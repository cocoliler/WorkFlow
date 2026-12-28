"""讨论编排引擎。

本层负责：
- 会话状态机与阶段迁移校验；
- 议题调度：首个议题激活、逐议题推进、议题切换；
- 首轮并行派发、质疑、点名回应、主持人整合；
- 人工澄清（暂停等用户补充）与定向修订（评审退回只调度相关角色）；
- 输入版本与快照一致性校验。

不在本层：角色正文生成与模型调用、HTTP 与持久化、界面渲染、规格契约校验与导出。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from typing import Mapping

from .models import distinct_questions
from .continuity import completed_evidence, reusable_topics
from .enums import (
    NAMABLE_ROLES,
    DivergenceKind,
    HostAction,
    IssueStatus,
    MessageKind,
    Phase,
    ReasonCode,
    Role,
    RoundKind,
    ScoreDimension,
    SessionStatus,
    Severity,
    TaskKind,
    Verdict,
    WaitingFor,
)
from .models import (
    ClarificationAnswer,
    DiscussionSession,
    Decision,
    DraftRevision,
    HostProposal,
    Issue,
    IssueResponse,
    Message,
    Rejection,
    ReviewResult,
    Scorecard,
    SpeakerOutput,
    SpeakerTask,
)
from .review_validation import answered_blockers, finding_key, review_problem
from .scoring import normalize_weights, rank_options
from .scoring import validate as scorecard_problem
from .state_machine import assert_transition, can_pause, can_resume, is_terminal
from .validation import (
    has_new_user_evidence,
    issue_fingerprint,
    blocking_issue_ids,
    candidate_uses_replaced_answer,
    citation_problem,
    competing_write_targets,
    draft_blockers, signing_problems, review_hash_valid,
    known_seqs,
    missing_statements,
    normalize_issue_text,
    replaced_answer_seqs,
    validate_agenda,
    validate_assignments,
)

_FIRST_PHASE: dict[RoundKind, Phase] = {
    RoundKind.FIRST: Phase.STATEMENTS,
    RoundKind.DIRECTED: Phase.RESPONSES,
    RoundKind.REVISION: Phase.RESPONSES,
}


@dataclass(frozen=True)
class _Dispatch:
    tasks: tuple[SpeakerTask, ...] = ()
    code: ReasonCode = ReasonCode.OK


class DiscussionEngine:
    """纯内存编排器。所有方法只改传入的会话对象，不做 IO。"""

    # ------------------------------------------------------------ 会话与用户
    def create_session(
        self, *, session_id: str, project_id: str, idea: str
    ) -> DiscussionSession:
        session = DiscussionSession(
            session_id=session_id, project_id=project_id
        )
        self._append(session, Role.USER, MessageKind.USER_INPUT, idea)
        return session

    def note_user_input(
        self,
        session: DiscussionSession,
        text: str,
        *,
        reply_to_seq: int | None = None,
        substantive: bool = True,
        clarification_answers: tuple[ClarificationAnswer, ...] = (),
        replaces_answer_seq: int | None = None,
        interaction_id: str | None = None,
        change_scope: str | None = None,
    ) -> Decision:
        """记录用户输入。实质补充升级输入版本并作废在途结果。"""

        if is_terminal(session.status):
            return self._reject(session, ReasonCode.SESSION_TERMINATED, "会话已结束")
        if session.status == SessionStatus.PAUSED:
            return self._reject(
                session, ReasonCode.INVALID_STATUS, "会话已暂停，请先恢复或取消"
            )
        if not text.strip():
            return self._reject(session, ReasonCode.EMPTY_OUTPUT, "用户输入不能为空")
        if reply_to_seq is not None:
            problem = citation_problem(session, (), reply_to_seq)
            if problem:
                return self._reject(session, problem[0], problem[1])

        if clarification_answers or replaces_answer_seq is not None:
            prompt = next((item for item in session.messages if item.seq == reply_to_seq), None)
            if not substantive or prompt is None or prompt.kind != MessageKind.CLARIFICATION:
                return self._reject(session, ReasonCode.ILLEGAL_REPLY_TARGET, "回答需关联原澄清问题")
            if replaces_answer_seq is not None:
                previous = next((item for item in reversed(session.messages)
                                 if item.kind == MessageKind.USER_INPUT and item.substantive
                                 and item.reply_to_seq == prompt.seq), None)
                if previous is None or previous.seq != replaces_answer_seq:
                    return self._reject(session, ReasonCode.ILLEGAL_REPLY_TARGET, "请打开该问题的最新回答重新填写")

        self._append(
            session,
            Role.USER,
            MessageKind.USER_INPUT,
            text,
            reply_to_seq=reply_to_seq,
            clarification_answers=clarification_answers,
            replaces_answer_seq=replaces_answer_seq,
            substantive=substantive,
            interaction_type="requirement_change" if interaction_id else None,
            interaction_id=interaction_id,
            change_scope=change_scope,
        )
        if not substantive:
            return self._result(
                session,
                ReasonCode.OK,
                detail={"input_version": session.input_version, "substantive": False},
            )

        session.topic_evidence = completed_evidence(session, session.messages[-1])
        superseded = sorted(session.tasks)
        for task in session.tasks.values():
            session.stale_tasks[task.task_id] = task
        session.tasks.clear()
        session.awaiting_draft_direction = False
        session.input_version += 1
        session.snapshot_ref = f"snap-v{session.input_version}"
        session.covered_statements.clear()
        session.challenged_topics.clear()
        session.closed_topics.clear()
        session.response_dispatches.clear()
        session.round_results.clear()
        session.directed_rounds = 0
        session.revision_rounds = 0
        session.named_responses.clear()
        session.round_challenged = False
        session.round_kind = None
        session.phase = None
        if session.initial_draft is not None:
            session.previous_outlines.append(session.initial_draft)
            session.initial_draft = None
        for draft in session.drafts:
            draft.current = False

        if session.status != SessionStatus.CLARIFYING:
            self._transition(session, SessionStatus.CLARIFYING)
        session.waiting_for = WaitingFor.HOST_AGENDA
        self._append(
            session,
            Role.HOST,
            MessageKind.SYSTEM,
            f"已记录输入版本 v{session.input_version}，等待主持人重建议题快照",
        )
        return self._result(
            session,
            ReasonCode.OK,
            message="需求已更新。在途任务已失效，主持人将按新需求重建讨论快照。" if interaction_id else "",
            detail={
                "input_version": session.input_version,
                "substantive": True,
                "superseded_tasks": superseded,
            },
        )

    def restart_from_confirmed_change(self, session: DiscussionSession, description: str, change_id: str) -> Decision:
        if session.status == SessionStatus.COMPLETED:
            self._transition(session, SessionStatus.DISCUSSING)
        return self.note_user_input(session, description, substantive=True,
                                    interaction_id=change_id, change_scope="global")

    # ------------------------------------------------------------ 议题调度
    def submit_agenda(self, session: DiscussionSession, agenda, *, defer_specialists: bool = False) -> Decision:
        """主持人提交「动作、议题、目标角色、问题、理由」的调度建议。"""

        if session.status != SessionStatus.CLARIFYING:
            return self._reject(
                session, ReasonCode.INVALID_STATUS, "只有在澄清阶段可以提交或重建议题"
            )
        problems = validate_agenda(agenda)
        if problems:
            return self._reject(session, ReasonCode.INVALID_AGENDA, "；".join(problems))
        if agenda.initial_outline is not None:
            problem = citation_problem(session, agenda.outline_source_seqs, None)
            if problem:
                return self._reject(session, problem[0], problem[1])
        working = agenda.working_draft
        if working:
            if (session.waiting_for != WaitingFor.HOST_AGENDA or working.current or working.version != 0
                    or working.working_schema_version != 2 or working.input_version != session.input_version
                    or working.content.get("session_id") != session.session_id
                    or working.content.get("snapshot_ref") != session.snapshot_ref
                    or not (working.quality_gate_result or {}).get("can_publish")
                    or agenda.missing_facts or agenda.initial_pause_reason or agenda.initial_outline):
                return self._reject(session, ReasonCode.INVALID_AGENDA, "初始草稿与当前任务快照或发布门禁不匹配")
            problem = citation_problem(session, working.source_seqs, None)
            if problem:
                return self._reject(session, problem[0], problem[1])
            if working.parent_id is not None and (
                not session.previous_outlines or session.previous_outlines[-1].draft_id != working.parent_id
            ):
                return self._reject(session, ReasonCode.INVALID_AGENDA, "增量草稿未基于当前会话的上一版工作草稿")

        # The artifact has a single copy in the session snapshot.
        session.topic_evidence = reusable_topics(session, agenda)
        agenda = replace(agenda, missing_facts=distinct_questions(agenda.missing_facts))
        session.agenda = replace(agenda, working_draft=None) if working else agenda
        for tid in session.topic_evidence:
            session.closed_topics.add(tid)
            session.challenged_topics.add(tid)
            session.covered_statements[tid] = set(agenda.item(tid).required_roles)
        lead = next((item for item in agenda.items if item.topic_id not in session.closed_topics), agenda.items[0])
        agenda_message = self._append(
            session, Role.HOST, MessageKind.AGENDA, agenda.summary, topic_id=lead.topic_id,
            plain_summary=agenda.plain_summary,
        )
        if agenda.missing_facts or agenda.initial_pause_reason:
            questions = "；".join(agenda.missing_facts)
            session.initial_question_ids = tuple(dict.fromkeys((*session.initial_question_ids, *agenda.asked_initial_ids)))
            self._append(
                session,
                Role.HOST,
                MessageKind.CLARIFICATION,
                f"需要用户补充关键事实：{questions}" if questions else agenda.initial_pause_reason,
                topic_id=lead.topic_id,
                clarification_questions=agenda.missing_facts,
            )
            session.waiting_for = WaitingFor.USER_INPUT
            return self._result(
                session,
                ReasonCode.AWAITING_USER_INPUT,
                detail={"missing_facts": list(agenda.missing_facts)},
            )

        if working:
            session.initial_draft = replace(working, publication_seq=agenda_message.seq)
            session.initial_question_ids = ()
        elif agenda.initial_outline is not None:
            session.initial_draft = DraftRevision(
                draft_id=f"{session.session_id}-outline-v{session.input_version}",
                version=0,
                input_version=session.input_version,
                content=asdict(agenda.initial_outline),
                source_seqs=tuple(dict.fromkeys((*agenda.outline_source_seqs, agenda_message.seq))),
                current=False,
                working_schema_version=1,
            )
        self._transition(session, SessionStatus.DISCUSSING)
        self._activate_topic(session, lead)
        if working and defer_specialists:
            session.awaiting_draft_direction = True
            session.waiting_for = WaitingFor.HOST_DECISION
            return self._result(session, ReasonCode.OK)
        return self._begin_round(session, RoundKind.FIRST)

    def start_draft_discussion(self, session: DiscussionSession) -> Decision:
        if (not session.awaiting_draft_direction or session.status != SessionStatus.DISCUSSING
                or session.tasks or session.current_item() is None):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前不能开始完善工作草稿")
        session.awaiting_draft_direction = False
        return self._begin_round(session, RoundKind.FIRST)

    def move_to_next_topic(self, session: DiscussionSession) -> Decision:
        """当前议题收敛后由主持人推进到下一个议题。"""

        if session.status != SessionStatus.DISCUSSING:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能切换议题")
        if session.waiting_for != WaitingFor.HOST_DECISION:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前不在等待主持人调度")
        if session.tasks:
            return self._reject(session, ReasonCode.PENDING_TASKS, "仍有角色任务未提交")
        item = session.current_item()
        if item is None:
            return self._reject(session, ReasonCode.INVALID_TOPIC, "当前没有活动议题")
        if missing_statements(session).get(item.topic_id):
            return self._reject(
                session, ReasonCode.MISSING_REQUIRED_SPEAKERS, "当前议题的必需发言未齐备"
            )
        if item.topic_id not in session.challenged_topics:
            return self._reject(session, ReasonCode.CHALLENGE_MISSING, "当前议题缺少质疑")
        tradeoffs = self._open_tradeoffs(session)
        if tradeoffs:
            return self._dispatch_scoring(session, tradeoffs)
        open_issues = session.open_issues(item.topic_id)
        if open_issues and not (session.adaptive_convergence and all(issue.needs_user for issue in open_issues)):
            return self._reject(
                session, ReasonCode.OPEN_BLOCKING_ISSUES, "当前议题仍有未关闭问题"
            )
        items = session.agenda.items if session.agenda else ()
        index = next(i for i, candidate in enumerate(items) if candidate.topic_id == item.topic_id)
        if session.adaptive_convergence:
            completed = set(session.closed_topics)
            if not open_issues:
                completed.add(item.topic_id)
            # 已确认只能等用户的议题没有可并行推进的工作。当前议题收敛后仍可返回这些议题发澄清卡。
            waiting = {
                topic.topic_id for topic in items
                if (pending := session.open_issues(topic.topic_id)) and all(issue.needs_user for issue in pending)
            } if open_issues else set()
            unavailable = completed | waiting
            remaining = (*items[index + 1:], *items[:index])
            next_item = next((candidate for candidate in remaining if candidate.topic_id not in unavailable and (
                candidate.depends_on is not None and set(candidate.depends_on) <= completed
                or candidate.depends_on is None and not open_issues)), None)
        else:
            next_item = items[index + 1] if index + 1 < len(items) else None
        if next_item is None:
            code = ReasonCode.OPEN_BLOCKING_ISSUES if open_issues else ReasonCode.LAST_TOPIC
            return self._reject(session, code, "当前议题需要补充，且没有可独立处理的议题" if open_issues
                                else "没有可继续的议题")
        if not open_issues:
            session.closed_topics.add(item.topic_id)
        self._activate_topic(session, next_item)
        self._append(
            session,
            Role.HOST,
            MessageKind.DECISION,
            (f"保留议题 {item.topic_id} 的待确认问题，转入独立议题 {next_item.topic_id}" if open_issues
             else f"议题 {item.topic_id} 已收敛，转入 {next_item.topic_id}"),
            topic_id=next_item.topic_id,
        )
        if (session.adaptive_convergence and next_item.topic_id in session.challenged_topics
                and not missing_statements(session).get(next_item.topic_id)
                and session.open_issues(next_item.topic_id)):
            session.round_challenged = True
            return self._await_host(session)
        return self._begin_round(session, RoundKind.FIRST)

    # ------------------------------------------------------------ 主持人调度
    def propose(self, session: DiscussionSession, proposal: HostProposal) -> Decision:
        """执行主持人调度卡。动作非法或越界时整卡拒绝。"""

        if proposal.topic_id and session.topic_id and proposal.topic_id != session.topic_id:
            return self._reject(
                session, ReasonCode.INVALID_TOPIC, "调度卡指向的议题不是当前议题"
            )
        if proposal.action == HostAction.ASK_USER:
            return self.ask_user(session, proposal.questions, proposal.issue_ids)
        if proposal.action == HostAction.NAME_RESPONSES:
            return self.name_responses(
                session, dict(proposal.assignments or {}), proposal.reason
            )
        if proposal.action == HostAction.START_DIRECTED_ROUND:
            return self.start_directed_round(
                session, dict(proposal.assignments or {}), proposal.reason
            )
        if proposal.action == HostAction.SUBMIT_DRAFT:
            return self.submit_candidate_draft(session)
        if proposal.action == HostAction.NEXT_TOPIC:
            return self.move_to_next_topic(session)
        if proposal.action == HostAction.DECIDE_ROUTINE:
            return self.decide_routine(session, proposal.issue_ids)
        if proposal.action == HostAction.DEFER_ISSUES:
            return self.defer_issues(session, proposal.issue_ids, proposal.reason)
        return self._reject(session, ReasonCode.INVALID_ASSIGNMENT, "未知的调度动作")

    def decide_routine(self, session: DiscussionSession, issue_ids: tuple[str, ...]) -> Decision:
        """在当前议题内采用有证据和重开条件的可逆默认方案。"""
        if (session.status != SessionStatus.DISCUSSING or session.waiting_for != WaitingFor.HOST_DECISION or session.topic_id is None
                or session.tasks):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能拍板")
        if not issue_ids or len(set(issue_ids)) != len(issue_ids):
            return self._reject(session, ReasonCode.INVALID_ISSUE, "拍板需要唯一的议题问题")
        open_issues = {issue.issue_id: issue for issue in session.open_issues(session.topic_id)}
        issues = [open_issues.get(issue_id) for issue_id in issue_ids]
        if any(issue is None or issue.kind != DivergenceKind.ROUTINE or issue.severity == Severity.BLOCKING
               or issue.needs_user or not issue.source_seqs or not (issue.proposed_resolution or "").strip()
               or not (issue.reopen_if or "").strip() for issue in issues):
            return self._reject(session, ReasonCode.INVALID_ISSUE, "只有当前议题的非阻断可逆问题可由主持人拍板")
        for issue in issues:
            assert issue is not None
            summary = f"本版暂按「{issue.proposed_resolution}」推进。"
            message = self._append(session, Role.HOST, MessageKind.DECISION,
                                   f"{summary}\n依据：{issue.summary}\n重开条件：{issue.reopen_if}",
                                   plain_summary=summary, issue_ids=(issue.issue_id,), source_seqs=issue.source_seqs)
            issue.status = IssueStatus.CLOSED
            issue.closed_by_seq = message.seq
            issue.assignee = Role.HOST
        if (session.phase in (Phase.CHALLENGE, Phase.RESPONSES) and session.round_challenged
                and not session.open_issues(session.topic_id)):
            return replace(self._enter_phase(session, Phase.INTEGRATION), seq=session.last_seq)
        return self._result(session, ReasonCode.OK, seq=session.last_seq)

    def defer_issues(self, session: DiscussionSession, issue_ids: tuple[str, ...], reason: str) -> Decision:
        if session.status != SessionStatus.DISCUSSING or session.waiting_for != WaitingFor.HOST_DECISION or session.tasks:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能暂缓问题")
        open_issues = {issue.issue_id: issue for issue in session.open_issues(session.topic_id)}
        if (not issue_ids or not reason.strip() or len(set(issue_ids)) != len(issue_ids)
                or any(identifier not in open_issues or open_issues[identifier].kind != DivergenceKind.FACT
                       or open_issues[identifier].severity == Severity.BLOCKING or open_issues[identifier].needs_user
                       for identifier in issue_ids)):
            return self._reject(session, ReasonCode.INVALID_ISSUE, "只可暂缓当前议题中非阻断的事实问题")
        message = self._append(session, Role.HOST, MessageKind.DECISION, reason, issue_ids=issue_ids,
                               source_seqs=tuple(dict.fromkeys(seq for identifier in issue_ids
                                                             for seq in open_issues[identifier].source_seqs)))
        for identifier in issue_ids:
            open_issues[identifier].status = IssueStatus.DEFERRED
            open_issues[identifier].closed_by_seq = message.seq
        if session.phase in (Phase.CHALLENGE, Phase.RESPONSES) and session.round_challenged and not session.open_issues(session.topic_id):
            return self._enter_phase(session, Phase.INTEGRATION)
        return self._result(session, ReasonCode.OK, seq=message.seq)

    def ask_user(
        self,
        session: DiscussionSession,
        questions: tuple[str, ...],
        issue_ids: tuple[str, ...] = (),
    ) -> Decision:
        """关键事实缺失或需要用户取舍时暂停讨论并发澄清卡。"""

        if session.status != SessionStatus.DISCUSSING:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能发起澄清")
        if session.tasks:
            return self._reject(session, ReasonCode.PENDING_TASKS, "仍有角色任务未提交")
        if not questions or not all(question.strip() for question in questions):
            return self._reject(session, ReasonCode.REASON_REQUIRED, "澄清问题不能为空")
        for issue_id in issue_ids:
            issue = session.issues.get(issue_id)
            if issue is None:
                return self._reject(session, ReasonCode.UNKNOWN_ISSUE, f"问题 {issue_id} 不存在")
            if issue.status != IssueStatus.OPEN and issue_id not in blocking_issue_ids(session):
                return self._reject(
                    session, ReasonCode.ISSUE_ALREADY_CLOSED, f"问题 {issue_id} 已处理"
                )

        questions = distinct_questions(questions)
        for issue_id in issue_ids:
            session.issues[issue_id].needs_user = True
        self._transition(session, SessionStatus.CLARIFYING)
        self._append(
            session,
            Role.HOST,
            MessageKind.CLARIFICATION,
            "；".join(questions),
            issue_ids=issue_ids,
            source_seqs=tuple(dict.fromkeys(
                seq for issue_id in issue_ids for seq in session.issues[issue_id].source_seqs
            )),
            clarification_questions=questions,
        )
        session.waiting_for = WaitingFor.USER_INPUT
        return self._result(
            session,
            ReasonCode.AWAITING_USER_INPUT,
            detail={"questions": list(questions), "issue_ids": list(issue_ids)},
        )

    def name_responses(
        self,
        session: DiscussionSession,
        assignments: Mapping[Role, tuple[str, ...]],
        reason: str = "",
    ) -> Decision:
        """质疑后点名相关角色定向回应，范围限于议题涉及角色。"""

        if session.status != SessionStatus.DISCUSSING:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能点名回应")
        if session.waiting_for != WaitingFor.HOST_DECISION:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前不在等待主持人调度")
        if session.tasks:
            return self._reject(session, ReasonCode.PENDING_TASKS, "仍有角色任务未提交")
        problem = validate_assignments(session, assignments)
        if problem:
            return self._reject(session, problem[0], problem[1])
        if session.adaptive_convergence:
            evidence = self._response_evidence(session, assignments)
            fingerprint = hashlib.sha256(repr((session.input_version, session.topic_id, evidence)).encode()).hexdigest()
            if fingerprint in session.response_dispatches:
                issue_ids = tuple(dict.fromkeys(key for keys in assignments.values() for key in keys))
                questions = tuple(dict.fromkeys(
                    f"「{session.issues[key].summary[:120]}」需要补充哪项新事实或验收依据？" for key in issue_ids
                ))
                return self.ask_user(session, questions, issue_ids)
            session.response_dispatches.add(fingerprint)

        for role, issue_ids in assignments.items():
            for issue_id in issue_ids:
                session.issues[issue_id].assignee = role
        session.named_responses = {role: tuple(ids) for role, ids in assignments.items()}
        self._append(
            session,
            Role.HOST,
            MessageKind.DECISION,
            reason or "点名回应：" + "，".join(role.value for role in assignments),
            issue_ids=tuple(iid for ids in assignments.values() for iid in ids),
        )
        return self._enter_phase(session, Phase.RESPONSES)

    @staticmethod
    def _response_evidence(session, assignments):
        messages = {message.seq: message for message in session.messages if message.substantive}
        replaced = {message.replaces_answer_seq for message in session.messages}
        working = session.initial_draft
        content = working.content.get("content", {}) if working and working.working_schema_version == 2 else {}
        checks = {
            entry["id"]: tuple(sorted({normalize_issue_text(value) for value in entry["acceptance_criteria"]}))
            for section in content.values() if isinstance(section, (list, tuple))
            for entry in section if isinstance(entry, Mapping) and "id" in entry and entry.get("acceptance_criteria")
        }
        evidence = set()
        for key in {key for keys in assignments.values() for key in keys}:
            issue = session.issues[key]
            topic, kind, summary, verification, targets = issue_fingerprint(issue)
            # 锚定同一设计对象与验收条件。引用链中的 Agent 转述沿用原始用户依据。
            identity = (topic, kind.value, "" if targets and verification else summary, verification, targets)
            sources, reviewed, seen, pending = set(), set(), set(), list(issue.source_seqs)
            while pending:
                seq = pending.pop()
                message = messages.get(seq)
                if seq in seen or seq in replaced or not message:
                    continue
                seen.add(seq)
                if message.role == Role.USER:
                    sources.add(seq)
                else:
                    if message.role == Role.REVIEWER and message.kind == MessageKind.REVIEW:
                        reviewed.update(message.item_refs)
                    pending.extend(message.source_seqs)
            findings = {
                (finding.target_item, finding.severity.value, normalize_issue_text(finding.close_condition))
                for review in session.reviews if review.input_version == session.input_version
                for finding in (*review.findings, *review.verified_findings)
                if finding.target_item in reviewed and (not targets or finding.target_item in targets)
            }
            current_checks = tuple((target, checks[target]) for target in targets if target in checks)
            evidence.add((identity, tuple(sorted(sources)), current_checks, tuple(sorted(findings))))
        return tuple(sorted(evidence))

    def start_directed_round(
        self,
        session: DiscussionSession,
        assignments: Mapping[Role, tuple[str, ...]],
        reason: str = "",
    ) -> Decision:
        """开一轮定向补充。"""

        if session.status != SessionStatus.DISCUSSING:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能开定向补充轮")
        if session.waiting_for != WaitingFor.HOST_DECISION:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前不在等待主持人调度")
        if session.tasks:
            return self._reject(session, ReasonCode.PENDING_TASKS, "仍有角色任务未提交")
        if session.max_directed_rounds is not None and session.directed_rounds >= session.max_directed_rounds:
            return self._reject(
                session,
                ReasonCode.ROUND_LIMIT,
                f"定向补充轮已达上限 {session.max_directed_rounds} 轮，请提交候选稿或请用户补充",
                detail={
                    "directed_rounds": session.directed_rounds,
                    "max_directed_rounds": session.max_directed_rounds,
                },
            )
        problem = validate_assignments(session, assignments)
        if problem:
            return self._reject(session, problem[0], problem[1])

        for role, issue_ids in assignments.items():
            for issue_id in issue_ids:
                session.issues[issue_id].assignee = role
        decision = self._begin_round(
            session,
            RoundKind.DIRECTED,
            assignments={role: tuple(ids) for role, ids in assignments.items()},
        )
        seq = self._append(
            session,
            Role.HOST,
            MessageKind.DECISION,
            reason or "开定向补充轮：" + "，".join(role.value for role in assignments),
        ).seq
        return replace(decision, seq=seq)

    def submit_candidate_draft(self, session: DiscussionSession) -> Decision:
        """主持人判定收敛，派发记录员写候选稿。"""

        if session.status != SessionStatus.DISCUSSING:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能提交候选稿")
        if session.waiting_for != WaitingFor.HOST_DECISION:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前不在等待主持人调度")
        if session.tasks:
            return self._reject(session, ReasonCode.PENDING_TASKS, "仍有角色任务未提交")
        blockers = draft_blockers(session)
        if blockers:
            return self._reject(
                session,
                ReasonCode.DRAFT_NOT_READY,
                "；".join(code.value for code in blockers),
                detail={
                    "blockers": [code.value for code in blockers],
                    "missing_statements": {
                        topic: [role.value for role in roles]
                        for topic, roles in missing_statements(session).items()
                    },
                    "blocking_issues": list(blocking_issue_ids(session)),
                },
            )
        # 权衡分歧不能靠点名争论收敛：先按维度打分，再由主持人采纳得分最高的方案。
        tradeoffs = self._open_tradeoffs(session)
        if tradeoffs:
            return self._dispatch_scoring(session, tradeoffs)
        self._append(session, Role.HOST, MessageKind.DECISION, "提交候选稿送审")
        return self._enter_phase(session, Phase.DRAFTING)

    @staticmethod
    def patch_publication_problem(session: DiscussionSession, *, replacing_review: bool = False) -> str | None:
        if session.tasks:
            return "当前仍有讨论任务。请先完成或恢复任务，再继续变更。"
        if session.status == SessionStatus.REVIEWING:
            return None if replacing_review else "当前规格正在评审。请先完成评审，若评审失败请重试评审，再继续变更。"
        if session.status not in {SessionStatus.DISCUSSING, SessionStatus.AWAITING_CONFIRMATION, SessionStatus.COMPLETED}:
            return "当前讨论阶段不能发布补丁版本，请先处理会话中的待办事项。"
        return None

    def publish_validated_patch(self, session: DiscussionSession, draft: DraftRevision, *, working: bool,
                                description: str, decision_id: str | None = None) -> Decision:
        """Application service supplies a validated, server-versioned artifact."""
        replacing_review = (not working and session.status == SessionStatus.REVIEWING
                            and (draft.patch_metadata or {}).get("consolidation"))
        if problem := self.patch_publication_problem(session, replacing_review=bool(replacing_review)):
            return self._reject(session, ReasonCode.INVALID_STATUS, problem)
        approval = self._append(session, Role.USER, MessageKind.DECISION, f"确认应用规格补丁：{description}",
                                item_refs=(draft.draft_id, decision_id) if decision_id else (draft.draft_id,),
                                source_seqs=tuple(seq for seq in draft.source_seqs if seq <= session.last_seq))
        draft.patch_metadata = {**draft.patch_metadata, "user_approval_seq": approval.seq}
        for prior in session.drafts:
            prior.current = False
        if working:
            session.previous_outlines.append(session.initial_draft)
            session.initial_draft = draft
            if session.status != SessionStatus.DISCUSSING:
                self._transition(session, SessionStatus.DISCUSSING)
            session.waiting_for = WaitingFor.HOST_DECISION
        else:
            session.drafts.append(draft)
            if not replacing_review:
                self._transition(session, SessionStatus.REVIEWING)
            session.waiting_for = WaitingFor.REVIEW
        session.phase = None
        message = self._append(session, Role.HOST, MessageKind.AGENDA if working else MessageKind.DRAFT,
                               "工作草稿补丁已发布" if working else f"候选稿 v{draft.version} 已由补丁生成并冻结送审",
                               source_seqs=(*draft.source_seqs, approval.seq), item_refs=(draft.draft_id,))
        draft.publication_seq = message.seq
        return self._result(session, ReasonCode.OK, seq=message.seq, detail={"draft_id": draft.draft_id})

    # ------------------------------------------------------------ 角色结果
    def request_analysis(self, session: DiscussionSession, role: Role, focus: str,
                         reply_to_seq: int | None = None, *, topic_id: str | None = None,
                         draft_id: str | None = None, interaction_id: str | None = None,
                         question: bool = False) -> Decision:
        available = session.status == SessionStatus.AWAITING_CONFIRMATION or (
            session.status == SessionStatus.DISCUSSING and session.waiting_for == WaitingFor.HOST_DECISION)
        active_question_window = question and session.status == SessionStatus.DISCUSSING and (
            session.waiting_for == WaitingFor.ROLE_RESULTS and
            session.phase in {Phase.STATEMENTS, Phase.CHALLENGE, Phase.RESPONSES})
        if not (available or active_question_window) or (
            any(task.focus_seq is not None for task in session.tasks.values()) if question else bool(session.tasks)
        ):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段暂不能提交提问或分析，请等待正在处理的任务完成")
        item = session.current_item()
        if item is None or session.phase is None or session.round_kind is None:
            return self._reject(session, ReasonCode.INVALID_TOPIC, "当前没有可分析的议题")
        problem = citation_problem(session, (), reply_to_seq)
        if problem:
            return self._reject(session, problem[0], problem[1])
        reference = next((entry for entry in session.messages if entry.seq == reply_to_seq), None)
        requested_topic = topic_id or (reference.topic_id if reference else None)
        if requested_topic:
            selected = next((candidate for candidate in session.agenda.items if candidate.topic_id == requested_topic), None)
            if topic_id and (selected is None or (reference and reference.topic_id not in (None, topic_id))):
                return self._reject(session, ReasonCode.INVALID_TOPIC, "指定议题无效或与引用消息不一致")
            item = selected or item
        if question:
            role = reference.role if reference and reference.role in NAMABLE_ROLES else Role.PRODUCT
        if role not in NAMABLE_ROLES or not focus.strip():
            return self._reject(session, ReasonCode.CONTRACT_MISMATCH, "请指定专业角色和分析问题")
        frozen = session.current_draft
        working_id = self._working_draft_id(session)
        if draft_id and draft_id not in {working_id, frozen.draft_id if frozen else None}:
            return self._reject(session, ReasonCode.STALE_DRAFT, "请基于当前有效的草稿提问或分析")
        interaction_type = "question" if question else "directed_analysis"
        message = self._append(session, Role.USER, MessageKind.USER_INPUT, focus.strip(),
                               topic_id=item.topic_id, reply_to_seq=reply_to_seq, substantive=False,
                               interaction_type=interaction_type, interaction_id=interaction_id)
        sources = set(self._context_seqs(session))
        sources.add(message.seq)
        if reply_to_seq is not None:
            sources.add(reply_to_seq)
        task = SpeakerTask(
            task_id=f"{session.session_id}:analysis:{session.dispatch_units}",
            session_id=session.session_id, role=role, kind=TaskKind.STATEMENT, phase=session.phase,
            round_kind=session.round_kind, round_no=session.round_no, topic_id=item.topic_id,
            snapshot_ref=session.snapshot_ref, input_version=session.input_version,
            message_seqs=tuple(sorted(sources)), focus_seq=message.seq,
            working_draft_id=working_id,
            focus_draft_id=draft_id or (frozen.draft_id if frozen else working_id),
        )
        session.tasks[task.task_id] = task
        session.dispatch_units += 1
        return self._result(session, ReasonCode.OK, tasks=(task,))

    def submit_output(self, session: DiscussionSession, output: SpeakerOutput) -> Decision:
        """校验并合并一份角色结果。旧输入版本的结果不能推进会话。"""

        if is_terminal(session.status):
            return self._reject(session, ReasonCode.SESSION_TERMINATED, "会话已结束")
        if output.session_id != session.session_id:
            return self._reject(
                session,
                ReasonCode.CROSS_SESSION_RESULT,
                f"结果属于会话 {output.session_id}，不能写入当前会话",
            )
        task = session.tasks.get(output.task_id)
        if task is None:
            if output.task_id in session.stale_tasks:
                return self._reject(
                    session,
                    ReasonCode.STALE_INPUT_VERSION,
                    "输入版本已更新，旧版本结果不能推进当前会话",
                )
            return self._reject(session, ReasonCode.UNKNOWN_TASK, f"未知任务 {output.task_id}")
        focused = task.focus_seq is not None
        if focused:
            valid_status = session.status == SessionStatus.AWAITING_CONFIRMATION or (
                session.status == SessionStatus.DISCUSSING and session.waiting_for in {
                    WaitingFor.HOST_DECISION, WaitingFor.ROLE_RESULTS})
        else:
            valid_status = session.status == SessionStatus.DISCUSSING and session.waiting_for == WaitingFor.ROLE_RESULTS
        if not valid_status:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不接受角色结果")
        if output.role != task.role or output.kind != task.kind:
            return self._reject(
                session, ReasonCode.CONTRACT_MISMATCH, "角色或任务类型与派发不一致"
            )
        if output.round_no != task.round_no or output.topic_id != task.topic_id:
            return self._reject(
                session, ReasonCode.STALE_ROUND, "结果回合或议题与当前派发不一致"
            )
        if (
            output.input_version != session.input_version
            or output.snapshot_ref != session.snapshot_ref
            or task.input_version != session.input_version
            or (task.working_draft_id is not None and task.working_draft_id != self._working_draft_id(session))
        ):
            return self._reject(
                session,
                ReasonCode.STALE_INPUT_VERSION,
                f"结果基于输入版本 {output.input_version}，当前为 {session.input_version}",
            )
        problem = citation_problem(session, output.source_seqs, output.reply_to_seq)
        if problem:
            return self._reject(session, problem[0], problem[1])
        if superseded := replaced_answer_seqs(session):
            evidence = (*output.source_seqs,
                        *(seq for item in (*output.raised_issues, *output.responses, *output.stances)
                          for seq in item.source_seqs))
            if superseded.intersection(evidence):
                return self._reject(session, ReasonCode.CROSS_SESSION_REFERENCE, "角色结果不能使用已被替换的回答作为依据")
            if (task.kind == TaskKind.DRAFT and output.draft_content
                    and candidate_uses_replaced_answer(output.draft_content, superseded)):
                return self._reject(session, ReasonCode.CROSS_SESSION_REFERENCE, "冻结稿条目不能引用已替换的回答")
        if task.cutoff_seq is not None and max((*output.source_seqs, output.reply_to_seq or 0)) > task.cutoff_seq:
            return self._reject(session, ReasonCode.CONTRACT_MISMATCH, "结果引用了任务派发后的消息")
        if focused and (set(output.source_seqs) - set(task.message_seqs) or output.reply_to_seq not in (None, task.focus_seq)):
            return self._reject(session, ReasonCode.CONTRACT_MISMATCH, "分析结果引用了任务快照之外的消息")
        problem = self._validate_payload(session, task, output)
        if problem:
            return self._reject(session, problem[0], problem[1])

        if output.raised_issues:
            output = self._remove_repeated_objections(session, output)

        if task.kind == TaskKind.STATEMENT and output.disposition == "no_new_input" and not focused:
            session.tasks.pop(task.task_id)
            session.round_results[task.task_id] = output
            self._bookkeep(session, task, output, session.last_seq)
            return self._advance_or_wait(session, task.phase)

        text = f"不适用：{output.not_applicable}" if output.not_applicable else output.text
        focus = next((message for message in session.messages if message.seq == task.focus_seq), None) if focused else None
        seq = self._append(
            session,
            output.role,
            _MESSAGE_KIND[task.kind],
            text,
            topic_id=task.topic_id,
            reply_to_seq=task.focus_seq if focused else output.reply_to_seq,
            source_seqs=output.source_seqs,
            item_refs=output.item_refs,
            issue_ids=output.issue_ids
            or tuple(issue.issue_id for issue in output.raised_issues),
            task_id=task.task_id,
            substantive=not focused,
            interaction_type=focus.interaction_type if focus else None,
            interaction_id=focus.interaction_id if focus else None,
            plain_summary=output.plain_summary,
            output=output,
        ).seq
        session.tasks.pop(task.task_id, None)
        if focused:
            if session.waiting_for == WaitingFor.ROLE_RESULTS:
                return replace(self._advance_or_wait(session, task.phase), seq=seq)
            return self._result(session, ReasonCode.OK, seq=seq)
        session.round_results[task.task_id] = output
        self._bookkeep(session, task, output, seq)

        if task.kind == TaskKind.DRAFT:
            return self._finalize_draft(session, output, seq)
        if task.kind == TaskKind.SCORING:
            return self._finalize_scoring(session, task, output, seq)
        return self._advance_or_wait(session, task.phase)

    # ------------------------------------------------------------ 评审与签收
    @staticmethod
    def _remove_repeated_objections(session: DiscussionSession, output: SpeakerOutput) -> SpeakerOutput:
        earlier: dict[tuple, set[int]] = {}
        closed_at: dict[tuple, int] = {}
        resolved_by_seq: dict[int, list[Issue]] = {}
        open_by_fingerprint: dict[tuple, Issue] = {}
        for issue in session.issues.values():
            if issue.input_version == session.input_version:
                key = issue_fingerprint(issue)
                earlier.setdefault(key, set()).update(issue.source_seqs)
                if issue.status != IssueStatus.OPEN:
                    resolved = issue.closed_by_seq or issue.response_seq or 0
                    closed_at[key] = max(closed_at.get(key, 0), resolved)
                    if resolved:
                        resolved_by_seq.setdefault(resolved, []).append(issue)
                elif key not in open_by_fingerprint or issue.severity == Severity.BLOCKING:
                    open_by_fingerprint[key] = issue
        messages = {message.seq: message for message in session.messages}
        draft_changes = {
            draft.publication_seq: set(draft.working_changes.get("touched_target_ids", ()))
            for draft in (*session.previous_outlines, session.initial_draft)
            if draft and draft.input_version == session.input_version and draft.working_changes
        } if closed_at else {}
        accepted = []
        accepted_positions = {}
        for issue in output.raised_issues:
            key = issue_fingerprint(issue)
            if key in accepted_positions:
                position = accepted_positions[key]
                first = accepted[position]
                accepted[position] = replace(
                    first, severity=(issue.severity if issue.severity == Severity.BLOCKING
                                     or first.severity == Severity.MINOR else first.severity),
                    source_seqs=tuple(dict.fromkeys((*first.source_seqs, *issue.source_seqs))),
                )
                continue
            existing = open_by_fingerprint.get(key)
            if existing and existing.severity != Severity.BLOCKING and issue.severity == Severity.BLOCKING:
                issue = replace(existing, severity=Severity.BLOCKING,
                                source_seqs=tuple(dict.fromkeys((*existing.source_seqs, *issue.source_seqs))))
                open_by_fingerprint[key] = issue
                accepted_positions[key] = len(accepted)
                accepted.append(issue)
                continue
            cutoff = closed_at.get(key, 0)
            # 引用既有处理决定不能凭换一种描述再次派发。有新来源时另行登记，保留原决定。
            for seq in issue.source_seqs:
                source = messages.get(seq)
                for reference in (seq, *(source.source_seqs if source else ())):
                    if any(prior.topic_id == issue.topic_id and prior.kind == issue.kind
                           and set(prior.draft_refs) & set(issue.draft_refs)
                           for prior in resolved_by_seq.get(reference, ())):
                        cutoff = max(cutoff, reference)
            novel = {seq for seq in issue.source_seqs if seq > cutoff} - earlier.get(key, set())
            changed = any(draft_changes.get(seq, set()).intersection(issue.draft_refs) for seq in novel)
            if novel and (not cutoff or changed or has_new_user_evidence(messages, novel, cutoff)):
                accepted_positions[key] = len(accepted)
                accepted.append(issue)
        repeated = len(output.raised_issues) - len(accepted)
        if not repeated:
            return replace(output, raised_issues=tuple(accepted))
        if not accepted and output.kind == TaskKind.STATEMENT:
            return replace(output, raised_issues=(), disposition="suggestion" if output.draft_suggestions else "no_new_input")
        return replace(output, raised_issues=tuple(accepted), text=f"{output.text}\n\n{repeated} 条异议已合并或没有新证据，未重复派发。")

    def submit_review(self, session: DiscussionSession, review: ReviewResult, *, auto_revise: bool = False) -> Decision:
        """评审结论绑定草稿版本与输入版本。"""

        if session.status != SessionStatus.REVIEWING or session.waiting_for != WaitingFor.REVIEW:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不接受评审结论")
        draft = session.current_draft
        if draft is None or review.draft_id != draft.draft_id:
            return self._reject(session, ReasonCode.STALE_DRAFT, "评审针对的草稿不是当前版本")
        if review.session_id != session.session_id:
            return self._reject(session, ReasonCode.CROSS_SESSION_RESULT, "评审不属于当前会话")
        if review.input_version != session.input_version or draft.input_version != session.input_version:
            return self._reject(
                session, ReasonCode.STALE_INPUT_VERSION, "评审针对的输入版本已过期"
            )
        if draft.working_schema_version is not None:
            return self._reject(session, ReasonCode.STALE_DRAFT, "工作草稿须形成冻结候选稿后才能独立评审")
        if not review_hash_valid(draft, review):
            return self._reject(session, ReasonCode.STALE_DRAFT, "评审未绑定当前补丁正文哈希")
        if problem := review_problem(session, draft, review):
            return self._reject(session, *problem)

        review = replace(review, stop_reason=None)
        self._publish_review(session, draft, review)
        if review.verdict == Verdict.NEEDS_INPUT:
            self._transition(session, SessionStatus.CLARIFYING)
            session.waiting_for = WaitingFor.USER_INPUT
            session.round_kind = None
            session.phase = None
            session.round_challenged = False
            questions = distinct_questions(review.questions)
            prompt = "；".join(questions)
            self._append(
                session,
                Role.REVIEWER,
                MessageKind.CLARIFICATION,
                f"需要用户补充：{prompt}",
                item_refs=tuple(f.target_item for f in review.findings),
                clarification_questions=questions,
            )
            detail: dict[str, object] = {
                "verdict": "needs_input",
                "findings": len(review.findings),
            }
            return self._result(session, ReasonCode.AWAITING_USER_INPUT, detail=detail)

        blockers = tuple(item for item in review.findings if item.severity == Severity.BLOCKING)
        focused = replace(review, findings=blockers)
        reason = self._revision_stop(session, draft, focused, auto_revise)
        if blockers and not reason:
            assignments = self._revision_assignments(session, focused)
            if assignments:
                self._transition(session, SessionStatus.DISCUSSING)
                decision = self._begin_round(session, RoundKind.REVISION, assignments=assignments)
                session.round_challenged = True
                return decision
            reason = "missing_role"
        if reason:
            session.reviews[-1] = replace(review, stop_reason=reason)
        self._transition(session, SessionStatus.AWAITING_CONFIRMATION)
        session.waiting_for = WaitingFor.USER_INPUT
        return self._result(session, ReasonCode.OK, detail={
            "verdict": review.verdict.value, "draft_id": draft.draft_id, "stop_reason": reason,
        })

    @staticmethod
    def _two_stalled_revisions(session, draft):
        drafts = {d.draft_id: d for d in session.drafts if d.input_version == draft.input_version}
        reviews = {r.draft_id: r for r in session.reviews if r.input_version == draft.input_version}
        scores = []
        for _ in range(3):
            review = reviews.get(draft.draft_id) if draft else None
            if not review or review.verdict != Verdict.REVISE:
                return False
            scores.append(sum(f.severity == Severity.BLOCKING for f in review.findings))
            draft = drafts.get(draft.parent_id)
        return scores[0] >= scores[1] >= scores[2]

    def _revision_stop(self, session, draft, focused, auto_revise):
        if not focused.findings:
            return None
        if draft.patch_metadata:
            return "patch_review"
        if session.tasks:
            return "pending_tasks"
        if not session.current_item():
            return "missing_topic"
        if any(f.responsible_role not in session.review_roles() for f in focused.findings):
            return "missing_role"
        # Compare two successive revisions on the same input and parent chain.
        if auto_revise and self._two_stalled_revisions(session, draft):
            return "convergence_stalled"
        ceiling = session.max_revision_rounds if session.max_revision_rounds is not None else 2
        if session.revision_rounds >= ceiling:
            return "revision_limit" if ceiling else "auto_disabled"
        if not auto_revise:
            return "manual_revision"
        if self._revision_stalled(session, draft, focused):
            return "revision_stalled"
        return None

    def _publish_review(self, session: DiscussionSession, draft: DraftRevision, review: ReviewResult) -> None:
        findings = (*review.findings, *review.verified_findings)
        message = self._append(
            session, Role.REVIEWER, MessageKind.REVIEW, self._review_text(review, draft),
            plain_summary=review.plain_summary,
            source_seqs=tuple(dict.fromkeys((*review.source_seqs, *(seq for item in findings for seq in item.source_seqs)))),
            item_refs=tuple(dict.fromkeys(item.target_item for item in findings)),
        )
        session.reviews.append(review)
        draft.review_id = review.review_id
        for finding in review.verified_findings:
            issue = session.issues.get(finding_key(finding))
            if issue and issue.input_version == session.input_version and issue.status == IssueStatus.ANSWERED:
                issue.status = IssueStatus.CLOSED
                issue.closed_by_seq = message.seq

    def confirm(
        self, session: DiscussionSession, *, draft_id: str, input_version: int
    ) -> Decision:
        """签收当前评审版本并保留评审原结论。"""

        problem = next(signing_problems(session, draft_id, input_version), None)
        if problem:
            return self._reject(session, problem[0], problem[2])
        draft = session.current_draft
        review = session.review_of(draft_id)
        self._transition(session, SessionStatus.COMPLETED)
        session.waiting_for = WaitingFor.NONE
        text = f"签收草稿 v{draft.version}"
        if review.verdict == Verdict.REVISE:
            text += "（保留建议修订的评审意见）"
        self._append(session, Role.USER, MessageKind.DECISION, text,
                     item_refs=(draft.draft_id, review.review_id))
        return self._result(
            session,
            ReasonCode.OK,
            detail={
                "handoff": {
                    "session_id": session.session_id,
                    "draft_id": draft.draft_id,
                    "draft_version": draft.version,
                    "review_id": review.review_id,
                    "input_version": session.input_version,
                }
            },
        )

    def require_changes(self, session: DiscussionSession, reason: str, *, draft_id: str | None = None) -> Decision:
        """收到用户退回后，按本版评审问题和用户补充意见派发修订。"""
        if session.status not in (SessionStatus.AWAITING_CONFIRMATION, SessionStatus.COMPLETED):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能要求修改")
        if session.tasks:
            return self._reject(session, ReasonCode.PENDING_TASKS, "请等待指定的专业分析完成")
        draft = session.current_draft
        if draft is None or (draft_id is not None and draft_id != draft.draft_id):
            return self._reject(session, ReasonCode.STALE_DRAFT, "请基于当前草稿提交修订意见")
        review = session.review_of(draft.draft_id)
        if (review is None or review.verdict not in (Verdict.PASS, Verdict.REVISE)
                or draft.review_id != review.review_id or review.session_id != session.session_id
                or draft.input_version != session.input_version or review.input_version != session.input_version
                or not review_hash_valid(draft, review)):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前草稿尚未完成评审")
        note = reason.strip() if isinstance(reason, str) else ""
        if not note and review.verdict == Verdict.PASS:
            return self._reject(session, ReasonCode.REASON_REQUIRED, "要求修改需要说明理由")
        item = session.current_item()
        if item is None:
            return self._reject(session, ReasonCode.INVALID_TOPIC, "当前没有可修订的议题")

        blockers = tuple(item for item in review.findings if item.severity == Severity.BLOCKING)
        focus = replace(review, findings=blockers) if blockers else review
        assignments = self._revision_assignments(session, focus) if review.verdict == Verdict.REVISE else {}
        if assignments is None:
            return self._reject(session, ReasonCode.REVISE_WITHOUT_RESPONSIBLE_ROLE, "评审问题缺少负责角色")
        message = self._append(
            session, Role.USER, MessageKind.DECISION,
            f"退回草稿 v{draft.version}：{note or '按本版评审意见修订'}",
            item_refs=(draft.draft_id,),
        )
        if note:
            role = Role.PRODUCT if Role.PRODUCT in item.role_scope else item.required_roles[0]
            issue_id = f"user-revision-{message.seq}"
            session.issues[issue_id] = Issue(
                issue_id=issue_id, topic_id=item.topic_id, raised_by=Role.USER, summary=note,
                severity=Severity.MAJOR, source_seqs=(message.seq,), assignee=role,
                input_version=session.input_version,
            )
            assignments[role] = (*assignments.get(role, ()), issue_id)
        self._transition(session, SessionStatus.DISCUSSING)
        return self._begin_round(session, RoundKind.REVISION, assignments=assignments)

    # ------------------------------------------------------------ 故障与预算
    def record_failure(
        self, session: DiscussionSession, task_id: str, error: str
    ) -> Decision:
        """记录一次调用失败。重试由角色执行层负责，编排层保持任务待处理。"""

        if task_id not in session.tasks:
            return self._reject(session, ReasonCode.UNKNOWN_TASK, f"未知任务 {task_id}")
        session.failures.setdefault(task_id, []).append(error)
        return self._result(
            session,
            ReasonCode.OK,
            detail={"task_id": task_id, "attempts": len(session.failures[task_id])},
        )

    def abandon_task(
        self, session: DiscussionSession, task_id: str, reason: str
    ) -> Decision:
        """放弃不可恢复的任务，进入暂停等待用户决定。"""

        task = session.tasks.get(task_id)
        if task is None:
            return self._reject(session, ReasonCode.UNKNOWN_TASK, f"未知任务 {task_id}")
        if task.focus_seq is not None:
            if session.status == SessionStatus.PAUSED:
                return self._reject(session, ReasonCode.INVALID_STATUS, "请先恢复讨论，再取消问答或分析")
            session.tasks.pop(task_id)
            self._append(session, Role.USER, MessageKind.DECISION, "已取消本次问答或分析",
                         topic_id=task.topic_id, reply_to_seq=task.focus_seq, substantive=False)
            if session.status == SessionStatus.DISCUSSING and session.waiting_for == WaitingFor.ROLE_RESULTS:
                return self._advance_or_wait(session, task.phase)
            return self._result(session, ReasonCode.OK, detail={"task_id": task_id})
        self._pause(session, reason or "角色任务失败，讨论暂停")
        return self._result(session, ReasonCode.OK, detail={"task_id": task_id})

    def pause(self, session: DiscussionSession, reason: str = "", *, budget_kind: str | None = None) -> Decision:
        if session.status == SessionStatus.PAUSED:
            return self._reject(session, ReasonCode.INVALID_STATUS, "会话已暂停")
        if not can_pause(session.status):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前阶段不能暂停")
        self._pause(session, reason or "讨论已暂停")
        session.budget_pause = budget_kind
        return self._result(session, ReasonCode.OK)

    def resume(self, session: DiscussionSession, *, extra_calls: int = 0, extra_tokens: int = 0) -> Decision:
        if session.status != SessionStatus.PAUSED:
            return self._reject(session, ReasonCode.INVALID_STATUS, "会话未暂停")
        if not can_resume(session.paused_from):
            return self._reject(session, ReasonCode.INVALID_TRANSITION, "缺少可恢复的暂停点")
        if (type(extra_calls) is not int or type(extra_tokens) is not int
                or not 0 <= extra_calls <= 32 or not 0 <= extra_tokens <= 600_000):
            return self._reject(session, ReasonCode.CONTRACT_MISMATCH, "追加额度超出单次授权范围")
        if (extra_calls or extra_tokens) and session.budget_pause is None:
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前暂停未要求追加额度")
        legacy_dispatch_pause = next(
            (message.text for message in reversed(session.messages) if message.kind == MessageKind.SYSTEM),
            "",
        ) == "讨论调用预算耗尽，等待用户授权追加"
        session.status = session.paused_from
        session.paused_from = None
        fallback = {
            SessionStatus.CLARIFYING: WaitingFor.HOST_AGENDA,
            SessionStatus.REVIEWING: WaitingFor.REVIEW,
            SessionStatus.AWAITING_CONFIRMATION: WaitingFor.USER_INPUT,
        }
        session.waiting_for = session.paused_waiting_for or fallback.get(
            session.status, WaitingFor.ROLE_RESULTS if session.tasks else WaitingFor.HOST_DECISION)
        session.paused_waiting_for = None
        # Accept the legacy resume payload, without reinstating cumulative ceilings.
        session.budget_pause = None
        self._append(session, Role.HOST, MessageKind.SYSTEM, "已恢复讨论")
        if legacy_dispatch_pause and session.status == SessionStatus.DISCUSSING and not session.tasks and session.phase:
            return self._enter_phase(session, session.phase)
        return self._result(session, ReasonCode.OK)

    def skip_peer_review(self, session: DiscussionSession, task_id: str) -> Decision:
        task = session.tasks.get(task_id)
        if (session.status != SessionStatus.DISCUSSING or task is None or not task.peer_review_refs
                or task.input_version != session.input_version or task.snapshot_ref != session.snapshot_ref):
            return self._reject(session, ReasonCode.INVALID_STATUS, "当前没有可略过的额外核对")
        session.tasks.pop(task_id)
        self._append(session, Role.HOST, MessageKind.DECISION, "略过额外核对，继续必要的讨论、成稿及评审。",
                     item_refs=task.peer_review_refs)
        if task.phase == Phase.CHALLENGE:
            return self._advance_or_wait(session, task.phase)
        return self._enter_phase(session, Phase.CHALLENGE)

    def cancel(self, session: DiscussionSession, reason: str = "") -> Decision:
        if is_terminal(session.status):
            return self._reject(session, ReasonCode.SESSION_TERMINATED, "会话已结束")
        session.status = SessionStatus.CANCELED
        session.paused_from = None
        session.paused_waiting_for = None
        session.tasks.clear()
        session.waiting_for = WaitingFor.NONE
        self._append(
            session,
            Role.USER,
            MessageKind.DECISION,
            f"取消讨论：{reason}" if reason else "取消讨论",
        )
        return self._result(session, ReasonCode.OK)

    # ------------------------------------------------------------ 内部实现
    def _begin_round(
        self,
        session: DiscussionSession,
        kind: RoundKind,
        *,
        assignments: Mapping[Role, tuple[str, ...]] | None = None,
    ) -> Decision:
        session.round_no += 1
        session.round_kind = kind
        session.phase = _FIRST_PHASE[kind]
        session.round_results.clear()
        session.round_challenged = False
        session.named_responses = {
            role: tuple(issue_ids) for role, issue_ids in (assignments or {}).items()
        }
        if kind == RoundKind.DIRECTED:
            session.directed_rounds += 1
        elif kind == RoundKind.REVISION:
            session.revision_rounds += 1
        return self._enter_phase(session, session.phase)

    def _enter_phase(self, session: DiscussionSession, phase: Phase) -> Decision:
        session.phase = phase
        dispatch = self._dispatch_phase(session, phase)
        if dispatch.code != ReasonCode.OK:
            return self._result(
                session,
                dispatch.code,
                ok=False,
                message="当前没有可派发的议题",
            )
        session.waiting_for = WaitingFor.ROLE_RESULTS
        return self._result(session, ReasonCode.OK, tasks=dispatch.tasks)

    @staticmethod
    def _working_draft_id(session: DiscussionSession) -> str | None:
        draft = session.initial_draft
        return draft.draft_id if draft and draft.working_schema_version == 2 and draft.input_version == session.input_version else None

    def _dispatch_phase(self, session: DiscussionSession, phase: Phase) -> _Dispatch:
        item = session.current_item()
        if item is None:
            return _Dispatch(code=ReasonCode.INVALID_TOPIC)
        seqs = self._context_seqs(session)
        specs: list[tuple[Role, TaskKind, tuple[str, ...]]] = []
        if phase == Phase.STATEMENTS:
            for role in item.required_roles:
                specs.append((role, TaskKind.STATEMENT, ()))
        elif phase == Phase.CHALLENGE:
            session.round_challenged = True
            specs.append((Role.CHALLENGER, TaskKind.CHALLENGE, ()))
        elif phase == Phase.RESPONSES:
            for role, issue_ids in session.named_responses.items():
                specs.append((role, TaskKind.RESPONSE, tuple(issue_ids)))
        elif phase == Phase.INTEGRATION:
            specs.append((Role.HOST, TaskKind.INTEGRATION, ()))
        elif phase == Phase.DRAFTING:
            specs.append((Role.HOST, TaskKind.DRAFT, ()))
        tasks: list[SpeakerTask] = []
        for ordinal, (role, kind, issue_ids) in enumerate(specs):
            task_id = (
                f"{session.session_id}:r{session.round_no}:{phase.value}:"
                f"{role.value}:{session.dispatch_units + ordinal}"
            )
            tasks.append(
                SpeakerTask(
                    task_id=task_id,
                    session_id=session.session_id,
                    role=role,
                    kind=kind,
                    phase=phase,
                    round_kind=session.round_kind or RoundKind.FIRST,
                    round_no=session.round_no,
                    topic_id=item.topic_id,
                    snapshot_ref=session.snapshot_ref,
                    input_version=session.input_version,
                    message_seqs=seqs,
                    issue_ids=issue_ids,
                    working_draft_id=self._working_draft_id(session),
                    cutoff_seq=session.last_seq,
                )
            )
        for task in tasks:
            session.tasks[task.task_id] = task
            session.dispatch_units += 1
        return _Dispatch(tasks=tuple(tasks))

    def _context_seqs(self, session: DiscussionSession) -> tuple[int, ...]:
        seqs = {message.seq for message in session.messages if message.round_no == session.round_no}
        seqs |= {
            message.seq
            for message in session.messages
            if message.role == Role.USER and message.input_version == session.input_version
        }
        seqs |= {
            message.seq
            for message in session.messages
            if message.kind == MessageKind.AGENDA
            and message.input_version == session.input_version
        }
        return tuple(message.seq for message in session.messages if message.seq in seqs and message.substantive)

    def _advance_or_wait(self, session: DiscussionSession, phase: Phase) -> Decision:
        pending = [task for task in session.tasks.values() if task.phase == phase]
        if pending:
            return self._result(session, ReasonCode.OK)
        return self._advance(session, phase)

    def _advance(self, session: DiscussionSession, phase: Phase) -> Decision:
        if phase == Phase.STANCES:
            return self._complete_scoring(session)
        if phase in {Phase.STATEMENTS, Phase.CHALLENGE}:
            if task := self._focused_peer_review(session, phase):
                session.tasks[task.task_id] = task
                session.dispatch_units += 1
                return self._result(session, ReasonCode.OK, tasks=(task,))
        if phase == Phase.STATEMENTS:
            return self._enter_phase(session, Phase.CHALLENGE)
        if phase == Phase.RESPONSES:
            if not session.round_challenged:
                return self._enter_phase(session, Phase.CHALLENGE)
            if session.open_issues(session.topic_id):
                return self._await_host(session)
            last_challenge = next((message.seq for message in reversed(session.messages)
                                   if message.role == Role.CHALLENGER and message.kind == MessageKind.CHALLENGE
                                   and message.topic_id == session.topic_id and message.round_no == session.round_no), 0)
            if session.round_kind != RoundKind.REVISION and any(
                issue.topic_id == session.topic_id and (issue.response_seq or 0) > last_challenge
                for issue in answered_blockers(session).values()
            ):
                return self._enter_phase(session, Phase.CHALLENGE)
            return self._enter_phase(session, Phase.INTEGRATION)
        if phase == Phase.CHALLENGE:
            if session.open_issues(session.topic_id):
                return self._await_host(session)
            return self._enter_phase(session, Phase.INTEGRATION)
        return self._await_host(session)

    def _focused_peer_review(self, session: DiscussionSession, phase: Phase) -> SpeakerTask | None:
        """显式竞争写入先核对。直接依赖上的未决事实留给 Challenger 先检查。"""
        item, draft_id = session.current_item(), self._working_draft_id(session)
        if not session.focused_collaboration or session.round_kind != RoundKind.FIRST or not item or not draft_id:
            return None
        prefix = f"{session.session_id}:r{session.round_no}:"
        attempts = {
            message.task_id for message in session.messages
            if message.input_version == session.input_version and message.topic_id == item.topic_id
            and message.role == Role.HOST and message.kind == MessageKind.DECISION
            and message.task_id and message.task_id.endswith(":peer-review")
        }
        if any(task_id.startswith(prefix) for task_id in attempts | session.round_results.keys()
               if task_id.endswith(":peer-review")):
            return None

        replaced = {message.replaces_answer_seq for message in session.messages}
        evidence = {message.seq: message for message in session.messages
                    if message.substantive and message.seq not in replaced}
        roles = tuple(role for role in item.required_roles if role in item.role_scope)
        candidates = (
            self._write_conflicts(session, draft_id, evidence, roles)
            if phase == Phase.STATEMENTS else self._dependency_risks(session, evidence, roles)
        )
        for role, refs, sources, issue_ids, basis in candidates:
            digest = hashlib.sha256(repr((session.input_version, item.topic_id, refs, basis)).encode()).hexdigest()[:24]
            if any(task_id.endswith(f":{digest}:peer-review") for task_id in attempts):
                continue
            task_id = f"{prefix}{digest}:peer-review"
            self._append(
                session, Role.HOST, MessageKind.DECISION,
                f"请 {role.value} 核对 {'、'.join(refs)} 的设计分歧。",
                item_refs=refs, source_seqs=sources, issue_ids=issue_ids, task_id=task_id,
            )
            return SpeakerTask(task_id, session.session_id, role, TaskKind.STATEMENT, phase,
                               session.round_kind, session.round_no, item.topic_id,
                               session.snapshot_ref, session.input_version, self._context_seqs(session),
                               issue_ids=issue_ids, working_draft_id=draft_id,
                               peer_review_refs=refs, cutoff_seq=session.last_seq)
        return None

    @staticmethod
    def _peer_evidence_roots(evidence, sources):
        roots, seen, pending = set(), set(), list(sources)
        while pending:
            seq = pending.pop()
            if seq in seen or seq not in evidence:
                continue
            seen.add(seq)
            message = evidence[seq]
            if message.role in {Role.USER, Role.REVIEWER} or not message.source_seqs:
                roots.add(seq)
            else:
                pending.extend(message.source_seqs)
        return tuple(sorted(roots))

    def _write_conflicts(self, session, draft_id, evidence, roles):
        targets = {}
        for message in evidence.values():
            if (message.round_no != session.round_no or message.input_version != session.input_version
                    or message.topic_id != session.topic_id or message.kind != MessageKind.STATEMENT
                    or message.role not in roles):
                continue
            for suggestion in message.draft_suggestions:
                if suggestion["draft_id"] != draft_id or suggestion["operation"] not in {"update", "delete"}:
                    continue
                if suggestion.get("requires_user_confirmation") or set(suggestion.get("source_seqs", ())) - evidence.keys():
                    continue
                targets.setdefault(suggestion["target_id"], []).append((message, suggestion))

        content = session.initial_draft.content.get("content", {})
        objects = {entry.get("id"): {key: value for key, value in entry.items() if key != "source_seqs"}
                   for section in content.values() for entry in (section if isinstance(section, (list, tuple)) else (section,))
                   if isinstance(entry, Mapping) and entry.get("id") in targets}
        user_decisions = {ref for issue in session.open_issues(session.topic_id)
                          if issue.kind == DivergenceKind.VALUE for ref in issue.draft_refs}
        for target, suggestions in targets.items():
            authors = {message.role for message, _ in suggestions}
            role = next((role for role in roles if role not in authors), None)
            writes = {(message.role, suggestion["operation"]) for message, suggestion in suggestions}
            if target in user_decisions or role is None or not competing_write_targets(
                (target, operation, author) for author, operation in writes
            ):
                continue
            roots = self._peer_evidence_roots(
                evidence, (seq for _, suggestion in suggestions for seq in suggestion.get("source_seqs", ())),
            )
            basis = ("writes", tuple(sorted(writes)), roots, json.dumps(objects.get(target), sort_keys=True))
            yield role, (target,), tuple(dict.fromkeys(message.seq for message, _ in suggestions)), (), basis

    def _dependency_risks(self, session, evidence, roles):
        if Role.ARCHITECT not in roles:
            return
        content = session.initial_draft.content.get("content", {})
        modules = {entry["id"]: entry for entry in content.get("modules", ())}
        scope = session.current_item().role_scope
        topic_refs = session.current_item().draft_refs
        current = [issue for issue in session.issues.values()
                   if issue.topic_id == session.topic_id and issue.input_version == session.input_version]
        for issue in current:
            if (issue.status != IssueStatus.OPEN or issue.kind != DivergenceKind.FACT or issue.needs_user
                    or issue.severity == Severity.MINOR or issue.raised_by == Role.ARCHITECT
                    or issue.assignee in scope or not (issue.closure_condition or "").strip()):
                continue
            refs = tuple(sorted(set(issue.draft_refs)))
            if len(refs) != 2 or set(refs) - modules.keys() or topic_refs and not set(refs).intersection(topic_refs):
                continue
            first, second = refs
            if second not in modules[first].get("depends_on", ()) and first not in modules[second].get("depends_on", ()):
                continue
            sources = tuple(seq for seq in issue.source_seqs if seq in evidence)
            if set(sources) != set(issue.source_seqs) or not any(
                issue.issue_id not in evidence[seq].issue_ids for seq in sources
            ):
                continue
            basis = self._response_evidence(session, {Role.ARCHITECT: (issue.issue_id,)})
            if any(
                related.issue_id != issue.issue_id and related.kind == DivergenceKind.FACT
                and set(related.draft_refs) == set(refs)
                and normalize_issue_text(related.closure_condition) == normalize_issue_text(issue.closure_condition)
                and ((related.status == IssueStatus.OPEN and related.assignee in scope)
                     or related.status in {IssueStatus.ANSWERED, IssueStatus.CLOSED})
                and self._response_evidence(session, {Role.ARCHITECT: (related.issue_id,)}) == basis
                for related in current
            ):
                continue
            challenge = next((m.seq for m in reversed(evidence.values()) if m.kind == MessageKind.CHALLENGE
                              and m.round_no == session.round_no and m.topic_id == session.topic_id), None)
            if challenge and challenge not in sources:
                sources = (*sources, challenge)
            yield Role.ARCHITECT, refs, sources, (issue.issue_id,), ("dependency", basis)

    def _await_host(self, session: DiscussionSession) -> Decision:
        session.waiting_for = WaitingFor.HOST_DECISION
        return self._result(
            session,
            ReasonCode.AWAITING_HOST_DECISION,
            detail={
                "round_no": session.round_no,
                "round_kind": session.round_kind.value if session.round_kind else None,
                "open_issue_ids": [
                    issue.issue_id for issue in session.open_issues(session.topic_id)
                ],
                "draft_blockers": [code.value for code in draft_blockers(session)],
                "directed_rounds": session.directed_rounds,
                "revision_rounds": session.revision_rounds,
                "max_directed_rounds": session.max_directed_rounds,
                "max_revision_rounds": session.max_revision_rounds,
                "remaining_directed_rounds": (
                    max(0, session.max_directed_rounds - session.directed_rounds)
                    if session.max_directed_rounds is not None else None
                ),
                "remaining_revision_rounds": (
                    max(0, session.max_revision_rounds - session.revision_rounds)
                    if session.max_revision_rounds is not None else None
                ),
                "tradeoff_issue_ids": [
                    issue.issue_id for issue in self._open_tradeoffs(session)
                ],
                "scoring_required": bool(self._open_tradeoffs(session)),
                "chosen_option_id": session.chosen_option_id,
            },
        )

    def _validate_payload(
        self, session: DiscussionSession, task: SpeakerTask, output: SpeakerOutput
    ) -> tuple[ReasonCode, str] | None:
        if task.kind == TaskKind.STATEMENT:
            if task.peer_review_refs and output.draft_suggestions:
                return (ReasonCode.CONTRACT_MISMATCH, "交叉核对只登记意见与异议，不提交草稿修改")
            if output.not_applicable is not None:
                if task.role != Role.BUSINESS:
                    return (
                        ReasonCode.NOT_APPLICABLE_NOT_ALLOWED,
                        "只有商业/市场分析可以提交有理由的「不适用」",
                    )
                if not output.not_applicable.strip():
                    return (ReasonCode.REASON_REQUIRED, "「不适用」必须给出理由")
            elif not output.text.strip():
                return (ReasonCode.EMPTY_OUTPUT, "发言正文不能为空")
            if task.focus_seq is not None:
                return (ReasonCode.CONTRACT_MISMATCH, "指定分析只记录建议，不变更当前草稿") if output.raised_issues else None
            if output.disposition not in {"suggestion", "no_new_input", "objection", "needs_clarification"}:
                return (ReasonCode.CONTRACT_MISMATCH, "未知专业分析结果")
            if bool(output.raised_issues) != (output.disposition in {"objection", "needs_clarification"}):
                return (ReasonCode.CONTRACT_MISMATCH, "只有异议或待澄清结果能提交问题")
            needs_user = any(issue.kind == DivergenceKind.VALUE for issue in output.raised_issues)
            if needs_user != (output.disposition == "needs_clarification"):
                return (ReasonCode.CONTRACT_MISMATCH, "只有需要澄清的结果可提交用户裁决问题")
            if not output.raised_issues:
                return None

        if task.kind in (TaskKind.STATEMENT, TaskKind.CHALLENGE) or (
                task.kind == TaskKind.INTEGRATION and output.raised_issues):
            if not output.text.strip():
                return (ReasonCode.EMPTY_OUTPUT, "质疑发言正文不能为空")
            if output.no_new_issues:
                # 快照可含本轮派发前的整合摘要与历史依据，但不能引用派发后的发言。
                cutoff = task.evidence_cutoff
                if output.raised_issues or output.issue_ids or not output.source_seqs or max(output.source_seqs) > cutoff:
                    return (ReasonCode.CONTRACT_MISMATCH, "无新增异议须引用本次任务中的发言，且不能同时提交问题")
                return None
            if not output.raised_issues:
                return (
                    ReasonCode.CHALLENGE_NEEDS_ISSUE,
                    "质疑者至少提出一条指向具体发言或用户输入的问题",
                )
            item = session.current_item()
            new_ids: set[str] = set()
            known = known_seqs(session)
            for issue in output.raised_issues:
                if not issue.issue_id.strip():
                    return (ReasonCode.INVALID_ISSUE, "问题 ID 不能为空")
                if issue.issue_id in session.issues or issue.issue_id in new_ids:
                    return (ReasonCode.INVALID_ISSUE, f"问题 {issue.issue_id} 已存在")
                new_ids.add(issue.issue_id)
                if issue.assignee is not None and (not item or issue.assignee not in item.role_scope):
                    return (ReasonCode.INVALID_ISSUE, "质疑点名角色不在当前议题范围内")
                if issue.topic_id != task.topic_id:
                    return (ReasonCode.INVALID_ISSUE, "问题所属议题与当前议题不一致")
                if ((task.kind != TaskKind.CHALLENGE and issue.raised_by != task.role)
                        or (task.cutoff_seq is not None or task.kind != TaskKind.CHALLENGE)
                        and max(issue.source_seqs, default=0) > task.evidence_cutoff):
                    return (ReasonCode.CONTRACT_MISMATCH, "专业异议必须归属当前角色且引用派发快照")
                if task.peer_review_refs and (
                    not issue.draft_refs or not set(issue.draft_refs) <= set(task.peer_review_refs)
                ):
                    return (ReasonCode.INVALID_ISSUE, "交叉核对只能登记所派发对象的异议")
                if issue.kind == DivergenceKind.TRADEOFF and issue.severity == Severity.BLOCKING:
                    return (ReasonCode.INVALID_ISSUE, "需要评分的取舍应标为重大，评分完成前不能成稿")
                if not issue.summary.strip():
                    return (ReasonCode.INVALID_ISSUE, "问题描述不能为空")
                if issue.kind == DivergenceKind.ROUTINE and (issue.severity == Severity.BLOCKING or issue.needs_user
                        or issue.user_question or not (issue.proposed_resolution or "").strip() or not (issue.reopen_if or "").strip()):
                    return (ReasonCode.INVALID_ISSUE, "可逆细节必须有默认做法和重开条件，且不能是阻断问题")
                if not issue.source_seqs:
                    return (
                        ReasonCode.CHALLENGE_NEEDS_REFERENCE,
                        f"问题 {issue.issue_id} 必须引用具体发言或用户输入",
                    )
                for seq in issue.source_seqs:
                    if seq not in known:
                        return (
                            ReasonCode.CROSS_SESSION_REFERENCE,
                            f"问题 {issue.issue_id} 引用了不属于当前会话的消息 {seq}",
                        )
            return None

        if task.kind == TaskKind.RESPONSE:
            if not output.text.strip():
                return (ReasonCode.EMPTY_OUTPUT, "回应正文不能为空")
            responses = {response.issue_id: response for response in output.responses}
            if len(responses) != len(output.responses) or (
                responses and (set(responses) != set(output.issue_ids) or set(responses) != set(task.issue_ids))
            ):
                return (ReasonCode.INVALID_ISSUE, "每个指派问题都必须有唯一的逐条回应")
            if len(output.issue_ids) > 1 and not responses:
                return (ReasonCode.INVALID_ISSUE, "多个问题必须分别提交处理方式和验证方法")
            if not output.issue_ids:
                return (ReasonCode.INVALID_ISSUE, "回应必须针对被点名的问题")
            for issue_id in output.issue_ids:
                if issue_id not in task.issue_ids:
                    return (
                        ReasonCode.INVALID_ISSUE,
                        f"问题 {issue_id} 未被指派给 {task.role.value}",
                    )
                issue = session.issues.get(issue_id)
                if issue is None:
                    return (ReasonCode.UNKNOWN_ISSUE, f"问题 {issue_id} 不存在")
                if issue.needs_user:
                    return (ReasonCode.ISSUE_NEEDS_USER, f"问题 {issue_id} 等待用户补充事实")
                if issue.status != IssueStatus.OPEN:
                    return (ReasonCode.ISSUE_ALREADY_CLOSED, f"问题 {issue_id} 已处理")
                response = responses.get(issue_id)
                if response:
                    from .validation import empty_remedy
                    if issue.severity == Severity.BLOCKING and empty_remedy(
                            response.treatment, response.verification, issue.summary):
                        return (ReasonCode.MISSING_EVIDENCE, "请给出可落实的整改条文、触发条件与预期结果")
                    if not response.treatment.strip() or not response.verification.strip():
                        return (ReasonCode.MISSING_EVIDENCE, "逐条回应必须包含处理方式和验证方法")
                    problem = citation_problem(session, response.source_seqs, None)
                    if problem:
                        return problem
                if issue.severity == Severity.BLOCKING and not (response or output.evidence):
                    return (
                        ReasonCode.MISSING_EVIDENCE,
                        f"阻断问题 {issue_id} 关闭前必须给出证据或可验证的处理方式",
                    )
            return None

        if task.kind == TaskKind.STANCE:
            card = self._latest_scorecard(session)
            option_ids = [stance.option_id for stance in output.stances]
            if (not card or len(option_ids) != len(set(option_ids))
                    or set(option_ids) != {option.option_id for option in card.options}):
                return (ReasonCode.INVALID_SCORECARD, "必须逐项提交本次备选方案的立场")
            visible_user = self._visible_user_sources(session, task)
            for stance in output.stances:
                if stance.position not in {"support", "oppose", "conditional"} or not stance.reason.strip():
                    return (ReasonCode.INVALID_SCORECARD, "每项立场必须包含明确的选择及理由")
                problem = citation_problem(session, stance.source_seqs, None)
                if problem:
                    return problem
                if stance.score_dimension is not None and (
                    not isinstance(stance.score_dimension, ScoreDimension) or stance.position == "support" or not stance.source_seqs
                ):
                    return (ReasonCode.INVALID_SCORECARD, "评分调整需要有引用依据的反对或有条件赞同")
                if stance.constraint_source_seqs and (
                    stance.position == "support"
                    or not set(stance.constraint_source_seqs) <= visible_user.intersection(stance.source_seqs)
                ):
                    return (ReasonCode.INVALID_SCORECARD, "硬约束冲突必须由异议引用快照内仍有效的用户依据")
            return None

        if task.kind == TaskKind.INTEGRATION:
            if not output.text.strip():
                return (ReasonCode.EMPTY_OUTPUT, "整合稿不能为空")
            if not output.source_seqs:
                return (
                    ReasonCode.CROSS_SESSION_REFERENCE,
                    "整合稿必须引用本轮已提交发言",
                )
            return None

        if task.kind == TaskKind.DRAFT:
            if not output.draft_content:
                return (ReasonCode.DRAFT_CONTENT_MISSING, "候选稿缺少正文内容")
            if output.draft_content.get("schema_version") and "requirements" in output.draft_content:
                from .candidate_scope import candidate_scope_problem, user_roots
                from backend.initial_drafts.delivery import delivery_conflict
                delivery = output.draft_content.get("delivery_requirements", ())
                if (not isinstance(delivery, (tuple, list)) or any(not isinstance(line, str) for line in delivery)
                        or delivery_conflict(delivery)):
                    return (ReasonCode.CONTRACT_MISMATCH, "交付平台和制品冲突，请明确交付目标")
                prior = session.drafts[-1] if session.drafts else None
                superseded = replaced_answer_seqs(session)
                visible = [m for m in session.messages if m.seq not in superseded
                           and (task.cutoff_seq is None or m.seq <= task.cutoff_seq)]
                visible_seqs = {m.seq for m in visible}
                rows = output.draft_content["requirements"]
                if (not isinstance(rows, (tuple, list)) or not rows or any(not isinstance(r, Mapping)
                        or not isinstance(r.get("id"), str) or not isinstance(r.get("text"), str)
                        or not isinstance(r.get("source_seqs"), (tuple, list)) or not r["source_seqs"]
                        or any(type(i) is not int or i not in visible_seqs for i in r["source_seqs"])
                        for r in rows)):
                    return (ReasonCode.CONTRACT_MISMATCH, "候选需求须绑定当前快照内的来源")
                if problem := candidate_scope_problem(
                    output.draft_content, prior.content if prior else None,
                    same_input=bool(prior and prior.input_version == session.input_version),
                    users={m.seq: m.text for m in visible if m.role == Role.USER}, roots=user_roots(visible),
                ):
                    return (ReasonCode.CONTRACT_MISMATCH, problem)
            blockers = draft_blockers(session)
            if blockers:
                return (
                    ReasonCode.DRAFT_NOT_READY,
                    "；".join(code.value for code in blockers),
                )
            return None

        if task.kind == TaskKind.SCORING:
            if output.scorecard is None:
                return (ReasonCode.INVALID_SCORECARD, "打分结果缺少评分卡")
            problem = scorecard_problem(output.scorecard.options, output.scorecard.weights)
            if problem:
                return problem
            if output.scorecard.topic_id and output.scorecard.topic_id != session.topic_id:
                return (ReasonCode.INVALID_SCORECARD, "评分卡议题与当前议题不一致")
            visible_user = self._visible_user_sources(session, task)
            for option in output.scorecard.options:
                if not set(option.covered_issue_ids) <= set(task.issue_ids):
                    return (ReasonCode.INVALID_SCORECARD, "备选方案只能声明覆盖已派发的权衡问题")
                if not set(option.constraint_source_seqs) <= visible_user:
                    return (ReasonCode.INVALID_SCORECARD, "硬约束冲突必须引用快照内仍有效的用户依据")
            return None
        return None

    @staticmethod
    def _visible_user_sources(session: DiscussionSession, task: SpeakerTask) -> set[int]:
        # 仍有效的早期约束可供评分读取，派发时间点之后的用户消息不属于本次快照。
        cutoff = task.evidence_cutoff
        return {message.seq for message in session.messages
                if message.role == Role.USER and message.substantive and message.seq <= cutoff} - {
                    message.replaces_answer_seq for message in session.messages
                }

    def _bookkeep(
        self,
        session: DiscussionSession,
        task: SpeakerTask,
        output: SpeakerOutput,
        seq: int,
    ) -> None:
        if task.kind == TaskKind.STATEMENT:
            session.covered_statements.setdefault(task.topic_id, set()).add(task.role)
        if task.kind in (TaskKind.STATEMENT, TaskKind.CHALLENGE, TaskKind.INTEGRATION):
            if task.kind == TaskKind.CHALLENGE:
                session.challenged_topics.add(task.topic_id)
            for issue in output.raised_issues:
                session.issues[issue.issue_id] = replace(
                    issue,
                    assignee=issue.assignee if issue.kind == DivergenceKind.FACT else None,
                    source_seqs=tuple(dict.fromkeys((*issue.source_seqs, seq))),
                    # 价值分歧不能靠角色互相说服，直接标记为待用户裁决。
                    needs_user=issue.kind == DivergenceKind.VALUE,
                    status=IssueStatus.OPEN,
                    closed_by_seq=None,
                    input_version=session.input_version,
                )
        elif task.kind == TaskKind.STANCE:
            card = self._latest_scorecard(session)
            if card is not None:
                index = session.scorecards.index(card)
                session.scorecards[index] = replace(card, stances={**card.stances, task.role: output.stances})
        elif task.kind == TaskKind.RESPONSE:
            responses = {response.issue_id: response for response in output.responses}
            for issue_id in output.issue_ids:
                issue = session.issues.get(issue_id)
                if issue is not None and issue.status == IssueStatus.OPEN:
                    issue.status = IssueStatus.ANSWERED
                    issue.response = responses.get(issue_id)
                    if issue.response is None and issue.severity == Severity.BLOCKING:
                        issue.response = IssueResponse(issue_id, output.text, "；".join(output.evidence), output.source_seqs)
                    issue.response_seq = seq
                    issue.closed_by_seq = None if issue.response else seq
                    issue.assignee = task.role

    @staticmethod
    def _open_tradeoffs(session: DiscussionSession) -> tuple[Issue, ...]:
        return tuple(
            issue
            for issue in session.open_issues(session.topic_id)
            if issue.kind == DivergenceKind.TRADEOFF
        )

    @staticmethod
    def _latest_scorecard(session: DiscussionSession) -> Scorecard | None:
        for card in reversed(session.scorecards):
            if card.input_version == session.input_version and card.topic_id == (session.topic_id or ""):
                return card
        return None

    def _dispatch_scoring(
        self, session: DiscussionSession, issues: tuple[Issue, ...]
    ) -> Decision:
        item = session.current_item()
        if item is None:
            return self._reject(session, ReasonCode.INVALID_TOPIC, "当前没有可打分的议题")
        task = SpeakerTask(
            task_id=f"{session.session_id}:score:{session.dispatch_units}",
            session_id=session.session_id,
            role=Role.HOST,
            kind=TaskKind.SCORING,
            phase=Phase.INTEGRATION,
            round_kind=session.round_kind or RoundKind.FIRST,
            round_no=session.round_no,
            topic_id=item.topic_id,
            snapshot_ref=session.snapshot_ref,
            input_version=session.input_version,
            message_seqs=self._context_seqs(session),
            issue_ids=tuple(issue.issue_id for issue in issues),
            working_draft_id=self._working_draft_id(session),
            cutoff_seq=session.last_seq,
        )
        session.tasks[task.task_id] = task
        session.dispatch_units += 1
        session.waiting_for = WaitingFor.ROLE_RESULTS
        return self._result(
            session,
            ReasonCode.OK,
            tasks=(task,),
            detail={
                "scoring_required": True,
                "tradeoff_issue_ids": [issue.issue_id for issue in issues],
                "topic_id": item.topic_id,
            },
        )

    def _finalize_scoring(
        self, session: DiscussionSession, task: SpeakerTask, output: SpeakerOutput, seq: int
    ) -> Decision:
        card = output.scorecard
        assert card is not None  # _validate_payload 已拦截
        stored = replace(
            card,
            scorecard_id=f"{session.session_id}:score:{len(session.scorecards) + 1}",
            session_id=session.session_id,
            topic_id=session.topic_id or "",
            input_version=session.input_version,
            weights=normalize_weights(card.weights) or {},
            chosen_option_id="",
            stances={},
        )
        session.scorecards.append(stored)
        item = session.current_item()
        stance_roles = item.required_roles if item else ()
        if item and task.issue_ids:
            issues = [session.issues[issue_id] for issue_id in task.issue_ids if issue_id in session.issues]
            sources = {source for issue in issues for source in issue.source_seqs}
            contributors = {issue.raised_by for issue in issues}
            contributors.update(message.role for message in session.messages
                                if message.seq in sources and message.seq < seq
                                and message.input_version == task.input_version)
            relevant = tuple(role for role in item.role_scope if role in contributors)
            if relevant:
                independent = tuple(role for role in dict.fromkeys((*item.required_roles, *item.role_scope))
                                    if role not in contributors)
                stance_roles = (*relevant, *independent[:max(0, 2 - len(relevant))])
        message_seqs = tuple(number for number in self._context_seqs(session) if number < seq)
        stance_tasks = tuple(
            SpeakerTask(
                task_id=f"{stored.scorecard_id}:stance:{role.value}",
                session_id=session.session_id, role=role, kind=TaskKind.STANCE, phase=Phase.STANCES,
                round_kind=session.round_kind or RoundKind.FIRST, round_no=session.round_no,
                topic_id=stored.topic_id, snapshot_ref=session.snapshot_ref,
                input_version=session.input_version, message_seqs=message_seqs,
                issue_ids=task.issue_ids,
                working_draft_id=task.working_draft_id,
                cutoff_seq=seq - 1,
            )
            for role in stance_roles
        )
        for task in stance_tasks:
            session.tasks[task.task_id] = task
        session.dispatch_units += len(stance_tasks)
        if not stance_tasks:
            return self._complete_scoring(session)
        session.phase = Phase.STANCES
        session.waiting_for = WaitingFor.ROLE_RESULTS
        return self._result(session, ReasonCode.OK, tasks=stance_tasks, detail={"scorecard_id": stored.scorecard_id})

    def _complete_scoring(self, session: DiscussionSession) -> Decision:
        card = self._latest_scorecard(session)
        if card is None:
            return self._reject(session, ReasonCode.INVALID_SCORECARD, "当前议题缺少评分卡")
        objections: dict[str, dict[ScoreDimension, set[int]]] = {}
        conflicts: dict[str, set[int]] = {}
        for stances in card.stances.values():
            for stance in stances:
                if stance.constraint_source_seqs:
                    conflicts.setdefault(stance.option_id, set()).update(stance.constraint_source_seqs)
                if stance.score_dimension is not None:
                    dimensions = objections.setdefault(stance.option_id, {})
                    dimensions.setdefault(stance.score_dimension, set()).update(stance.source_seqs)
        labels = {ScoreDimension.USER_VALUE: "用户价值", ScoreDimension.FEASIBILITY: "可行性",
                  ScoreDimension.COST: "成本可控性", ScoreDimension.DIFFERENTIATION: "差异化", ScoreDimension.RISK: "风险可控性"}
        options, changes, sources = [], [], set()
        for option in card.options:
            scores = dict(option.scores)
            for dimension in ScoreDimension:
                refs = objections.get(option.option_id, {}).get(dimension)
                if refs and scores[dimension] > 0:
                    scores[dimension] -= 1
                    changes.append(f"{option.option_id} {labels[dimension]} {option.scores[dimension]}→{scores[dimension]}")
                    sources.update(refs)
            constraint_sources = set(option.constraint_source_seqs) | conflicts.get(option.option_id, set())
            options.append(replace(option, scores=scores, constraint_source_seqs=tuple(sorted(constraint_sources))))
        rationale = card.rationale
        if changes:
            rationale = " ".join(filter(None, (rationale, f"根据有依据的角色异议复核评分：{'、'.join(changes)}。")))
        eligible = tuple(option for option in options if not option.constraint_source_seqs)
        ranked = rank_options(eligible, card.weights)
        blocked = tuple(option for option in options if option.constraint_source_seqs)
        if blocked:
            sources.update(seq for option in blocked for seq in option.constraint_source_seqs)
            excluded = "、".join(option.option_id for option in blocked)
            rationale = " ".join(filter(None, (rationale, f"排除与用户硬约束冲突的方案：{excluded}。")))
        stored = replace(card, options=tuple(options), rationale=rationale,
                         chosen_option_id=ranked[0].option_id if ranked else "")
        session.scorecards[session.scorecards.index(card)] = stored
        session.chosen_option_id = stored.chosen_option_id or None
        ranking = "；".join(f"{item.rank}. {item.option_id}「{item.title}」{item.total:.2f}" for item in ranked)
        text = f"收敛评分：{ranking}。采纳 {stored.chosen_option_id}。" if ranked else "没有符合用户硬约束的备选方案。"
        if stored.rationale:
            text += f"依据：{stored.rationale}"
        decision = self._append(session, Role.HOST, MessageKind.DECISION, text,
                                plain_summary=f"本轮暂选「{ranked[0].title}」。" if ranked else text,
                                item_refs=tuple(option.option_id for option in options), source_seqs=tuple(sorted(sources)))
        chosen = next((option for option in eligible if option.option_id == stored.chosen_option_id), None)
        covered = set(chosen.covered_issue_ids) if chosen else set()
        for issue in self._open_tradeoffs(session):
            if issue.issue_id in covered:
                issue.status = IssueStatus.CLOSED
                issue.closed_by_seq = decision.seq
                issue.assignee = Role.HOST
        # A non-selected implementation option is not a new user decision. Defer only
        # explicitly reversible work with evidence, never a formal objection or a blocker.
        if chosen:
            for issue in self._open_tradeoffs(session):
                if (issue.severity == Severity.MINOR and not issue.needs_user and not issue.user_question
                        and not issue.user_decision_scope and not issue.draft_refs and issue.source_seqs
                        and (issue.proposed_resolution or "").strip() and (issue.reopen_if or "").strip()
                        and set(issue.source_seqs) <= {m.seq for m in session.messages}
                        and not any(m.replaces_answer_seq in issue.source_seqs for m in session.messages)):
                    self._append(session, Role.HOST, MessageKind.DECISION,
                                 f"暂缓未覆盖的可逆实现建议「{issue.proposed_resolution}」。"
                                 f"当前方案未采纳。重开条件为{issue.reopen_if}",
                                 issue_ids=(issue.issue_id,), source_seqs=issue.source_seqs)
                    issue.status = IssueStatus.DEFERRED
        remaining = self._open_tradeoffs(session)
        if remaining:
            return self.ask_user(
                session,
                tuple(issue.user_question or f"关于「{issue.summary}」"
                      + (f"是否采纳以下建议？{issue.proposed_resolution} 如不采纳，请说明限制。"
                         if issue.proposed_resolution else "请选择处理方式或说明限制。")
                      for issue in remaining),
                tuple(issue.issue_id for issue in remaining),
            )
        working_id = self._working_draft_id(session)
        if (working_id and not session.open_issues(session.topic_id)
                and any(suggestion["draft_id"] == working_id for message in session.messages
                        if message.topic_id == session.topic_id for suggestion in message.draft_suggestions)):
            return self._enter_phase(session, Phase.INTEGRATION)
        session.waiting_for = WaitingFor.HOST_DECISION
        return self._result(
            session,
            ReasonCode.OK,
            detail={
                "scorecard_id": stored.scorecard_id,
                "chosen_option_id": stored.chosen_option_id,
                "weights": {dimension.value: weight for dimension, weight in stored.weights.items()},
                "ranking": [
                    {
                        "option_id": item.option_id,
                        "title": item.title,
                        "total": item.total,
                        "rank": item.rank,
                        "scores": {dimension.value: value for dimension, value in item.scores.items()},
                    }
                    for item in ranked
                ],
            },
        )

    def _finalize_draft(
        self, session: DiscussionSession, output: SpeakerOutput, seq: int
    ) -> Decision:
        # 用户补充会取消旧稿的 current 标记，但上一份冻结稿仍是新版本的父稿。
        current = session.drafts[-1] if session.drafts else None
        for draft in session.drafts:
            draft.current = False
        version = len(session.drafts) + 1
        scorecard = self._latest_scorecard(session)
        draft = DraftRevision(
            draft_id=f"{session.session_id}-v{version}",
            version=version,
            input_version=session.input_version,
            content=dict(output.draft_content or {}),
            source_seqs=output.source_seqs,
            parent_id=current.draft_id if current else None,
            based_on_working_draft_id=self._working_draft_id(session),
            open_issue_ids=tuple(issue.issue_id for issue in session.open_issues()),
            agreements=tuple(output.agreements),
            alternatives=tuple(output.alternatives),
            disagreements=tuple(output.disagreements),
            assumptions=tuple(output.assumptions),
            risks=tuple(output.risks),
            scorecard_id=scorecard.scorecard_id if scorecard else None,
            chosen_option_id=scorecard.chosen_option_id if scorecard else None,
        )
        session.drafts.append(draft)
        self._transition(session, SessionStatus.REVIEWING)
        message = self._append(
            session,
            output.role,
            MessageKind.DRAFT,
            f"候选稿 v{version} 已冻结送审",
            source_seqs=output.source_seqs,
            item_refs=output.item_refs,
        )
        session.waiting_for = WaitingFor.REVIEW
        return self._result(
            session,
            ReasonCode.AWAITING_REVIEW,
            seq=message.seq,
            detail={
                "draft_id": draft.draft_id,
                "version": version,
                "parent_id": draft.parent_id,
                "frozen_at_seq": seq,
            },
        )

    @staticmethod
    def _revision_stalled(session: DiscussionSession, draft: DraftRevision, review: ReviewResult) -> bool:
        if not review.findings:
            return False

        def scope(result: ReviewResult) -> set[tuple[str, str]]:
            return {(finding_key(f), f.target_item) for f in result.findings if f.severity == Severity.BLOCKING}

        def content(revision: DraftRevision) -> dict:
            body = dict(revision.content)
            for key in ("removed_requirement_ids", "version", "updated_at", "created_at"):
                body.pop(key, None)
            if isinstance(body.get("requirements"), (list, tuple)):
                body["requirements"] = [
                    {key: value for key, value in item.items() if key != "source_seqs"}
                    if isinstance(item, Mapping) else item
                    for item in body["requirements"]
                ]
            return body

        current_scope = scope(review)
        current_content = content(draft)
        prior_reviews = {
            item.draft_id: item for item in session.reviews
            if item.input_version == draft.input_version and item.verdict == Verdict.REVISE
            and item.draft_id != draft.draft_id
        }
        by_id = {d.draft_id: d for d in session.drafts}
        chain = []
        cursor = draft
        while cursor.parent_id in by_id:
            parent = by_id[cursor.parent_id]
            if parent.version >= cursor.version or parent.input_version != draft.input_version:
                break
            chain.append(parent)
            cursor = parent
        history = chain[::-1] if draft.parent_id else session.drafts
        previous = [prior for prior in history if prior.draft_id in prior_reviews and prior.version < draft.version]

        def evidence(result):
            return {(finding_key(f), tuple(sorted(f.source_seqs))) for f in result.findings
                    if f.severity == Severity.BLOCKING}

        # Look for progress on the affected parts, rather than rewarding edits
        # elsewhere in the draft. Compare two review rounds to detect A/B churn.
        targets = {finding.target_item for finding in review.findings}

        def normalize(value):
            if isinstance(value, str):
                return re.sub(r"\s+", "", value).rstrip("。！？；.;!?")
            if isinstance(value, Mapping):
                return {key: normalize(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [normalize(item) for item in value]
            return value

        def substance(revision):
            body = content(revision)
            requirements = {
                item.get("id"): item for item in body.get("requirements", ()) if isinstance(item, Mapping)
            }
            if all(target in current_content or target in current_requirements for target in targets):
                linked = {key for target in targets for key in requirements.get(target, {}).get("constraint_ids", ())}
                result = {target: body.get(target, requirements.get(target)) for target in targets}
                if linked:
                    result["linked_constraints"] = [row for row in body.get("constraints", ())
                                                    if isinstance(row, Mapping) and row.get("id") in linked]
                return normalize(result)
            return normalize({
                key: value for key, value in body.items()
                if key not in {"product_name", "background", "supplemental_text"} - targets
            })

        def affected(result):
            return {(finding.target_item, normalize(finding.close_condition), tuple(sorted(finding.source_seqs)))
                    for finding in result.findings if finding.severity == Severity.BLOCKING}

        current_requirements = {
            item.get("id") for item in current_content.get("requirements", ()) if isinstance(item, Mapping)
        }
        current_substance = substance(draft)
        if any((affected(prior_reviews[prior.draft_id]) == affected(review)
                or (scope(prior_reviews[prior.draft_id]) == current_scope
                    and evidence(prior_reviews[prior.draft_id]) == evidence(review)))
               and substance(prior) == current_substance for prior in previous):
            return True
        recent = [
            prior for prior in history
            if prior.input_version == draft.input_version and prior.version < draft.version
        ][-2:]
        if len(recent) != 2 or any(
            prior.draft_id not in prior_reviews or affected(prior_reviews[prior.draft_id]) != affected(review)
            for prior in recent
        ):
            return False
        return any(substance(prior) == current_substance for prior in recent)

    def _revision_assignments(
        self, session: DiscussionSession, review: ReviewResult
    ) -> dict[Role, tuple[str, ...]] | None:
        responsible = [
            finding
            for finding in review.findings
            if finding.responsible_role is not None
            and finding.responsible_role in NAMABLE_ROLES and finding.responsible_role in session.review_roles()
        ]
        if not responsible or len(responsible) != len(review.findings):
            return None
        topic_id = session.topic_id
        if topic_id is None and session.agenda is not None:
            topic_id = session.agenda.items[0].topic_id
        grouped: dict[Role, list[str]] = {}
        for finding in responsible:
            role = finding.responsible_role
            if role is None or role not in NAMABLE_ROLES:
                continue
            issue_id = finding_key(finding)
            existing = session.issues.get(issue_id)
            if existing is None:
                session.issues[issue_id] = Issue(
                    issue_id=issue_id,
                    topic_id=topic_id or "",
                    raised_by=Role.REVIEWER,
                    summary=finding.summary,
                    severity=finding.severity,
                    source_seqs=finding.source_seqs,
                    assignee=role,
                    input_version=session.input_version,
                    closure_condition=finding.close_condition,
                )
            else:
                existing.summary = finding.summary
                existing.severity = finding.severity
                existing.source_seqs = finding.source_seqs
                existing.status = IssueStatus.OPEN
                existing.assignee = role
                existing.needs_user = False
                existing.closed_by_seq = None
                existing.response = None
                existing.response_seq = None
                existing.input_version = session.input_version
                existing.closure_condition = finding.close_condition
            grouped.setdefault(role, []).append(issue_id)
        return {role: tuple(ids) for role, ids in grouped.items()}

    @staticmethod
    def _review_text(review: ReviewResult, draft: DraftRevision) -> str:
        verdict = {
            Verdict.PASS: "通过",
            Verdict.REVISE: "退回修订",
            Verdict.NEEDS_INPUT: "需要用户补充",
        }[review.verdict]
        details = "；".join(
            f"{finding.finding_id}/{finding.severity.value}：{finding.summary}"
            for finding in review.findings
        )
        return f"评审 {verdict} 草稿 v{draft.version}" + (f"。{details}" if details else "")

    def _pause(self, session: DiscussionSession, message: str) -> None:
        if session.status == SessionStatus.PAUSED:
            return
        if not can_pause(session.status):
            return
        session.paused_from = session.status
        session.paused_waiting_for = session.waiting_for
        session.status = SessionStatus.PAUSED
        session.waiting_for = WaitingFor.HOST_DECISION
        self._append(session, Role.HOST, MessageKind.SYSTEM, message)

    def _transition(self, session: DiscussionSession, target: SessionStatus) -> None:
        assert_transition(session.status, target)
        session.status = target

    def _append(
        self,
        session: DiscussionSession,
        role: Role,
        kind: MessageKind,
        text: str,
        *,
        topic_id: str | None = None,
        reply_to_seq: int | None = None,
        source_seqs: tuple[int, ...] = (),
        item_refs: tuple[str, ...] = (),
        issue_ids: tuple[str, ...] = (),
        task_id: str | None = None,
        clarification_questions: tuple[str, ...] = (),
        clarification_answers: tuple[ClarificationAnswer, ...] = (),
        replaces_answer_seq: int | None = None,
        substantive: bool = True,
        interaction_type: str | None = None,
        interaction_id: str | None = None,
        change_scope: str | None = None,
        plain_summary: str | None = None,
        output: SpeakerOutput | None = None,
    ) -> Message:
        message = Message(
            seq=session.next_seq(),
            role=role,
            kind=kind,
            text=text,
            input_version=session.input_version,
            round_no=session.round_no,
            topic_id=session.topic_id if topic_id is None else topic_id,
            reply_to_seq=reply_to_seq,
            source_seqs=tuple(source_seqs),
            item_refs=tuple(item_refs),
            issue_ids=tuple(issue_ids),
            task_id=task_id,
            clarification_questions=clarification_questions,
            clarification_answers=clarification_answers,
            replaces_answer_seq=replaces_answer_seq,
            substantive=substantive,
            interaction_type=interaction_type,
            interaction_id=interaction_id,
            change_scope=change_scope,
            plain_summary=plain_summary,
            **({key: getattr(output, key) for key in (
                "basis", "verification", "agreements", "alternatives", "disagreements", "assumptions", "risks",
                "draft_suggestions",
            )} if output is not None else {}),
        )
        session.messages.append(message)
        return message

    def _activate_topic(self, session: DiscussionSession, item) -> None:
        session.topic_id = item.topic_id
        session.named_responses.clear()
        session.round_results.clear()
        session.round_challenged = False

    def _result(
        self,
        session: DiscussionSession,
        code: ReasonCode,
        *,
        ok: bool = True,
        message: str = "",
        tasks: tuple[SpeakerTask, ...] = (),
        seq: int | None = None,
        detail: Mapping[str, object] | None = None,
    ) -> Decision:
        return Decision(
            ok=ok,
            code=code,
            message=message,
            tasks=tuple(tasks),
            seq=session.last_seq if seq is None else seq,
            status=session.status,
            waiting_for=session.waiting_for,
            detail=dict(detail or {}),
        )

    def _reject(
        self,
        session: DiscussionSession,
        code: ReasonCode,
        message: str,
        *,
        detail: Mapping[str, object] | None = None,
    ) -> Decision:
        session.rejections.append(
            Rejection(
                task_id="",
                code=code,
                note=message,
                input_version=session.input_version,
                round_no=session.round_no,
            )
        )
        return self._result(session, code, ok=False, message=message, detail=detail)


_MESSAGE_KIND: dict[TaskKind, MessageKind] = {
    TaskKind.STATEMENT: MessageKind.STATEMENT,
    TaskKind.CHALLENGE: MessageKind.CHALLENGE,
    TaskKind.RESPONSE: MessageKind.RESPONSE,
    TaskKind.STANCE: MessageKind.STANCE,
    TaskKind.INTEGRATION: MessageKind.INTEGRATION,
    TaskKind.DRAFT: MessageKind.DRAFT,
    TaskKind.SCORING: MessageKind.DECISION,
}
