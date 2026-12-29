"""Resumable, independent review of design modules."""

import asyncio
import json
import re
from hashlib import sha256

from pydantic import ValidationError

from backend.initial_drafts.collaboration import draft_entry_source_seqs
from .contracts import _recover_role_json, ReviewOutput, RoleRuleError, build_messages, finding_identity, review_target_ids, validate_output
from .prompt_builder import ContextProblem, fit_role_prompt, read_prompt_data, retry_messages, review_evidence_prompt
from .provider import CONTEXT_ERRORS, Completion, ProviderError
from .review_reuse import digest, seed_reviews
from .runner import _validation_diagnostic


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


RECOVERABLE = {*CONTEXT_ERRORS, "output_truncated", "timeout", "invalid_output"}
SEGMENTED_MODULE_COUNT = 4


def needs_segmented_review(module_count, requirement_count):
    """判断冻结稿是否需要在全局评审之外逐模块评审。"""
    return module_count >= SEGMENTED_MODULE_COUNT or (module_count > 0 and requirement_count > 36)


def review_aliases(request):
    keys = {issue.issue_id for issue in request.issues}
    return {f"R{n}": issue.issue_id for n, issue in enumerate(request.issues, 1) if f"R{n}" not in keys}


def expand_review_delta(request, raw):
    """Only an explicit keep-open instruction may reuse the previous finding."""
    from .contracts import _unwrap_role_object
    data = _unwrap_role_object(_recover_role_json(raw, allow_identical=False))
    if not isinstance(data, dict) or "findings" in data:
        return raw
    aliases = review_aliases(request)
    previous = {issue.issue_id: issue for issue in request.issues}
    unchanged = data.pop("unchanged_open", [])
    entries = data.setdefault("reassessments", [])
    if not isinstance(unchanged, list) or not isinstance(entries, list):
        raise RoleRuleError("unchanged_open 和 reassessments 必须为数组")
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("issue_id"), str):
            entry["issue_id"] = aliases.get(entry["issue_id"], entry["issue_id"])
    for key in unchanged:
        if not isinstance(key, str) or aliases.get(key, key) not in previous:
            raise RoleRuleError("unchanged_open 只允许历史编号中已列出的 ID")
        prior = previous[aliases.get(key, key)]
        if not prior.source_seqs:
            raise RoleRuleError("无原始证据的问题不能简写，须提供复核依据")
        entries.append(dict(issue_id=prior.issue_id, status="open", description=prior.description,
                            source_seqs=prior.source_seqs))
    return _json(data)


def _affected_units(units, diagnostic):
    """找出诊断点名的评审单元；无法定位时由调用方回退到全部单元。"""
    affected = set()
    for name, value in units.items():
        if name == "final" or not isinstance(value, dict):
            continue
        for item in value.get("findings", ()):
            issue_id = item.get("issue_id") if isinstance(item, dict) else None
            if isinstance(issue_id, str) and issue_id and re.search(
                    r"(?<![A-Za-z0-9_-])" + re.escape(issue_id) + r"(?![A-Za-z0-9_-])", diagnostic):
                affected.add(name)
                break
    return affected


def _cached_rejection(request, units):
    """诊断没有点名问题时，重新校验缓存的合并结果以恢复精确拒绝原因。"""
    final = units.get("final")
    if not final:
        return None
    try:
        validate_output(request, _json(final))
    except (ValueError, TypeError, KeyError) as exc:
        return str(exc) or None
    except Exception:
        return None
    return None


class DesignStages:
    def __init__(self, provider, repository, owner, *, real=True):
        self.provider = provider
        self.real = real
        self.repo = repository
        self.owner = owner

    async def complete(self, request, messages, validation_diagnostic=None):
        if request.kind != "review":
            raise ValueError("DesignStages only supports review")
        modules = (request.draft.design_context or {}).get("module_index", ())
        key = sha256(_json(["design/v2", self.real, getattr(self.provider, "model", None),
                            messages, modules]).encode()).hexdigest()
        sid, task = request.session_id, request.logical_task_id
        state = self.repo.read_adaptive_draft(sid, task, key) or {
            "design_stage": "module_review", "units": {}, "attempts": {}, "status": "running",
        }
        units = state["units"]
        if validation_diagnostic:
            # 服务端在提交阶段拒绝了合并结果：丢弃受影响的单元检查点，并把原因交给重试反馈。
            feedback = state.setdefault("validation_feedback", {})
            reason = validation_diagnostic
            affected = _affected_units(units, reason)
            if not affected and (precise := _cached_rejection(request, units)):
                # 旧记录或只带单元名的诊断没有点名问题编号：用缓存结果恢复精确原因再定位单元。
                reason = precise
                affected = _affected_units(units, reason)
            if not affected:
                affected = {name for name in units if name != "final"}
            for name in affected:
                units.pop(name, None)
                feedback[name] = reason
        gate = asyncio.Semaphore(3)
        usage = {}
        state["status"] = "running"

        def save():
            self.repo.write_adaptive_draft(sid, task, request.input_version, key, self.owner, state,
                                           status="reviewing")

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
                retry_diagnostic = state.get("validation_feedback", {}).get(name)
                large_review = name == "review:global" and len(request.issues) >= 12
                for retry in range(2):
                    if budget_failure:
                        raise ProviderError(budget_failure.code)
                    state["attempts"][name] = state["attempts"].get(name, 0) + 1
                    save()
                    try:
                        async with asyncio.timeout(50):
                            response = await call(retry_diagnostic)
                        charge(response)
                        result = validate(response.content, live=self.real, last_attempt=bool(retry or large_review))
                    except TimeoutError:
                        code, retry_diagnostic = "timeout", "timeout" if request.scribe_contract else "上一请求超时，简明完成本段"
                    except ProviderError as exc:
                        for field, amount in (exc.usage or {}).items():
                            if isinstance(amount, int):
                                usage[field] = usage.get(field, 0) + amount
                        code, retry_diagnostic = exc.code, exc.diagnostic or exc.code
                    except ContextProblem as exc:
                        code, retry_diagnostic = exc.code, str(exc)
                    except (ValueError, TypeError, KeyError) as exc:
                        code = "invalid_output"
                        retry_diagnostic = (str(exc) if isinstance(exc, RoleRuleError) else
                                            _validation_diagnostic(request, exc) if isinstance(exc, ValidationError) else
                                            "JSON 字段结构无效")
                    else:
                        state.get("validation_feedback", {}).pop(name, None)
                        units[name] = result
                        save()
                        return result
                    if request.scribe_contract and code in {"timeout", "output_truncated"}:
                        retry_diagnostic = code
                    expensive = (large_review
                                 and not (request.scribe_contract and code in {"timeout", "output_truncated"}))
                    if expensive and code == "invalid_output":
                        state.setdefault("validation_feedback", {})[name] = retry_diagnostic[:500]
                    if retry or code not in RECOVERABLE or expensive:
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

        async def send_role(scoped, prompt):
            final_prompt, valid_request, _ = fit_role_prompt(scoped, review_evidence_prompt(scoped, prompt))
            if len(valid_request.messages) != len(scoped.messages):
                raise ContextProblem("context_evidence_missing", "角色分段遗漏任务快照中的消息")
            return await self.provider.complete(valid_request, final_prompt)

        def complete_result(value):
            units["final"] = value
            state["status"] = "complete"
            save()
            return Completion(_json(value), usage or None)

        try:
            seed_reviews(request, self.provider, self.repo, state, real=self.real)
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
            context = {"project_module_index": design.get("module_index", []), "module_index": [module], "module_details": module_details,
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
            # Keep project-wide clauses as context. Only expose selectable evidence that
            # both the frozen review and this unit can actually validate.
            allowed = {mid, *source_map, *(item["id"] for item in context["design_decisions"])}
            allowed.intersection_update(review_target_ids(request.draft))
            context["review_target_ids"] = sorted(allowed)
            local_targets = allowed - (source_map.keys() - local_ids)
            issues = [issue for issue in request.issues if issue.target_item in local_targets
                      or local_ids.intersection(issue.successor_ids or ())]
            for issue in issues:
                seqs.update(issue.source_seqs)
                seqs.update(issue.closure_source_seqs or ())
            sub = request.model_copy(update={"draft": draft, "issues": issues, "logical_task_id": f"{request.logical_task_id}:module:{mid}",
                "topic": f"独立评审模块 {module['name']}，发现只引用此模块、其需求和决策", "user_input": "依据冻结规格和给定来源。",
                "protected_source_seqs": sorted(seqs),
                "messages": [m for m in request.messages if m.seq in seqs or (
                    m.role == "user" and m.seq not in draft.rename_approval_seqs)]})
            def validate(raw, *, live=False, last_attempt=False):
                output = validate_output(sub, raw, live_review=live, last_review_attempt=last_attempt)
                report = output.model_dump(mode="json")
                for item in report["findings"]:
                    if item["target_item"] not in allowed:
                        raise RoleRuleError("module finding must identify a local target")
                return report
            prompt = build_messages(sub)
            return mid, await run_unit(f"review:{mid}", lambda feedback: send_role(
                sub, retry_messages(prompt, feedback, kind="review") if feedback else prompt), validate)

        local = await parallel(module_review(module) for module in modules)
        def global_review(raw, *, live=False, last_attempt=False):
            if len(request.issues) >= 12 and not request.scribe_contract:
                raw = expand_review_delta(request, raw)
            return validate_output(request, raw, live_review=live, last_review_attempt=last_attempt).model_dump(mode="json")
        prior = {issue.issue_id for issue in request.issues}

        overview = [{"module_id": mid, "verdict": review["verdict"], "source_seqs": review["source_seqs"],
                     "findings": [{**item, "issue_id": _module_key(item, prior)} for item in review["findings"]
                                  if item["status"] == "open"]}
                    for mid, review in local]
        async def send_global(feedback):
            summary = {"独立模块评审摘要": overview}
            if len(request.issues) >= 12 and not request.scribe_contract:
                summary["复核简写"] = (
                    "历史问题可使用下方短编号，逐项复核后，未改变且仍待整改的编号可统一放在顶层 "
                    "unchanged_open 数组，不要在 reassessments 重复。关闭或有新证据的仍逐条填写 "
                    "reassessments 并引用依据。新增问题不能用短编号。禁止遗漏、猜测编号或凭回应关闭。"
                )
                summary["历史编号"] = review_aliases(request)
            prompt = [*messages, {"role": "user", "content": _json(summary)}]
            if feedback:
                prompt = retry_messages(prompt, feedback, kind="review")
            read_prompt_data(prompt, expected=summary, index=len(messages))
            return await send_role(request, prompt)

        global_result = await run_unit("review:global", send_global, global_review)
        combined = combine_reviews(global_result, local, request.issues)
        return ReviewOutput.model_validate(combined).model_dump(mode="json")


def _failure(item):
    # Keep case, operators, permissions and counterexamples. Never merge by similarity.
    return finding_identity(item["target_item"], item["closure_condition"], item["description"], item.get("current_quote"))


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

    # The global reviewer sees local IDs in the overview and may quote one
    # with different wording. Reserve local IDs for their exact identities.
    local_keys = {_module_key(item, prior) for _, report in local for item in report["findings"]}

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
                # Preserve the blocking assessment's impact when a local reviewer
                # supplies a counterexample to a global optimization.
                strongest = item if item["severity"] == "blocking" and existing["severity"] != "blocking" else existing
                by_id[key] = {**strongest, "issue_id": key, "source_seqs": sources, "severity": severity}
                return key
        if module or key in local_keys or key in by_id:
            key = _module_key(item, prior)
        if key in by_id:
            raise RoleRuleError("distinct module findings must not share an ID")
        by_id[key] = {**item, "issue_id": key}
        by_failure[failure] = key
        return key

    for item in global_result["findings"]:
        register(item)
    # A later module may upgrade a shared advisory to a blocker.
    registered = []
    for mid, report in sorted(local, key=lambda pair: pair[0]):
        keys = list(dict.fromkeys(register(item, True) for item in report["findings"]))
        registered.append((mid, report, keys))
    for mid, report, keys in registered:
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
