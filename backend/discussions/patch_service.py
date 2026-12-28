"""Persist previews and publish validated patch results in the discussion transaction."""

import json
import re
from dataclasses import replace
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from backend.initial_drafts.contracts import WorkingDraft, working_draft_id
from backend.initial_drafts.delivery import DELIVERY_LABELS, delivery_conflict, delivery_kind, delivery_values, replace_delivery_lines
from backend.initial_drafts.validation import EvidenceContext, InitialDraftQualityGate
from pydantic import ValidationError
from spec_handoff import DraftSpec
from spec_handoff.validation import build_report

from .design_objects import unique_seqs
from .errors import ApiError
from .impact_service import _baseline
from .impact import delivery_replacement
from .repository import IdempotencyRecorded
from discussion_orchestration.candidate_references import bound_design
from .project_design import validate_design
from .spec_patch import (
    PatchProblem, SpecPatch, base_content, bind_operations, content_hash, explicit_replacement, explicitly_revokes,
    merge_patch,
)


def _policy_clause(text):
    normalized = re.sub(r"[\s。！；;]+", "", text)
    match = re.fullmatch(r"(禁止|不得|不允许|允许|可以|必须|支持)(.{2,})", normalized)
    if not match:
        return None
    return match[2], match[1] in {"禁止", "不得", "不允许"}


def _semantic_issues(session, draft, change, differences):
    rules = []
    outline = session.initial_draft
    if outline and outline.working_schema_version == 2:
        content = WorkingDraft.model_validate(outline.content).content
        rules.extend((item.id, item.text, True) for item in content.constraints)
        rules.extend((item.id, item.text, False) for item in content.scope_in if item.status == "confirmed")
    if draft.working_schema_version is None:
        parsed = DraftSpec.parse(draft.content)
        rules.extend((item.requirement_id, item.text, False) for item in parsed.requirements)
        rules.extend(("candidate-constraint", text, True)
                     for text in (*parsed.technical_constraints, *parsed.development_constraints))
    for item in differences:
        after = item.after.get("text") if isinstance(item.after, dict) else item.after
        clause = _policy_clause(after) if isinstance(after, str) else None
        if not clause:
            continue
        for rule_id, text, hard in rules:
            original = _policy_clause(text)
            if rule_id != item.target_id and original and original[0] == clause[0] and original[1] != clause[1]:
                key = content_hash([change.change_id, rule_id, item.target_id, clause[0]])[:16]
                yield PatchProblem(code="semantic_conflict", message=f"{item.target_id} 与规则 {rule_id} 的允许条件冲突",
                                   resolution="user" if hard else "agent", issue_id=f"patch-issue-{key}")


def read_patches(service, session_id, change_id):
    session, meta = service._load(session_id)
    change = service.changes(session_id, change_id)
    patches = service.repo.read_patches(session_id, change_id)
    view = {"items": patches, "state_version": meta["state_version"], "available_actions": []}
    latest = next(iter(service.repo.read_impacts(session_id, change_id)), None)
    if change.status != "proposed" or not latest or latest.analysis_status != "confirmed":
        return view
    try:
        _baseline(service, session, change)
    except ApiError as exc:
        return {**view, "publication_block": exc.message}
    patch = next(iter(patches), None)
    active = patch and patch.status == "previewed" and patch.report_id == latest.report_id
    if active:
        view["available_actions"].append("cancel")
    if problem := service.engine.patch_publication_problem(session):
        return {**view, "publication_block": problem}
    plan = service.repo.read_execution(session_id, change_id)
    if not plan or plan.status == "ready":
        view["available_actions"].append("generate")
        if active and patch.preview.can_merge and (not patch.generation_usage or not plan or plan.patch_id == patch.patch_id):
            view["available_actions"].append("apply")
    return view


def patch_context(service, session_id, change_id, version, replay, *, cancel=False):
    session, meta = service._load(session_id)
    if recorded := service._check_version(session_id, version, meta, replay=replay):
        return recorded
    change = service.changes(session_id, change_id)
    latest = next(iter(service.repo.read_impacts(session_id, change_id)), None)
    if change.status != "proposed" or latest is None or latest.analysis_status != "confirmed":
        raise ApiError("REVISION_CONFLICT", "需要当前变更的已确认影响报告", status=409)
    draft = _baseline(service, session, change)
    if not cancel and (problem := service.engine.patch_publication_problem(session)):
        raise ApiError("REVISION_CONFLICT", problem, status=409)
    return session, meta, change, latest, draft


def _preview(session, change, report, draft, operations, challenger_issues=()):
    kind = change.target.kind
    superseded = {message.replaces_answer_seq for message in session.messages}
    visible = {message.seq for message in session.messages} - superseded
    trusted = set(report.source_seqs)
    trusted.update(draft.source_seqs)
    for item in (*report.directly_affected, *report.indirectly_affected, *report.protected_objects):
        trusted.update(item.source_seqs)
    for op in operations:
        if not set(op.source_seqs) <= visible & trusted:
            raise ApiError("VALIDATION_FAILED", "补丁包含未经报告绑定的消息证据", status=422)
    users = {message.seq: message.text for message in session.messages
             if message.role.value == "user" and message.seq in visible}
    replacement_evidence = set()
    delivery = delivery_replacement(change.description)
    if kind == "candidate":
        enrichment = getattr(change, "enrichment", None)
        if enrichment and (clause := enrichment.clauses.get("delivery_requirements")):
            delivery = delivery_values(clause)
        if delivery:
            expected_delivery = replace_delivery_lines(draft.content.get("delivery_requirements", ()),
                                                       {DELIVERY_LABELS[key]: value for key, value in delivery.items()},
                                                       migration=not enrichment)
            if any(op.target_id == "delivery_requirements" and op.value != expected_delivery for op in operations):
                raise ApiError("VALIDATION_FAILED", "交付补丁只能替换本次确认的目标与交付形式", status=422)
    for op in operations:
        if op.target_id not in report.approved_constraint_ids or change.source != "requirement_change":
            continue
        if op.operation_type == "REMOVE_OBJECT" and explicitly_revokes(change.description, op.target_id):
            replacement_evidence.update((op.target_id, seq) for seq in op.source_seqs if seq in users)
        if isinstance(op.value, dict):
            value = op.value.get("text")
            if isinstance(value, str) and value:
                explicitly_requested = (value == explicit_replacement(change.description)
                                        or value == delivery.get(delivery_kind(op.target_id)))
                replacement_evidence.update((op.target_id, seq) for seq in op.source_seqs
                                            if seq in users and (value in users[seq] or explicitly_requested))
    working = WorkingDraft.model_validate(draft.content) if kind == "working_draft" else None
    sources = unique_seqs(draft.source_seqs, report.source_seqs, *(op.source_seqs for op in operations))

    def validate(result, lineage):
        deleted = {key for key, record in lineage.items() if "removed_reason" in record}
        if deleted:
            refs = {ref for issue in session.issues.values() if issue.input_version == session.input_version
                    and issue.status.value != "closed" for ref in issue.draft_refs}
            refs.update(value for link in (draft.content.get("design_links") or ()) if isinstance(link, dict)
                        for value in (link.get("source_id"), link.get("target_id")) if isinstance(value, str))
            review = session.review_of(draft.draft_id)
            if review:
                refs.update(finding.target_item for finding in review.findings)
            if refs & deleted:
                yield "已移除对象仍被显式关系、未解决问题或评审引用：" + "、".join(sorted(refs & deleted))
        if working:
            original = working.content.constraints
            required = tuple(item for item in original if item.id not in report.approved_constraint_ids)
            data = {**working.model_dump(mode="json"), "content": result, "source_seqs": sources}
            context = EvidenceContext(session_id=session.session_id, input_version=session.input_version,
                                      visible_source_seqs=tuple(sorted(visible)), confirmed_source_seqs=tuple(users),
                                      required_constraints=required, pending_questions=working.content.open_questions)
            # An approved replacement retains its constraint identity and must still pass the original gate.
            if report.approved_constraint_ids:
                try:
                    updated = WorkingDraft.model_validate(data)
                except ValidationError as exc:
                    yield from (f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}"
                                for issue in exc.errors(include_input=False))
                    return
                context = context.model_copy(update={"required_constraints": (*required, *(
                    item for item in updated.content.constraints if item.id in report.approved_constraint_ids
                ))})
            quality = InitialDraftQualityGate().evaluate(data, context)
            if not quality.can_publish:
                yield from (f"{issue.path}: {issue.message}" for issue in quality.findings if issue.blocks_publication)
        else:
            from discussion_orchestration.candidate_scope import candidate_scope_problem, user_roots
            withdrawals = {op.target_id for op in operations if op.operation_type == "REMOVE_OBJECT"
                           and change.source == "requirement_change"
                           and explicitly_revokes(change.description, op.target_id)}
            if problem := candidate_scope_problem(
                result, draft.content, users=users, withdrawals=withdrawals,
                authorized_changes={op.target_id: change.description for op in operations
                                    if change.source in {"requirement_change", "candidate_revision", "review_remediation"}},
                roots=user_roots(m for m in session.messages if m.seq in visible),
            ):
                yield problem
            if delivery_conflict(result.get("delivery_requirements", ())):
                yield "目标平台与交付物冲突，请明确是否更换平台并同步修改旧交付要求"
            quality = build_report(DraftSpec.parse(result), session=session, parent=DraftSpec.parse(draft.content))
            yield from (f"{item.path}: {item.message}" for item in quality.errors)
            if quality.ok:
                try:
                    linked = bound_design(session, draft)
                    validate_design(result, (m["id"] for m in linked.get("modules", ())),
                                    (c["id"] for c in linked.get("constraints", ())),
                                    visible, (item.seq for item in session.messages
                                              if item.kind.value == "decision" and item.role.value == "user"))
                except ValueError as exc:
                    yield str(exc)

    return merge_patch(base_content(draft), kind, report, operations,
                       replacement_evidence=replacement_evidence, validate=validate,
                       semantic_checks=lambda differences: (*_semantic_issues(session, draft, change, differences),
                                                            *challenger_issues))


def preview_patch(service, session_id, change_id, version, operations, replay, *, author="user", usage=None,
                  challenger_issues=(), execution_owner=None):
    if recorded := service._replay(*replay):
        return recorded
    loaded = patch_context(service, session_id, change_id, version, replay)
    if len(loaded) == 2:
        return loaded
    session, meta, change, report, draft = loaded
    operations = bind_operations(change, operations)
    default_sources = report.source_seqs or draft.source_seqs[:1]
    operations = tuple(op if op.source_seqs else op.model_copy(update={"source_seqs": default_sources})
                       for op in operations)
    result, _ = _preview(session, change, report, draft, operations, challenger_issues)
    identity = str(uuid5(NAMESPACE_URL, f"design-room/patch/{session_id}/{change_id}/{replay[1]}"))
    patch = SpecPatch(patch_id=identity, change_id=change_id, report_id=report.report_id,
                      session_id=session_id, base_kind=change.target.kind, base_draft_id=draft.draft_id,
                      base_revision=report.base_revision, input_version=report.input_version, author=author,
                      operations=operations, source_seqs=unique_seqs(report.source_seqs, *(op.source_seqs for op in operations)),
                      base_content_hash=result.base_content_hash, preview=result, status="previewed",
                      created_at=datetime.now(timezone.utc), generation_usage=usage or {},
                      challenger_issues=challenger_issues)
    return _write_preview(service, patch, meta["state_version"], replay, status=201, execution_owner=execution_owner)


def patch_command(service, session_id, change_id, patch_id, command, replay, request_id):
    if recorded := service._replay(*replay):
        return recorded
    loaded = patch_context(service, session_id, change_id, command.expected_state_version, replay,
                           cancel=command.action == "cancel")
    if len(loaded) == 2:
        return loaded
    session, meta, change, report, draft = loaded
    patch = next(iter(service.repo.read_patches(session_id, change_id)), None)
    if (patch is None or patch.patch_id != patch_id or patch.status != "previewed" or patch.report_id != report.report_id
            or patch.preview.patch_hash != command.patch_hash or patch.preview.preview_hash != command.preview_hash):
        raise ApiError("REVISION_CONFLICT", "补丁或预览已变更，请刷新", status=409)
    if command.action == "cancel":
        return _write_preview(service, patch.model_copy(update={"status": "canceled"}), meta["state_version"], replay,
                              previous=patch, status=200)
    preview, result = _preview(session, change, report, draft, patch.operations, patch.challenger_issues)
    if not preview.can_merge or preview.preview_hash != patch.preview.preview_hash:
        raise ApiError("REVISION_CONFLICT", "基线、授权或校验结果已变化，请重新预览", status=409)
    sources = unique_seqs(draft.source_seqs, patch.source_seqs)
    metadata = {"patch_id": patch.patch_id, "change_id": change_id, "report_id": report.report_id,
                "content_hash": preview.content_hash, "patch_hash": preview.patch_hash,
                "source_seqs": list(patch.source_seqs), "lineage": preview.lineage, "validation": "passed",
                "review_focus": sorted({item.object_id for item in (*report.directly_affected, *report.indirectly_affected)
                                        if item.object_id} | {item.target_id for item in preview.changes}),
                "review_scope": "full" if report.risk_level == "high" or report.effective_scope in {"CROSS_MODULE", "GLOBAL"}
                or report.potentially_affected else "targeted"}
    working = patch.base_kind == "working_draft"
    if working:
        revision = patch.base_revision + 1
        result_draft = WorkingDraft.model_validate({
            **draft.content, "draft_id": working_draft_id(session_id, session.input_version, revision),
            "revision": revision, "content": result, "source_seqs": sources, "created_at": datetime.now(timezone.utc),
        }).as_working_revision()
        result_draft = replace(result_draft, parent_id=draft.draft_id, patch_metadata=metadata)
    else:
        revision = max(item.version for item in session.drafts) + 1
        result_draft = replace(draft, draft_id=f"{session_id}-v{revision}", version=revision, content=result,
                               parent_id=draft.draft_id, review_id=None, source_seqs=sources, current=True,
                               patch_metadata=metadata)
    decision = service.engine.publish_validated_patch(session, result_draft, working=working, description=change.description)
    finished = patch.model_copy(update={"status": "applied", "result_draft_id": result_draft.draft_id})
    changes = (change.transition("submitted", datetime.now(timezone.utc),
                                 (result_draft.patch_metadata["user_approval_seq"], decision.seq)),) if decision.ok else ()
    return service._commit(session, meta, decision, action="apply_spec_patch",
                           payload={"patch_id": patch_id, "patch_change_id": change_id, "draft_id": result_draft.draft_id},
                           request_id=request_id, idempotency=replay, changes=changes, patch_write=(patch, finished))


def _write_preview(service, patch, version, replay, *, status, previous=None, execution_owner=None):
    body = patch.model_dump(mode="json")
    try:
        service.repo.save_patch_preview(patch, version, (*replay, status, json.dumps(body, ensure_ascii=False)),
                                        previous=previous, execution_owner=execution_owner)
    except IdempotencyRecorded:
        return service._replay(*replay)
    return status, body
