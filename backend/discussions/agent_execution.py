"""Drive discussion roles until the engine needs a user decision."""

import asyncio
from contextlib import contextmanager
from hashlib import sha256
import json
import logging
import os
import re
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from uuid import uuid4

from discussion_orchestration import (
    DivergenceKind,
    IssueStatus,
    MessageKind,
    Role,
    Severity,
    SessionStatus,
    TaskKind,
    WaitingFor,
)
from discussion_orchestration.enums import NAMABLE_ROLES, RoundKind
from discussion_orchestration.review_validation import (
    answered_blockers, requirement_lineage, review_binding, review_parent,
)
from discussion_orchestration.models import SpeakerTask
from discussion_orchestration.validation import (
    blocking_issue_ids, draft_delivery_problem, issue_fingerprint,
)
from spec_handoff.draft import DraftSpec

from backend.roles.contracts import CandidateOption, DirectedPrompt, DraftSnapshot, PriorIssue, RoleRequest, SourceMessage, build_draft_content
from backend.initial_drafts.contracts import HardConstraint, WorkingDraft
from backend.initial_drafts.delivery import (
    DELIVERY_CLARIFICATION, NETWORK_CLARIFICATION, conflicting_delivery_formats, merge_delivery_constraints, network_requirements,
)
from backend.initial_drafts.collaboration import (
    agenda_refs, bind_suggestion, build_review, business_conflicts, draft_entry_source_seqs, pending_suggestions, plan_working_topics,
)
from backend.initial_drafts.generation import InitialDraftOutput, InitialDraftTask, explicit_user_constraints, initial_strategy, prepare_working_draft
from backend.initial_drafts.policy import MINIMAL_DRAFT_POLICY
from backend.initial_drafts.template import MINIMAL_SOFTWARE_TEMPLATE
from backend.initial_drafts.validation import EvidenceContext
from backend.platform.config import ModelSettings
from backend.roles.provider import CONTEXT_ERRORS, DeepSeekProvider
from backend.roles.runner import RoleRunner
from backend.roles.simulation import SimulationProvider
from backend.roles.telemetry import PriceBook, PromptMeter
from .codec import encode
from .observation_store import provider_context
from .project_design import parse_scope, review_context
from . import directed
from .errors import ApiError
from .repository import LeaseLost, VersionConflict
from .routing import fact_routes, stalled_facts

if TYPE_CHECKING:
    from .application import DiscussionService

logger = logging.getLogger(__name__)
ROLE_ALIASES = {"business": "market", "challenger": "critic", "recorder": "scribe"}
ENGINE_ROLES = {alias: role for role, alias in ROLE_ALIASES.items()}
RECENT_CONTEXT_LIMIT = 24
OPTIONAL_CONTEXT_CHARS = 16000
HOST_DECISION = "host_decision"


def _revision_focus(findings, source_map, issues=()):
    """Keep isolated edits local. Cross-references may require changing shared clauses."""
    blockers = [item for item in findings if item.severity == Severity.BLOCKING]
    scopes = {issue.issue_id: issue.successor_ids for issue in issues if issue.successor_ids is not None}
    targets = set()
    for item in blockers:
        scope = scopes.get(item.issue_id or item.finding_id, (item.target_item,))
        if not scope:
            return []
        targets.update(scope)
    if not targets or not targets <= source_map.keys():
        return []
    for item in blockers:
        text = f"{item.summary}\n{item.close_condition}"
        if re.search(r"全局验收|交付约束|模块依赖|范围映射|摘要|全局约束|顶层|跨模块", text):
            return []
        scope = scopes.get(item.issue_id or item.finding_id, (item.target_item,))
        for rid in source_map:
            if rid not in scope and rid in text and re.search(
                rf"(?<![A-Za-z0-9_.-]){re.escape(rid)}(?![A-Za-z0-9_.-])", text
            ):
                return []
    return sorted(targets)


@dataclass(frozen=True)
class HostDecisionContext:
    last_seq: int
    assignments: dict[str, list[str]]


@dataclass(frozen=True)
class Job:
    request: RoleRequest
    role: str
    kind: str
    snapshot_ref: str
    task: object | None = None
    host_decision: HostDecisionContext | None = None


class DispatchEvidenceMissing(ValueError):
    def __init__(self, session, task_id, role, kind, seqs):
        super().__init__("任务缺少快照内的必需证据：" + "、".join(f"#{seq}" for seq in sorted(seqs)[:12]))
        self.session_id = session.session_id
        self.task_id = task_id
        self.role = role
        self.kind = kind
        self.input_version = session.input_version
        self.snapshot_ref = session.snapshot_ref


class AgentExecution:
    LEASE_SECONDS = 120
    MAX_ACTIVE_SESSIONS = 4
    MAX_PARALLEL_ROLES = 3
    MAX_AUTO_BATCHES = 96

    def __init__(self, settings: ModelSettings | None = None) -> None:
        self.model_settings = settings or ModelSettings.from_environment()
        self.mode = self.model_settings.mode
        self._prompt_meters: OrderedDict[str, PromptMeter] = OrderedDict()
        try:
            self.price_book = PriceBook(json.loads(os.getenv("DISCUSSION_PRICE_BOOK_JSON") or "{}"))
        except ValueError:
            logger.warning("Invalid DISCUSSION_PRICE_BOOK_JSON; cost estimates are unavailable")
            self.price_book = PriceBook()
        self.initial_mode = os.environ.get("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first").strip().lower()
        if self.initial_mode not in ("draft_first", "discussion_first", "legacy_outline"):
            raise ValueError("unknown DISCUSSION_INITIAL_DRAFT_MODE")
        constraints = json.loads(os.environ.get("DISCUSSION_INITIAL_CONSTRAINTS", "[]"))
        if not isinstance(constraints, list):
            raise ValueError("DISCUSSION_INITIAL_CONSTRAINTS must be a JSON array")
        self.initial_constraints = tuple(HardConstraint.model_validate(item) for item in constraints)
        if (any(item.origin != "enterprise" or item.source_seqs or item.id.startswith("USER-")
                for item in self.initial_constraints)
                or len({item.id for item in self.initial_constraints}) != len(self.initial_constraints)):
            raise ValueError("configured initial constraints require unique enterprise rules without message references")
        self.routing_mode = os.environ.get("DISCUSSION_ROUTING_MODE", "active").strip().lower()
        if self.routing_mode not in ("shadow", "active"):
            raise ValueError("DISCUSSION_ROUTING_MODE must be shadow or active")
        self.active: set[str] = set()
        self.session_slots = asyncio.Semaphore(self.MAX_ACTIVE_SESSIONS)

    async def recover(self, service: "DiscussionService") -> None:
        if self.mode == "off":
            return
        from .execution_service import run_plan

        active_plans = set()

        async def finish_plan(key):
            try:
                async with self.session_slots:
                    await run_plan(service, *key)
            except Exception:
                logger.exception("Could not restore change plan %s", key[1])
            finally:
                active_plans.discard(key)

        async with asyncio.TaskGroup() as tasks:
            while True:
                try:
                    capacity = self.MAX_ACTIVE_SESSIONS - len(self.active)
                    if capacity > 0:
                        for session_id in service.repo.pending_runs(self.mode, limit=capacity):
                            if session_id not in self.active:
                                tasks.create_task(self.run(service, session_id))
                    for key in service.repo.pending_executions(self.mode, max(0, self.MAX_ACTIVE_SESSIONS - len(active_plans))):
                        if key not in active_plans:
                            active_plans.add(key)
                            tasks.create_task(finish_plan(key))
                except Exception:
                    logger.exception("Could not check pending discussions")
                await asyncio.sleep(1)

    async def run(self, service: "DiscussionService", session_id: str) -> None:
        if self.mode == "off" or session_id in self.active:
            return
        self.active.add(session_id)
        owner = uuid4().hex
        try:
            async with self.session_slots:
                # Every batch renews the lease before starting provider calls. Two
                # per-task timeouts (2 × 45s) fit within the lease.
                while (generation := service.repo.claim_run(session_id, self.mode, owner, self.LEASE_SECONDS)) is not None:
                    finished = False
                    try:
                        await self._drive(service, session_id, owner)
                        finished = True
                    except LeaseLost:
                        return
                    except DispatchEvidenceMissing as exc:
                        self._record_missing_evidence(service, exc, owner)
                        finished = True
                    except Exception:
                        logger.exception("Automatic role execution failed for discussion %s", session_id)
                        finished = True
                    finally:
                        service.repo.release_run(session_id, owner, generation, finished=finished)
        except Exception:
            logger.exception("Could not claim or release discussion %s", session_id)
        finally:
            self.active.discard(session_id)

    async def _drive(self, service: "DiscussionService", session_id: str, owner: str) -> None:
        session, _ = service._load(session_id)
        steps = iter(range(self.MAX_AUTO_BATCHES))
        jobs = self._next_jobs(service, session, owner, steps=steps)
        if not jobs:
            return
        try:
            provider = (DeepSeekProvider(api_key=self.model_settings.api_key,
                                         model=self.model_settings.model, max_tokens=8192, candidate_max_tokens=65536)
                        if self.mode == "real" else SimulationProvider())
        except ValueError:
            for job in jobs:
                number, _ = self._start(service, job, owner)
                self._finish(service, job, owner, number, "FAILED", error={"code": "PROVIDER_CONFIG"})
            return

        meter = self._prompt_meters.pop(session_id, None) or PromptMeter()
        self._prompt_meters[session_id] = meter
        if len(self._prompt_meters) > 2 * self.MAX_ACTIVE_SESSIONS:
            self._prompt_meters.popitem(last=False)
        from backend.roles.adaptive_draft import AdaptiveDraftEngine, DiscussionBudgetProvider
        from backend.roles.design_stages import DesignStages, needs_segmented_review

        adaptive = (AdaptiveDraftEngine(provider, service.repo, owner, self.LEASE_SECONDS)
                    if self.mode == "real" and hasattr(provider, "complete_draft") else None)
        if adaptive:
            provider = DiscussionBudgetProvider(provider, service.repo, owner)
        design_stages = DesignStages(provider, service.repo, owner, real=self.mode == "real")
        runner = RoleRunner(session_id, provider, mode=self.mode, prompt_meter=meter)
        while jobs:
            service.repo.renew_run(session_id, owner, self.LEASE_SECONDS)
            first = jobs[0]
            optional = first.host_decision is not None or (bool(first.request.peer_review_refs) and self.mode == "real")
            # Keep each task and its retry in one batch. Recompute pending jobs from
            # committed state so rolling over cannot replay successful tasks.
            if runner.call_limit - runner.calls_used < runner.MAX_ATTEMPTS:
                runner = RoleRunner(session_id, provider, mode=self.mode, prompt_meter=meter)
            slots = (runner.call_limit - runner.calls_used) // runner.MAX_ATTEMPTS
            jobs = jobs[:min(slots, self.MAX_PARALLEL_ROLES)]
            starts = [self._start(service, job, owner) for job in jobs]
            @contextmanager
            def observe(job, initial_number, number):
                attempt_no = initial_number + number - 1
                if number > 1:
                    self._record(service, job, owner, attempt_no)
                with provider_context(service.repo, session_id, price_book=self.price_book,
                                      admit=lambda: service.repo.reserve_model_call(
                                          session_id, owner),
                                      logical_task_id=job.request.logical_task_id,
                                      attempt_no=attempt_no, input_version=job.request.input_version,
                                      role=job.role, task_kind=job.kind):
                    yield

            def staged(job):
                if job.kind == "review":
                    draft = job.request.draft
                    modules = (draft.design_context or {}).get("module_index", ())
                    if needs_segmented_review(len(modules), len(draft.source_map)):
                        return design_stages
                return adaptive if job.request.initial_task else None

            results = await asyncio.gather(*(runner.run(job.request, validation_diagnostic=diagnostic,
                                                       adaptive_draft=staged(job),
                                                       observation=lambda count, job=job, number=number: observe(job, number, count),
                                                       max_attempts=1 if optional else runner.MAX_ATTEMPTS,
                                                       **self._directed_run_options(service, job))
                                             for job, (number, diagnostic) in zip(jobs, starts)), return_exceptions=True)
            failed = False
            optional_applied = False
            for job, (number, _), result in zip(jobs, starts, results):
                if isinstance(result, BaseException):
                    self._finish(service, job, owner, number, "FAILED", error={"code": "AGENT_EXECUTION_FAILED"})
                    failed |= job.request.directed is None
                    continue
                applied = False
                error = result.error
                submission_diagnostic = None
                if result.output is not None:
                    try:
                        applied = self._apply(service, job, result.output, owner)
                    except (ApiError, VersionConflict) as exc:
                        error = getattr(exc, "code", "REVISION_CONFLICT")
                        submission_diagnostic = getattr(exc, "message", None)
                        if job.kind == "review" and error in {
                                "VALIDATION_FAILED", "review_pass_with_blocking"}:
                            # 评审输出已生成但被提交校验拒绝：按可重试的模型输出错误处理并保留原因。
                            error = "invalid_output"
                for index, attempt in enumerate(result.attempts):
                    last = index == len(result.attempts) - 1
                    code = error if last else attempt.error
                    status = "FAILED" if code else "SUCCEEDED" if applied else "IGNORED"
                    failure = {"code": code} if code else None
                    if code and code == attempt.error and attempt.diagnostic:
                        failure["diagnostic"] = attempt.diagnostic
                    elif code and last and submission_diagnostic:
                        failure["diagnostic"] = submission_diagnostic[:500]
                    self._finish(service, job, owner, number + index, status, usage=attempt.usage,
                                 error=failure, elapsed_seconds=attempt.elapsed_seconds,
                                 started_at=attempt.started_at, finished_at=attempt.finished_at,
                                 call_metrics=self._call_metrics(result, attempt))
                if not result.attempts:
                    self._finish(service, job, owner, number, "FAILED", error={"code": error or "NO_OUTPUT"})
                if optional:
                    optional_applied = applied
                failed |= bool(error) and job.request.directed is None
            if optional and not optional_applied:
                if not first.host_decision and not self._skip_peer_review(service, first, owner):
                    return
            elif failed:
                return
            session, _ = service._load(session_id)
            if session.input_version != jobs[0].request.input_version:
                return  # A substantive message schedules execution for the new input.
            next_jobs = self._next_jobs(service, session, owner, steps=steps,
                                       after_directed=jobs[0].request.directed is not None)
            still_pending = {job.request.logical_task_id for job in next_jobs}
            repeated = [
                (job, number, result) for job, (number, _), result in zip(jobs, starts, results)
                if job.request.logical_task_id in still_pending and not isinstance(result, BaseException)
            ]
            if repeated:
                for job, number, result in repeated:
                    last = result.attempts[-1] if result.attempts else None
                    self._finish(
                        service, job, owner, number + max(0, len(result.attempts) - 1), "FAILED",
                        usage=last.usage if last else None, elapsed_seconds=last.elapsed_seconds if last else None,
                        error={"code": "AGENT_NO_PROGRESS"},
                    )
                return
            jobs = next_jobs

    def _skip_peer_review(self, service, job, owner):
        return self._commit(service, job.request.session_id, "skip_peer_review", {"task_id": job.task.task_id},
                            lambda current: current.tasks.get(job.task.task_id) == job.task,
                            owner=owner, allow_rejection=True)

    def _pause_run(self, service, session_id, owner, input_version, reason, budget_kind=None):
        self._commit(service, session_id, "pause", {"reason": reason, "budget_kind": budget_kind},
                     lambda current: current.input_version == input_version
                     and current.status in {SessionStatus.DISCUSSING, SessionStatus.CLARIFYING,
                                            SessionStatus.REVIEWING, SessionStatus.AWAITING_CONFIRMATION},
                     owner=owner, allow_rejection=True)

    def _next_jobs(self, service, session, owner, *, after_directed=False, steps=None) -> list[Job]:
        if steps is None:
            steps = iter(range(self.MAX_AUTO_BATCHES))
        if next(steps, None) is None:
            pending = (session.status in {SessionStatus.DISCUSSING, SessionStatus.REVIEWING}
                       and not session.awaiting_draft_direction
                       or session.status == SessionStatus.CLARIFYING and session.waiting_for == WaitingFor.HOST_AGENDA)
            if pending:
                self._pause_run(service, session.session_id, owner, session.input_version,
                                "本次自动推进达到上限，请检查已有结果后恢复。")
            return []
        if session.status not in {SessionStatus.PAUSED, SessionStatus.CANCELED, SessionStatus.COMPLETED}:
            for entry in sorted(session.directed_tasks.values(), key=lambda item: item.task.focus_seq):
                if not directed.current(session, entry) or entry.canceled or entry.result_message_seq is not None:
                    continue
                attempt = service.repo.latest_attempt(session.session_id, entry.task.task_id)
                if directed.state(session, entry, attempt) == "QUEUED":
                    return [self._directed_job(session, entry)]
        if session.awaiting_draft_direction:
            return []
        if session.status == SessionStatus.CLARIFYING and session.waiting_for == WaitingFor.HOST_AGENDA:
            conflict = None
            if network_requirements(session.messages)[0]:
                conflict = ("运行环境", NETWORK_CLARIFICATION)
            elif conflicting_delivery_formats(session.messages):
                conflict = ("交付形式", DELIVERY_CLARIFICATION)
            if conflict:
                title, question = conflict
                self._commit(service, session.session_id, "submit_agenda", {
                    "summary": f"用户为首版指定了互斥的{title}硬约束。",
                    "missing_facts": [question],
                    "items": [{"topic_id": "T1", "title": title, "question": question}],
                }, lambda current: current.input_version == session.input_version and current.last_seq == session.last_seq,
                    owner=owner, allow_rejection=True)
                return []
        if (session.status == SessionStatus.DISCUSSING and session.waiting_for == WaitingFor.HOST_DECISION
                and not session.tasks and session.current_item() is not None):
            item = session.current_item()
            issues = session.open_issues(item.topic_id)
            routine = [issue.issue_id for issue in issues if issue.kind == DivergenceKind.ROUTINE and not issue.needs_user]
            stalled = stalled_facts(session, issues)
            stalled_blockers = [issue for issue in stalled if issue.severity == Severity.BLOCKING]
            stalled_advisories = [issue.issue_id for issue in stalled if issue.severity != Severity.BLOCKING]
            incomplete = [session.issues[key] for key in blocking_issue_ids(session)
                          if session.issues[key].status == IssueStatus.ANSWERED]
            if routine:
                proposal = {"action": "decide_routine", "issue_ids": routine}
            elif stalled_blockers or any(issue.needs_user for issue in issues):
                if (session.adaptive_convergence and issues and all(issue.needs_user for issue in issues)
                        and len(session.agenda.items) > 1
                        and self._commit(service, session.session_id, "propose", {"action": "next_topic"},
                                         lambda current: current.last_seq == session.last_seq
                                         and current.input_version == session.input_version,
                                         owner=owner, allow_rejection=True)):
                    advanced, _ = service._load(session.session_id)
                    return self._jobs(advanced) if advanced.tasks else self._next_jobs(
                        service, advanced, owner, steps=steps)
                questions_by_id = {
                    issue.issue_id: f"「{issue.summary}」经过两次核对仍缺少依据。请提供能验证「{issue.closure_condition or issue.summary}」的业务事实或限制。"
                    for issue in stalled_blockers
                }
                issues = [issue for issue in issues if issue.needs_user or issue.issue_id in questions_by_id]
                questions = list(dict.fromkeys(
                    questions_by_id.get(issue.issue_id) or issue.user_question
                    or (issue.summary if len(issue.summary) <= 200 and "\n" not in issue.summary else
                        f"关于「{item.title}」，首版应优先满足哪些业务约束？请说明你的取舍。")
                    for issue in issues
                ))
                proposal = {"action": "ask_user", "questions": questions,
                            "issue_ids": [issue.issue_id for issue in issues]}
                if stalled_blockers:
                    proposal["stall_issue_ids"] = list(questions_by_id)
            elif stalled_advisories:
                proposal = {"action": "defer_issues", "issue_ids": stalled_advisories,
                            "reason": "两次核对得出相同结论，暂无新的独立依据。这些非阻断问题保留为待验证项。"}
            elif incomplete:
                proposal = {"action": "ask_user",
                            "questions": list(dict.fromkeys(
                                f"请为「{issue.summary[:120]}」补充处理方案和可核对的验收条件。" for issue in incomplete)),
                            "issue_ids": [issue.issue_id for issue in incomplete]}
            elif issues:
                # 权衡分歧不能点名争论，交给引擎的收敛打分；只有事实分歧才点名回应。
                assignable = sorted(
                    (issue for issue in issues if issue.kind == DivergenceKind.FACT),
                    key=lambda issue: (Severity.BLOCKING, Severity.MAJOR, Severity.MINOR).index(issue.severity),
                )
                if not assignable:
                    items = session.agenda.items
                    proposal = {"action": self._finish_action(session, item, items)}
                else:
                    assignments, comparison = fact_routes(assignable, item.role_scope, session.messages,
                                                          active=self.routing_mode == "active")
                    explanation = {"existing_owner": "已有负责角色", "capability_match": "能力匹配",
                                   "source_author": "熟悉现有依据", "topic_scope": "议题范围内的默认角色"}
                    reason = "点名回应：" + "；".join(
                        f"{route['issue_id']} 由 {route['selected']} 核对（{explanation[route['applied_reason']]}）"
                        for route in comparison
                    )
                    proposal = {"action": "name_responses", "assignments": assignments, "reason": reason,
                                "routing": {"mode": self.routing_mode, "comparison": comparison}}
                    if session.focused_collaboration and self.routing_mode == "active":
                        ambiguous = next((issue for issue, route in zip(assignable, comparison)
                                          if issue.severity != Severity.MINOR and route["reason"] == "topic_scope"), None)
                        if ambiguous:
                            try:
                                job = self._host_decision_job(session, item, ambiguous, assignments)
                            except DispatchEvidenceMissing as problem:
                                previous = service.repo.latest_attempt(session.session_id, problem.task_id)
                                if not previous or previous["snapshot_ref"] != problem.snapshot_ref:
                                    self._record_missing_evidence(service, problem, owner)
                                # 留待补齐快照，定向回应也需要使用有效证据。
                                return []
                            attempt = service.repo.latest_attempt(session.session_id, job.request.logical_task_id)
                            if not attempt:
                                return [job]
                            if attempt["status"] == "RUNNING":
                                self._finish(service, job, owner, attempt["attempt_no"], "FAILED",
                                             error={"code": "PROCESS_INTERRUPTED"})
                                attempt.update(status="FAILED", error={"code": "PROCESS_INTERRUPTED"})
                            proposal["routing"][HOST_DECISION] = {
                                "issue_id": ambiguous.issue_id, "status": attempt["status"],
                                "code": (attempt["error"] or {}).get("code"),
                            }
            else:
                items = session.agenda.items
                proposal = {"action": self._finish_action(session, item, items)}
            if self._commit(service, session.session_id, "propose", proposal,
                            lambda current: current.status == session.status and current.waiting_for == session.waiting_for
                            and current.last_seq == session.last_seq and current.input_version == session.input_version,
                            owner=owner, allow_rejection=True):
                session, _ = service._load(session.session_id)
                if proposal["action"] in ("decide_routine", "defer_issues"):
                    return self._next_jobs(service, session, owner, steps=steps)
                if (proposal["action"] == "next_topic" and not session.tasks
                        and session.waiting_for == WaitingFor.HOST_DECISION):
                    return self._next_jobs(service, session, owner, steps=steps)
        jobs = self._jobs(session)
        if after_directed and any(
            (attempt := service.repo.latest_attempt(session.session_id, job.request.logical_task_id))
            and attempt["status"] == "FAILED" and attempt["snapshot_ref"] == job.snapshot_ref
            for job in jobs
        ):
            # A new question is not a retry command for an unrelated failed batch.
            return []
        return jobs

    @staticmethod
    def _finish_action(session, item, items):
        remaining = any(topic.topic_id not in session.closed_topics and topic != item for topic in items)
        advance = remaining if session.adaptive_convergence else item != items[-1]
        return "next_topic" if advance else "submit_draft"

    @staticmethod
    def _host_decision_job(session, item, issue, assignments):
        """用当前议题的工作稿视图和有效原文处理未分配的重大事实问题。"""
        history, _ = AgentExecution._effective_history(session)
        visible = {message.seq: message for message in history}
        # 问题登记消息由引擎自动附加，同一问题重新登记本身不构成新证据。
        evidence = tuple(seq for seq in sorted(set(issue.source_seqs))
                         if seq not in visible or issue.issue_id not in visible[seq].issue_ids)
        key = (issue_fingerprint(issue), issue.severity, evidence, item.role_scope)
        digest = sha256(repr(key).encode("utf-8")).hexdigest()
        logical_task_id = f"{session.session_id}:host-decision:v{session.input_version}:{digest}"
        initial = session.initial_draft
        review = None
        if initial and initial.working_schema_version == 2 and initial.input_version == session.input_version:
            working = WorkingDraft.model_validate(initial.content)
            refs = tuple(dict.fromkeys((*item.draft_refs, *issue.draft_refs)))
            review = build_review(working, "host", refs)
            pending = tuple((suggestion, seq) for suggestion, seq in pending_suggestions(
                working, history, item.topic_id, session.round_no) if suggestion.target_id in review.target_ids)
            review = review.model_copy(update={
                "suggestions": tuple(suggestion for suggestion, _ in pending),
                "suggestion_message_seqs": {suggestion.suggestion_id: seq for suggestion, seq in pending},
            })
        idea = "\n".join(message.text for message in history if message.kind == MessageKind.USER_INPUT)
        job = AgentExecution._job(
            session, history, idea, "host", HOST_DECISION, item.topic_id,
            logical_task_id=logical_task_id, topic=f"{item.title}｜{item.question}", allowed_roles=item.role_scope,
            issues=(AgentExecution._prior_issue(visible, issue, None),), working_projection=review,
        )
        return replace(job, host_decision=HostDecisionContext(session.last_seq, assignments))

    def _directed_job(self, session, entry):
        task = entry.task
        scoped = set(task.message_seqs)
        messages = [message for message in session.messages if message.seq in scoped]
        focus = next(message for message in messages if message.seq == task.focus_seq)
        reference = next((message for message in messages if message.seq == focus.reply_to_seq), None)
        agenda_item = next((item for item in session.agenda.items if item.topic_id == task.topic_id), None) if session.agenda else None
        draft = directed.bound_draft(session, entry.draft_id)
        excerpt = ()
        constraints = tuple(item.text for item in self.initial_constraints)
        role = ROLE_ALIASES.get(task.role.value, task.role.value)
        review = directed.working_projection(session, draft, task.role, task.topic_id, entry.draft_item_id)
        if review and task.cutoff_seq is None:
            # 旧专项任务仍按当时锁定的范围恢复。
            review = review.model_copy(update={key: tuple(
                item.model_copy(update={"content": self._project_sources(item, scoped)})
                for item in getattr(review, key)
            ) for key in ("goals", "entries", "constraints", "assumptions")})
        if draft and not draft.working_schema_version:
            spec = DraftSpec.parse(draft.content)
            constraints = (*constraints, *spec.technical_constraints, *spec.development_constraints)
            local = [item for item in draft.content.get("requirements", ())
                     if entry.draft_item_id in parse_scope(item).module_ids]
            excerpt = (tuple(f"{item['id']} {item['text']} · 验收 {' / '.join(item.get('acceptance_criteria', ()))}"
                             for item in local[:8]) if local else
                       self._draft_excerpt(draft, reference, entry.draft_item_id or focus.text))
        issue_summary = entry.issue_summary
        job = self._job(
            session, messages, "有效项目目标及用户需求见 messages 中的用户输入。", task.role.value, "statement", task.topic_id,
            task=task, topic=f"{agenda_item.title}｜{agenda_item.question}" if agenda_item else None,
            focus=focus.text, focus_reference_seq=focus.reply_to_seq, draft_excerpt=excerpt, working_projection=review,
            directed_prompt=DirectedPrompt(kind=entry.interaction_type, issue_id=entry.issue_id,
                                           issue_summary=issue_summary, draft_item_id=entry.draft_item_id,
                                           options=entry.options, constraints=tuple(dict.fromkeys(constraints))),
        )
        return job

    @staticmethod
    def _project_sources(item, scoped):
        content = {**item.content, "source_seqs": [seq for seq in item.content.get("source_seqs", ()) if seq in scoped]}
        if item.section == "business_flows":
            content["steps"] = [{**step, "source_seqs": [seq for seq in step.get("source_seqs", ()) if seq in scoped]}
                                for step in content.get("steps", ())]
        return content

    @staticmethod
    def _directed_run_options(service, job):
        if job.request.directed is None:
            return {}
        interaction_id = job.task.task_id.rsplit(":", 1)[-1]

        def may_start():
            session, _ = service._load(job.request.session_id)
            entry = session.directed_tasks.get(interaction_id)
            return bool(entry and not entry.canceled and directed.current(session, entry)
                        and session.status not in {SessionStatus.CANCELED, SessionStatus.COMPLETED})

        return {"may_start": may_start}

    @staticmethod
    def _effective_history(session):
        replaced = {m.replaces_answer_seq for m in session.messages if m.replaces_answer_seq is not None}
        history = [m for m in session.messages if m.seq not in replaced and m.substantive and m.text.strip()
                   and (not replaced or m.role == Role.USER or m.input_version == session.input_version)]
        return history, replaced

    def _jobs(self, session) -> list[Job]:
        history, replaced = self._effective_history(session)
        user_messages = [m for m in history if m.kind == MessageKind.USER_INPUT]
        if not user_messages:
            return []
        idea = "\n".join(m.text for m in user_messages)
        if session.status == SessionStatus.CLARIFYING and session.waiting_for == WaitingFor.HOST_AGENDA:
            latest = session.drafts[-1] if session.drafts else None
            if self.initial_mode == "draft_first":
                seqs = tuple(message.seq for message in user_messages)
                previous = getattr(session.agenda, "initial_questions", ())
                previous_questions = [
                    {**question, "source_seqs": [seq for seq in question.get("source_seqs", ()) if seq in seqs]}
                    for question in previous
                ]
                prior = session.previous_outlines[-1] if session.previous_outlines else None
                base = None
                if prior and prior.working_schema_version == 2 and prior.input_version < session.input_version:
                    candidate = WorkingDraft.model_validate(prior.content)
                    # A replaced answer can invalidate old citations. Rebuild in that case.
                    if set(candidate.source_seqs) <= {message.seq for message in history}:
                        base = candidate
                scoped_messages = [message for message in history if message in user_messages
                                   or (base and message.seq in base.source_seqs)]
                visible_seqs = tuple(message.seq for message in scoped_messages)
                new_seqs = tuple(seq for seq in seqs if base and seq > (prior.publication_seq or max(base.source_seqs)))
                if not new_seqs:
                    base = None
                    scoped_messages = user_messages
                    visible_seqs = seqs
                strategy = initial_strategy(
                    [message.text for message in user_messages], base,
                    prefer_single=os.getenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT") != "0",
                )
                canonical = {item.id: item for item in (base.content.constraints if base else ())}
                canonical.update((item.id, item) for item in (*self.initial_constraints, *explicit_user_constraints(user_messages)))
                correction_seq = network_requirements(session.messages)[1]
                task = InitialDraftTask(
                    snapshot_ref=session.snapshot_ref, template=MINIMAL_SOFTWARE_TEMPLATE,
                    policy=MINIMAL_DRAFT_POLICY,
                    strategy=strategy, base_draft=base,
                    new_source_seqs=new_seqs,
                    evidence=EvidenceContext(session_id=session.session_id, input_version=session.input_version,
                                             visible_source_seqs=visible_seqs, confirmed_source_seqs=seqs,
                                             required_constraints=merge_delivery_constraints(
                                                 (message for message in user_messages if not base or message.seq in new_seqs),
                                                 canonical.values(), network_correction_seq=correction_seq)),
                    asked_ids=session.initial_question_ids,
                    previous_questions=previous_questions,
                    clarification_seq=next((message.seq for message in reversed(session.messages)
                                            if previous and message.kind == MessageKind.CLARIFICATION), 0),
                )
                topic_id = session.topic_id or "T1"
                if session.adaptive_convergence and session.agenda and session.agenda.items:
                    topic_id = session.agenda.items[0].topic_id
                return [self._job(session, scoped_messages, idea, "host", "initial_outline", topic_id,
                                  initial_task=task, draft_excerpt=[] if base else self._draft_excerpt(latest))]
            return [self._job(session, user_messages, idea, "host", "agenda", session.topic_id or "T1",
                              draft_excerpt=self._draft_excerpt(latest), agenda_only=self.initial_mode == "discussion_first")]
        item = session.current_item()
        topic = f"{item.title}｜{item.question}" if item else None
        draft = session.current_draft
        if session.status == SessionStatus.REVIEWING and session.waiting_for == WaitingFor.REVIEW and draft:
            prior = review_parent(session, draft)
            metadata = draft.patch_metadata or {}
            focus = metadata.get("review_focus", ()) or (
                tuple(dict.fromkeys(item.target_item for item in prior.findings if item.severity == Severity.BLOCKING))
                if prior and session.round_kind == RoundKind.REVISION else ()
            )
            targets = "、".join(focus)
            if targets:
                guidance = "全量核对并优先检查" if metadata.get("review_scope") == "full" else "优先检查本次受影响目标"
                topic = f"{topic or ''}\n{guidance}：{targets}。同时核对父稿未决问题、保护约束及验收条件。"
            return [self._job(session, history, idea, "reviewer", "review", session.topic_id or "T1",
                              topic=topic, allowed_roles=session.review_roles(), draft=draft,
                              issues=self._pending_review_issues(session, prior.draft_id if prior else None, history))]
        if session.status not in (SessionStatus.DISCUSSING, SessionStatus.AWAITING_CONFIRMATION):
            return []
        jobs = []
        for task in session.tasks.values():
            if task.focus_seq is not None:
                focus = next(m for m in session.messages if m.seq == task.focus_seq)
                messages = [m for m in session.messages if m.seq in task.message_seqs and m.seq not in replaced]
                focused_item = session.agenda.item(task.topic_id)
                focused_draft = draft if draft and task.focus_draft_id in (None, draft.draft_id) else None
                target = next((m for m in messages if m.seq == focus.reply_to_seq), None)
                jobs.append(self._job(session, messages, idea, task.role.value, task.kind.value, task.topic_id,
                                      task=task, topic=f"{focused_item.title}｜{focused_item.question}", focus=focus.text,
                                      focus_reference_seq=focus.reply_to_seq,
                                      draft_excerpt=self._draft_excerpt(focused_draft, target, focus.text)))
                continue
            if session.status != SessionStatus.DISCUSSING or session.waiting_for != WaitingFor.ROLE_RESULTS:
                continue
            all_messages = task.kind in (TaskKind.INTEGRATION, TaskKind.DRAFT, TaskKind.SCORING)
            # Recover older evidence without exposing messages committed after dispatch.
            cutoff = task.evidence_cutoff
            messages = [m for m in history if m.seq <= cutoff]
            visible = {m.seq: m for m in messages}
            previous = session.drafts[-1] if session.drafts and all_messages else None
            issues = self._review_issues(session, previous.draft_id, messages) if previous else []
            draft_excerpt = []
            if task.kind in (TaskKind.INTEGRATION, TaskKind.DRAFT):
                known = {issue.issue_id for issue in issues}
                answered = [issue for issue in session.issues.values()
                            if issue.input_version == session.input_version and issue.assignee
                            and issue.response and issue.response_seq in visible and issue.issue_id not in known]
                peer_answers = [issue for issue in answered if issue.raised_by != Role.USER and (
                    issue.topic_id == task.topic_id
                    or task.kind == TaskKind.DRAFT and issue.severity == Severity.BLOCKING)]
                decisions = [issue for issue in session.issues.values() if issue.kind == DivergenceKind.ROUTINE
                             and issue.input_version == session.input_version and issue.topic_id == task.topic_id
                             and issue.closed_by_seq in visible and issue.issue_id not in known]
                issues.extend(
                    self._prior_issue(visible, issue, issue.assignee.value, for_draft=task.kind == TaskKind.DRAFT)
                    for issue in [*(item for item in answered if item.raised_by == Role.USER),
                                  *(item for item in peer_answers if item.severity == Severity.BLOCKING),
                                  *[item for item in peer_answers if item.severity != Severity.BLOCKING][-8:]]
                )
                issues.extend(self._prior_issue(visible, issue, "recorder") for issue in decisions[-8:])
                issues.extend(self._prior_issue(visible, issue, "recorder") for issue in session.issues.values()
                              if issue.status == IssueStatus.DEFERRED and issue.input_version == task.input_version
                              and issue.closed_by_seq in visible and issue.issue_id not in known
                              and (task.kind == TaskKind.DRAFT or issue.topic_id == task.topic_id))
            include_parent = task.kind == TaskKind.DRAFT or (
                task.kind == TaskKind.INTEGRATION and not task.working_draft_id
            )
            parent = draft if include_parent else None
            # 回答被替换后只能使用新的可见消息重建正文；旧评审项仍要逐项复核。
            if (include_parent and previous and issues
                    and (not replaced or previous.input_version == session.input_version)):
                parent = previous
            if task.peer_review_refs:
                issues = [self._prior_issue(visible, session.issues[issue_id], "recorder") for issue_id in task.issue_ids]
            elif task.kind == TaskKind.CHALLENGE:
                # Keep unresolved issues ahead of recently answered ones. Older resolved
                # issues are covered by the topic checkpoints, not reintroduced as work.
                current_issues = session.open_issues(task.topic_id)
                recent_answers = [issue for issue in session.issues.values()
                                  if issue.topic_id == task.topic_id and issue.status == IssueStatus.ANSWERED
                                  and issue.input_version == task.input_version and issue.response_seq in visible
                                  and visible[issue.response_seq].round_no == task.round_no]
                blocking_answers = [issue for issue in recent_answers if issue.severity == Severity.BLOCKING]
                advisory_answers = [issue for issue in recent_answers if issue.severity != Severity.BLOCKING]
                issues = [self._prior_issue(visible, issue, issue.assignee.value if issue.assignee in NAMABLE_ROLES else "recorder")
                          for issue in (*current_issues, *blocking_answers, *advisory_answers[-4:])]
            if task.kind in (TaskKind.SCORING, TaskKind.STANCE):
                issue_ids = task.issue_ids
                if task.kind == TaskKind.STANCE and not issue_ids:
                    issue_ids = tuple(issue.issue_id for issue in session.open_issues(task.topic_id)
                                      if issue.kind == DivergenceKind.TRADEOFF)
                issues = [self._prior_issue(visible, session.issues[issue_id], "recorder") for issue_id in issue_ids
                          if issue_id in session.issues]
                parent = None
            elif task.kind == TaskKind.RESPONSE:
                owner = ROLE_ALIASES.get(task.role.value, task.role.value)
                findings = {
                    issue.issue_id: issue for issue in self._review_issues(session, draft.draft_id, messages)
                    if issue.owner_role == owner
                } if draft else {}
                issues = [findings.get(issue_id) or self._prior_issue(visible, session.issues[issue_id], owner)
                          for issue_id in task.issue_ids if issue_id in session.issues]
                if findings:
                    targets = {rid for issue in issues if issue.issue_id in findings
                               for rid in (issue.successor_ids or [issue.target_item])}
                    # A collection or module finding needs its actual scope, not just a reviewer summary.
                    context = review_context(session, draft)
                    scopes = context["requirement_scopes"]
                    local_ids = {rid for rid, scope in scopes.items() if targets.intersection(scope.get("module_ids", ()))}
                    requirements = {req.requirement_id: req for req in DraftSpec.parse(draft.content).requirements
                                    if req.requirement_id in targets}
                    draft_excerpt = [f"{req.requirement_id} {req.text}\n验收：{'；'.join(req.acceptance_criteria)}"
                                     for req in requirements.values()]
                    for module in context["module_details"]:
                        if module["id"] in targets:
                            draft_excerpt.append(json.dumps(module, ensure_ascii=False))
                    for row in draft.content.get("requirements", ()):
                        if row["id"] not in requirements and ("requirements" in targets or row["id"] in local_ids):
                            draft_excerpt.append(f"{row['id']} [{row.get('priority', '')}] {row['text']}")
                    for field in sorted(targets.intersection({"delivery_requirements", "technical_constraints",
                                                             "acceptance_criteria", "development_constraints"})):
                        draft_excerpt.append(f"{field}: {json.dumps(draft.content.get(field, []), ensure_ascii=False)}")
                    for index, issue in enumerate(issues):
                        if issue.issue_id in findings:
                            refs = [seq for rid in (issue.successor_ids or [issue.target_item]) if rid in requirements
                                    for seq in requirements[rid].source_seqs]
                            issues[index] = issue.model_copy(update={
                                "source_seqs": list(dict.fromkeys((*issue.source_seqs, *refs))),
                            })
            previous_ids = ()
            if task.kind == TaskKind.DRAFT and previous and parent is None:
                previous_ids = tuple(item.requirement_id for item in DraftSpec.parse(previous.content).requirements)
            card = next((card for card in reversed(session.scorecards)
                         if card.input_version == session.input_version and card.topic_id == task.topic_id), None)
            candidates = () if task.kind != TaskKind.STANCE or card is None else card.options
            task_idea = "\n".join(m.text for m in user_messages if m.seq <= cutoff)
            jobs.append(self._job(session, messages, task_idea, task.role.value, task.kind.value, task.topic_id,
                                  task=task, topic=topic, allowed_roles=item.role_scope if item else None,
                                  draft=parent, issues=issues, candidates=candidates, previous_ids=previous_ids,
                                  draft_excerpt=draft_excerpt))
        return jobs

    @staticmethod
    def _draft_excerpt(draft, reference=None, question=None) -> list[str]:
        if draft is None:
            return []
        spec = DraftSpec.parse(draft.content)
        if question:
            referenced = set(reference.item_refs if reference else ())
            requested = [item for item in spec.requirements
                         if item.requirement_id in referenced or item.requirement_id in question]
            if requested:
                return [f"{item.requirement_id} {item.text}\n验收：{'；'.join(item.acceptance_criteria)}"
                        for item in requested[:12]]
        return [f"{req.requirement_id} {req.text}" for req in spec.requirements[:12]]

    @staticmethod
    def _prior_issue(visible, issue, owner, *, for_draft=False) -> PriorIssue:
        closing = visible.get(issue.closed_by_seq or issue.response_seq)
        response = issue.response if issue.response_seq in visible else None
        refs = list(issue.source_seqs)
        if response:
            refs.extend((*response.source_seqs, issue.response_seq))
        if closing:
            refs.append(closing.seq)
        return PriorIssue(issue_id=issue.issue_id, severity="blocking" if issue.severity.value == "blocking" else "advisory",
                          draft_refs=list(issue.draft_refs),
                          closure_source_seqs=([issue.response_seq] if for_draft and response
                                               and issue.status == IssueStatus.ANSWERED else None),
                          kind=getattr(getattr(issue, "kind", None), "value", "fact"),
                          target_item="background", description=(
                              f"仍待验证：{issue.summary}" if issue.status == IssueStatus.DEFERRED else issue.summary
                          ),
                          owner_role=ROLE_ALIASES.get(owner, owner),
                          closure_condition=issue.closure_condition or issue.summary,
                          proposed_resolution=(issue.proposed_resolution or "").strip() or None,
                          treatment=(None if issue.status == IssueStatus.DEFERRED else
                                     response.treatment if response else closing.text if closing else None),
                          verification=response.verification if response and response.verification.strip() else None,
                          source_seqs=list(dict.fromkeys(refs)))

    def _pending_review_issues(self, session, parent_id, history) -> list[PriorIssue]:
        issues = self._review_issues(session, parent_id, history)
        tracked = {prior.issue_id for prior in issues}
        visible = {m.seq: m for m in history}
        answered = answered_blockers(session)
        for issue in answered.values():
            if issue.issue_id not in tracked:
                issues.append(self._prior_issue(visible, issue, issue.assignee.value if issue.assignee else "recorder"))
        for index, prior in enumerate(issues):
            binding = review_binding(session, session.current_draft, prior.target_item,
                                     answered.get(prior.issue_id), prior.closure_condition, issue_id=prior.issue_id)
            proofs = None if binding.proofs is None else sorted(binding.proofs.intersection(visible))
            issues[index] = prior.model_copy(update={
                "target_item": binding.target, "original_target": prior.original_target or prior.target_item,
                "successor_ids": list(binding.successors), "closure_source_seqs": proofs,
                "unchanged_criteria": list(binding.original_criteria) or None,
            })
        return issues

    def _review_issues(self, session, draft_id, history) -> list[PriorIssue]:
        review = session.review_of(draft_id) if draft_id else None
        if review is None:
            return []
        visible = {m.seq: m for m in history}
        superseded = {m.replaces_answer_seq for m in session.messages if m.replaces_answer_seq is not None}
        result = []
        draft = next((d for d in session.drafts if d.draft_id == draft_id), None)
        for finding in review.findings:
            # NEEDS_INPUT 的发现存在评审记录中，只有 REVISE 会创建定向整改任务。
            key = finding.issue_id or finding.finding_id
            issue = session.issues.get(key)
            related = issue if issue and issue.input_version in (review.input_version, session.input_version) else None
            closure = (related.closed_by_seq or related.response_seq) if related else None
            message = visible.get(closure)
            owner = finding.responsible_role.value if finding.responsible_role else "recorder"
            # 旧评审的问题与关闭条件继续有效，已明确替换的旧回答只留在历史评审里。
            refs = [seq for seq in finding.source_seqs if seq not in superseded]
            response = related.response if related and related.response_seq in visible else None
            if response:
                refs.extend((*response.source_seqs, related.response_seq))
            if message:
                refs.append(message.seq)
            lineage = requirement_lineage(session, draft, key, finding.target_item) if draft else None
            result.append(PriorIssue(issue_id=key, target_item=finding.target_item, description=finding.summary,
                                     original_target=lineage.origin if lineage else None,
                                     successor_ids=list(lineage.successors) if lineage else None,
                                     severity="blocking" if finding.severity.value == "blocking" else "advisory",
                                     owner_role=ROLE_ALIASES.get(owner, owner), closure_condition=finding.close_condition,
                                     treatment=response.treatment if response else message.text if message else None,
                                     verification=response.verification if response and response.verification.strip() else None,
                                     closure_source_seqs=[related.response_seq] if response else None,
                                     source_seqs=list(dict.fromkeys(refs))))
        return result

    @staticmethod
    def _job(session, messages, idea, role, kind, topic_id, *, task=None, topic=None, allowed_roles=None, draft=None,
             issues=(), candidates=(), previous_ids=(), focus=None, focus_reference_seq=None, draft_excerpt=(),
             initial_task=None, agenda_only=False, directed_prompt=None, working_projection=None,
             logical_task_id=None) -> Job:
        task_id = logical_task_id or (
            task.task_id if task else f"{draft.draft_id}:agent:review" if kind == "review"
            else f"{session.session_id}:agent:{kind}:v{session.input_version}")
        snapshot = None
        revision_focus = []
        if draft:
            spec = DraftSpec.parse(draft.content)
            snapshot = DraftSnapshot(id=draft.draft_id, session_id=session.session_id, input_version=draft.input_version,
                                     revision=draft.version, content=spec.to_content(),
                                     source_map={req.requirement_id: list(req.source_seqs) for req in spec.requirements},
                                     analysis=AgentExecution._message_analysis(draft),
                                     design_context=review_context(session, draft) if kind == "review" else
                                     {"requirement_scopes": review_context(session, draft)["requirement_scopes"],
                                      "design_decisions": draft.content.get("design_decisions", [])}
                                     if kind == "draft" else None)
            if kind == "review":
                # A server-issued product rename approval belongs to the global review.
                # Never classify user input by matching its text.
                approvals = {d.draft_id: meta.get("user_approval_seq") for d in session.drafts
                             if (meta := d.patch_metadata) and meta.get("review_scope") == "targeted"
                             and meta.get("review_focus") == ["@product_name"]}
                snapshot.rename_approval_seqs = {
                    m.seq for m in messages if m.kind == MessageKind.DECISION and m.role == Role.USER
                    and any(approvals.get(ref) == m.seq for ref in m.item_refs)
                }
            if kind == "review" and len(snapshot.design_context["design_decisions"]) > 20:
                # Unapproved alternatives are not a delivery contract. Keep the
                # decision, status, links and citations. Preserve full text for
                # anything under review and all accepted decisions.
                targets = {issue.target_item for issue in issues}
                snapshot.design_context["design_decisions"] = [
                    {key: value for key, value in item.items()
                     if key not in {"alternatives", "tradeoffs", "rationale"}}
                    if item.get("status") in {"proposed", "deferred"} and item["id"] not in targets else item
                    for item in snapshot.design_context["design_decisions"]
                ]
            if kind == "review" and draft.content.get("requirement_changes"):
                snapshot.design_context["requirement_changes"] = list(draft.content["requirement_changes"])
            if kind == "review" and draft.parent_id and (
                    not draft.patch_metadata or draft.patch_metadata.get("review_scope") == "targeted"):
                previous = session.review_of(draft.parent_id)
                if previous and previous.session_id == session.session_id and previous.module_reviews:
                    snapshot.review_parent = {"task": previous.review_id, "draft": draft.parent_id,
                                              "reports": previous.module_reviews}
            if (kind == "draft" and session.round_kind == RoundKind.REVISION
                    and draft.input_version == session.input_version and not draft.patch_metadata
                    and draft.based_on_working_draft_id == (
                        session.initial_draft.draft_id if session.initial_draft else None)
                    and not any(m.kind == MessageKind.DECISION and m.role == Role.USER
                                and m.round_no >= session.round_no - 1
                                and (draft.draft_id not in m.item_refs or f"user-revision-{m.seq}" in session.issues)
                                for m in messages)):
                prior = session.review_of(draft.draft_id)
                # A local edit would freeze the invalid delivery fields into every retry.
                if prior and not draft_delivery_problem(session, draft):
                    revision_focus = _revision_focus(prior.findings, snapshot.source_map, issues)
        initial = getattr(session, "initial_draft", None)
        targets_frozen = focus and task and task.focus_draft_id and task.focus_draft_id != task.working_draft_id
        if (kind in {"agenda", "initial_outline", "review", HOST_DECISION} or targets_frozen or directed_prompt
                or (initial and initial.input_version != session.input_version)):
            initial = None
        working = WorkingDraft.model_validate(initial.content) if initial and initial.working_schema_version == 2 else None
        if (working and draft and draft.input_version == session.input_version
                and draft.based_on_working_draft_id == initial.draft_id and draft.content.get("module_updates")):
            from .project_design import working_content
            working = working.model_copy(update={"content": working_content(session, draft)})
        review = working_projection
        pending = ()
        if working and task and task.working_draft_id == working.draft_id:
            item = session.agenda.item(topic_id)
            refs = task.peer_review_refs or tuple(dict.fromkeys(
                (*item.draft_refs, *(ref for issue in issues for ref in issue.draft_refs))))
            if kind in {"integration", "challenge"} or task.peer_review_refs:
                pending = pending_suggestions(working, messages, topic_id)
            if task.peer_review_refs:
                pending = tuple((suggestion, seq) for suggestion, seq in pending
                                if suggestion.target_id in task.peer_review_refs)
            review = build_review(working, ROLE_ALIASES.get(role, role), refs, pending, for_candidate=kind == "draft",
                                  explicit=bool(task.peer_review_refs))
        required = {message.seq for message in messages if message.kind == MessageKind.USER_INPUT}
        required.update(seq for issue in issues for seq in issue.source_seqs)
        if kind == "draft":
            required.update(seq for refs in session.topic_evidence.values() for seq in refs)
        if kind not in {"agenda", "initial_outline"}:
            feedback, feedback_sources = directed.host_feedback(session, task, messages) if task else ((), set())
            required.update(feedback_sources)
            if directed_prompt:
                required.update(task.message_seqs)
            if isinstance(task, SpeakerTask) and task.peer_review_refs:
                required.update(seq for m in messages if m.task_id == task.task_id and m.kind == MessageKind.DECISION
                                for seq in m.source_seqs)
            if task and task.focus_seq is not None:
                required.add(task.focus_seq)
                required.update(m.reply_to_seq for m in messages if m.seq == task.focus_seq and m.reply_to_seq is not None)
            if snapshot:
                required.update(seq for seqs in snapshot.source_map.values() for seq in seqs)
                if snapshot.design_context:
                    required.update(seq for field in ("module_details", "design_decisions", "flow_index")
                                    for item in snapshot.design_context.get(field, ())
                                    for seq in draft_entry_source_seqs(item))
                if draft.patch_metadata and draft.patch_metadata.get("user_approval_seq"):
                    required.add(draft.patch_metadata["user_approval_seq"])
            if review:
                required.update(seq for entry in (*review.goals, *review.entries, *review.constraints, *review.assumptions)
                                for seq in entry.source_seqs)
                required.update(seq for suggestion in review.suggestions for seq in suggestion.source_seqs)
                required.update(review.suggestion_message_seqs.values())
                if kind == "draft":
                    required.update(working.source_seqs)
            elif initial:
                required.update(initial.source_seqs)
            if focus_reference_seq is not None:
                required.add(focus_reference_seq)
        else:
            feedback = ()
        if initial_task:
            evidence = initial_task.evidence
            required.update(evidence.confirmed_source_seqs)
            required.update(seq for entry in (*evidence.required_constraints, *evidence.pending_questions)
                            for seq in entry.source_seqs)
        # 候选记录必须来自同一个已锁定的会话快照。允许仍有效的旧版本原话。
        cutoff = (task.evidence_cutoff if isinstance(task, SpeakerTask)
                  else max(task.message_seqs, default=0) if task else None)
        superseded = {m.replaces_answer_seq for m in session.messages if m.replaces_answer_seq is not None}
        original = {m.seq: m for m in session.messages}
        eligible = {m.seq: m for m in messages if original.get(m.seq) == m and m.seq not in superseded
                    and m.input_version <= session.input_version and (cutoff is None or m.seq <= cutoff)}
        if missing := required - eligible.keys():
            raise DispatchEvidenceMissing(session, task_id, role, kind, missing)
        messages = list(eligible.values())
        if kind not in {"agenda", "initial_outline"}:
            messages = AgentExecution._select_context(session, messages, kind, topic_id, task, required, scoped=bool(review))
        included = {m.seq for m in messages if eligible.get(m.seq) == m}
        if invalid := (required - included) | {m.seq for m in messages if m.seq not in included}:
            raise DispatchEvidenceMissing(session, task_id, role, kind, invalid)
        from discussion_orchestration.candidate_scope import user_roots
        link_clarifications = session.adaptive_convergence and kind in {"statement", "challenge", "integration", "scoring", "stance", "draft", "review"}
        request = RoleRequest(
            role=ROLE_ALIASES.get(role, role), kind=kind,
            logical_task_id=task_id, session_id=session.session_id,
            input_version=session.input_version, topic_id=topic_id, topic=topic, user_input=idea,
            round=max(1, session.round_no),
            previous_requirement_ids=list(previous_ids),
            user_roots={k: sorted(v) for k, v in user_roots(messages).items()} if kind == "draft" else {},
            revision_focus=revision_focus,
            # The specialists who propose and revise rules need the same
            # evidence policy as the challenger, host, writer and reviewer.
            scribe_contract=session.scribe_contract if kind in {
                "initial_outline", "statement", "response", "draft", "review", "challenge", "integration"
            } else 0,
            candidate_options=[CandidateOption(option_id=option.option_id, title=option.title) for option in candidates],
            consensus=list(dict.fromkeys(agreement for message in messages for agreement in message.agreements
                                         if len(agreement) <= 600))[-12:],
            messages=[
                SourceMessage(session_id=session.session_id, input_version=m.input_version, seq=m.seq,
                              role=ROLE_ALIASES.get(m.role.value, m.role.value), text=m.text,
                              analysis=AgentExecution._message_analysis(
                                  m, original.get(m.reply_to_seq) if link_clarifications else None,
                                   pending=(session.issues if link_clarifications and kind == "challenge"
                                            and m.input_version == session.input_version else None)))
                for m in messages
            ], draft=snapshot,
            protected_source_seqs=sorted(required) if kind not in {"agenda", "initial_outline"} else [],
            initial_outline=encode(initial.content) if initial and not working else None,
            working_review=review,
            initial_task=initial_task, agenda_only=agenda_only,
            focus=focus, focus_reference_seq=focus_reference_seq,
            directed=directed_prompt,
            host_feedback=feedback,
            peer_review_refs=list(task.peer_review_refs) if task else [],
            adaptive_convergence=session.adaptive_convergence,
            focused_collaboration=session.focused_collaboration and kind in {"statement", "challenge"},
            draft_excerpt=list(draft_excerpt),
            issues=list(issues),
            **({"allowed_roles": [ROLE_ALIASES.get(r.value, r.value) for r in allowed_roles]}
               if allowed_roles is not None else {}),
        )
        return Job(request, role, kind, session.snapshot_ref, task)

    @staticmethod
    def _select_context(session, messages, kind, topic_id, task, cited, *, scoped=False):
        current = [m for m in messages if m.input_version == session.input_version
                   and m.kind != MessageKind.SYSTEM]
        topic_history = [m for m in reversed(current) if m.topic_id == topic_id]
        keep = cited | {m.seq for m in messages if m.kind == MessageKind.USER_INPUT}

        # Reuse checkpoints in the same topic even after they leave the recent
        # window. Required evidence stays citable without using the optional budget.
        checkpoints = [
            next((m for m in topic_history if m.role == Role.HOST and m.kind == MessageKind.DECISION
                  and m.item_refs), None),
            next((m for m in topic_history if m.kind == MessageKind.INTEGRATION), None),
        ]
        if kind == "draft" and session.agenda:
            # Cross-topic decisions, challenges and integrations are never
            # optional narrative, including the previous agenda item's record.
            cited.update(m.seq for m in current if m.kind in {
                MessageKind.INTEGRATION, MessageKind.DECISION, MessageKind.CHALLENGE})
            keep.update(cited)
            checkpoints.extend(next((m for m in reversed(current) if m.topic_id == item.topic_id
                                     and m.kind == MessageKind.INTEGRATION), None)
                               for item in session.agenda.items if item.topic_id != topic_id)
        recent = current if kind in {"draft", "review"} else list(reversed(topic_history))
        if kind == HOST_DECISION:
            decisions = {message.seq for message in checkpoints if message is not None}
            cited.update(decisions)
            keep.update(decisions)
            recent = [message for message in recent if message.round_no == session.round_no
                      and message.kind in {MessageKind.STATEMENT, MessageKind.RESPONSE}]
        if task and kind not in {"integration", "draft", "scoring"}:
            dispatched = set(task.message_seqs)
            recent = [m for m in recent if m.seq in dispatched]
            checkpoints.append(next((m for m in topic_history if m.role == task.role and m.round_no < task.round_no), None))
            if kind == "challenge":
                peer_views = {}
                for message in topic_history:
                    if (message.seq in dispatched and message.round_no == task.round_no
                            and message.kind in {MessageKind.STATEMENT, MessageKind.RESPONSE}):
                        peer_views.setdefault(message.role, message)
                checkpoints.extend(peer_views.values())
            if scoped:
                recent = [m for m in recent if m.topic_id == topic_id][-8:]

        remaining = OPTIONAL_CONTEXT_CHARS
        for message in (*checkpoints, *reversed(recent[-RECENT_CONTEXT_LIMIT:])):
            if message is None or message.seq in keep or len(message.text) > remaining:
                continue
            keep.add(message.seq)
            remaining -= len(message.text)
        return [m for m in messages if m.seq in keep]

    @staticmethod
    def _message_analysis(message, reply_target=None, *, pending=None) -> dict | None:
        notes = {key: value for key in ("basis", "verification")
                 if (value := getattr(message, key, None)) and len(value) <= 600}
        if pending and message.kind == MessageKind.STATEMENT:
            questions = list(dict.fromkeys(
                issue.user_question for key in message.issue_ids
                if (issue := pending.get(key)) and issue.user_question
                and issue.status == IssueStatus.OPEN and issue.input_version == message.input_version
                and issue.topic_id == message.topic_id and message.seq in issue.source_seqs
            ))
            if questions:
                notes["open_user_questions"] = questions
        if (reply_target and message.kind == MessageKind.USER_INPUT
                and reply_target.kind == MessageKind.CLARIFICATION and reply_target.seq < message.seq):
            questions = [question for question in reply_target.clarification_questions if len(question) <= 600]
            if questions:
                notes["clarification_questions"] = questions[:4]
        if getattr(message, "kind", None) == MessageKind.CHALLENGE and not message.issue_ids:
            notes["challenge_result"] = "no_new_issues"
        for key in ("agreements", "alternatives", "disagreements", "assumptions", "risks"):
            items = [item for item in getattr(message, key) if len(item) <= 600][:3]
            if items:
                notes[key] = items
        return notes or None

    @staticmethod
    def _apply_host_decision(service, job, output, owner):
        """仅转换合法建议，仍由引擎核验议题、状态和问题归属。"""
        action = output["action"]
        if action == "use_default":
            return False
        request = job.request
        issue_id = output["issue_id"]
        payload = {"action": action, "topic_id": request.topic_id, "reason": output["text"],
                   HOST_DECISION: {"issue_id": issue_id, "source_seqs": output["source_seqs"]}}
        if action == "ask_user":
            payload.update(questions=[output["question"]], issue_ids=[issue_id])
        else:
            role = ENGINE_ROLES.get(output["target_role"], output["target_role"])
            assignments = {key: [identifier for identifier in ids if identifier != issue_id]
                           for key, ids in job.host_decision.assignments.items()}
            assignments.setdefault(role, []).append(issue_id)
            payload["assignments"] = {key: ids for key, ids in assignments.items() if ids}
            payload["reason"] = f"{issue_id} 由 {role} 核对。{output['text']}"

        return AgentExecution._commit(
            service, request.session_id, "propose", payload,
            lambda current: current.focused_collaboration and current.status == SessionStatus.DISCUSSING
            and current.waiting_for == WaitingFor.HOST_DECISION and not current.tasks
            and current.topic_id == request.topic_id and current.input_version == request.input_version
            and current.last_seq == job.host_decision.last_seq and current.snapshot_ref == job.snapshot_ref
            and any(issue.issue_id == issue_id for issue in current.open_issues(request.topic_id)),
            owner=owner,
        )

    @staticmethod
    def _apply(service, job: Job, output: dict, owner: str) -> bool:
        request = job.request
        task = job.task
        if job.host_decision:
            return AgentExecution._apply_host_decision(service, job, output, owner)
        if request.directed:
            interaction_id = task.task_id.rsplit(":", 1)[-1]

            def is_directed_current(session):
                entry = session.directed_tasks.get(interaction_id)
                return (entry is not None and not entry.canceled and entry.result_message_seq is None
                        and directed.current(session, entry)
                        and session.status not in {SessionStatus.COMPLETED, SessionStatus.CANCELED})

            return AgentExecution._commit(service, request.session_id, "complete_directed",
                                          {"interaction_id": interaction_id, "output": output},
                                          is_directed_current, owner=owner)
        if job.kind == "review":
            findings = {"open": [], "closed": []}
            for finding in output["findings"]:
                role = finding["owner_role"]
                # 澄清后重开议题可能承接九角色旧稿。保持原问题 ID 和依据，仅转交新的整改负责人。
                if finding["status"] == "open" and role not in request.allowed_roles and request.allowed_roles:
                    fallback = {"research": "designer", "market": "product", "scribe": "product"}.get(role)
                    role = fallback if fallback in request.allowed_roles else request.allowed_roles[0]
                findings[finding["status"]].append({
                    "finding_id": finding["issue_id"], "issue_id": finding["issue_id"],
                    "source_seqs": finding["source_seqs"],
                    "severity": "blocking" if finding["severity"] == "blocking" else "major",
                    "target_item": finding["target_item"],
                    "summary": finding["description"] + (
                        f" 当前稿原文「{finding['current_quote']}」" if finding.get("current_quote") else ""),
                    "close_condition": finding["closure_condition"],
                    "responsible_role": ENGINE_ROLES.get(role, role),
                })
            payload = {"review_id": request.logical_task_id, "session_id": request.session_id,
                       "draft_id": output["draft_id"], "input_version": request.input_version,
                       "verdict": output["verdict"].lower(), "questions": output["questions"],
                       "source_seqs": output["source_seqs"],
                       "plain_summary": output.get("plain_summary"),
                       "module_reviews": output.get("module_reviews", {}),
                       "question_options": output.get("question_options", {}),
                       "findings": findings["open"], "verified_findings": findings["closed"]}
            action = "submit_review"
        elif job.kind == "initial_outline":
            result = InitialDraftOutput.model_validate(output)
            payload = {
                "summary": result.text, "plain_summary": result.plain_summary,
                "items": [{"topic_id": request.topic_id, "title": request.user_input.splitlines()[0][:80],
                           "question": result.discussion_focus or "需要补充哪些关键事实？"}],
                "initial_input_version": request.input_version,
                "resolved_initial_questions": [item.model_dump(mode="json") for item in result.resolved_questions],
            }
            if result.action in {"CREATE_OUTLINE", "UPDATE_OUTLINE"}:
                working, report = prepare_working_draft(request, result)
                if not report.can_publish:
                    raise ApiError("VALIDATION_FAILED", "初始草稿未通过结构校验", status=422)
                payload["defer_specialists"] = os.getenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT") == "0"
                if payload["defer_specialists"]:
                    payload["summary"] = f"已发布「{working.content.product_name}」工作草稿。"
                    payload["plain_summary"] = None
                else:
                    payload["summary"] = f"「{working.content.product_name}」开题：{payload['items'][0]['question']}"
                payload["items"][0]["required_roles"] = [ENGINE_ROLES.get(role, role) for role in result.target_roles]
                payload["items"][0]["draft_refs"] = list(agenda_refs(working.content, result.discussion_targets))
                payload["items"] = plan_working_topics(working.content, payload["items"][0],
                                                       enabled=request.adaptive_convergence,
                                                       allowed_roles=[ENGINE_ROLES.get(role, role) for role in request.allowed_roles])
                payload["working_draft"] = encode(replace(working.as_working_revision(),
                                                          parent_id=result.base_draft_id,
                                                          quality_gate_result=report.model_dump(mode="json")))
            else:
                plan = request.initial_task.policy.clarification_policy().plan(result.questions,
                                                                              asked_ids=request.initial_task.asked_ids)
                pause_reason = plan.pause_reason
                if not plan.ask_now:
                    reasons = "、".join(dict.fromkeys(item.reason for item in result.questions))
                    pause_reason = f"{pause_reason} {reasons}。请在讨论输入框补充相应业务信息。"
                payload.update(
                    missing_facts=[item.question for item in plan.ask_now],
                    question_options={item.question: list(item.suggested_options) for item in plan.ask_now},
                    initial_questions=[item.model_dump(mode="json") for item in result.questions],
                    asked_initial_ids=[item.question_id for item in plan.ask_now],
                    initial_pause_reason=pause_reason,
                )
            action = "submit_agenda"
        elif task is None:
            payload = {"summary": output["text"], "plain_summary": output.get("plain_summary"), "items": [{"topic_id": request.topic_id,
                       "title": request.user_input.splitlines()[0][:80],
                       "question": "首版应该解决哪些用户需求与关键约束？"}],
                       "missing_facts": output["questions"], "question_options": output.get("question_options", {})}
            if output["action"] == "DISCUSS":
                payload["items"][0]["required_roles"] = [
                    ENGINE_ROLES.get(role, role) for role in output["target_roles"]
                ]
            if output.get("initial_outline") is not None:
                payload.update(initial_outline=output["initial_outline"], outline_source_seqs=output["source_seqs"])
            elif output["action"] == "DISCUSS" and not request.agenda_only:
                notice = "本次未生成初始设计框架，已按当前议题继续讨论。"
                payload["summary"] += f"\n\n{notice}"
                if payload["plain_summary"]:
                    payload["plain_summary"] += f"\n\n{notice}"
            action = "submit_agenda"
        else:
            payload = {"task_id": task.task_id, "session_id": task.session_id, "role": job.role, "kind": job.kind,
                       "input_version": task.input_version, "snapshot_ref": task.snapshot_ref,
                       "round_no": task.round_no, "topic_id": task.topic_id, "text": output["text"],
                       "source_seqs": output["source_seqs"]}
            for key in ("basis", "verification", "agreements", "alternatives", "disagreements", "assumptions", "risks", "plain_summary"):
                if key in output:
                    payload[key] = output[key]
            if task.kind == TaskKind.INTEGRATION:
                payload["draft_decisions"] = output.get("draft_decisions", [])
            if task.kind in (TaskKind.STATEMENT, TaskKind.CHALLENGE, TaskKind.INTEGRATION):
                prefix = f"I-{task.round_no}-{task.task_id.rsplit(':', 1)[-1]}"
                payload["no_new_issues"] = output.get("no_new_issues", False)
                objections = list(output.get("objections") or [])
                if task.kind == TaskKind.STATEMENT:
                    payload["disposition"] = output.get("disposition", "suggestion")
                    if request.working_review and task.working_draft_id:
                        suggestions = [bind_suggestion(item, task.task_id, job.role, request.working_review, index)
                                       for index, item in enumerate(output.get("draft_suggestions", ()), 1)]
                        payload["draft_suggestions"] = [item.model_dump(mode="json") for item in suggestions]
                        payload["item_refs"] = list(dict.fromkeys(item.target_id for item in suggestions))
                        payload["source_seqs"] = list(dict.fromkeys([
                            *payload["source_seqs"], *(seq for item in suggestions for seq in item.source_seqs),
                        ]))
                elif task.kind == TaskKind.CHALLENGE and not objections and not payload["no_new_issues"]:
                    objections = [{
                        "description": output["text"], "owner_role": output["target_roles"][0],
                        "source_seqs": output["source_seqs"], "verification": output["verification"],
                        "divergence": output.get("divergence", "fact"), "user_question": output.get("user_question"),
                    }]
                if task.kind == TaskKind.CHALLENGE and request.working_review:
                    objections.extend(AgentExecution._draft_conflicts(request, objections))
                    if objections:
                        payload["no_new_issues"] = False
                payload["raised_issues"] = [
                    {"issue_id": f"{prefix}-{index}" if len(objections) > 1 or output.get("objections") else prefix,
                     "topic_id": task.topic_id, "raised_by": job.role, "severity": item.get("severity", "major"),
                     "kind": item["divergence"], "user_question": item.get("user_question"),
                     "user_decision_scope": item.get("user_decision_scope"),
                     "summary": item["description"], "source_seqs": item["source_seqs"],
                     "assignee": ENGINE_ROLES.get(item.get("owner_role"), item.get("owner_role")),
                     "closure_condition": item["verification"], "proposed_resolution": item.get("proposed_resolution"),
                     "reopen_if": item.get("reopen_if"), "draft_refs": item.get("draft_refs", [])}
                    for index, item in enumerate(objections, 1)
                ]
                payload["source_seqs"] = list(dict.fromkeys([
                    *payload["source_seqs"], *(seq for item in objections for seq in item["source_seqs"]),
                ]))
                if output.get("objections"):
                    payload["text"] += "\n\n" + "\n".join(
                        f"- {item['description']}（关闭条件：{item['verification']}）" for item in objections
                    )
            elif task.kind == TaskKind.RESPONSE:
                responses = output["responses"]
                payload["issue_ids"] = [response["issue_id"] for response in responses]
                payload["responses"] = responses
                payload["source_seqs"] = list(dict.fromkeys([
                    *payload["source_seqs"], *(seq for item in output["responses"] for seq in item["source_seqs"]),
                ]))
                payload["text"] += "\n" + "\n".join(
                    f"{response['issue_id']}：{response['treatment']}。验证方法：{response['verification']}"
                    for response in responses
                )
            elif task.kind == TaskKind.STANCE:
                positions = {"support": "赞同", "oppose": "反对", "conditional": "有条件赞同"}
                payload["stances"] = output["stances"]
                payload["source_seqs"] = list(dict.fromkeys([
                    *payload["source_seqs"], *(seq for item in output["stances"] for seq in item["source_seqs"]),
                ]))
                payload["item_refs"] = [stance["option_id"] for stance in output["stances"]]
                payload["text"] += "\n" + "\n".join(
                    f"{stance['option_id']} · {positions[stance['position']]}：{stance['reason']}"
                    for stance in output["stances"]
                )
            elif task.kind == TaskKind.SCORING:
                scorecard = output.get("scorecard") or {}
                payload["scorecard"] = {
                    "options": scorecard.get("options", []),
                    "rationale": scorecard.get("rationale", ""),
                }
                payload["item_refs"] = [
                    str(option.get("option_id", "")) for option in payload["scorecard"]["options"]
                ]
            elif task.kind == TaskKind.DRAFT:
                payload["draft_content"] = build_draft_content(output)
                payload["item_refs"] = list(output["source_map"])
                # 分歧记录随草稿版本落库，导出 DesignSpecContent 时不会带出。
                payload["agreements"] = output.get("agreements", [])
                payload["alternatives"] = output.get("alternatives", [])
                payload["disagreements"] = output.get("disagreements", [])
            action = "submit_output"

        def is_current(session):
            if session.input_version != request.input_version or session.snapshot_ref != job.snapshot_ref:
                return False
            if job.kind == "review":
                return (session.status == SessionStatus.REVIEWING and session.waiting_for == WaitingFor.REVIEW
                        and session.current_draft is not None and session.current_draft.draft_id == output["draft_id"])
            if task is None:
                return session.status == SessionStatus.CLARIFYING and session.waiting_for == WaitingFor.HOST_AGENDA
            return (session.tasks.get(task.task_id) == task
                    and (task.working_draft_id is None or
                         session.initial_draft is not None and session.initial_draft.draft_id == task.working_draft_id)
                    and (session.status == SessionStatus.DISCUSSING
                         or task.focus_seq is not None and session.status == SessionStatus.AWAITING_CONFIRMATION))

        return AgentExecution._commit(service, request.session_id, action, payload, is_current, owner=owner)

    @staticmethod
    def _draft_conflicts(request, objections):
        suggestions = request.working_review.suggestions
        covered = {ref for issue in request.issues if issue.kind != "routine" and not issue.treatment
                   for ref in issue.draft_refs}
        covered.update(ref for issue in objections if issue["divergence"] != "routine" for ref in issue.get("draft_refs", ()))
        result = []
        conflicts = business_conflicts(suggestions)
        for target in sorted(conflicts - covered):
            competing = [item for item in suggestions if item.target_id == target and item.operation in {"update", "delete", "retain"}]
            if request.scribe_contract and all(
                item.operation == "update" and item.severity == "advisory" and not item.requires_user_confirmation
                for item in competing
            ):
                # Disagreeing optional rewrites can be deferred without changing the draft.
                # The role's actual objections still carry independently identified business conflicts.
                continue
            refs = sorted({seq for item in competing
                           for seq in (*item.source_seqs, request.working_review.suggestion_message_seqs[item.suggestion_id])})
            changes = "；".join(dict.fromkeys(item.proposed_change for item in competing))
            result.append({
                "description": f"{target} 存在相互冲突的修改建议：{changes}",
                "owner_role": next((ROLE_ALIASES.get(item.agent_role, item.agent_role) for item in competing
                                    if ROLE_ALIASES.get(item.agent_role, item.agent_role) in request.allowed_roles),
                                   request.allowed_roles[0]),
                "severity": "major", "divergence": "tradeoff",
                "verification": "在评分卡中比较各修改方案，并说明其对用户价值、成本与风险的影响。",
                "source_seqs": refs, "user_question": None, "draft_refs": [target],
            })
            if request.scribe_contract:
                result[-1].update(divergence="value", user_decision_scope="business_policy",
                                  user_question=f"关于 {target}，请选择可同时执行的业务规则或说明限制：{changes[:145]}",
                                  verification="按用户选择核对约束和验收，不以评分覆盖业务冲突。")
        return result

    @staticmethod
    def _commit(service, session_id, action, payload, is_current, *, owner, allow_rejection=False) -> bool:
        for _ in range(3):
            session, meta = service._load(session_id)
            if not is_current(session):
                return False
            try:
                _, result = service.act(session_id, action=action, payload=payload,
                                        expected_state_version=meta["state_version"], idempotency_key=None,
                                        request_hash="", scope="", lease_owner=owner)
                if not result["decision"]["ok"]:
                    if allow_rejection:
                        return False
                    raise ApiError(result["decision"]["code"], result["decision"]["message"], status=409)
                return True
            except VersionConflict:
                continue
            except ApiError as exc:
                if exc.code != "REVISION_CONFLICT":
                    if allow_rejection:
                        return False
                    raise
        raise ApiError("REVISION_CONFLICT", "讨论状态已更新", status=409)

    def _start(self, service, job: Job, owner: str) -> tuple[int, str | None]:
        previous = service.repo.latest_attempt(job.request.session_id, job.request.logical_task_id)
        number = previous["attempt_no"] + 1 if previous else 1
        diagnostic = None
        if (previous and previous["input_version"] == job.request.input_version
                and previous["snapshot_ref"] == job.snapshot_ref):
            error = previous["error"] or {}
            if error.get("code") == "invalid_output":
                diagnostic = error.get("diagnostic")
            elif error.get("code") == "VALIDATION_FAILED" and job.kind == "review":
                # 旧版本把评审提交校验拒绝记为 VALIDATION_FAILED 且未保留原因，按可重试的输出错误处理。
                diagnostic = ("评审提交校验未通过：未修改条目的误报复核须逐字引用原验收条文并说明具体反例，"
                              "请重新核对全部复核项后返回完整评审结果")
            elif error.get("code") == "output_truncated" and (
                job.request.kind in {"initial_outline", "draft"}
                or (job.request.kind == "review" and job.request.scribe_contract)
            ):
                diagnostic = "output_truncated"
            elif error.get("code") in CONTEXT_ERRORS and job.request.kind == "integration":
                diagnostic = error["code"]
        self._record(service, job, owner, number)
        return number, diagnostic

    @staticmethod
    def _record(service, job: Job, owner: str, number: int) -> None:
        service.repo.record_attempt(session_id=job.request.session_id, logical_task_id=job.request.logical_task_id,
                                    attempt_no=number, role=job.role,
                                    task_kind=job.request.directed.kind if job.request.directed else job.kind,
                                    snapshot_ref=job.snapshot_ref, input_version=job.request.input_version, status="RUNNING", lease_owner=owner)

    @staticmethod
    def _record_missing_evidence(service, problem, owner):
        previous = service.repo.latest_attempt(problem.session_id, problem.task_id)
        attempt = previous["attempt_no"] + 1 if previous else 1
        service.repo.record_attempt(session_id=problem.session_id, logical_task_id=problem.task_id,
                                    attempt_no=attempt, role=problem.role, task_kind=problem.kind,
                                    snapshot_ref=problem.snapshot_ref, input_version=problem.input_version,
                                    status="RUNNING", lease_owner=owner)
        service.repo.finish_attempt(session_id=problem.session_id, logical_task_id=problem.task_id,
                                    attempt_no=attempt, status="FAILED", lease_owner=owner,
                                    error={"code": "context_evidence_missing", "diagnostic": str(problem)})

    def _call_metrics(self, result, attempt) -> dict:
        real = result.mode == "real"
        return {
            "mode": result.mode,
            "model": result.model,
            "price_version": self.price_book.version if real else None,
            "estimated_cost_usd": self.price_book.estimate(result.model, attempt.usage) if real else None,
            "prompt": attempt.prompt_metrics,
        }

    @staticmethod
    def _finish(service, job: Job, owner: str, number: int, status: str, **fields) -> None:
        service.repo.finish_attempt(session_id=job.request.session_id, logical_task_id=job.request.logical_task_id,
                                    attempt_no=number, status=status, lease_owner=owner, **fields)
