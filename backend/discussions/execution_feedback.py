"""Downstream feedback intake and version-bound human approval."""

from collections.abc import Mapping
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from backend.initial_drafts.contracts import DraftModel, Positive

from .changes import ChangeTarget, change_identity, draft_revision, new_change
from .design_objects import build_index
from .errors import ApiError
from .observability import reference
from .repository import utcnow
from .spec_patch import content_hash


Publisher = Literal["planning", "development", "integration", "testing"]
Ref = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9@][A-Za-z0-9_.:@/-]{0,159}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Category = Literal["code_error", "implementation_mismatch", "test_failure", "merge_conflict", "build_environment",
                   "tool_failure", "missing_task", "dag_dependency", "incomplete_plan", "task_scope",
                   "requirement_ambiguity", "requirement_conflict", "technology_infeasible", "design_interface_conflict",
                   "invalidated_assumption", "acceptance_ambiguity", "goal_or_scope_change", "uncertain"]
PLANNING = {"missing_task", "dag_dependency", "incomplete_plan", "task_scope"}
EXECUTION = {"code_error", "implementation_mismatch", "test_failure", "merge_conflict", "build_environment",
             "tool_failure"}
EVIDENCE_KINDS = {
    "planning": {"planning_diagnostic", "artifact"},
    "development": {"execution_result", "test_result", "artifact"},
    "integration": {"execution_result", "test_result", "build_result", "artifact"},
    "testing": {"test_result", "artifact"},
}


class EvidenceRef(DraftModel):
    kind: Literal["planning_diagnostic", "execution_result", "test_result", "build_result", "artifact"]
    ref_id: Ref
    sha256: Digest


class FeedbackContext(DraftModel):
    source: Publisher
    project_id: UUID
    workflow_run_id: UUID
    plan_revision_id: UUID | None = None
    planning_run_id: UUID | None = None
    task_id: Ref | None = None
    attempt_id: Ref | None = None
    draft_id: Ref
    source_spec_revision_id: UUID
    source_spec_content_hash: Digest
    evidence_refs: tuple[EvidenceRef, ...] = Field(max_length=12)
    created_at: AwareDatetime

    @model_validator(mode="after")
    def valid_refs(self):
        ids = [item.ref_id for item in self.evidence_refs]
        if (len(ids) != len(set(ids)) or len({item.sha256 for item in self.evidence_refs}) != len(ids)
                or not all(reference(value) for value in (*ids, self.task_id, self.attempt_id, self.draft_id) if value is not None)
                or any(item.kind not in EVIDENCE_KINDS[self.source] for item in self.evidence_refs)):
            raise ValueError("invalid or duplicate evidence references")
        if self.plan_revision_id:
            if self.planning_run_id or not self.task_id or not self.attempt_id:
                raise ValueError("a plan revision requires a task and attempt")
        elif not (self.source == "planning" and self.planning_run_id
                  and any(item.kind == "planning_diagnostic" for item in self.evidence_refs)):
            raise ValueError("feedback needs a plan revision or a planning-run diagnostic")
        return self


class ExecutionFeedback(FeedbackContext):
    schema_version: Literal["design-room.execution-feedback/v1"]
    feedback_id: UUID
    discussion_id: UUID
    issue_key: Ref
    category: Category
    severity: Literal["blocking", "major", "minor"]
    affected_requirement_ids: tuple[Ref, ...] = Field(default=(), max_length=12)
    affected_design_object_ids: tuple[Ref, ...] = Field(default=(), max_length=12)
    summary: str = Field(min_length=1, max_length=1200)
    suggested_action: str | None = Field(default=None, max_length=800)

    @model_validator(mode="after")
    def valid_issue(self):
        targets = (*self.affected_requirement_ids, *self.affected_design_object_ids)
        if (not self.summary.strip() or not reference(self.issue_key) or len(set(targets)) != len(targets)
                or len(targets) > 12 or not all(reference(target) for target in targets)):
            raise ValueError("invalid issue key, summary or affected IDs")
        return self


class FeedbackDecision(DraftModel):
    action: Literal["accept", "defer", "reject"]
    expected_revision: Positive
    expected_state_version: Positive
    analysis_request: str | None = Field(default=None, min_length=1, max_length=2000)
    target_id: Ref | None = None


class FeedbackVerification(FeedbackContext):
    schema_version: Literal["design-room.execution-feedback-verification/v1"]
    source: Literal["testing"]
    plan_revision_id: UUID
    task_id: Ref
    attempt_id: Ref
    verification_id: UUID
    outcome: Literal["passed"]


def _fail(message, status=409):
    raise ApiError("REVISION_CONFLICT" if status == 409 else "VALIDATION_FAILED", message, status=status)


def _context(conn, sid, body):
    signed = conn.execute(
        "SELECT * FROM spec_handoff_versions WHERE session_id=? AND draft_id=?", (sid, body.draft_id),
    ).fetchone()
    if not signed or not signed["content_json"] or signed["content_hash"] != body.source_spec_content_hash:
        _fail("签收规格、会话或正文哈希不匹配")
    receipt = conn.execute(
        """SELECT destination FROM engineering_handoff_submissions
           WHERE session_id=? AND draft_id=? AND project_id=?
           AND json_extract(record,'$.status')='SUCCEEDED'
           AND json_extract(record,'$.spec_revision_id')=? AND json_extract(record,'$.spec_hash')=?""",
        (sid, body.draft_id, str(body.project_id), str(body.source_spec_revision_id), body.source_spec_content_hash),
    ).fetchone()
    if not receipt:
        _fail("下游项目、规格版本或工程交接回执不匹配")
    bound = conn.execute(
        """SELECT 1 FROM observation_run_links WHERE discussion_id=? AND workflow_run_id=? AND global_project_id=?
           AND relation='artifact_reference' AND artifact_id=?""",
        (sid, str(body.workflow_run_id), str(body.project_id), body.draft_id),
    ).fetchone()
    if not bound:
        _fail("此下游运行尚未关联该签收规格")
    return signed, receipt["destination"]


def _check_plan(service, body, destination, *, require_pass=False):
    module = service.engineering
    if module is None or content_hash(f"local:{module.destination_id}") != destination:
        raise ApiError("STORAGE_BUSY", "原工程交接服务当前不可用，待恢复后重试反馈", status=503)
    plan_id = body.plan_revision_id
    try:
        plan = module.read_plan(plan_id) if plan_id else module.read_planning_run(body.planning_run_id)
        attempt = module.read_attempt(body.workflow_run_id, body.task_id, body.attempt_id) if plan_id else None
    except (TimeoutError, OSError) as exc:
        raise ApiError("STORAGE_BUSY", "暂时无法验证下游计划版本，请重试同一反馈", status=503) from exc
    if (not isinstance(plan, Mapping) or plan.get("id") != str(plan_id or body.planning_run_id)
            or plan.get("spec_revision_id") != str(body.source_spec_revision_id)):
        _fail("下游规划引用与规格版本不匹配")
    if not plan_id and plan.get("status") not in {"SUCCEEDED", "FAILED", "NEEDS_INPUT"}:
        _fail("候选规划运行尚未产生可引用结果")
    task_source = plan if plan_id else plan.get("proposal")
    tasks = task_source.get("tasks") if isinstance(task_source, Mapping) else None
    if body.task_id and (not isinstance(tasks, (list, tuple))
                         or not any(isinstance(task, Mapping) and task.get("task_id") == body.task_id for task in tasks)):
        _fail("下游计划版本、规格版本或任务归属不匹配")
    if plan_id and (not isinstance(attempt, Mapping) or attempt.get("plan_revision_id") != str(plan_id)):
        _fail("执行尝试不属于指定的运行、任务和计划版本")
    evidence_source = attempt if plan_id else plan
    available = {(item["kind"], item["ref_id"], item["sha256"]) for item in evidence_source.get("evidence_refs", ())}
    if any((item.kind, item.ref_id, item.sha256) not in available for item in body.evidence_refs):
        _fail("证据引用与下游记录不匹配")
    if require_pass and attempt.get("status") != "passed":
        _fail("下游尝试尚未记录通过结果")


def _targets(session, draft, body):
    index = build_index(session, draft, draft_revision(draft)).objects
    requirements = {"requirement", "nonfunctional_requirement"}
    if (any(key not in index or index[key].kind not in requirements for key in body.affected_requirement_ids)
            or any(key not in index or index[key].kind in {"open_question", "review_finding"}
                   for key in body.affected_design_object_ids)):
        _fail("受影响对象需要存在于引用的签收候选稿", 422)


def _evidence_hash(body):
    return content_hash(sorted(item.sha256 for item in body.evidence_refs))


def _view(row, result=None):
    payload = json.loads(row["payload"])
    return {**payload, "base_input_version": row["base_input_version"],
            "status": row["status"], "revision": row["revision"], "change_id": row["change_id"],
            "history": json.loads(row["history"]), "result_draft_id": result,
            "verification": json.loads(row["verification"]) if row["verification"] else None}


def _row(conn, sid, fid):
    row = conn.execute("SELECT * FROM execution_feedback WHERE session_id=? AND feedback_id=?", (sid, fid)).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "找不到该会话的下游反馈", status=404)
    return row


def _result_draft(conn, sid, change_id):
    if not change_id:
        return None
    row = conn.execute(
        "SELECT json_extract(record,'$.result_draft_id') FROM spec_patches"
        " WHERE session_id=? AND change_id=? AND json_extract(record,'$.status')='applied'",
        (sid, change_id),
    ).fetchone()
    return row[0] if row else None


def _replay(conn, sid, fid, digest, dedup):
    existing = conn.execute("SELECT * FROM execution_feedback WHERE session_id=? AND feedback_id=?", (sid, fid)).fetchone()
    if existing and existing["payload_hash"] != digest:
        _fail("反馈 ID 已由不同内容使用")
    if not existing:
        existing = conn.execute("SELECT * FROM execution_feedback WHERE session_id=? AND dedup_key=?", (sid, dedup)).fetchone()
    return _view(existing, _result_draft(conn, sid, existing["change_id"])) if existing else None


def receive(service, body: ExecutionFeedback):
    """Accept a validated record from an in-process producer."""
    sid = str(body.discussion_id)
    session, meta = service._load(sid)
    project, fid = str(body.project_id), str(body.feedback_id)
    payload = body.model_dump(mode="json")
    digest = content_hash(payload)
    evidence = _evidence_hash(body)
    dedup = content_hash([body.source, project, str(body.source_spec_revision_id), body.issue_key, evidence])
    with service.repo.connect() as conn:
        if existing := _replay(conn, sid, fid, digest, dedup):
            return 200, existing
        signed, destination = _context(conn, sid, body)
    draft = service._find_draft(session, body.draft_id)
    _targets(session, draft, body)
    _check_plan(service, body, destination)
    with service.repo._write() as conn:
        if existing := _replay(conn, sid, fid, digest, dedup):
            return 200, existing
        service.repo._check_change_version(conn, sid, meta["state_version"])
        current = session.current_draft
        previous = conn.execute(
            """SELECT 1 FROM execution_feedback WHERE session_id=? AND project_id=? AND source=?
               AND issue_key=? AND evidence_hash=? AND change_id IS NOT NULL""",
            (sid, project, body.source, body.issue_key, evidence),
        ).fetchone()
        if body.category in EXECUTION:
            status = "routed_to_execution"
        elif body.category in PLANNING:
            status = "routed_to_planning"
        elif (current is None or current.draft_id != body.draft_id or session.input_version != signed["input_version"]
              or session.status.value == "canceled"):
            status = "stale"
        elif previous:
            status = "manual_review"
        else:
            status = "pending"
        now = utcnow()
        history = [{"status": "received", "at": now}, {"status": status, "at": now}]
        conn.execute(
            """INSERT INTO execution_feedback(session_id,feedback_id,source,project_id,issue_key,evidence_hash,dedup_key,
               payload_hash,base_draft_id,base_input_version,status,payload,history) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, fid, body.source, project, body.issue_key, evidence, dedup, digest, body.draft_id, signed["input_version"],
             status, json.dumps(payload, ensure_ascii=False), json.dumps(history)),
        )
        return 201, _view(_row(conn, sid, fid))


def read_feedback(service, sid, fid=None, *, before=None, limit=20):
    service._meta(sid)
    with service.repo.connect() as conn:
        if fid:
            row = _row(conn, sid, fid)
            return _view(row, _result_draft(conn, sid, row["change_id"]))
        rows = conn.execute(
            "SELECT rowid,* FROM execution_feedback WHERE session_id=? AND (? IS NULL OR rowid<?)"
            " ORDER BY rowid DESC LIMIT ?", (sid, before, before, limit + 1),
        ).fetchall()
        return {"items": [_view(row, _result_draft(conn, sid, row["change_id"])) for row in rows[:limit]],
                "next_before": rows[limit - 1]["rowid"] if len(rows) > limit else None}


def _transition(conn, row, status, *, change=None, verification=None):
    history = json.loads(row["history"])
    now = utcnow()
    if change:
        history.append({"status": "accepted", "at": now})
    history.append({"status": status, "at": now})
    conn.execute(
        """UPDATE execution_feedback SET status=?,revision=revision+1,history=?,
           change_id=COALESCE(?,change_id),verification=COALESCE(?,verification) WHERE session_id=? AND feedback_id=?""",
        (status, json.dumps(history), change.change_id if change else None, verification, row["session_id"], row["feedback_id"]),
    )
    return _view(_row(conn, row["session_id"], row["feedback_id"]),
                 _result_draft(conn, row["session_id"], row["change_id"]))


def decide(service, sid, fid, body):
    session, meta = service._load(sid)
    if body.expected_state_version != meta["state_version"]:
        _fail("讨论版本已变化，请刷新")
    with service.repo._write() as conn:
        service.repo._check_change_version(conn, sid, body.expected_state_version)
        row = _row(conn, sid, fid)
        allowed = row["status"] in {"pending", "deferred"} or (row["status"] == "manual_review" and body.action == "reject")
        if row["revision"] != body.expected_revision or not allowed:
            _fail("反馈已处理或基线已变化，请刷新")
        if body.action != "accept":
            return _transition(conn, row, {"defer": "deferred", "reject": "rejected"}[body.action])
        feedback = ExecutionFeedback.model_validate_json(row["payload"])
        draft = session.current_draft
        if (not draft or draft.draft_id != row["base_draft_id"] or session.input_version != row["base_input_version"]
                or session.status.value != "completed"):
            _fail("只能对当前已签收且已结束的候选稿启动反馈分析")
        targets = ((body.target_id,) if body.target_id else
                   (*feedback.affected_requirement_ids, *feedback.affected_design_object_ids))
        description = (body.analysis_request or "").strip()
        if not description or not targets:
            _fail("请提供人工分析说明，并定位至少一个签收规格对象", 422)
        if body.target_id:
            index = build_index(session, draft, draft_revision(draft)).objects
            if body.target_id not in index or index[body.target_id].kind in {"open_question", "review_finding"}:
                _fail("人工指定的对象不属于当前签收规格", 422)
        requirement_ids = {item["id"] for item in draft.content.get("requirements", ())}
        pin = targets[0] if len(targets) == 1 and (
            targets[0] in draft.content or targets[0] in requirement_ids) else None
        fields = dict(base_draft_id=draft.draft_id, base_revision=draft_revision(draft), input_version=draft.input_version,
                      source="execution_feedback", source_ref=fid, scope="local", change_type="revise",
                      target=ChangeTarget(kind="candidate", item_id=pin), analysis_required=True,
                      description=description, source_seqs=())
        service._validate_change(session, fields)
        change = new_change(change_id=change_identity(sid, "execution_feedback", fid), session_id=sid, at=utcnow(), **fields)
        service.repo._write_change(conn, change)
        return _transition(conn, row, "linked", change=change)


def lineage(service, sid, draft):
    patch = draft.patch_metadata or {}
    if not patch.get("change_id"):
        return None
    with service.repo.connect() as conn:
        row = conn.execute("SELECT * FROM execution_feedback WHERE session_id=? AND change_id=?",
                           (sid, patch["change_id"])).fetchone()
        if not row:
            return None
        applied = conn.execute(
            "SELECT record FROM spec_patches WHERE session_id=? AND change_id=? AND patch_id=?"
            " AND json_extract(record,'$.status')='applied' AND json_extract(record,'$.result_draft_id')=?",
            (sid, row["change_id"], patch["patch_id"], draft.draft_id),
        ).fetchone()
        if not applied:
            return None
        feedback = json.loads(row["payload"])
        differences = json.loads(applied["record"])["preview"]["changes"]
        return {"feedback_id": row["feedback_id"], "change_id": row["change_id"], "impact_report_id": patch["report_id"],
                "patch_id": patch["patch_id"], "previous_draft_id": row["base_draft_id"],
                "previous_spec_revision_id": feedback["source_spec_revision_id"],
                "previous_content_hash": feedback["source_spec_content_hash"],
                "source_workflow_run_id": feedback["workflow_run_id"], "source_project_id": row["project_id"],
                "affected_object_ids": patch["review_focus"],
                "diff": [{key: item[key] for key in ("target_id", "field_path", "category")} for item in differences]}


def verify(service, sid, fid, body: FeedbackVerification):
    service._meta(sid)
    payload = body.model_dump(mode="json")
    with service.repo.connect() as conn:
        row = _row(conn, sid, fid)
        if row["status"] == "resolved":
            if json.loads(row["verification"]) == payload:
                return _view(row, _result_draft(conn, sid, row["change_id"]))
            _fail("该反馈已关联另一份验证结果")
        original = ExecutionFeedback.model_validate_json(row["payload"])
        result = _result_draft(conn, sid, row["change_id"])
        if (row["status"] != "linked" or not result or result != body.draft_id or body.project_id != original.project_id
                or body.workflow_run_id == original.workflow_run_id or body.plan_revision_id == original.plan_revision_id
                or body.source_spec_revision_id == original.source_spec_revision_id
                or body.source_spec_content_hash == original.source_spec_content_hash):
            _fail("验证必须关联同一项目的修订稿、新下游规格、新计划和新运行")
        if (not any(item.kind == "test_result" for item in body.evidence_refs)
                or {item.sha256 for item in body.evidence_refs} & {item.sha256 for item in original.evidence_refs}):
            _fail("需要测试来源和新的通过证据引用", 422)
        _, destination = _context(conn, sid, body)
    _check_plan(service, body, destination, require_pass=True)
    with service.repo._write() as conn:
        current = _row(conn, sid, fid)
        if current["status"] == "resolved":
            if json.loads(current["verification"]) == payload:
                return _view(current, result)
            _fail("该反馈已关联另一份验证结果")
        return _transition(conn, row, "resolved", verification=json.dumps(payload))
