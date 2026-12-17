"""Resumable, bounded drafting and independent review of design modules."""

import asyncio
import json
from hashlib import sha256

from pydantic import ValidationError

from backend.discussions.consolidation import behavior_key
from backend.initial_drafts.collaboration import draft_entry_source_seqs
from backend.initial_drafts.contracts import DesignDecision
from .contracts import (
    DuplicateJSONKey, check_module_updates, coalesce_findings, finding_identity, related_obligations, SPEC_SCHEMA, IntegrationOutput, DirectedPrompt, RequirementChange, ReviewOutput, RoleRuleError, build_messages,
    check_source_map, check_sources, normalize_scribe, validate_output, _recover_role_json, revision_evidence,
)
from .prompt_builder import CANDIDATE_EVIDENCE_RULES, ContextProblem, fit_role_prompt, read_prompt_data, retry_messages
from .provider import CONTEXT_ERRORS, Completion, ProviderError
from .review_reuse import digest, seed_reviews
from .runner import _validation_diagnostic


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def decision_id(decision, previous, slot):
    """A page position is not an identity across revisions."""
    if not previous:
        return slot

    def identity(item):
        return (item.get("topic"), item.get("conclusion"), sorted(item.get("module_ids", ())),
                sorted(item.get("requirement_ids", ())))

    key = identity(decision)
    matches = [old["id"] for old in previous if identity(old) == key]
    if len(matches) == 1:
        return matches[0]
    return f"{slot}-{sha256(_json(key).encode()).hexdigest()[:12]}"


def _decode(raw):
    try:
        value = _recover_role_json(raw, allow_identical=True)
    except DuplicateJSONKey as exc:
        raise PageFormatError(
            "JSON 同名字段的值冲突。请重新生成当前段，每个对象中的字段只写一次。"
            "需求 ID 不得重复，source_map 每个 ID 只写一次，多条依据合在一个序号数组中。"
        ) from exc
    if not isinstance(value, dict):
        raise RoleRuleError("设计阶段必须返回 JSON 对象")
    return value


def _encoded_schema(properties, required):
    return _json({"properties": properties, "required": required, "$defs": SPEC_SCHEMA["$defs"]})


GLOBAL_FIELDS = {key: value for key, value in SPEC_SCHEMA["properties"].items() if key != "requirements"}
FOUNDATION_SCHEMA = _encoded_schema(GLOBAL_FIELDS, [key for key in SPEC_SCHEMA["required"] if key != "requirements"])
PAGE_LIMIT = 12
# Candidate pages cannot authorize adoption of a decision.
_PAGE_DECISION = DesignDecision.model_json_schema()
_PAGE_DECISION["properties"]["status"]["enum"] = ["proposed", "deferred"]
REQUIREMENTS_SCHEMA = _encoded_schema({
    "requirements": {**SPEC_SCHEMA["properties"]["requirements"], "minItems": 0, "maxItems": PAGE_LIMIT},
    "source_map": {"type": "object", "additionalProperties": {
        "type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1, "uniqueItems": True}},
    "more": {"type": "boolean"},
    "requirement_changes": {"type": "array", "items": RequirementChange.model_json_schema()},
    "design_decisions": {"type": "array", "items": _PAGE_DECISION},
}, ["requirements", "source_map", "more"])
RECOVERABLE = {*CONTEXT_ERRORS, "output_truncated", "timeout", "invalid_output"}
SEGMENTED_MODULE_COUNT = 4
SEGMENTED_DRAFT_REQUIREMENT_COUNT = 24
REQUIREMENT_PAGE_SIZE = 8


def needs_segmented_review(module_count, requirement_count):
    """判断冻结稿是否需要在全局评审之外逐模块评审。"""
    return module_count >= SEGMENTED_MODULE_COUNT or (module_count > 0 and requirement_count > 36)


class PageFormatError(RoleRuleError):
    """Safe, server-authored feedback to retain across retries."""


def _requirement_page(raw):
    page = _decode(raw)
    items = page.get("requirements")
    if not isinstance(items, list):
        raise PageFormatError("requirements 必须是顶层数组，无需求时返回 []")
    if len(items) > PAGE_LIMIT:
        raise PageFormatError(f"requirements 每页最多 {PAGE_LIMIT} 条，请拆分并设置 more=true")

    # Accept explicit per-item citations without inferring a source from context.
    mapping = page.setdefault("source_map", {})
    if not isinstance(mapping, dict):
        raise PageFormatError("source_map 必须是以需求 ID 为键、消息序号数组为值的对象")
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise PageFormatError("requirements 每个条目都必须提供字符串 id")
        rid = item["id"]
        if rid.strip().casefold() in seen:
            raise PageFormatError("同页需求 ID 重复。相同行为合并为一条，不同行为分配独立 ID 并同步 source_map")
        seen.add(rid.strip().casefold())
        if "source_seqs" in item:
            inline = item.pop("source_seqs")
            if rid in mapping and mapping[rid] != inline:
                raise PageFormatError("source_map 与条目来源不一致，请核对后只保留 source_map")
            mapping[rid] = inline
        seqs = mapping.get(rid)
        if not isinstance(seqs, list) or not seqs or any(type(seq) is not int or seq < 1 for seq in seqs):
            raise PageFormatError("source_map 必须为每条需求提供非空的原始消息序号数组")
    if not items and mapping:
        raise PageFormatError("空需求段的 source_map 必须为 {}")
    more = page.get("more")
    if not isinstance(more, bool) or (not items and more):
        raise PageFormatError("more 必须是布尔值，空页必须为 false")
    return page


def review_aliases(request):
    keys = {issue.issue_id for issue in request.issues}
    return {f"R{n}": issue.issue_id for n, issue in enumerate(request.issues, 1) if f"R{n}" not in keys}


def expand_review_delta(request, raw):
    """Only an explicit keep-open instruction may reuse the previous finding."""
    data = _recover_role_json(raw, allow_identical=False)
    if not isinstance(data, dict) or "findings" in data:
        return raw
    aliases = review_aliases(request)
    previous = {issue.issue_id: issue for issue in request.issues}
    unchanged = data.pop("unchanged_open", [])
    entries = data.setdefault("reassessments", [])
    if not isinstance(unchanged, list) or not isinstance(entries, list):
        raise PageFormatError("unchanged_open 和 reassessments 必须为数组")
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("issue_id"), str):
            entry["issue_id"] = aliases.get(entry["issue_id"], entry["issue_id"])
    for key in unchanged:
        if not isinstance(key, str) or aliases.get(key, key) not in previous:
            raise PageFormatError("unchanged_open 只允许历史编号中已列出的 ID")
        prior = previous[aliases.get(key, key)]
        if not prior.source_seqs:
            raise PageFormatError("无原始证据的问题不能简写，须提供复核依据")
        entries.append(dict(issue_id=prior.issue_id, status="open", description=prior.description,
                            source_seqs=prior.source_seqs))
    return _json(data)


class DesignStages:
    def __init__(self, provider, repository, owner):
        self.provider = provider
        self.repo = repository
        self.owner = owner

    async def complete(self, request, messages):
        drafting = request.kind == "draft"
        modules = ([entry.content for entry in request.working_review.entries if entry.section == "modules"]
                   if drafting and request.working_review else
                   (request.draft.design_context or {}).get("module_index", ()) if request.draft else ())
        complex_design = len(modules) >= SEGMENTED_MODULE_COUNT or bool(
            request.working_review and request.working_review.from_staged_outline)
        known_requirements = (len(request.draft.source_map) if request.draft else len(request.previous_requirement_ids))
        split_candidate = complex_design or known_requirements > SEGMENTED_DRAFT_REQUIREMENT_COUNT
        key = sha256(_json(["design/v1", getattr(self.provider, "model", None), messages, modules]).encode()).hexdigest()
        sid, task = request.session_id, request.logical_task_id
        stage = "candidate" if drafting else "module_review"
        state = self.repo.read_adaptive_draft(sid, task, key) or {
            "design_stage": stage, "units": {}, "attempts": {}, "status": "running",
        }
        units = state["units"]
        budgeted = hasattr(self.provider, "complete_section")
        gate = asyncio.Semaphore(3)
        usage = {}
        if "final" in units and drafting and not split_candidate and not state.get("segmented"):
            try:
                cached = validate_output(request, _json(units["final"]))
                return Completion(cached.model_dump_json(), module_topics=state.get("module_topics"))
            except ValueError:
                units.pop("final")
        state["status"] = "running"

        def save():
            self.repo.write_adaptive_draft(sid, task, request.input_version, key, self.owner, state,
                                           status="discussing" if drafting else "reviewing")

        def charge(completion):
            for field, amount in (completion.usage or {}).items():
                if isinstance(amount, int):
                    usage[field] = usage.get(field, 0) + amount

        budget_failure = None

        async def run_unit(name, call, validate):
            nonlocal budget_failure
            if name in units:
                try:
                    return validate(_json(units[name]))
                except (ValueError, TypeError, KeyError) as exc:
                    if isinstance(exc, PageFormatError):
                        state.setdefault("page_feedback", {})[name] = str(exc)
                    # 旧检查点也必须通过当前分片的来源校验。
                    units.pop(name)
            async with gate:
                retry_diagnostic = state.get("page_feedback", {}).get(name)
                for retry in range(2):
                    if budget_failure:
                        raise ProviderError(budget_failure.code)
                    state["attempts"][name] = state["attempts"].get(name, 0) + 1
                    save()
                    try:
                        async with asyncio.timeout(50):
                            response = await call(retry_diagnostic)
                        charge(response)
                        result = validate(response.content)
                    except TimeoutError:
                        code, retry_diagnostic = "timeout", "上一请求超时，简明完成本段"
                    except ProviderError as exc:
                        for field, amount in (exc.usage or {}).items():
                            if isinstance(amount, int):
                                usage[field] = usage.get(field, 0) + amount
                        code, retry_diagnostic = exc.code, exc.diagnostic or exc.code
                    except ContextProblem as exc:
                        code, retry_diagnostic = exc.code, str(exc)
                    except (ValueError, TypeError, KeyError) as exc:
                        if isinstance(exc, PageFormatError):
                            state.setdefault("page_feedback", {})[name] = str(exc)
                        code = "invalid_output"
                        retry_diagnostic = (str(exc) if isinstance(exc, RoleRuleError) else
                                            _validation_diagnostic(request, exc) if isinstance(exc, ValidationError) else
                                            "JSON 字段结构无效")
                    else:
                        state.get("page_feedback", {}).pop(name, None)
                        units[name] = result
                        save()
                        return result
                    expensive_review = name == "review:global" and len(request.issues) >= 12
                    if retry or code not in RECOVERABLE or expensive_review:
                        if expensive_review:
                            state.setdefault("page_feedback", {})[name] = retry_diagnostic
                        failure = ProviderError(code, diagnostic=f"{name}: {retry_diagnostic}", usage=usage)
                        if code in {"discussion_budget_exhausted", "discussion_call_budget_exhausted"} and not budget_failure:
                            budget_failure = failure
                        raise failure

        async def parallel(calls):
            # Await all in-flight units before reporting a failure. Successful siblings stay checkpointed.
            results = await asyncio.gather(*calls, return_exceptions=True)
            # A validation failure must not hide a sibling's budget pause.
            if budget_failure:
                raise budget_failure
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            return results

        async def section(contract, data, diagnostic, budget=4800):
            payload = {"session_id": sid, "logical_task_id": task, "input_version": request.input_version,
                       "topic_id": request.topic_id, **data, "上次校验反馈": diagnostic}
            prompt = [{"role": "system", "content": contract + "。只输出 JSON。来源只使用给定 seq。未知信息保留为空或待确认。"},
                      {"role": "user", "content": _json(payload)}]
            read_prompt_data(prompt, expected=payload)
            return await self.provider.complete_section(request, prompt, budget)

        def evidence(seqs):
            entries = [{"seq": message.seq, "role": message.role, "text": message.text}
                       for message in request.messages if message.seq in seqs]
            if set(seqs) - {row["seq"] for row in entries}:
                raise ProviderError("context_evidence_missing", diagnostic="分段需要的证据不在当前快照中")
            return entries

        async def send_role(scoped, prompt):
            final_prompt, valid_request, _ = fit_role_prompt(scoped, prompt)
            if len(valid_request.messages) != len(scoped.messages):
                raise ContextProblem("context_evidence_missing", "角色分段遗漏任务快照中的消息")
            return await self.provider.complete(valid_request, final_prompt)

        working = request.working_review
        shared_entries = (*working.goals, *working.constraints, *working.assumptions) if working else ()
        shared_context = {"working_draft_id": working.draft_id, "working_draft_revision": working.revision,
                          "goals": [entry.content for entry in working.goals],
                          "constraints": [entry.content for entry in working.constraints],
                          "assumptions": [entry.content for entry in working.assumptions]} if working else {}
        if drafting:
            shared_context["related_obligations"] = related_obligations(request.issues)
        shared_context.update(issues=[issue.model_dump(mode="json", exclude_none=True) for issue in request.issues],
                              host_feedback=list(request.host_feedback))
        globals_seqs = {m.seq for m in request.messages if m.role == "user"}
        globals_seqs.update(seq for issue in request.issues for seq in issue.source_seqs)
        globals_seqs.update(request.protected_source_seqs)
        globals_seqs.update(seq for entry in shared_entries for seq in entry.source_seqs)

        def module_context(module):
            mid = module["id"]
            refs = {mid, module.get("parent_id"), *module.get("depends_on", ()), *module.get("interacts_with", ()),
                    *module.get("scenario_ids", ()), *module.get("risk_ids", ())}
            entries = [item for item in working.entries if item.target_id in refs
                       or (item.section == "business_flows" and any(
                           step.get("module_id") == mid for step in item.content.get("steps", ())))] if working else []
            seqs = globals_seqs | {seq for entry in entries for seq in entry.source_seqs}
            return {**shared_context, "module": module,
                    "related_design": [entry.content for entry in entries if entry.content != module],
                    "evidence": evidence(seqs)}

        async def module_topic(module):
            mid = module["id"]
            specialist = "architect" if "architect" in request.allowed_roles else next(iter(request.allowed_roles), "product")
            context = module_context(module)
            # The role envelope already carries these sources verbatim in messages.
            seqs = {row["seq"] for row in context.pop("evidence")}
            sub = request.model_copy(update={
                "logical_task_id": f"{task}:topic:{mid}", "role": specialist, "kind": "statement",
                "draft": None, "working_review": None, "issues": [], "initial_outline": None, "host_feedback": (),
                "directed": DirectedPrompt(kind="focused_analysis", draft_item_id=mid),
                "focus": "检查这个模块的职责、接口、风险和可观察验收条件，给出供成稿参考的建议。",
                "draft_excerpt": [_json(context)],
                "consensus": [], "user_input": "用户目标和业务约束见给定依据。",
                "protected_source_seqs": sorted(seqs),
                "messages": [m for m in request.messages if m.seq in seqs],
            })
            def validate(raw):
                return validate_output(sub, raw).model_dump(mode="json")
            prompt = build_messages(sub)
            return await run_unit(f"topic:{mid}", lambda feedback: send_role(
                sub, retry_messages(prompt, feedback) if feedback else prompt), validate)

        def complete_result(value):
            units["final"] = value
            state["status"] = "complete"
            save()
            return Completion(_json(value), usage or None, state.get("module_topics"))

        try:
            if drafting:
                topics = await parallel(module_topic(module) for module in modules) if complex_design else []
                if topics:
                    state["module_topics"] = {module["id"]: note for module, note in zip(modules, topics, strict=True)}
                if not budgeted or not split_candidate and not state.get("segmented"):
                    try:
                        if topics:
                            request = request.model_copy(update={"draft_excerpt": [*request.draft_excerpt,
                                *[f"{module['name']}：{note['text']}" for module, note in zip(modules, topics, strict=True)]]})
                            messages = build_messages(request)
                        async with asyncio.timeout(45):
                            response = await send_role(request, messages)
                        charge(response)
                        return complete_result(validate_output(request, response.content).model_dump(mode="json"))
                    except (ProviderError, ValueError, TimeoutError) as exc:
                        if not budgeted or (isinstance(exc, ProviderError) and exc.code not in RECOVERABLE):
                            raise
                        state["segmented"] = True
                        save()
                return complete_result(await self._compose(request, modules, topics, module_context, shared_context,
                                                           globals_seqs, evidence, run_unit, section, parallel,
                                                           has_global_page=any(k.startswith("requirements:global:") for k in units)))
            seed_reviews(request, self.provider, self.repo, state)
            result = await self._review(request, messages, modules, run_unit, parallel, send_role)
            state["review_hashes"] = {m["id"]: digest(units["review:" + m["id"]]) for m in modules}
            return complete_result(result)
        except ContextProblem as exc:
            state["status"] = "paused"
            save()
            raise ProviderError(exc.code, diagnostic=str(exc), usage=usage) from None
        except (ValueError, TypeError, KeyError) as exc:
            state["status"] = "paused"
            save()
            diagnostic = str(exc) if isinstance(exc, RoleRuleError) else "设计阶段结果无法通过结构校验"
            raise ProviderError("invalid_output", diagnostic=diagnostic, usage=usage) from None
        except Exception:
            state["status"] = "paused"
            save()
            raise

    async def _compose(self, request, modules, topics, module_context, shared_context, global_seqs, evidence,
                       run_unit, section, parallel, *, has_global_page=False):
        global_context = {**shared_context, "evidence": evidence(global_seqs), "consensus": request.consensus,
                          "module_index": [{"id": item["id"], "name": item["name"]} for item in modules]}
        if modules:
            global_context["module_baseline"] = [
                {k: entry[k] for k in ("id", "name", "depends_on", "interacts_with", "acceptance_criteria") if k in entry}
                for entry in modules]
        foundation_prompt = ("撰写全局规格，不撰写需求条目。返回 text、source_seqs、content 和可选的 "
                             "agreements、alternatives、disagreements、assumptions、risks 均为字符串数组，引用统一写入顶层 source_seqs。"
                             "以通过交付验收为目标，先逐条落实本轮阻断，禁止用扩写需求取代修复。"
                             "如指出模块依赖、交互或验收缺失，按 module_baseline 修订，顶层 module_updates 为对象，"
                             "键是待修改模块 ID，值为完整的 depends_on、interacts_with、acceptance_criteria、source_seqs 四个数组。"
                             "保留有效验收，补齐可观察的成功和失败结果。落实整改的模块在 source_seqs 引用对应 "
                             "closure_source_seqs 中的实际回应，未落实不得引用。没有改动则省略。"
                             "整理回执中的需求数量是历史统计，不能当作数量指标。"
                             "先按用户可观察的独立行为规划归属，在顶层返回 ownership 数组，每项为 "
                             "{behavior:行为短句,owner:一个模块ID或global}。同一行为只分配一次，跨模块实现仍指定唯一主责。"
                             "正反例、边界和失败路径并入原行为验收。暂定策略、实现细节和评审意见不单列为需求。"
                             "交付要求和全局验收条件每项最多 120 个字符，长条目按独立条件拆开，保留原意和限制。"
                             + CANDIDATE_EVIDENCE_RULES + "content 字段符合 " + FOUNDATION_SCHEMA)
        def foundation(raw):
            value = _decode(raw)
            normalize_scribe(value)
            content = value.get("content")
            if not isinstance(content, dict) or set(content) != GLOBAL_FIELDS.keys():
                raise RoleRuleError("全局段必须逐项返回规格字段，需求单独生成")
            # A local validator uses the same field limits, without requiring the separately generated requirements.
            from jsonschema import Draft202012Validator
            schema = {"type": "object", "properties": GLOBAL_FIELDS, "required": list(GLOBAL_FIELDS)}
            if error := next(Draft202012Validator(schema).iter_errors(content), None):
                if error.validator == "maxLength":
                    field, *indices = error.absolute_path
                    position = f"第 {indices[0] + 1} 项" if indices else ""
                    raise PageFormatError(f"全局段 {field} {position}超过 {error.validator_value} 个字符，请保留条件并精简表述")
                raise RoleRuleError(f"全局段 {list(error.absolute_path)}: {error.validator}")
            # Validate the shared notes before caching, so a bad field retries
            # this section instead of breaking every subsequent assembly.
            notes = {key: value[key] for key in IntegrationOutput.model_fields if key in value}
            value.update(IntegrationOutput.model_validate(notes).model_dump(exclude_none=True))
            check_sources(value["source_seqs"], global_seqs)
            if "module_updates" in value:
                if not isinstance(value["module_updates"], dict):
                    raise PageFormatError("module_updates 必须为以模块 ID 为键的对象")
                check_module_updates(value["module_updates"], modules, global_seqs)
            return value
        base = await run_unit("global-spec", lambda diagnostic: section(foundation_prompt, global_context, diagnostic), foundation)
        base = dict(base)
        modules = [{**entry, **base.get("module_updates", {}).get(entry["id"], {})} for entry in modules]
        plan = base.pop("ownership", [])
        owners = {"global", *(m["id"] for m in modules)}
        ownership = {}
        for entry in plan if isinstance(plan, list) else ():
            if (isinstance(entry, dict) and isinstance(entry.get("behavior"), str)
                    and isinstance(entry.get("owner"), str) and entry["owner"] in owners):
                ownership.setdefault(entry["behavior"].strip()[:100], entry["owner"])
        written = []
        global_specification = {key: base["content"][key] for key in (
            "goals", "technical_constraints", "development_constraints", "delivery_requirements", "acceptance_criteria",
            "confirmed_assumptions",
        )}
        previous = request.draft
        previous_decisions = (previous.design_context or {}).get("design_decisions", ()) if previous else ()
        prior_scopes = (previous.design_context or {}).get("requirement_scopes", {}) if previous else {}
        previous_items = (previous.content["requirements"] if previous else [{"id": rid} for rid in request.previous_requirement_ids])
        existing = {item["id"] for item in previous_items}
        revision_sources = revision_evidence(request) if previous else set()
        catalog = [[row["id"], row.get("text", "")[:64]] for row in previous_items]
        by_module = {item["id"]: [] for item in modules}
        by_module[None] = []
        for item in previous_items:
            owner = next((mid for mid in prior_scopes.get(item["id"], {}).get("module_ids", ()) if mid in by_module), None)
            by_module[owner].append(item)

        # With one module, a second writer sees the same inputs and duplicates
        # the same behaviors. Keep a global page when it owns prior IDs.
        single_scope = len(modules) == 1 and not by_module[None] and not has_global_page

        async def requirements(module, note):
            mid = module["id"] if module else None
            context = module_context(module) if module else global_context
            previous_items = by_module[mid]
            result = []
            covered_behaviors = set()
            for index, offset in enumerate(range(0, max(1, len(previous_items)), REQUIREMENT_PAGE_SIZE)):
                batch = previous_items[offset:offset + REQUIREMENT_PAGE_SIZE]
                pending = {item["id"]: item for item in batch}
                for page in range(24):
                    name = f"requirements:{mid or 'global'}:{index}:{page}"
                    prompt = ("仅撰写当前范围的需求。返回 requirements、source_map（每条需求对应消息序号数组）、"
                              "requirement_changes（删除或合并时填写 previous_id、replacement_ids、reason）和布尔 more。"
                              "可用 design_decisions 保留带依据的建议，包含 id、topic、conclusion、rationale、"
                              "source_seqs、本页需求的 requirement_ids、有效模块的 module_ids 及 proposed 或 deferred 状态。"
                              "仅在有实质架构取舍时记录决策，普通规则放入需求及其验收。"
                              "related_obligations 中同因的意见合并修订原需求，逐项覆盖关闭条件。"
                              "仅在实际落实整改时，向对应条目的 source_map 加入该问题 closure_source_seqs 中的回应序号，"
                              "保留原用户依据，不可为消除阻断直接填入所有序号。"
                              "ownership 指定主责。先查 written 中其他范围已写的行为，同一行为只写一条。"
                              "跨模块只由主责写，正反例、错误处理、不同状态合为验收条件，不能按技术层或评审编号拆条。"
                              "没有独立用户行为要补充时返回空页。不得重复已覆盖的行为来填满页面。"
                              "先核对全局旧需求索引 catalog，已有行为沿用原 ID，只修改所属批次。"
                              "修订时新增独立条目须引用 revision_sources，不能将旧需求换编号重写。"
                              "暂定策略仅记录为 deferred 设计决策，禁止写入正式需求或验收。"
                              "优先合并同一行为的正反例，避免按每个输入值拆条。不要为凑页数填 more=true。"
                              "最多 12 条。以 global_specification 中的统一范围、接口、数据和验收口径为准。"
                              "与用户证据冲突或尚未确认的设计作为决策提议，不能写成硬性需求。"
                              "每个 JSON 对象内键名唯一。source_map 每个需求 ID 仅出现一次，多条来源放进同一个数组。"
                              "只允许使用 pending_ids 中的旧 ID，catalog 和 written 仅用来查重，不可复制到本页。"
                              "pending_ids 已空且没有新的独立行为时，立即返回空页，more=false。"
                              "previous 是本批尚未处理的旧需求。逐项沿用原 ID（含未改动项），删除、合并或拆分须在 "
                              "requirement_changes 说明原 ID 去向。优先处理旧需求，每页至少处理一条待处理的旧需求。"
                              "不要重复此前页或修改其他批次的旧需求。新增需求用 NEW-1 等本页临时 ID。"
                              "本批还有待处理的旧需求或新增需求时 more=true。source_map 的键必须与本页需求 ID 完全一致。"
                              '无需求时返回 {"requirements":[],"source_map":{},"more":false}。契约 ' + REQUIREMENTS_SCHEMA)
                    if single_scope:
                        prompt = "本项目仅有一个模块，在同一份需求表内覆盖业务、交付与验收，每项行为只写一次。" + prompt
                    elif modules and not mid:
                        prompt = ("当前是全局段，仅新增跨模块约束或整体验收、部署要求。"
                                  "单个模块的业务行为及其正反例由该模块撰写，不在全局段重复。"
                                  "仍须处理 previous 中的所有旧需求。" + prompt)
                    elif mid:
                        prompt = "模块段只补本模块拥有的业务行为，避免重复全局条款或为同一职责定义第二套规则。" + prompt
                    data = {**context, "scope": "module" if mid else "global", "topic": note,
                            "global_specification": global_specification,
                            "ownership": ownership, "written": list(written),
                            "pending_ids": list(pending), "previous": list(pending.values()),
                            "covered": [item["text"][:140] for part in result for item in part["requirements"]]}
                    if previous and request.issues:
                        # The foundation sees all obligations. Do not make every
                        # page rewrite findings assigned to another owner.
                        page_ids = set(pending)
                        if mid:
                            page_ids.add(mid)
                        page_issues = [issue for issue in request.issues if issue.target_item in page_ids
                                       or not mid and issue.target_item not in (existing | by_module.keys())]
                        data["issues"] = [issue.model_dump(mode="json", exclude_none=True) for issue in page_issues]
                        data["related_obligations"] = related_obligations(page_issues)
                    if module:
                        data["valid_module_ids"] = sorted(by_module.keys() - {None})
                    page_sources = {row["seq"] for row in context["evidence"]}
                    if previous:
                        page_sources.update(revision_sources)
                        data.update(base_draft_id=previous.id, base_draft_revision=previous.revision,
                                    catalog=catalog, revision_sources=sorted(revision_sources))
                        page_sources.update(seq for item in batch for seq in previous.source_map.get(item["id"], ()))
                    page_sources.update((note or {}).get("source_seqs", ()))
                    data["evidence"] = evidence(page_sources)
                    def parse(raw):
                        candidate = _requirement_page(raw)
                        items = candidate["requirements"]
                        mapping = candidate["source_map"]
                        if items:
                            check_source_map({**base["content"], "requirements": items}, mapping, page_sources)
                        changes = [RequirementChange.model_validate(item) for item in candidate.get("requirement_changes", ())]
                        changed = {item.previous_id for item in changes}
                        if previous and existing:
                            replacements = {rid for change in changes for rid in change.replacement_ids}
                            for rid in mapping.keys() - existing - replacements:
                                if not revision_sources.intersection(mapping[rid]):
                                    raise PageFormatError("新增需求须引用 revision_sources，否则请更新 previous 原条目")
                        if len(changes) != len(changed):
                            raise PageFormatError("requirement_changes 中每个 previous_id 只能登记一次")
                        if (changed | (mapping.keys() & existing)) - pending.keys():
                            raise PageFormatError("旧需求 ID 只能在所属分片中修改。仅处理 pending_ids 中的旧条目，"
                                                  "不得重新输出已完成的需求。没有待处理项和独立新增时返回空页，more=false。")
                        missing = pending.keys() - mapping.keys() - changed
                        if missing and (not candidate["more"] or len(missing) == len(pending)):
                            raise PageFormatError(
                                f"未处理旧需求 {', '.join(sorted(missing))}。保留原 ID 或在 requirement_changes 说明去向；"
                                "本页至少处理一条旧需求，剩余项可用 more=true 续写")
                        if (candidate["more"] and not pending and items
                                and all(behavior_key(row) in covered_behaviors for row in items)):
                            raise PageFormatError("续页重复已有行为。只补独立的新行为，无遗漏时返回空页并设置 more=false")
                        for item in changes:
                            if set(item.replacement_ids) - (mapping.keys() | existing):
                                raise RoleRuleError("变更记录引用了未知需求")
                        for item in candidate.get("design_decisions", ()):
                            decision = DesignDecision.model_validate(item)
                            check_sources(decision.source_seqs, page_sources)
                            if decision.status not in {"proposed", "deferred"}:
                                raise PageFormatError("设计决策 status 只能为 proposed 或 deferred，采纳需要用户确认")
                            if set(decision.module_ids) - (by_module.keys() - {None}):
                                raise PageFormatError("设计决策 module_ids 只能引用给定模块 ID，无关联时留空")
                            if set(decision.requirement_ids) - (mapping.keys() | existing):
                                raise PageFormatError("设计决策 requirement_ids 请引用本页 requirements 的实际 ID")
                        return candidate
                    part = await run_unit(name, lambda diagnostic: section(prompt, data, diagnostic), parse)
                    # Advance only after validation, including when replaying a checkpoint.
                    for rid in part["source_map"]:
                        pending.pop(rid, None)
                    for change in part.get("requirement_changes", ()):
                        pending.pop(change["previous_id"], None)
                    result.append(part)
                    covered_behaviors.update(behavior_key(row) for row in part["requirements"])
                    written.extend([mid or "global", item["text"][:100]] for item in part["requirements"])
                    if not part.get("more"):
                        break
                else:
                    raise ProviderError("design_page_limit", diagnostic="需求分片未能在预算内收敛")
            return mid, result

        scopes_to_write = [] if single_scope else [(None, None)]
        scopes_to_write.extend(zip(modules, topics or [None] * len(modules), strict=True))
        # Only the requirement writers depend on earlier scopes. Keep independent
        # checkpoints when a malformed page needs correction on the next run.
        slices, invalid = [], None
        for module, note in scopes_to_write:
            try:
                slices.append(await requirements(module, note))
            except ProviderError as exc:
                if exc.code != "invalid_output":
                    raise
                invalid = invalid or exc
        if invalid:
            raise invalid
        requirements_all, changes, decisions, source_map, scopes = [], [], [], {}, {}
        reserved_ids = {rid.casefold() for rid in existing}
        for mid, parts in slices:
            for ordinal, part in enumerate(parts):
                key = sha256(_json([mid, ordinal]).encode()).hexdigest()[:12]
                # A new row can occupy an old row's position after a reorder or deletion.
                renames = {}
                for index, item in enumerate(part["requirements"], 1):
                    rid = item["id"]
                    if rid not in existing:
                        rid = f"REQ-{key}-{index}"
                        while rid.casefold() in reserved_ids:
                            index += 1
                            rid = f"REQ-{key}-{index}"
                        reserved_ids.add(rid.casefold())
                    renames[item["id"]] = rid
                for item in part["requirements"]:
                    rid = renames[item["id"]]
                    requirements_all.append({**item, "id": rid})
                    source_map[rid] = part["source_map"][item["id"]]
                    inherited = prior_scopes.get(rid)
                    scopes[rid] = inherited if inherited else ({"module_ids": [mid], "scope": "modules"} if mid else {"scope": "global"})
                changes.extend({**item, "replacement_ids": [renames.get(rid, rid) for rid in item["replacement_ids"]]}
                               for item in part.get("requirement_changes", ()))
                for index, item in enumerate(part.get("design_decisions", ())):
                    entry = {**item, "requirement_ids": [renames.get(rid, rid) for rid in item.get("requirement_ids", ())]}
                    entry["id"] = decision_id(entry, previous_decisions, f"ADR-{key}-{index + 1}")
                    decisions.append(entry)
        candidate = {**base, "content": {**base["content"], "requirements": requirements_all}, "source_map": source_map,
                     "requirement_scopes": scopes, "requirement_changes": changes, "design_decisions": decisions,
                     "source_seqs": list(dict.fromkeys([*base["source_seqs"], *(seq for seqs in source_map.values() for seq in seqs)]))}
        return validate_output(request, _json(candidate)).model_dump(mode="json")

    async def _review(self, request, messages, modules, run_unit, parallel, send_role):
        design = request.draft.design_context
        scopes = design.get("requirement_scopes", {})
        detail = {item["id"]: item for item in design.get("module_details", ())}
        async def module_review(module):
            mid = module["id"]
            references = {mid, module.get("parent_id"), *module.get("depends_on", ()), *module.get("interacts_with", ())}
            module_details = [entry for identifier, entry in detail.items() if identifier in references]
            if mid not in detail:
                module_details.insert(0, module)
            source_map = {rid: seqs for rid, seqs in request.draft.source_map.items() if mid in scopes.get(rid, {}).get("module_ids", ())}
            context = {"module_index": [module], "module_details": module_details,
                       "requirement_scopes": {rid: scopes[rid] for rid in source_map},
                       "flow_index": [item for item in design.get("flow_index", ()) if mid in item.get("module_ids", ())],
                       "design_decisions": [item for item in design.get("design_decisions", ()) if mid in item.get("module_ids", ())]}
            context["project_module_index"] = design.get("module_index", [])
            context["tracked_obligations"] = [
                [issue.issue_id, issue.target_item, issue.severity, issue.closure_condition]
                for issue in request.issues if issue.target_item in {mid, *source_map, "requirements", "acceptance_criteria"}]
            draft = request.draft.model_copy(update={"design_context": context, "source_map": source_map,
                "content": {**request.draft.content, "requirements": [item for item in request.draft.content["requirements"]
                                                                    if item["id"] in source_map]}})
            seqs = {seq for group in source_map.values() for seq in group}
            seqs.update(seq for field in ("module_details", "design_decisions", "flow_index")
                        for item in context[field] for seq in draft_entry_source_seqs(item))
            sub = request.model_copy(update={"draft": draft, "issues": [], "logical_task_id": f"{request.logical_task_id}:module:{mid}",
                "topic": (f"独立评审模块 {module['name']}，只检查本模块独有的缺陷。跨模块一致性由全局评审负责。"
                          "project_module_index 是全项目模块关系。当前需求只是局部切片，不能据此认定其他模块缺失、所有需求只归本模块或全局需求重复。"
                          "只报没有纳入历史整改的独立交付风险，同一问题在不同条目出现时合并证据。"
                          "tracked_obligations 是历史问题索引，同一问题仍存在时沿用其编号和关闭条件，"
                          "不得换编号重复报告。历史问题关闭由全局复核。"),
                "user_input": "依据冻结规格和给定来源。",
                "protected_source_seqs": sorted(seqs),
                "messages": [m for m in request.messages if m.seq in seqs or m.role == "user"]})
            def validate(raw):
                output = validate_output(sub, raw)
                report = output.model_dump(mode="json")
                allowed = {mid, *source_map, *(item["id"] for item in context["design_decisions"])}
                for item in report["findings"]:
                    if item["target_item"] not in allowed:
                        item["target_item"] = mid
                return report
            prompt = build_messages(sub)
            return mid, await run_unit(f"review:{mid}", lambda feedback: send_role(
                sub, retry_messages(prompt, feedback) if feedback else prompt), validate)

        local = await parallel(module_review(module) for module in modules)
        def global_review(raw):
            if len(request.issues) >= 12:
                raw = expand_review_delta(request, raw)
            return validate_output(request, raw).model_dump(mode="json")
        previous = {issue.issue_id: issue for issue in request.issues}
        def issue_key(finding):
            target, severity = finding["target_item"], finding["severity"]
            prior = previous.get(finding["issue_id"])
            if prior and (target, severity) == (prior.target_item, prior.severity):
                return prior.issue_id
            identity = finding_identity(target, severity, finding["closure_condition"])
            for prior in request.issues:
                if identity == finding_identity(prior.target_item, prior.severity, prior.closure_condition):
                    return prior.issue_id
            key = f"module-{sha256(_json(identity).encode()).hexdigest()[:24]}"
            if key in design.get("closed_issue_ids", ()):
                return f"module-{sha256(_json([request.draft.id, identity]).encode()).hexdigest()[:24]}"
            return key

        overview = [{"module_id": mid, "verdict": review["verdict"], "source_seqs": review["source_seqs"],
                     "findings": [{**item, "issue_id": issue_key(item)} for item in review["findings"]
                                  if item["status"] == "open"]}
                    for mid, review in local]
        async def send_global(feedback):
            summary = {"独立模块评审摘要": overview,
                       "分工": "模块问题自动汇入结果。仅新增独立的跨模块缺陷，禁止复述模块或历史问题。"
                               "模块仍发现的历史阻断须维持 open。已满足关闭条件的历史问题逐条引用证据关闭。",
                       "引用规则": "只复制当前 review_target_ids 中的单个 ID。跨模块重复问题使用 requirements。"
                                   "旧需求合并后用当前 ID，暂定策略不作正式验收。"}
            if len(request.issues) >= 12:
                summary["复核简写"] = (
                    "历史问题可使用下方短编号，逐项复核后，未改变且仍待整改的编号可统一放在顶层 "
                    "unchanged_open 数组，不要在 reassessments 重复。关闭或有新证据的仍逐条填写 "
                    "reassessments 并引用依据。新增问题不能用短编号。禁止遗漏、猜测编号或凭回应关闭。"
                )
                summary["历史编号"] = review_aliases(request)
            prompt = [*messages, {"role": "user", "content": _json(summary)}]
            if feedback:
                prompt = retry_messages(prompt, feedback)
            read_prompt_data(prompt, expected=summary, index=len(messages))
            return await send_role(request, prompt)

        global_result = await run_unit("review:global", send_global, global_review)
        combined = {**global_result, "findings": list(global_result["findings"]), "module_reviews": {}}
        tracked = {item["issue_id"]: index for index, item in enumerate(combined["findings"])}
        for mid, review in local:
            finding_ids = []
            new_blocker = False
            for finding in review["findings"]:
                key = issue_key(finding)
                finding_ids.append(key)
                blocking = finding["severity"] == "blocking" and finding["status"] == "open"
                new_blocker |= blocking
                if key not in tracked:
                    tracked[key] = len(combined["findings"])
                    combined["findings"].append({**finding, "issue_id": key})
                else:
                    current = combined["findings"][tracked[key]]
                    if key in previous or current["severity"] == finding["severity"]:
                        current["status"] = "open"
                        current["source_seqs"] = list(dict.fromkeys([*current["source_seqs"], *finding["source_seqs"]]))
                        if finding["description"] not in current["description"]:
                            current["description"] += "；" + finding["description"]
                        condition = finding["closure_condition"]
                        if condition != current["closure_condition"] and condition not in current["description"]:
                            current["description"] += "；模块复核要求：" + condition
                    elif blocking:
                        combined["findings"][tracked[key]] = {**finding, "issue_id": key}
            combined["module_reviews"][mid] = {"verdict": review["verdict"], "finding_ids": list(dict.fromkeys(finding_ids)),
                                               "source_seqs": review["source_seqs"]}
            if review["verdict"] == "NEEDS_INPUT" and new_blocker:
                combined["verdict"] = "NEEDS_INPUT"
                combined["questions"] = list(dict.fromkeys([*combined["questions"], *review["questions"]]))
        if combined["verdict"] == "PASS" and any(item["severity"] == "blocking" and item["status"] == "open"
                                                 for item in combined["findings"]):
            combined["verdict"] = "REVISE"
        return coalesce_findings(ReviewOutput.model_validate(combined), request.issues).model_dump(mode="json")
