"""Typed change plans and deterministic scheduling, reuse and convergence decisions."""

import os
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field, model_validator

from backend.initial_drafts.contracts import DraftModel, Sources
from discussion_orchestration.validation import normalize_issue_text
from .spec_patch import content_hash

Strategy = Literal["DIRECT", "SPECIALIST", "PARALLEL", "DELIBERATION", "HUMAN_DECISION", "FULL_DISCUSSION"]
TaskStatus = Literal["pending", "running", "succeeded", "reused", "failed", "stale"]
SUCCESS = {"succeeded", "reused"}


class ExecutionBudget(DraftModel):
    max_model_calls: int = Field(default=10, ge=1, le=50)
    max_total_tokens: int = Field(default=65000, ge=1000, le=300000)
    max_output_tokens: int = Field(default=1800, ge=128, le=4000)
    max_revision_rounds: int = Field(default=3, ge=1, le=12)
    max_replan_attempts: int = Field(default=1, ge=0, le=5)
    max_retries: int = Field(default=2, ge=0, le=8)
    execution_timeout: int = Field(default=35, ge=1, le=60)
    max_stalls: int = Field(default=2, ge=1, le=10)

    @classmethod
    def configured(cls):
        values = {name: int(os.environ[f"DISCUSSION_CHANGE_{name.upper()}"])
                  for name in cls.model_fields if f"DISCUSSION_CHANGE_{name.upper()}" in os.environ}
        return cls(**values)


class TaskResult(DraftModel):
    summary: str = Field(default="", max_length=2000)
    findings: tuple[str, ...] = Field(default=(), max_length=12)
    operations: tuple[dict[str, Any], ...] = Field(default=(), max_length=12)
    objections: tuple[str, ...] = Field(default=(), max_length=12)
    questions: tuple[str, ...] = Field(default=(), max_length=12)
    evidence_refs: Sources = ()
    task_status: Literal["PROPOSED", "NO_CHANGE", "NO_NEW_FINDINGS", "AGREED", "NEEDS_EVIDENCE",
                         "NEEDS_USER", "BLOCKED"] = "PROPOSED"
    next_actions: tuple[str, ...] = Field(default=(), max_length=12)
    diagnostics: tuple[dict[str, Any], ...] = Field(default=(), max_length=12)

    def structured_hash(self):
        return content_hash({
            "status": self.task_status, "operations": [
                {key: value for key, value in operation.items() if key != "reason"} for operation in self.operations
            ], "findings": sorted(set(self.findings)), "objections": sorted(set(self.objections)),
            "questions": sorted(set(self.questions)), "evidence": sorted(set(self.evidence_refs)),
            "diagnostics": self.diagnostics,
        })


class ChangeExecutionTask(DraftModel):
    task_id: str
    change_id: str
    session_id: str
    role: str
    capability: str
    task_type: Literal["rules", "specialist", "challenge", "deliberation"]
    input_object_refs: tuple[str, ...] = ()
    output_object_refs: tuple[str, ...] = ()
    issue_ids: tuple[str, ...] = ()
    dependency_task_ids: tuple[str, ...] = ()
    input_fingerprint: str = ""
    base_draft_id: str
    execution_attempt: int = 0
    status: TaskStatus = "pending"
    output_budget: int = 0
    allow_add: bool = False
    result_ref: str | None = None
    reused_from: str | None = None
    reuse_reason: str | None = None
    result: TaskResult | None = None
    error: str | None = None
    usage: dict[str, int | None] = Field(default_factory=dict)
    prompt_bytes: int = 0


class ProgressEntry(DraftModel):
    event: str
    at: str
    completed: tuple[str, ...]
    remaining: tuple[str, ...]
    reused: tuple[str, ...]
    open_issues: tuple[str, ...]
    closed_issues: tuple[str, ...] = ()
    pending_questions: tuple[str, ...] = ()
    patch_id: str | None = None
    candidate_hash: str | None = None
    calls: int = 0
    charged_tokens: int = 0
    progress: bool = False
    next_action: str


class ChangeExecutionPlan(DraftModel):
    plan_id: str
    change_id: str
    report_id: str
    session_id: str
    base_draft_id: str
    input_version: int
    base_content_hash: str
    authorization_hash: str
    mode: str
    config_hash: str
    strategy: Strategy
    status: Literal["queued", "running", "failed", "paused", "budget", "waiting_user", "ready", "stale"] = "queued"
    tasks: tuple[ChangeExecutionTask, ...]
    budget: ExecutionBudget
    calls: int = 0
    charged_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reported_calls: int = 0
    ledger: tuple[ProgressEntry, ...] = ()
    revision_rounds: int = 0
    replan_attempts: int = 0
    stalls: int = 0
    last_signature: str | None = None
    patch_id: str | None = None
    candidate_hash: str | None = None
    reason: str | None = None
    resolution_notes: tuple[dict[str, Any], ...] = ()
    preview_replay: tuple[str, str, str] | None = None
    uncovered_intents: tuple[str, ...] = ()
    open_issue_ids: tuple[str, ...] = ()
    closed_issue_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def valid_graph(self):
        completed = set()
        for task in self.tasks:
            if (task.task_id in completed or task.change_id != self.change_id or task.session_id != self.session_id
                    or task.base_draft_id != self.base_draft_id or not set(task.dependency_task_ids) <= completed):
                raise ValueError("invalid change task dependency graph")
            completed.add(task.task_id)
        return self


class ExecutionCommand(DraftModel):
    action: Literal["pause", "resume", "retry", "replan", "decide", "start_full_discussion"]
    expected_state_version: int = Field(ge=1)
    task_id: str | None = None
    operation_id: str | None = None
    reason: str = Field(default="", max_length=4000)
    max_model_calls: int | None = Field(default=None, ge=1, le=50)
    max_total_tokens: int | None = Field(default=None, ge=1000, le=300000)


def stable_id(*parts):
    return str(uuid5(NAMESPACE_URL, "design-room/execution/" + "/".join(str(part) for part in parts)))


def unique_questions(values):
    found = {}
    for value in values:
        found.setdefault(normalize_issue_text(value), value)
    return tuple(found.values())


def ready_tasks(plan):
    done = {task.task_id for task in plan.tasks if task.status in SUCCESS}
    return tuple(task for task in plan.tasks if task.status == "pending" and set(task.dependency_task_ids) <= done)


def impact_strategy(report, roles, *, rule=False):
    if rule:
        return "DIRECT"
    if report.effective_scope == "NEEDS_CLARIFICATION" and not report.approved_constraint_ids:
        return "HUMAN_DECISION"
    if report.effective_scope == "GLOBAL":
        return "FULL_DISCUSSION"
    if report.risk_level == "high" and report.related_issue_ids:
        return "DELIBERATION"
    return "PARALLEL" if len(roles) > 1 else "SPECIALIST"


def classify_dependency(previous, current_fingerprint, *, known=True, live=True):
    if not known:
        return "unknown"
    if not live:
        return "stale"
    if not previous.input_fingerprint or previous.input_fingerprint != current_fingerprint:
        return "rerun"
    return "valid" if previous.status in SUCCESS and previous.result is not None else "revalidate"


def convergence(plan, session, patch):
    review = None
    draft = session.current_draft
    matched = bool(patch and draft and patch.result_draft_id == draft.draft_id
                   and draft.patch_metadata and draft.patch_metadata.get("content_hash") == content_hash(draft.content))
    if matched:
        review = session.review_of(draft.draft_id)
    semantic = bool(review and review.verdict.value in {"pass", "revise"}
                    and not any(item.severity.value == "blocking" for item in review.findings)
                    and review.reviewed_content_hash == draft.patch_metadata.get("content_hash"))
    blocked = tuple(issue.issue_id for issue in session.open_issues() if issue.severity.value == "blocking")
    complete = all(task.status in SUCCESS for task in plan.tasks)
    decided = any("chosen" in note for note in plan.resolution_notes)
    pending = unique_questions(question for task in plan.tasks if task.result and
                               not (decided and task.task_type == "deliberation" and task.result.task_status == "NEEDS_USER")
                               for question in (*task.result.questions, *task.result.objections))
    structural = bool(patch and patch.preview.can_merge)
    covered = structural and bool(patch.preview.changes) and not plan.uncovered_intents
    return {"converged": plan.status == "ready" and complete and structural and covered and semantic and not blocked and not pending,
            "required_tasks_done": complete, "patch_valid": structural, "coverage": "review_verified" if covered and semantic else
            "pending_review" if covered else "pending", "blocking_issue_ids": blocked, "pending_questions": pending,
            "independent_review_passed": semantic, "current_version_bound": matched}
