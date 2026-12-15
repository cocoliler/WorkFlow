"""Application entry points for repeatable analysis and plan confirmation."""

import json
from datetime import datetime, timezone

from starlette.concurrency import run_in_threadpool

from backend.roles.adaptive_draft import SESSION_TOKENS
from backend.platform.config import ModelSettings
from backend.roles.provider import ProviderError

from .changes import change_identity, remediation_findings
from .design_objects import build_index
from .errors import ApiError
from .observation_store import provider_context
from .impact import (COMPLETION_TOKENS, AnalysisUsage, DetectedIntent, ImpactReport, IntentOutput,
                     analyze_intents, make_report)
from .repository import IdempotencyRecorded, utcnow


BUDGET_ERRORS = {"discussion_budget_exhausted", "discussion_call_budget_exhausted"}


def analysis_context(service, session, **references):
    # The provider invokes admission immediately before each physical request.
    return provider_context(service.repo, session.session_id,
                            admit=lambda: service.repo.reserve_model_call(session.session_id, None, session.call_budget),
                            **references)


def _baseline(service, session, change):
    if session.status.value == "canceled":
        raise ApiError("REVISION_CONFLICT", "会话已取消", status=409)
    fields = {name: getattr(change, name) for name in (
        "base_draft_id", "base_revision", "input_version", "target", "scope", "source", "source_ref",
        "source_seqs", "analysis_required",
    )}
    if not fields["base_draft_id"]:
        raise ApiError("REVISION_CONFLICT", "变更缺少可分析的草稿基线", status=409)
    service._validate_change(session, fields)
    return session.initial_draft if change.target.kind == "working_draft" else session.current_draft


def _view(service, session, change, report, *, latest=True):
    if report.analysis_status == "canceled":
        return report
    try:
        _baseline(service, session, change)
    except ApiError:
        return report.model_copy(update={"analysis_status": "stale"})
    if change.status == "withdrawn":
        return report.model_copy(update={"analysis_status": "canceled"})
    return report if latest else report.model_copy(update={"analysis_status": "superseded"})


def read_reports(service, session_id, change_id=None):
    session, _ = service._load(session_id)
    if change_id:
        change = service.changes(session_id, change_id)
        reports = service.repo.read_impacts(session_id, change_id)
        return {"items": [_view(service, session, change, report, latest=index == 0)
                          for index, report in enumerate(reports)]}
    reports = service.repo.read_impacts(session_id)
    changes = {change.change_id: change for change in service.repo.read_changes(session_id)}
    return {"items": [_view(service, session, changes[report.change_id], report)
                      for report in reports if report.change_id in changes]}


async def run_analysis(service, session_id, change_id, body, replay, mode):
    if recorded := service._replay(*replay):
        return recorded
    session, meta = service._load(session_id)
    if recorded := service._check_version(session_id, body.expected_state_version, meta, replay=replay):
        return recorded
    change = service.changes(session_id, change_id)
    if change.status != "proposed" or change.source == "agent_suggestion":
        raise ApiError("REVISION_CONFLICT", "当前变更不支持影响分析", status=409)
    previous = next(iter(service.repo.read_impacts(session_id, change_id)), None)
    if previous and previous.analysis_status == "confirmed":
        raise ApiError("REVISION_CONFLICT", "此计划已确认，请创建新的变更提案", status=409)
    draft = _baseline(service, session, change)
    index = build_index(session, draft, change.base_revision)
    if change.target.kind == "candidate" and index.invalid_relations:
        raise ApiError("VALIDATION_FAILED", "候选稿包含无效引用：" + "、".join(index.invalid_relations), status=422)
    requested_scope = body.requested_scope or (previous.requested_scope if previous else change.scope)
    supplement = body.supplement or (previous.supplement if previous else "")
    obligations = remediation_findings(session, draft, change)
    notes = list(dict.fromkeys(note.strip() for note in (change.description, supplement) if note.strip()))
    detail = "\n用户补充：".join(notes)
    if obligations:
        lines = [f"修改 `{f['target_item']}`（{f['issue_id'] or f['finding_id']}）：{f['summary']}。"
                 f"关闭条件：{f['close_condition']}" for f in obligations]
        detail = "\n".join(lines) + "\n用户补充：" + "；".join(notes)
    base = dict(report_id=change_identity(session_id, "impact", f"{change_id}:{replay[1]}"),
                change_id=change_id, session_id=session_id, base_draft_id=change.base_draft_id,
                base_revision=change.base_revision, input_version=change.input_version,
                requested_scope=requested_scope, source_seqs=change.source_seqs, supplement=supplement, created_at=utcnow())

    attempted_bytes = 0
    async def model(messages, size):
        nonlocal attempted_bytes
        attempted_bytes = size
        with analysis_context(service, session, task_kind="impact_analysis", change_id=change_id,
                              draft_id=draft.draft_id, input_version=change.input_version, report_id=base["report_id"]):
            return await _model_call(service, session_id, messages, size)

    try:
        if obligations and mode in ("off", "simulation"):
            intents = []
            questions = []
            for f, line in zip(obligations, lines):
                target = f["target_item"]
                if target not in index.objects or target in index.read_only or index.objects[target].protected:
                    questions.append(f"请确认评审目标 {target} 及其修改权限")
                    continue
                summary = line + "。用户补充：" + "；".join(notes)
                if len(summary) > 1000 or len(intents) >= 20:
                    raise ProviderError("impact_context_budget")
                intents.append(DetectedIntent(type="UPDATE", summary=summary, target_ids=(target,)))
            output = IntentOutput(intents=tuple(intents) or (DetectedIntent(type="UNKNOWN", summary="请确认整改对象"),),
                                  clarification_questions=tuple(dict.fromkeys(questions))[:10])
            usage = AnalysisUsage(mode="rules")
        elif change.enrichment:
            targets = change.enrichment.target_ids
            if any(key not in index.objects or key in index.read_only or index.objects[key].protected for key in targets):
                raise ApiError("REVISION_CONFLICT", "完善目标已失效", status=409)
            replacement = ("delivery_requirements",) if "delivery_requirements" in change.enrichment.clauses else ()
            intents = [DetectedIntent(type=kind, summary=change.description[:1000], target_ids=refs)
                       for kind, refs in (("REFINE", tuple(key for key in targets if key not in replacement)),
                                          ("REPLACE", replacement)) if refs]
            output = IntentOutput(intents=tuple(intents))
            usage = AnalysisUsage(mode="rules")
        else:
            output, usage = await analyze_intents(change.model_copy(update={"scope": requested_scope}), index,
                                                   session, detail, mode, model)
        report = make_report(base, change, index, output, usage)
        if obligations:
            keys = [f["issue_id"] or f["finding_id"] for f in obligations]
            report = report.model_copy(update={
                "related_issue_ids": tuple(dict.fromkeys((*report.related_issue_ids, *keys))),
            })
        if change.enrichment:
            report = report.model_copy(update={
                "required_roles": tuple(dict.fromkeys((*report.required_roles, *change.enrichment.roles)))
            })
    except (ProviderError, TimeoutError) as exc:
        code = exc.code if isinstance(exc, ProviderError) else "timeout"
        counts = getattr(exc, "usage", None) or {}
        called = code not in BUDGET_ERRORS | {"impact_context_budget", "impact_model_config"}
        report = ImpactReport(**base, analysis_status="failed", error_code=code,
                              usage=AnalysisUsage(mode="real", model_calls=int(called),
                                                  prompt_bytes=attempted_bytes,
                                                  prompt_tokens=counts.get("prompt_tokens"),
                                                  completion_tokens=counts.get("completion_tokens")))
    # A model call can outlive a status-only update. Recheck the actual baseline before persisting.
    current, current_meta = service._load(session_id)
    try:
        _baseline(service, current, change)
    except ApiError:
        report = report.model_copy(update={"analysis_status": "stale"})
    return _save(service, report, previous, current_meta["state_version"], replay)


async def _model_call(service, session_id, messages, size, *, output_tokens=COMPLETION_TOKENS):
    try:
        settings = service.model_settings or ModelSettings.from_environment()
        provider = settings.discussion_provider(max_tokens=output_tokens)
    except ValueError as exc:
        raise ProviderError("impact_model_config") from exc
    reserved = size + 64 + output_tokens
    if not await run_in_threadpool(service.repo.reserve_role_tokens, session_id, None, reserved, SESSION_TOKENS):
        raise ProviderError("discussion_budget_exhausted")
    used = reserved
    try:
        with provider_context(service.repo, session_id, task_kind="design_analysis"):
            completion = await provider.complete(None, messages)
        used = (completion.usage or {}).get("total_tokens") or reserved
        return completion
    except ProviderError as exc:
        used = 0 if exc.code in BUDGET_ERRORS else (exc.usage or {}).get("total_tokens") or reserved
        raise
    finally:
        await run_in_threadpool(service.repo.settle_role_tokens, session_id, None, reserved, used)


def command_report(service, session_id, change_id, report_id, body, replay):
    if recorded := service._replay(*replay):
        return recorded
    session, meta = service._load(session_id)
    if recorded := service._check_version(session_id, body.expected_state_version, meta, replay=replay):
        return recorded
    change = service.changes(session_id, change_id)
    previous = next(iter(service.repo.read_impacts(session_id, change_id)), None)
    if recorded := service._replay(*replay):
        return recorded
    if not previous or previous.report_id != report_id or previous.analysis_status == "canceled":
        raise ApiError("REVISION_CONFLICT", "请在最新影响报告上操作", status=409)
    withdrawal = None
    if body.action == "confirm":
        status = _view(service, session, change, previous).analysis_status
        constrained = {item.object_id for item in previous.directly_affected if item.permission == "protected"}
        approval = set(body.approve_constraint_ids)
        # Only the explicit hard-constraint questions can be resolved at this gate.
        constraint_approval = (change.target.kind == "working_draft" and status == "needs_clarification" and change.source == "requirement_change"
                               and bool(approval) and approval == constrained
                               and all(intent.type == "CONSTRAINT_CHANGE" and intent.origin == "explicit"
                                       for intent in previous.detected_intents)
                               and set(previous.clarification_questions) <= {
                                   "请确认拟调整的硬性约束及其适用范围。",
                                   "本次变更涉及已确认约束，请先确认约束变更。",
                               })
        if (status != "ready" and not constraint_approval) or previous.effective_scope == "NO_OP":
            raise ApiError("REVISION_CONFLICT", "当前影响报告不能确认，请先澄清或重新分析", status=409)
        if approval and not constraint_approval:
            raise ApiError("VALIDATION_FAILED", "约束确认与已分析对象不匹配", status=422)
        updated = previous.model_copy(update={"analysis_status": "confirmed", "resolved_at": datetime.now(timezone.utc),
                                              "approved_constraint_ids": tuple(sorted(approval))})
    else:
        if previous.analysis_status == "confirmed":
            raise ApiError("REVISION_CONFLICT", "已确认计划不可取消", status=409)
        updated = previous.model_copy(update={"analysis_status": "canceled", "resolved_at": datetime.now(timezone.utc)})
        withdrawal = change.transition("withdrawn", utcnow())
    return _save(service, updated, previous, meta["state_version"], replay, withdrawal=withdrawal)


def _save(service, report, previous, expected_version, replay, **options):
    body = report.model_dump(mode="json")
    try:
        service.repo.save_impact(report, previous, expected_version,
                                 (*replay, 200, json.dumps(body, ensure_ascii=False)), **options)
    except IdempotencyRecorded:
        return service._replay(*replay)
    return 200, body
