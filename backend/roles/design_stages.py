"""Resumable, bounded drafting and independent review of design modules."""

import asyncio
import json
from hashlib import sha256

from pydantic import ValidationError

from backend.initial_drafts.collaboration import draft_entry_source_seqs
from backend.initial_drafts.contracts import DesignDecision
from .contracts import (
    SPEC_SCHEMA, IntegrationOutput, DirectedPrompt, RequirementChange, ReviewOutput, RoleRuleError, build_messages,
    check_source_map, check_sources, normalize_scribe, validate_output, _recover_role_json,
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
    value = _recover_role_json(raw, allow_identical=False)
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
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise PageFormatError("requirements 每个条目都必须提供字符串 id")
        rid = item["id"]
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
            return Completion(_json(units["final"]), module_topics=state.get("module_topics"))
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
                except (ValueError, TypeError, KeyError):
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
                    if retry or code not in RECOVERABLE:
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
        foundation_prompt = ("撰写全局规格，不撰写需求条目。返回 text、source_seqs、content 和可选的 "
                             "agreements、alternatives、disagreements、assumptions、risks 均为字符串数组，引用统一写入顶层 source_seqs。"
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
            return value
        base = await run_unit("global-spec", lambda diagnostic: section(foundation_prompt, global_context, diagnostic), foundation)
        global_specification = {key: base["content"][key] for key in (
            "goals", "technical_constraints", "development_constraints", "delivery_requirements", "acceptance_criteria",
            "confirmed_assumptions",
        )}
        previous = request.draft
        previous_decisions = (previous.design_context or {}).get("design_decisions", ()) if previous else ()
        prior_scopes = (previous.design_context or {}).get("requirement_scopes", {}) if previous else {}
        previous_items = (previous.content["requirements"] if previous else [{"id": rid} for rid in request.previous_requirement_ids])
        existing = {item["id"] for item in previous_items}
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
                              "优先合并同一行为的正反例，避免按每个输入值拆条。不要为凑页数填 more=true。"
                              "最多 12 条。以 global_specification 中的统一范围、接口、数据和验收口径为准。"
                              "与用户证据冲突或尚未确认的设计作为决策提议，不能写成硬性需求。"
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
                            "previous": list(pending.values()),
                            "covered": [item["text"][:140] for part in result for item in part["requirements"]]}
                    if module:
                        data["valid_module_ids"] = sorted(by_module.keys() - {None})
                    page_sources = {row["seq"] for row in context["evidence"]}
                    if previous:
                        data.update(base_draft_id=previous.id, base_draft_revision=previous.revision)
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
                        if len(changes) != len(changed):
                            raise PageFormatError("requirement_changes 中每个 previous_id 只能登记一次")
                        if (changed | (mapping.keys() & existing)) - pending.keys():
                            raise PageFormatError("旧需求 ID 只能在所属分片中修改。仅沿用 previous 中的 ID，新增需求使用本页临时 ID 并同步 source_map")
                        missing = pending.keys() - mapping.keys() - changed
                        if missing and (not candidate["more"] or len(missing) == len(pending)):
                            raise PageFormatError(
                                f"未处理旧需求 {', '.join(sorted(missing))}。保留原 ID 或在 requirement_changes 说明去向；"
                                "本页至少处理一条旧需求，剩余项可用 more=true 续写")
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
                    if not part.get("more"):
                        break
                else:
                    raise ProviderError("design_page_limit", diagnostic="需求分片未能在预算内收敛")
            return mid, result

        jobs = [] if single_scope else [requirements(None, None)]
        jobs.extend(requirements(module, note) for module, note in zip(
            modules, topics or [None] * len(modules), strict=True))
        slices = await parallel(jobs)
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
            # A split is one historical issue. Include every successor in each affected review.
            local_ids = set(source_map)
            for issue in request.issues:
                if local_ids.intersection(issue.successor_ids or ()):
                    for rid in issue.successor_ids:
                        if rid in request.draft.source_map:
                            source_map[rid] = request.draft.source_map[rid]
            context = {"module_index": [module], "module_details": module_details,
                       "requirement_scopes": {rid: scopes.get(rid, {}) for rid in source_map},
                       "flow_index": [item for item in design.get("flow_index", ()) if mid in item.get("module_ids", ())],
                       "design_decisions": [item for item in design.get("design_decisions", ()) if mid in item.get("module_ids", ())]}
            changes = [change for change in design.get("requirement_changes", ())
                       if isinstance(change, dict) and source_map.keys() & set(change.get("replacement_ids", ()))]
            if changes:
                context["requirement_changes"] = changes
            draft = request.draft.model_copy(update={"design_context": context, "source_map": source_map,
                "content": {**request.draft.content, "requirements": [item for item in request.draft.content["requirements"]
                                                                    if item["id"] in source_map]}})
            seqs = {seq for group in source_map.values() for seq in group}
            seqs.update(seq for field in ("module_details", "design_decisions", "flow_index")
                        for item in context[field] for seq in draft_entry_source_seqs(item))
            allowed = {mid, *source_map, *(item["id"] for item in context["design_decisions"])}
            local_targets = allowed - (source_map.keys() - local_ids)
            issues = [issue for issue in request.issues if issue.target_item in local_targets
                      or local_ids.intersection(issue.successor_ids or ())]
            for issue in issues:
                seqs.update(issue.source_seqs)
                seqs.update(issue.closure_source_seqs or ())
            sub = request.model_copy(update={"draft": draft, "issues": issues, "logical_task_id": f"{request.logical_task_id}:module:{mid}",
                "topic": f"独立评审模块 {module['name']}，发现只引用此模块、其需求和决策", "user_input": "依据冻结规格和给定来源。",
                "protected_source_seqs": sorted(seqs),
                "messages": [m for m in request.messages if m.seq in seqs or m.role == "user"]})
            def validate(raw):
                output = validate_output(sub, raw)
                report = output.model_dump(mode="json")
                for item in report["findings"]:
                    if item["target_item"] not in allowed:
                        raise RoleRuleError("module finding must identify a local target")
                return report
            prompt = build_messages(sub)
            return mid, await run_unit(f"review:{mid}", lambda feedback: send_role(
                sub, retry_messages(prompt, feedback) if feedback else prompt), validate)

        local = await parallel(module_review(module) for module in modules)
        def global_review(raw):
            return validate_output(request, raw).model_dump(mode="json")
        prior = {issue.issue_id for issue in request.issues}

        overview = [{"module_id": mid, "verdict": review["verdict"], "source_seqs": review["source_seqs"],
                     "findings": [{**item, "issue_id": _module_key(item, prior)} for item in review["findings"]
                                  if item["status"] == "open"]}
                    for mid, review in local]
        async def send_global(feedback):
            summary = {"独立模块评审摘要": overview}
            prompt = [*messages, {"role": "user", "content": _json(summary)}]
            if feedback:
                prompt = retry_messages(prompt, feedback)
            read_prompt_data(prompt, expected=summary, index=len(messages))
            return await send_role(request, prompt)

        global_result = await run_unit("review:global", send_global, global_review)
        combined = combine_reviews(global_result, local, request.issues)
        return ReviewOutput.model_validate(combined).model_dump(mode="json")


def _failure(item):
    # Keep case, operators, permissions and counterexamples. Never merge by similarity.
    return tuple(" ".join(item[field].split()) for field in ("target_item", "closure_condition", "description"))


def _module_key(item, prior):
    if item["issue_id"] in prior:
        return item["issue_id"]
    return "module-" + digest(_failure(item))[:24]


def combine_reviews(global_result, local, issues):
    """Preserve every historical assessment. Group only identical new failures."""
    prior = {issue.issue_id for issue in issues}
    by_id = {}
    by_failure = {}
    reports = {}
    questions = list(global_result["questions"])
    options = dict(global_result.get("question_options", {}))
    for item in global_result["findings"]:
        if item["issue_id"] in prior:
            by_id[item["issue_id"]] = item
    for issue in issues:
        if issue.issue_id not in by_id:
            raise RoleRuleError("missing global reassessment")
        by_failure[_failure(issue.model_dump())] = issue.issue_id
        by_failure[_failure(by_id[issue.issue_id])] = issue.issue_id

    def register(item, module=False):
        failure = _failure(item)
        key = item["issue_id"]
        if key in prior:
            return key  # Global reassessment has seen every module and the frozen evidence.
        if failure in by_failure:
            key = by_failure[failure]
            existing = by_id[key]
            if key in prior and (existing["severity"] == "blocking" or item["severity"] != "blocking"):
                return key
            if key not in prior:
                sources = sorted(set(existing["source_seqs"]) | set(item["source_seqs"]))
                severity = "blocking" if "blocking" in (existing["severity"], item["severity"]) else "advisory"
                by_id[key] = {**existing, "source_seqs": sources, "severity": severity}
                return key
        if module or key in by_id:
            key = _module_key(item, prior)
        if key in by_id:
            raise RoleRuleError("distinct module findings must not share an ID")
        by_id[key] = {**item, "issue_id": key}
        by_failure[failure] = key
        return key

    for item in global_result["findings"]:
        register(item)
    for mid, report in sorted(local, key=lambda pair: pair[0]):
        keys = list(dict.fromkeys(register(item, True) for item in report["findings"]))
        blocked = any(by_id[key]["status"] == "open" and by_id[key]["severity"] == "blocking" for key in keys)
        needs_input = blocked and report["verdict"] == "NEEDS_INPUT"
        if needs_input:
            for question in report["questions"]:
                if question not in questions:
                    questions.append(question)
                    if question in report.get("question_options", {}):
                        options[question] = report["question_options"][question]
        reports[mid] = {"verdict": "NEEDS_INPUT" if needs_input else "REVISE" if blocked else "PASS",
                        "finding_ids": keys, "source_seqs": report["source_seqs"]}
    blocked = any(item["severity"] == "blocking" and item["status"] == "open" for item in by_id.values())
    revise = blocked or global_result["verdict"] == "REVISE"
    verdict = "NEEDS_INPUT" if blocked and questions else "REVISE" if revise else "PASS"
    return {**global_result, "findings": list(by_id.values()), "module_reviews": reports,
            "questions": questions if blocked else [], "question_options": options if blocked else {}, "verdict": verdict}
