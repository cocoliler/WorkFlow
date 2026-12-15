"""Versioned change proposals and their audit history."""

from discussion_orchestration.candidate_references import bound_design, candidate_review_targets
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from backend.initial_drafts.collaboration import target_index
from backend.initial_drafts.contracts import DraftModel, Positive, Sources, WorkingDraft

from .errors import ApiError

ChangeSource = Literal["requirement_change", "candidate_revision", "review_remediation", "agent_suggestion",
                       "execution_feedback"]
ChangeStatus = Literal["proposed", "submitted", "withdrawn", "accepted", "rejected"]
ChangeType = Literal["revise", "add", "update", "delete", "retain"]
ChangeScope = Literal["local", "global"]
Revision = Annotated[int, Field(ge=0, strict=True)]
ObjectId = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Description = Annotated[str, StringConstraints(min_length=1, max_length=8000)]

_TRANSITIONS = {"proposed": {"submitted", "withdrawn", "accepted", "rejected"}}


class ChangeTarget(DraftModel):
    kind: Literal["input", "working_draft", "candidate"]
    item_id: ObjectId | None = None


class ChangeBaseline(DraftModel):
    base_draft_id: ObjectId
    base_revision: Revision
    input_version: Positive


class ChangeProposal(ChangeBaseline):
    source: Literal["requirement_change", "candidate_revision", "review_remediation"]
    change_type: ChangeType = "revise"
    target: ChangeTarget
    scope: ChangeScope
    description: Description
    source_seqs: Sources = Field(default=(), max_length=200)
    review_id: ObjectId | None = None
    expected_state_version: Positive
    analysis_required: bool = False


class ChangeCommand(DraftModel):
    action: Literal["submit", "withdraw"]
    expected_state_version: Positive


class ChangeEvent(DraftModel):
    status: ChangeStatus
    at: AwareDatetime
    source_seqs: Sources = ()


class EnrichmentLink(DraftModel):
    report_id: ObjectId
    gap_ids: tuple[ObjectId, ...] = Field(min_length=1, max_length=12)
    target_ids: tuple[ObjectId, ...] = Field(min_length=1, max_length=12)
    clauses: dict[ObjectId, str] = Field(default_factory=dict)
    roles: tuple[str, ...] = ()


class ChangeRequest(DraftModel):
    change_id: str
    session_id: str
    base_draft_id: str | None
    base_revision: Revision | None
    input_version: Positive
    source: ChangeSource
    source_ref: str | None = None
    change_type: ChangeType
    target: ChangeTarget
    scope: ChangeScope
    description: str
    source_seqs: Sources
    status: ChangeStatus
    history: tuple[ChangeEvent, ...] = Field(min_length=1)
    analysis_required: bool = False

    enrichment: EnrichmentLink | None = None

    @model_validator(mode="after")
    def consistent_history(self):
        if (self.base_draft_id is None) != (self.base_revision is None):
            raise ValueError("draft ID and revision must be supplied together")
        if self.history[0].status not in {"proposed", "submitted"} or self.history[-1].status != self.status:
            raise ValueError("invalid change history")
        for previous, current in zip(self.history, self.history[1:]):
            if current.status not in _TRANSITIONS.get(previous.status, ()):
                raise ValueError("invalid change transition")
        return self

    def transition(self, status: ChangeStatus, at: str, source_seqs: Sources = ()) -> "ChangeRequest":
        if status not in _TRANSITIONS.get(self.status, ()):
            raise ApiError("REVISION_CONFLICT", "当前变更状态不支持此操作", status=409)
        if ((status in {"accepted", "rejected"} and self.source != "agent_suggestion")
                or (status in {"submitted", "withdrawn"} and self.source == "agent_suggestion")):
            raise ApiError("VALIDATION_FAILED", "该来源须通过原有 Agent 审查流程处理", status=422)
        event = ChangeEvent(status=status, at=at, source_seqs=source_seqs)
        return self.model_copy(update={"status": status, "history": (*self.history, event)})


def change_identity(session_id: str, source: str, reference: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"design-room/change/{session_id}/{source}/{reference}"))


def new_change(*, at: str, status: ChangeStatus = "proposed", **fields) -> ChangeRequest:
    return ChangeRequest(status=status, history=(ChangeEvent(status=status, at=at),), **fields)


def draft_revision(draft):
    return draft.content["revision"] if draft.working_schema_version == 2 else draft.version


def validate_baseline(session, *, base_draft_id, base_revision, input_version, target, scope, source, source_ref,
                      analysis_required=False):
    if input_version != session.input_version:
        raise ApiError("REVISION_CONFLICT", "变更基于旧输入版本，请刷新后重建提案", status=409)
    working = target.kind == "working_draft"
    current = session.initial_draft if working else session.current_draft
    revisions = (session.initial_draft, *session.previous_outlines) if working else session.drafts
    if not any(draft and draft.draft_id == base_draft_id for draft in revisions):
        raise ApiError("VALIDATION_FAILED", "基线草稿不属于本会话或目标类型不匹配", status=422)
    if (current is None or current.draft_id != base_draft_id or draft_revision(current) != base_revision
            or current.input_version != input_version):
        raise ApiError("REVISION_CONFLICT", "基线草稿已更新，请刷新后重建提案", status=409)
    if scope == "local" and target.item_id is None and not analysis_required:
        raise ApiError("VALIDATION_FAILED", "局部变更必须指定目标条目", status=422)
    if working:
        items = {}
        if current.working_schema_version == 2:
            content = WorkingDraft.model_validate(current.content).content
            items = set(target_index(content, strict=False))
            if analysis_required:
                items.update(step.id for flow in content.business_flows for step in flow.steps)
                if content.product_name:
                    items.add("@product_name")
    else:
        try:
            content = bound_design(session, current)
        except ValueError as exc:
            raise ApiError("VALIDATION_FAILED", str(exc), status=422) from exc
        items, ambiguous = candidate_review_targets(current.content, content.get("modules", ()), content.get("constraints", ()))
        if ambiguous:
            raise ApiError("VALIDATION_FAILED", "候选稿包含重复对象 ID：" + "、".join(sorted(ambiguous)), status=422)
        if not analysis_required:
            items &= ({row["id"] for row in current.content.get("requirements", ())} | current.content.keys())
        items -= {"schema_version", "removed_requirement_ids"}
    if target.item_id is not None and target.item_id not in items:
        raise ApiError("VALIDATION_FAILED", "目标条目不属于基线草稿", status=422)
    if source in {"candidate_revision", "review_remediation"} and working:
        raise ApiError("VALIDATION_FAILED", "候选修订和评审整改需要候选稿基线", status=422)
    if source == "review_remediation":
        review = session.review_of(current.draft_id)
        if (review is None or current.review_id != source_ref or review.session_id != session.session_id
                or review.review_id != source_ref or review.input_version != input_version
                or review.verdict.value != "revise"
                or (target.item_id is not None and all(f.target_item != target.item_id for f in review.findings))):
            raise ApiError("VALIDATION_FAILED", "请引用当前候选稿待整改的评审及其目标", status=422)
    elif source == "execution_feedback":
        if target.kind != "candidate" or not source_ref or not analysis_required or scope != "local":
            raise ApiError("VALIDATION_FAILED", "执行反馈需要关联已签收候选稿和局部影响分析", status=422)
    elif source_ref is not None:
        raise ApiError("VALIDATION_FAILED", "评审引用仅用于评审整改", status=422)


def remediation_findings(session, draft, change, targets=None):
    """Resolve review obligations from the frozen baseline, never from client prose."""
    if change.source != "review_remediation":
        return []
    review = session.review_of(draft.draft_id)
    if (not review or review.review_id != change.source_ref or review.review_id != draft.review_id
            or review.session_id != session.session_id or review.verdict.value != "revise"
            or change.base_draft_id != draft.draft_id or change.base_revision != draft.version
            or not session.input_version == draft.input_version == review.input_version == change.input_version):
        raise ApiError("REVISION_CONFLICT", "整改评审已失效，请返回当前稿", status=409)
    items = []
    for f in review.findings:
        target = "@product_name" if f.target_item == "product_name" else f.target_item
        if change.target.item_id not in (None, f.target_item) or targets is not None and target not in targets:
            continue
        issue = session.issues.get(f.issue_id or f.finding_id)
        sources = list(f.source_seqs)
        if issue and issue.input_version == session.input_version and issue.response_seq:
            sources.append(issue.response_seq)
            if issue.response:
                sources.extend(issue.response.source_seqs)
        items.append(dict(finding_id=f.finding_id, issue_id=f.issue_id, target_item=target,
                          severity=f.severity.value, summary=f.summary, close_condition=f.close_condition,
                          responsible_role=f.responsible_role.value if f.responsible_role else None,
                          source_seqs=list(dict.fromkeys(sources))))
    return items
