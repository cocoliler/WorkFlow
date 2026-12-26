"""The patch generation entry point uses one durable task graph per confirmed change."""

import asyncio
import json
import re
from uuid import uuid4

from pydantic import ValidationError

from backend.platform.config import ModelSettings
from backend.roles.prompt_builder import PROMPT_VERSION, SCHEMA_VERSION
from backend.roles.provider import ProviderError

from .change_execution import (
    SUCCESS, ChangeExecutionPlan, ChangeExecutionTask, ExecutionBudget, ProgressEntry, TaskResult,
    classify_dependency, convergence, impact_strategy, ready_tasks, stable_id, unique_questions,
)
from .design_objects import build_index
from .errors import ApiError
from backend.initial_drafts.delivery import DELIVERY_LABELS, delivery_values, replace_delivery_lines

from .impact import _NAME, _normalized, delivery_replacement
from .impact_service import BUDGET_ERRORS, _baseline, _model_call, analysis_context
from .patch_generation import CAPABILITIES, _contexts, _legacy_suggestions, _operation, _simulate
from .patch_service import patch_context, preview_patch
from .repository import IdempotencyRecorded, LeaseLost, VersionConflict, utcnow
from .spec_patch import base_content, content_hash, explicit_replacement, explicitly_revokes

LEASE_SECONDS = 90
PARALLEL_LIMIT = 3
FORMAT_RETRIES = {
    "invalid_patch_json": "上次 JSON 语法错误。只返回完整 JSON 对象，不要代码围栏、说明或截断内容。",
    "missing_patch_question": "上次声明等待用户却没有说明问题。缺少业务决定时请在 questions 明确提问，"
                              "若已能按要求修改则返回 PROPOSED 和完整 operations，预览确认由系统处理。",
}
CONTRACT_VERSION = "change-execution/v1"


def _identity(session, mode, model_name):
    roles = sorted(role.value for role in session.review_roles())
    return content_hash([CONTRACT_VERSION, PROMPT_VERSION, SCHEMA_VERSION, mode,
                         model_name, roles,
                         {key: sorted(value) for key, value in CAPABILITIES.items()}])


def _rules(change, report, draft):
    link = change.enrichment
    if link and link.clauses and set(link.clauses) == set(link.target_ids):
        direct = {item.object_id: item.kind for item in report.directly_affected if item.permission == "proposed_change"}
        requirements = {item["id"]: item for item in draft.content.get("requirements", ())}
        operations = []
        for target, clause in link.clauses.items():
            if target == "delivery_requirements" and target in direct:
                updates = {DELIVERY_LABELS[key]: value for key, value in delivery_values(clause).items()
                           if key in {"platform", "artifact"} and value}
                operations.append({"operation_type": "REPLACE_OBJECT", "object_type": target, "target_id": target,
                                   "value": replace_delivery_lines(draft.content.get(target, ()), updates),
                                   "reason": "应用用户确认的交付条件"})
                continue
            if target not in direct or target not in requirements:
                return ()
            criteria = list(requirements[target].get("acceptance_criteria", ()))
            if clause not in criteria:
                operations.append({"operation_type": "UPDATE_FIELD", "object_type": direct[target], "target_id": target,
                                   "field_path": "acceptance_criteria", "value": [*criteria, clause],
                                   "reason": "加入用户为该需求确认的验收条件"})
        return tuple(operations)

    direct = {item.object_id for item in report.directly_affected}
    delivery = delivery_replacement(change.description)
    if delivery and change.target.kind == "candidate" and direct == {"delivery_requirements"}:
        values = draft.content["delivery_requirements"]
        updates = {DELIVERY_LABELS[kind]: value for kind, value in delivery.items()}
        return ({"operation_type": "REPLACE_OBJECT", "object_type": "delivery_requirements",
                 "target_id": "delivery_requirements",
                 "value": replace_delivery_lines(values, updates, migration=True), "reason": change.description},)
    if delivery and change.target.kind == "working_draft":
        updates = {f"delivery-{kind}": value for kind, value in delivery.items()}
        if set(updates) == set(report.approved_constraint_ids):
            return tuple({"operation_type": "REPLACE_OBJECT", "object_type": "constraint",
                          "target_id": key, "value": {"text": value}, "reason": change.description}
                         for key, value in updates.items())
    policy = report.approved_constraint_ids[0] if len(report.approved_constraint_ids) == 1 else None
    replacement = explicit_replacement(change.description)
    revoke = explicitly_revokes(change.description, policy)
    if policy and (replacement or revoke) and change.target.kind == "working_draft":
        return ({"operation_type": "REMOVE_OBJECT" if revoke else "REPLACE_OBJECT", "object_type": "constraint",
                 "target_id": policy, "value": None if revoke else {"text": replacement}, "reason": change.description},)
    name = _NAME.match(_normalized(change.description))
    if name and report.effective_scope == "DIRECT":
        return ({"operation_type": "UPDATE_FIELD", "object_type": "product_name", "target_id": "@product_name",
                 "field_path": "value", "value": _normalized(name[1]), "reason": change.description},)
    return ()


def build_plan(session, change, report, draft, mode, *, model_settings=None):
    settings = model_settings or ModelSettings.from_environment()
    identity = _identity(session, mode, settings.model)
    budget = ExecutionBudget.configured()
    rules = _rules(change, report, draft)
    direct = {item.object_id: item.kind for item in report.directly_affected if item.object_id}
    additions = any(item.object_id is None for item in report.directly_affected)
    roles = [role for role in report.required_roles if role in CAPABILITIES and any(
        kind in CAPABILITIES[role] for kind in direct.values()
    )]
    owner = None
    issues_by_role = {}
    for issue_id in report.related_issue_ids:
        issue = session.issues.get(issue_id)
        if issue and issue.status.value != "closed" and issue.assignee and issue.assignee.value in CAPABILITIES:
            issues_by_role.setdefault(issue.assignee.value, []).append(issue_id)
    for role in issues_by_role:
        if role not in roles:
            roles.append(role)
    if additions:
        owner = "architect" if re.search(r"非功能|性能|可用性|安全", change.description) else "product"
        if owner not in roles:
            roles.insert(0, owner)
    if not roles and not rules:
        roles = [role for role in report.required_roles if role in CAPABILITIES][:1] or ["product"]
    strategy = impact_strategy(report, roles, rule=bool(rules))
    tasks = []
    index = build_index(session, draft, change.base_revision)
    for role in ("rules",) if rules else roles:
        approved = tuple(sorted(key for key in direct if role == "rules" or direct[key] in CAPABILITIES[role]))
        if not rules and not approved and role != owner and role not in issues_by_role:
            continue
        relevant = set(approved)
        for key in approved:
            relevant.update(other for other, _ in index.adjacency[key])
        if role == owner:
            relevant.update(item.object_id for item in (*report.indirectly_affected, *report.potentially_affected) if item.object_id)
        relevant.update(item.object_id for item in report.protected_objects if item.object_id)
        tasks.append(ChangeExecutionTask(
            task_id=stable_id(change.change_id, report.report_id, role), session_id=session.session_id,
            change_id=change.change_id, role=role, capability="structured_patch", task_type="rules" if rules else "specialist",
            input_object_refs=tuple(sorted(relevant)), output_object_refs=approved,
            issue_ids=tuple(issues_by_role.get(role, ())),
            base_draft_id=draft.draft_id, output_budget=0 if rules else budget.max_output_tokens, allow_add=role == owner,
        ))
    if not rules and "challenger" in report.required_roles:
        tasks.append(ChangeExecutionTask(
            task_id=stable_id(change.change_id, report.report_id, "challenge"), session_id=session.session_id,
            change_id=change.change_id, role="challenger", capability="conflict_analysis", task_type="challenge",
            input_object_refs=tuple(sorted({key for task in tasks for key in task.input_object_refs})),
            issue_ids=report.related_issue_ids, dependency_task_ids=tuple(task.task_id for task in tasks),
            base_draft_id=draft.draft_id, output_budget=min(900, budget.max_output_tokens),
        ))
    return ChangeExecutionPlan(plan_id=stable_id(change.change_id, report.report_id), change_id=change.change_id,
                               report_id=report.report_id, session_id=session.session_id, base_draft_id=draft.draft_id,
                               input_version=change.input_version, base_content_hash=content_hash(base_content(draft)),
                               authorization_hash=content_hash(report.model_dump(mode="json")),
                               mode=mode, config_hash=identity, strategy=strategy,
                               tasks=tuple(tasks), budget=budget)


def _projection(session, change, report, draft, task):
    role = task.role if task.role in CAPABILITIES else "product"
    allowed = set(task.output_object_refs)
    indexed = set(task.input_object_refs)
    projected = report.model_copy(update={
        "directly_affected": tuple(item for item in report.directly_affected
                                   if item.object_id in allowed or item.object_id is None and task.allow_add),
        "indirectly_affected": tuple(item for item in (*report.directly_affected, *report.indirectly_affected,
                                                      *report.potentially_affected)
                                     if item.object_id in indexed - allowed),
    })
    messages = ([{"role": "user", "content": json.dumps({"change": change.description}, ensure_ascii=False)}]
                if task.task_type == "rules" else _contexts(session, draft, change, projected, role, expand=True)[0])
    superseded = {message.replaces_answer_seq for message in session.messages}
    from .changes import remediation_findings
    obligations = remediation_findings(session, draft, change, indexed | allowed)
    evidence_ids = set(report.source_seqs)
    for finding in obligations:
        evidence_ids.update(finding["source_seqs"])
    for group in (projected.directly_affected, projected.indirectly_affected, projected.protected_objects):
        for item in group:
            evidence_ids.update(item.source_seqs)
    if evidence_ids & superseded:
        raise ApiError("REVISION_CONFLICT", "任务证据已被替换，需要重新分析影响", status=409)
    evidence = [(message.seq, message.role.value, message.text) for message in session.messages if message.seq in evidence_ids]
    issues = [{"id": issue.issue_id, "summary": issue.summary, "status": issue.status.value,
               "assignee": issue.assignee.value if issue.assignee else None, "criteria": issue.closure_condition,
               "sources": list(issue.source_seqs)}
              for issue in session.issues.values() if issue.issue_id in task.issue_ids]
    dynamic = json.loads(messages[-1]["content"])
    dynamic.pop("evidence", None)
    if obligations:
        dynamic["remediation"] = {"review_id": change.source_ref, "draft_id": draft.draft_id,
                                  "input_version": draft.input_version, "findings": obligations}
        dynamic["supplement"] = report.supplement
    design = _object_values(base_content(draft), allowed)
    messages[-1]["content"] = json.dumps({**dynamic, "issues": issues, "verified_evidence": evidence,
                                         "authorized_object_fields": design},
                                         ensure_ascii=False, separators=(",", ":"))
    return messages, evidence


def _object_values(content, keys):
    values = {}
    if "@product_name" in keys:
        values["@product_name"] = content.get("product_name")
    for section, items in content.items():
        if section in keys:
            values[section] = items
        entries = items if isinstance(items, (list, tuple)) else (items,)
        for item in entries:
            if isinstance(item, dict):
                for entry in (item, *item.get("steps", ())):
                    if isinstance(entry, dict):
                        key = entry.get("id", entry.get("question_id"))
                        if key in keys:
                            values[key] = entry
    return values


def _fingerprint(plan, task, session, change, report, draft, messages, evidence):
    index = build_index(session, draft, change.base_revision)
    objects = [index.objects[key].model_dump(mode="json", exclude={"draft_id", "revision"})
               for key in task.input_object_refs if key in index.objects]
    done = {item.task_id: item for item in plan.tasks}
    dependencies = [done[key].result.structured_hash() for key in task.dependency_task_ids]
    superseded = {message.replaces_answer_seq for message in session.messages}
    effective = [(message.seq, message.text) for message in session.messages
                 if message.role.value == "user" and message.substantive and message.kind.value == "user_input"
                 and message.seq not in superseded]
    # Opaque/global dependencies cannot be pruned using a partial object projection.
    opaque = (plan.strategy == "FULL_DISCUSSION" or bool(set(task.input_object_refs) - index.objects.keys())
              or any(" → " in item and any(ref in item for ref in task.input_object_refs) for item in index.unknown)
              or report.risk_level == "high" or (not task.input_object_refs and not task.allow_add))
    hard = (base_content(session.initial_draft).get("constraints", ()) if session.initial_draft else ())
    return content_hash([plan.config_hash, task.role, task.task_type, task.output_budget, task.output_object_refs,
                         messages, evidence, effective, objects, dependencies, hard,
                         _object_values(base_content(draft), set(task.input_object_refs)),
                         base_content(draft) if opaque else None])


def _entry(plan, event, *, progress=False):
    done = tuple(task.task_id for task in plan.tasks if task.status in SUCCESS)
    questions = unique_questions(question for task in plan.tasks if task.result
                                 for question in (*task.result.questions, *task.result.objections))
    return ProgressEntry(event=event, at=utcnow(), completed=done,
                         remaining=tuple(task.task_id for task in plan.tasks if task.task_id not in done),
                         reused=tuple(task.task_id for task in plan.tasks if task.status == "reused"),
                         open_issues=plan.open_issue_ids, closed_issues=plan.closed_issue_ids,
                         pending_questions=questions, patch_id=plan.patch_id,
                         candidate_hash=plan.candidate_hash, calls=plan.calls, charged_tokens=plan.charged_tokens,
                         progress=progress, next_action=plan.status)


def _with_event(plan, event, *, progress=False, **updates):
    current = plan.model_copy(update=updates)
    return current.model_copy(update={"ledger": (*plan.ledger[-99:], _entry(current, event, progress=progress))})


def _set_task(plan, current):
    return plan.model_copy(update={"tasks": tuple(current if task.task_id == current.task_id else task for task in plan.tasks)})


def _validated_result(task, raw, base, change, visible):
    if isinstance(raw.get("operations"), dict) and "operation_type" in raw["operations"]:
        raw = {**raw, "operations": [raw["operations"]]}
    result = TaskResult.model_validate(raw)
    if not set(result.evidence_refs) <= visible:
        raise ValueError("任务引用了无效证据")
    for number, op in enumerate(result.operations, 1):
        if op.get("operation_type") == "ADD_OBJECT":
            if not task.allow_add:
                raise ValueError("任务没有新增权限")
        elif op.get("target_id") not in task.output_object_refs:
            raise ValueError("任务超出其对象写入范围")
        _operation(base, change.target.kind, task.role, op, number)
    return result


def _prior_result(repo, plan, task, base, change, visible):
    for raw in repo.reusable_change_tasks(plan.session_id, plan.change_id, task.role, task.input_fingerprint):
        prior = ChangeExecutionTask.model_validate(raw)
        if classify_dependency(prior, task.input_fingerprint) != "valid":
            continue
        if prior.result.task_status not in {"PROPOSED", "NO_CHANGE", "NO_NEW_FINDINGS", "AGREED"} or (
            prior.result.questions or prior.result.objections
        ):
            continue
        try:
            return prior, _validated_result(task, prior.result.model_dump(mode="json"), base, change, visible)
        except (ValidationError, ValueError, KeyError, TypeError):
            continue
    return None


async def _perform(service, plan, task, session, change, report, draft, messages, size, visible):
    if task.task_type == "rules":
        return _validated_result(task, {"operations": _rules(change, report, draft)}, base_content(draft), change, visible), {}
    if plan.mode != "real":
        if task.task_type in {"challenge", "deliberation"}:
            return TaskResult(task_status="NO_NEW_FINDINGS"), {}
        legacy = list(_legacy_suggestions(session, draft, change, report)) if change.target.kind == "working_draft" else []
        generated = _simulate(change, report) if plan.mode == "simulation" and task.allow_add else []
        ops = [op for role, op in (*legacy, *generated) if role == task.role and
               (op.get("target_id") in task.output_object_refs or op.get("operation_type") == "ADD_OBJECT" and task.allow_add)]
        return _validated_result(task, {"operations": ops, "task_status": "PROPOSED" if ops else "NO_NEW_FINDINGS"},
                                 base_content(draft), change, visible), {}
    with analysis_context(service, session, task_kind="patch_generation", role=task.role,
                          logical_task_id=task.task_id, execution_id=plan.plan_id, change_id=plan.change_id,
                          report_id=plan.report_id, draft_id=draft.draft_id, input_version=draft.input_version):
        async with asyncio.timeout(plan.budget.execution_timeout):
            output = await _model_call(service, session.session_id, messages, size, output_tokens=task.output_budget)
    try:
        raw = json.loads(output.content)
        if not isinstance(raw, dict):
            raise ValueError("invalid task result")
        result = _validated_result(task, raw, base_content(draft), change, visible)
        if result.task_status in {"NEEDS_USER", "NEEDS_EVIDENCE", "BLOCKED"} and not any(
                item.strip() for item in (*result.questions, *result.objections)):
            raise ProviderError("missing_patch_question", usage=output.usage)
        return result, output.usage or {}
    except json.JSONDecodeError as exc:
        raise ProviderError("invalid_patch_json", usage=output.usage) from exc
    except (ValidationError, ValueError, TypeError, KeyError) as exc:
        raise ProviderError("invalid_patch_task_output", usage=output.usage) from exc


def _dependencies_messages(plan, task, messages):
    local_plan = [note for note in plan.resolution_notes if task.task_id in note.get("task_ids", ())]
    if local_plan:
        messages.append({"role": "user", "content": json.dumps(local_plan, ensure_ascii=False)})
    if task.error in FORMAT_RETRIES:
        messages.append({"role": "user", "content": FORMAT_RETRIES[task.error]})
    if task.task_type not in {"challenge", "deliberation"}:
        messages[0]["content"] += (
            ' Optional fields: summary, findings, objections, questions, evidence_refs, next_actions, task_status. '
            'Use PROPOSED when returning edits. Preview approval is handled separately. '
            'Use NO_NEW_FINDINGS when there are no edits, NEEDS_USER for a business choice, '
            'and state the unresolved question in questions for any blocking status. Use '
            'NEEDS_EVIDENCE for missing facts. Only emit operations in the task write scope. '
            'Keep existing formatting and unrelated rules. Do not ask about templates or out-of-scope behavior. '
            'Read the supplement and decisions before asking at most three unresolved business questions. '
            'For requirement updates preserve existing acceptance_criteria and append requested examples.'
        )
        return messages
    tasks = {item.task_id: item for item in plan.tasks}
    messages[0]["content"] = (
        'You are Challenger. Inspect the scoped evidence and structured proposals. Do not provide edits. '
        'Return JSON with summary, objections, questions, evidence_refs and task_status. Use NO_NEW_FINDINGS '
        'if nothing remains, NEEDS_USER for an unresolved business choice or BLOCKED for a concrete conflict.'
    )
    messages.append({"role": "user", "content": json.dumps(
        [{'status': tasks[key].result.task_status, 'operations': [
            {field: value for field, value in op.items() if field != 'reason'} for op in tasks[key].result.operations
        ], 'questions': list(tasks[key].result.questions)} for key in task.dependency_task_ids],
        ensure_ascii=False, separators=(",", ":"))})
    return messages


TASK_PROMPT_BYTES = 20_000


def _task_context(plan, task, session, change, report, draft):
    """Use the same input projection for scheduling and post-call validation."""
    messages, evidence = _projection(session, change, report, draft, task)
    payload = messages[-1]
    messages = _dependencies_messages(plan, task, messages)
    size = sum(len(item["content"].encode()) for item in messages)
    visible = {seq for seq, _, _ in evidence}
    if plan.mode != "real" or task.task_type == "rules" or size <= TASK_PROMPT_BYTES:
        return messages, evidence, visible, size

    # Only drop whole, indirectly linked discussions. Preserve all user decisions,
    # direct sources, review evidence and constraints. Never shorten an actual quote.
    data = json.loads(payload["content"])
    required = set(report.source_seqs)
    for item in report.directly_affected:
        required.update(item.source_seqs)
    for item in data.get("remediation", {}).get("findings", ()):
        required.update(item["source_seqs"])
    for item in data["issues"]:
        required.update(item["sources"])
    required.update(seq for seq, role, _ in evidence if role in {"user", "reviewer"})
    overhead = size - len(payload["content"].encode())
    for seq, _, _ in sorted(evidence, key=lambda row: len(row[2].encode()), reverse=True):
        if seq in required:
            continue
        visible.remove(seq)
        data["verified_evidence"] = [row for row in evidence if row[0] in visible]
        payload["content"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        size = overhead + len(payload["content"].encode())
        if size <= TASK_PROMPT_BYTES:
            break
    # Fingerprint all original sources, but accept citations only for those actually sent.
    return messages, evidence, visible, size


def _require_current(service, plan):
    session, meta = service._load(plan.session_id)
    change = service.changes(plan.session_id, plan.change_id)
    reports = service.repo.read_impacts(plan.session_id, plan.change_id)
    if (not reports or reports[0].report_id != plan.report_id or reports[0].analysis_status != "confirmed"
            or content_hash(reports[0].model_dump(mode="json")) != plan.authorization_hash
            or change.status != "proposed" or _identity(session, plan.mode, (service.model_settings or ModelSettings.from_environment()).model) != plan.config_hash):
        raise ApiError("REVISION_CONFLICT", "影响授权或执行配置已变更", status=409)
    report = reports[0]
    draft = _baseline(service, session, change)
    if content_hash(base_content(draft)) != plan.base_content_hash:
        raise ApiError("REVISION_CONFLICT", "执行计划的基线正文已变化", status=409)
    return session, meta, change, report, draft


async def _execute_task(service, plan, task, session, change, report, draft, messages, size, visible):
    try:
        result, usage = await _perform(service, plan, task, session, change, report, draft, messages, size, visible)
        return task, result, usage, None
    except (ProviderError, ApiError, TimeoutError, ValidationError, ValueError, KeyError, TypeError) as exc:
        return task, None, getattr(exc, "usage", None) or {}, getattr(exc, "code", "timeout" if isinstance(exc, TimeoutError)
                                                                     else "invalid_patch_task_output")


def _settle(plan, task, result, usage, error, reserved):
    did_not_call = error in BUDGET_ERRORS | {"impact_model_config"}
    if result:
        updated = task.model_copy(update={"status": "succeeded", "result": result,
                                         "result_ref": result.structured_hash(), "usage": usage, "error": None})
    else:
        updated = task.model_copy(update={"status": "failed", "error": error, "usage": usage})
    plan = _set_task(plan, updated)
    actual = usage.get("total_tokens")
    if actual is None and usage.get("prompt_tokens") is not None and usage.get("completion_tokens") is not None:
        actual = usage["prompt_tokens"] + usage["completion_tokens"]
    counts = {"calls": plan.calls - int(did_not_call and reserved > 0),
              "prompt_tokens": plan.prompt_tokens + (usage.get("prompt_tokens") or 0),
              "completion_tokens": plan.completion_tokens + (usage.get("completion_tokens") or 0),
              "reported_calls": plan.reported_calls + int(reserved > 0 and usage.get("prompt_tokens") is not None),
              "charged_tokens": plan.charged_tokens - reserved + (0 if did_not_call else actual if actual is not None else reserved)}
    return _with_event(plan, "task_failed" if error else "task_completed", progress=bool(result), **counts)


async def run_plan(service, session_id, change_id, replay=None):
    repo = service.repo
    owner = uuid4().hex
    plan = repo.claim_execution(session_id, change_id, owner, service.agent_mode, LEASE_SECONDS)
    if plan is None:
        return None
    try:
        session, meta, change, report, draft = _require_current(service, plan)
        closed = tuple(issue_id for issue_id in report.related_issue_ids
                       if issue_id in session.issues and session.issues[issue_id].status.value == "closed")
        plan = _with_event(plan, "lease_claimed", status="running", reason=None,
                           open_issue_ids=tuple(issue for issue in report.related_issue_ids if issue not in closed),
                           closed_issue_ids=tuple(dict.fromkeys((*plan.closed_issue_ids, *closed))),
                           preview_replay=replay or plan.preview_replay, tasks=tuple(
            task.model_copy(update={"status": "pending", "error": "PROCESS_INTERRUPTED"}) if task.status == "running"
            else task for task in plan.tasks))
        repo.save_execution(plan, owner, LEASE_SECONDS)

        if plan.strategy in {"HUMAN_DECISION", "FULL_DISCUSSION"}:
            repo.save_execution(_with_event(plan, "human_gate", status="waiting_user", reason=plan.strategy), owner)
            return None

        visible = {m.seq for m in session.messages} - {m.replaces_answer_seq for m in session.messages}
        while runnable := ready_tasks(plan):
            batch = []
            reserves = {}
            budget_block = False
            for task in runnable[:PARALLEL_LIMIT]:
                uses_model = plan.mode == "real" and task.task_type != "rules"
                try:
                    messages, evidence, sent, size = _task_context(plan, task, session, change, report, draft)
                except (ProviderError, ValueError, KeyError) as exc:
                    plan = _with_event(_set_task(plan, task.model_copy(update={"status": "failed",
                                            "error": getattr(exc, "code", "invalid_task_context")})), "context_failed")
                    continue
                if uses_model and size > TASK_PROMPT_BYTES:
                    plan = _with_event(_set_task(plan, task.model_copy(update={"status": "failed", "error": "context_budget"})),
                                       "context_budget")
                    continue
                permitted_evidence = visible & sent
                fingerprint = _fingerprint(plan, task, session, change, report, draft, messages, evidence)
                if task.result is not None and task.input_fingerprint == fingerprint and not task.error:
                    verified = _validated_result(task, task.result.model_dump(mode="json"), base_content(draft), change,
                                                 permitted_evidence)
                    plan = _with_event(_set_task(plan, task.model_copy(update={
                        "status": "reused", "result": verified, "reused_from": task.reused_from or task.task_id,
                        "reuse_reason": "unchanged_dependency_output",
                    })), "unchanged_dependency_output", progress=True)
                    continue
                task = task.model_copy(update={"input_fingerprint": fingerprint, "prompt_bytes": size})
                if prior := _prior_result(repo, plan, task, base_content(draft), change, permitted_evidence):
                    source, result = prior
                    reused = task.model_copy(update={"status": "reused", "result": result, "result_ref": result.structured_hash(),
                                                     "reused_from": source.reused_from or source.task_id, "error": None,
                                                     "reuse_reason": "matching_fingerprint_and_validated_result"})
                    plan = _with_event(_set_task(plan, reused), "verified_reuse", progress=True)
                    continue
                real = int(uses_model)
                reserve = (size + 64 + task.output_budget) * real
                if plan.calls + real > plan.budget.max_model_calls or plan.charged_tokens + reserve > plan.budget.max_total_tokens:
                    budget_block = True
                    break
                if task.execution_attempt > plan.budget.max_retries:
                    plan = _with_event(_set_task(plan, task.model_copy(update={"status": "failed", "error": "retry_limit"})),
                                       "retry_limit")
                    continue
                task = task.model_copy(update={"status": "running", "execution_attempt": task.execution_attempt + 1})
                plan = _set_task(plan, task).model_copy(update={"calls": plan.calls + real,
                                                              "charged_tokens": plan.charged_tokens + reserve})
                batch.append((task, messages, size, permitted_evidence))
                reserves[task.task_id] = reserve
            repo.save_execution(plan, owner, LEASE_SECONDS)
            if batch:
                futures = [asyncio.create_task(_execute_task(service, plan, task, session, change, report, draft,
                                                              messages, size, allowed)) for task, messages, size, allowed in batch]
                try:
                    for future in asyncio.as_completed(futures):
                        task, result, usage, error = await future
                        current, current_meta, current_change, current_report, current_draft = _require_current(service, plan)
                        current_messages, current_evidence, _, _ = _task_context(
                            plan, task, current, current_change, current_report, current_draft)
                        if _fingerprint(plan, task, current, current_change, current_report, current_draft,
                                        current_messages, current_evidence) != task.input_fingerprint:
                            raise ApiError("REVISION_CONFLICT", "任务读取的证据或设计对象已变化", status=409)
                        plan = _settle(plan, task, result, usage, error, reserves[task.task_id])
                        # Re-enter the normal scheduler so budgets, leases and successful siblings are preserved.
                        if error in FORMAT_RETRIES and task.execution_attempt <= min(2, plan.budget.max_retries):
                            failed = next(item for item in plan.tasks if item.task_id == task.task_id)
                            plan = _set_task(plan, failed.model_copy(update={"status": "pending"}))
                        repo.save_execution(plan, owner, LEASE_SECONDS, expected_version=current_meta["state_version"])
                        budget_block |= error in BUDGET_ERRORS
                finally:
                    for task in futures:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*futures, return_exceptions=True)
            if budget_block:
                repo.save_execution(_with_event(plan, "budget_exhausted", status="budget", reason="budget_exhausted"), owner)
                return None
        if any(task.status not in SUCCESS for task in plan.tasks):
            repo.save_execution(_with_event(plan, "partial_failure", status="failed", reason="task_failed"), owner)
            return None
        return _finish(service, plan, owner, replay)
    except (LeaseLost, VersionConflict):
        return None
    except ApiError as exc:
        repo.save_execution(_with_event(plan, "execution_conflict", status="stale" if exc.status == 409 else "failed",
                                        reason=exc.message), owner)
        return None


def _finish(service, plan, owner, replay):
    session, meta, change, report, draft = _require_current(service, plan)
    tasks = plan.tasks
    decided = any("chosen" in note for note in plan.resolution_notes)
    unresolved = tuple(task for task in tasks if not (
        decided and task.task_type == "deliberation" and task.result.task_status == "NEEDS_USER"
    ) and
                       (task.result.task_status in {"NEEDS_USER", "NEEDS_EVIDENCE", "BLOCKED"}
                        or task.result.questions or task.result.objections))
    if unresolved:
        reason = "competing_patches" if plan.patch_id and all(task.task_type == "deliberation" for task in unresolved) else (
            "needs_evidence" if any(task.result.task_status == "NEEDS_EVIDENCE" for task in unresolved) else "needs_user")
        service.repo.save_execution(_with_event(plan, "human_gate", status="waiting_user",
                                                reason=reason), owner)
        return None
    proposals = [(task.role, op) for task in tasks for op in task.result.operations]
    if not proposals:
        stalls = plan.stalls + 1
        service.repo.save_execution(_with_event(plan, "no_effective_changes", status="paused" if stalls >= plan.budget.max_stalls
                                                else "waiting_user", reason="no_effective_changes", stalls=stalls), owner)
        return None
    operations = tuple(_operation(base_content(draft), change.target.kind, role, op, number)
                       for number, (role, op) in enumerate(proposals, 1))
    rejected = {key for note in plan.resolution_notes for key in note.get("rejected", ())}
    operations = tuple(op for op in operations if op.operation_id not in rejected)
    replay = replay or plan.preview_replay or ("change-execution/recovery", stable_id(plan.plan_id, plan.revision_rounds),
                        content_hash([operation.model_dump(mode="json") for operation in operations]))
    usage = {"mode": "rules" if all(t.task_type == "rules" for t in tasks) else plan.mode, "model_calls": plan.calls,
             "prompt_bytes": sum(t.prompt_bytes for t in tasks if t.status != "reused"),
             "prompt_tokens": plan.prompt_tokens if plan.calls == plan.reported_calls else None,
             "completion_tokens": plan.completion_tokens if plan.calls == plan.reported_calls else None}
    result = preview_patch(service, plan.session_id, plan.change_id, meta["state_version"], operations, replay,
                           author="+".join(dict.fromkeys(role for role, _ in proposals)), usage=usage, execution_owner=owner)
    preview = result[1]["preview"]
    signature = content_hash([preview["content_hash"], sorted({(item["code"], item["message"]) for item in preview["conflicts"]}),
                              preview["validation_errors"]])
    stalls = plan.stalls + 1 if signature == plan.last_signature else 0
    changed_ids = {item["target_id"] for item in preview["changes"]}
    authorized = {item.object_id for item in report.directly_affected if item.object_id}
    additions = sum(item["category"] == "added" for item in preview["changes"])
    explicit = [intent for intent in report.detected_intents if intent.origin == "explicit"]
    add_intents = [intent.summary for intent in explicit if intent.type == "ADD"]
    missing = (*add_intents[additions:], *(intent.summary for intent in explicit
                                         if intent.type not in {"ADD", "NO_CHANGE"}
                                         and (set(intent.target_ids) & authorized) - changed_ids))
    ready = preview["can_merge"] and not missing
    competing = any(item["code"] == "competing_write" for item in preview["conflicts"])
    conflict_ids = tuple(dict.fromkeys(item["issue_id"] or stable_id(plan.change_id, item["code"], item["operation_id"])
                                      for item in preview["conflicts"]))
    schedule_dialogue = (competing and not any(task.task_type == "deliberation" for task in tasks)
                         and plan.revision_rounds < plan.budget.max_revision_rounds)
    if schedule_dialogue:
        losing = {item["operation_id"].rsplit("-", 1)[0] for item in preview["conflicts"]
                  if item["code"] == "competing_write" and item["operation_id"]}
        involved = tuple(task.task_id for task in tasks if task.role in losing or
                         task.task_type == "specialist" and set(task.output_object_refs) & changed_ids)
        tasks = (*tasks, ChangeExecutionTask(task_id=stable_id(plan.plan_id, "deliberation"), session_id=plan.session_id,
                                           change_id=plan.change_id, role="challenger", capability="targeted_deliberation",
                                           task_type="deliberation", input_object_refs=tuple(sorted(changed_ids & authorized)),
                                           dependency_task_ids=involved, base_draft_id=plan.base_draft_id,
                                           output_budget=min(900, plan.budget.max_output_tokens)))
    status = "ready" if ready else "queued" if schedule_dialogue else "paused" if stalls >= plan.budget.max_stalls else "waiting_user"
    retained_issues = tuple(key for key in plan.open_issue_ids if key in report.related_issue_ids)
    resolved = tuple(key for key in plan.open_issue_ids if key not in retained_issues and key not in conflict_ids)
    plan = _with_event(plan, "preview_validated" if ready else "preview_conflict", progress=ready and not stalls,
                       status=status, strategy="DELIBERATION" if competing else plan.strategy,
                       reason=None if ready else "competing_patches" if competing else "missing_coverage" if missing
                       else "preview_conflict", tasks=tasks, uncovered_intents=missing,
                       revision_rounds=plan.revision_rounds + int(schedule_dialogue),
                       open_issue_ids=tuple(dict.fromkeys((*retained_issues, *conflict_ids))),
                       closed_issue_ids=tuple(dict.fromkeys((*plan.closed_issue_ids, *resolved))),
                       candidate_hash=preview["content_hash"], patch_id=result[1]["patch_id"],
                       last_signature=signature, stalls=stalls)
    service.repo.save_execution(plan, owner)
    return result


async def generate(service, session_id, change_id, version, replay):
    if recorded := service._replay(*replay):
        return recorded
    loaded = patch_context(service, session_id, change_id, version, replay)
    if len(loaded) == 2:
        return loaded
    session, meta, change, report, draft = loaded
    plan = service.repo.read_execution(session_id, change_id)
    if plan is None:
        plan = build_plan(session, change, report, draft, service.agent_mode, model_settings=service.model_settings)
        service.repo.insert_execution(plan, meta["state_version"])
    elif plan.status == "ready":
        service.repo.control_execution(plan, plan.model_copy(update={"status": "queued"}))
    result = await run_plan(service, session_id, change_id, replay)
    if result:
        return result
    plan = service.repo.read_execution(session_id, change_id)
    if plan and plan.status == "ready":
        patch = next((item for item in service.repo.read_patches(session_id, change_id) if item.patch_id == plan.patch_id), None)
        if patch:
            service.repo.put_idempotent(*replay, 201, patch.model_dump_json())
            return service._replay(*replay)
    raise ApiError("REVISION_CONFLICT", (plan.reason or plan.status) if plan else "执行计划不可用", status=409)


def retryable_tasks(plan):
    return [task["task_id"] for task in plan["tasks"] if task["status"] == "failed"
            and task["execution_attempt"] <= plan["budget"]["max_retries"]
            and task.get("error") not in {"context_budget", "patch_context_budget", "retry_limit"}]


def recovery_actions(plan):
    """Expose achievable next steps without changing the command authorization checks."""
    status, reason = plan["status"], plan.get("reason")
    budget = plan["budget"]
    if status in {"running", "queued"}:
        return ["pause"]
    if status == "failed":
        return ["retry"] if retryable_tasks(plan) else []
    if status in {"paused", "budget"}:
        return [] if reason == "no_effective_changes" else ["resume"]
    if status != "waiting_user":
        return []
    if plan["strategy"] == "FULL_DISCUSSION":
        return ["start_full_discussion"]
    if plan["revision_rounds"] >= budget["max_revision_rounds"]:
        return []
    actions = ["decide"] if reason == "competing_patches" else []
    if (plan["replan_attempts"] < budget["max_replan_attempts"]
            and any(t["task_type"] == "specialist" for t in plan["tasks"])):
        actions.append("replan")
    return actions


def execution_view(service, session_id, change_id):
    session, _ = service._load(session_id)
    service.changes(session_id, change_id)
    plan = service.repo.read_execution(session_id, change_id)
    if not plan:
        return {"plan": None, "convergence": None}
    patches = service.repo.read_patches(session_id, change_id)
    patch = next((item for item in patches if item.patch_id == plan.patch_id), None)
    data = plan.model_dump(mode="json", exclude={"preview_replay"})
    change = service.changes(session_id, change_id)
    if change.status == "submitted" and plan.strategy == "FULL_DISCUSSION":
        data.update(status="handed_off", reason=None)
    elif change.status == "proposed":
        try:
            _require_current(service, plan)
            if service.agent_mode != plan.mode:
                raise ApiError("REVISION_CONFLICT", "执行模式已变化", status=409)
        except ApiError as exc:
            data.update(status="stale", reason=exc.message)
    for task in data["tasks"]:
        task["dependency_state"] = ("stale" if data["status"] == "stale" else "unknown"
                                    if not task["input_fingerprint"] else "valid" if task["status"] in SUCCESS
                                    else "revalidate" if task["result"] else "rerun")
    alternatives = []
    if patch and plan.reason == "competing_patches":
        competing = {item.operation_id for item in patch.preview.conflicts if item.code == "competing_write"}
        affected = {op.target_id for op in patch.operations if op.operation_id in competing}
        alternatives = [{"operation_id": op.operation_id, "target_id": op.target_id, "reason": op.reason, "value": op.value}
                        for op in patch.operations if op.target_id in affected]
    actions = recovery_actions(data) if change.status == "proposed" else []
    if service.engine.patch_publication_problem(session):
        actions = [action for action in actions if action == "pause"]
    return {"plan": data, "convergence": convergence(plan, session, patch), "alternatives": alternatives,
            "available_actions": actions, "retryable_task_ids": retryable_tasks(data) if "retry" in actions else []}


def _reset(plan, selected):
    pending = set(selected)
    for task in plan.tasks:
        if pending.intersection(task.dependency_task_ids):
            pending.add(task.task_id)
    return tuple(task.model_copy(update={"status": "pending", "error": None}) if task.task_id in pending else task
                 for task in plan.tasks)


async def control(service, session_id, change_id, body, request_id="", replay=None):
    if replay and (recorded := service._replay(*replay)):
        return recorded
    session, meta = service._load(session_id)
    service._check_version(session_id, body.expected_state_version, meta)
    old = service.repo.read_execution(session_id, change_id)
    if not old:
        service.changes(session_id, change_id)
        raise ApiError("NOT_FOUND", "找不到变更执行计划", status=404)
    if body.action != "pause" and (problem := service.engine.patch_publication_problem(session)):
        raise ApiError("REVISION_CONFLICT", problem, status=409)
    if body.action == "start_full_discussion":
        if old.strategy != "FULL_DISCUSSION" or old.status != "waiting_user" or not body.reason:
            raise ApiError("REVISION_CONFLICT", "当前计划需要明确确认后才能进入整轮讨论", status=409)
        session, meta, change, _, _ = _require_current(service, old)
        decision = service.engine.restart_from_confirmed_change(session, change.description, change_id)
        records = (change.transition("submitted", utcnow(), (session.messages[meta["last_seq"]].seq,)),) if decision.ok else ()
        return service._commit(session, meta, decision, action="post_message",
                               payload={"substantive": True, "execution_change_id": change_id},
                               request_id=request_id, idempotency=replay, changes=records)
    _require_current(service, old)
    if body.action == "pause":
        if old.status not in {"queued", "running", "failed", "budget", "waiting_user"}:
            raise ApiError("REVISION_CONFLICT", "当前计划不能暂停", status=409)
        stopped = _with_event(old, "user_paused", status="paused", reason="user_paused",
                              tasks=_reset(old, {task.task_id for task in old.tasks if task.status == "running"}))
        return _control_receipt(service, old, stopped, replay, interrupt=True)

    if old.status not in {"paused", "failed", "budget", "waiting_user"}:
        raise ApiError("REVISION_CONFLICT", "当前计划不能恢复或调整", status=409)
    if old.reason == "no_effective_changes" and old.status == "paused":
        raise ApiError("REVISION_CONFLICT", "计划因连续无实质进展暂停，需要提交新证据或新变更", status=409)
    budget = old.budget.model_copy(update={name: getattr(body, name) for name in ("max_model_calls", "max_total_tokens")
                                          if getattr(body, name) is not None and getattr(body, name) >= getattr(old.budget, name)})
    notes = old.resolution_notes
    selected = {task.task_id for task in old.tasks if task.status == "failed" and
                (not body.task_id or task.task_id == body.task_id)}
    replans, rounds = old.replan_attempts, old.revision_rounds
    if body.action == "retry" and not selected:
        raise ApiError("VALIDATION_FAILED", "指定任务不处于可重试状态", status=422)
    if body.action == "replan":
        if not body.reason or replans >= budget.max_replan_attempts or rounds >= budget.max_revision_rounds:
            raise ApiError("REVISION_CONFLICT", "需要明确整改依据，或已达到重规划上限", status=409)
        candidates = {task.task_id for task in old.tasks if task.task_type == "specialist"}
        selected = {body.task_id} & candidates if body.task_id else candidates
        if not selected:
            raise ApiError("VALIDATION_FAILED", "重规划必须定位专业任务", status=422)
        notes = (*notes, {"task_ids": sorted(selected), "reason": body.reason, "at": utcnow()})
        replans, rounds = replans + 1, rounds + 1
    if body.action == "decide":
        if old.reason != "competing_patches" or not body.reason or not body.operation_id or rounds >= budget.max_revision_rounds:
            raise ApiError("VALIDATION_FAILED", "需要选择具体竞争方案并记录理由", status=422)
        patch = next((item for item in service.repo.read_patches(session_id, change_id) if item.patch_id == old.patch_id), None)
        selected_op = next((item for item in patch.operations if item.operation_id == body.operation_id), None) if patch else None
        if not selected_op:
            raise ApiError("VALIDATION_FAILED", "选择的竞争方案不存在", status=422)
        competing = {item.operation_id for item in patch.preview.conflicts if item.code == "competing_write"}
        alternatives = [op for op in patch.operations if op.target_id == selected_op.target_id
                        and (op.field_path == selected_op.field_path or not op.field_path or not selected_op.field_path)]
        if len(alternatives) < 2 or not set(op.operation_id for op in alternatives) & competing:
            raise ApiError("VALIDATION_FAILED", "该操作不属于竞争字段", status=422)
        notes = (*notes, {"chosen": selected_op.operation_id, "rejected": [op.operation_id for op in alternatives if op != selected_op],
                          "reason": body.reason, "at": utcnow(), "patch_id": patch.patch_id})
        selected = set()
        rounds += 1
    if body.action == "resume" and old.status == "waiting_user":
        raise ApiError("REVISION_CONFLICT", "请先提供决定或重新规划", status=409)
    # Older records used HUMAN_DECISION for both the initial gate and a specialist's question.
    # Restore the executable strategy only after an explicit answer to the latter.
    strategy = old.strategy
    if (strategy == "HUMAN_DECISION" and body.action in {"replan", "decide"}
            and old.reason in {"needs_user", "needs_evidence", "competing_patches"}):
        strategy = "DELIBERATION" if any(t.task_type in {"challenge", "deliberation"} for t in old.tasks) else (
            "PARALLEL" if len(old.tasks) > 1 else "SPECIALIST")
    updated = _with_event(old, body.action, status="queued", reason=None, budget=budget, strategy=strategy,
                          resolution_notes=notes, replan_attempts=replans, revision_rounds=rounds,
                          preview_replay=None, tasks=_reset(old, selected))
    receipt = _control_receipt(service, old, updated, replay)
    await run_plan(service, session_id, change_id)
    return receipt


def _control_receipt(service, old, updated, replay, *, interrupt=False):
    body = {"plan": updated.model_dump(mode="json", exclude={"preview_replay"}), "convergence": None}
    record = (*replay, 200, json.dumps(body, ensure_ascii=False)) if replay else None
    try:
        service.repo.control_execution(old, updated, interrupt=interrupt, idempotency=record)
    except IdempotencyRecorded:
        return service._replay(*replay)
    return 200, body
