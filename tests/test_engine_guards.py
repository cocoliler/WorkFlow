"""编排防线测试：轮次硬上限、价值分歧转人工、分歧记录随草稿留存。

这些是把设计稿里「无限循环」「假共识」「分歧记录」三条落成代码后的回归。
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from discussion_orchestration import (
    Agenda,
    AgendaItem,
    DivergenceKind,
    DiscussionEngine,
    DraftRevision,
    Issue,
    IssueStatus,
    MessageKind,
    Phase,
    ReasonCode,
    ReviewFinding,
    ReviewResult,
    Role,
    RoundKind,
    SessionStatus,
    Severity,
    SpeakerOutput,
    SpeakerTask,
    TaskKind,
    Verdict,
    WaitingFor,
    draft_blockers,
)
from discussion_orchestration.models import IssueResponse
from discussion_orchestration.validation import validate_assignments

IDEA = "名称：会议室预约。用户：行政人员。目标：预约会议室。"


def build_session(engine: DiscussionEngine):
    session = engine.create_session(session_id="s-guard", project_id="p-guard", idea=IDEA)
    agenda = Agenda(
        summary="明确首版范围",
        items=(AgendaItem(topic_id="T1", title="预约与冲突", question="如何避免重复预约？"),),
    )
    decision = engine.submit_agenda(session, agenda)
    assert decision.ok, decision.code
    return session


class RoundLimitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = DiscussionEngine()

    def test_conflicting_peer_suggestions_dispatch_one_new_snapshot_before_challenge(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.focused_collaboration = True
        session.initial_draft = DraftRevision("working", 1, 1, {}, working_schema_version=2)
        roles = session.current_item().required_roles
        sources = []
        for index, role in enumerate(roles[:2]):
            msg = self.engine._append(session, role, MessageKind.STATEMENT, f"专业观点 {index}")
            session.messages[-1] = replace(msg, draft_suggestions=({
                "target_id": "module", "operation": ("update", "delete")[index],
                "proposed_change": f"方案 {index}", "draft_id": "working",
            },))
            sources.append(msg.seq)
        result = self.engine._advance(session, Phase.STATEMENTS)
        peer, = result.tasks
        self.assertEqual(peer.kind, TaskKind.STATEMENT)
        self.assertEqual(peer.role, roles[2])
        self.assertEqual(peer.peer_review_refs, ("module",))
        self.assertTrue(set(sources) <= set(peer.message_seqs))

        output = SpeakerOutput(peer.task_id, session.session_id, peer.role, peer.kind, peer.input_version,
                               peer.snapshot_ref, peer.round_no, peer.topic_id, text="两方均已核对",
                               disposition="no_new_input")
        checked = self.engine.submit_output(session, output)
        self.assertTrue(checked.ok, checked.code)
        self.assertEqual([task.kind for task in checked.tasks], [TaskKind.CHALLENGE])

    def test_host_integration_records_grounded_gap_before_drafting(self):
        session = build_session(self.engine)
        session.tasks.clear()
        task, = self.engine._enter_phase(session, Phase.INTEGRATION).tasks
        issue = Issue("host-gap", task.topic_id, task.role, "缺少并发失败恢复",
                      Severity.BLOCKING, source_seqs=(1,), assignee=Role.ARCHITECT,
                      closure_condition="第二个请求看到冲突提示")
        output = SpeakerOutput(task.task_id, session.session_id, task.role, task.kind, task.input_version,
                               task.snapshot_ref, task.round_no, task.topic_id, text="发现覆盖缺口",
                               source_seqs=(1,), raised_issues=(issue,))
        self.assertTrue(self.engine.submit_output(session, output).ok)
        self.assertEqual(session.issues["host-gap"].status, IssueStatus.OPEN)
        self.assertFalse(self.engine.submit_candidate_draft(session).ok)

    def test_legacy_pause_resumes_with_no_surcharge_and_preserves_tasks(self):
        for kind in ("calls", "tokens"):
            session = build_session(self.engine)
            outstanding = dict(session.tasks)
            self.assertTrue(self.engine.pause(session, "旧版额度已耗尽", budget_kind=kind).ok)
            self.assertTrue(self.engine.resume(session).ok)
            self.assertEqual(session.tasks, outstanding)
            self.assertIsNone(session.budget_pause)
            self.assertFalse(self.engine.resume(session).ok)


    def test_unresolved_topic_only_yields_to_a_declared_independent_topic(self):
        session = self.engine.create_session(session_id="yield", project_id="p", idea=IDEA)
        session.adaptive_convergence = True
        agenda = Agenda(summary="预约、审批、交付", items=(
            AgendaItem("T1", "权限", "谁能审批"),
            AgendaItem("T2", "审批", "何时生效", depends_on=("T1",)),
            AgendaItem("T3", "部署", "如何离线安装", depends_on=()),
        ))
        self.assertTrue(self.engine.submit_agenda(session, agenda).ok)
        session.tasks.clear()
        session.waiting_for = WaitingFor.HOST_DECISION
        session.covered_statements["T1"] = set(agenda.items[0].required_roles)
        session.challenged_topics.add("T1")
        issue = Issue("user-choice", "T1", Role.CHALLENGER, "谁能审批", Severity.BLOCKING,
                      kind=DivergenceKind.VALUE, needs_user=True, source_seqs=(1,))
        session.issues[issue.issue_id] = issue
        moved = self.engine.move_to_next_topic(session)
        self.assertTrue(moved.ok, moved.code)
        self.assertEqual(session.topic_id, "T3")
        self.assertNotIn("T1", session.closed_topics)
        self.assertEqual(issue.status, IssueStatus.OPEN)
        self.assertIn(ReasonCode.OPEN_BLOCKING_ISSUES, draft_blockers(session, signing=True))

    def test_new_evidence_allows_fourth_response_but_same_issue_and_evidence_cannot_repeat(self):
        session = build_session(self.engine)
        session.adaptive_convergence = True
        session.tasks.clear()
        for index in range(4):
            session.waiting_for = WaitingFor.HOST_DECISION
            evidence = self.engine._append(session, Role.USER, MessageKind.USER_INPUT, f"验收前提更新 {index}")
            issue = Issue(f"issue-{index}", session.topic_id, Role.ARCHITECT, "确认失败恢复",
                          Severity.MAJOR, source_seqs=(evidence.seq,), closure_condition="能恢复到一致状态")
            session.issues = {issue.issue_id: issue}
            decision = self.engine.name_responses(session, {Role.ARCHITECT: (issue.issue_id,)})
            self.assertTrue(decision.ok, decision.code)
            self.assertEqual(len(decision.tasks), 1)
            session.tasks.clear()
        session.waiting_for = WaitingFor.HOST_DECISION
        cloned = replace(issue, issue_id="different-id", summary="确认失败恢复。")
        session.issues = {cloned.issue_id: cloned}
        stopped = self.engine.name_responses(session, {Role.ARCHITECT: (cloned.issue_id,)})
        self.assertTrue(stopped.ok)
        self.assertEqual(session.status, SessionStatus.CLARIFYING)
        self.assertFalse(stopped.tasks)

    def test_legacy_answer_without_verification_cannot_freeze_or_sign(self):
        session = build_session(self.engine)
        item = session.current_item()
        session.tasks.clear()
        session.covered_statements[item.topic_id] = set(item.required_roles)
        session.challenged_topics.add(item.topic_id)
        session.waiting_for = WaitingFor.HOST_DECISION
        issue = Issue("legacy-answered", item.topic_id, Role.REVIEWER, "需要验证并发",
                      Severity.BLOCKING, status=IssueStatus.ANSWERED, source_seqs=(1,))
        session.issues[issue.issue_id] = issue
        self.assertFalse(self.engine.submit_candidate_draft(session).ok)

        draft = DraftRevision("legacy-draft", 1, session.input_version, {}, review_id="legacy-review")
        session.drafts.append(draft)
        session.reviews.append(ReviewResult(draft.review_id, session.session_id, draft.draft_id,
                                            session.input_version, Verdict.PASS))
        session.status = SessionStatus.AWAITING_CONFIRMATION
        session.waiting_for = WaitingFor.USER_INPUT
        self.assertFalse(self.engine.confirm(session, draft_id=draft.draft_id, input_version=session.input_version).ok)
        self.assertEqual(issue.status, IssueStatus.ANSWERED)

    def test_host_decides_only_reversible_issues_and_records_when_to_reopen(self) -> None:
        session = build_session(self.engine)
        session.tasks.clear()
        session.waiting_for = WaitingFor.HOST_DECISION
        chosen = Issue("I-1", "T1", Role.CHALLENGER, "两种排序都可撤回", Severity.MAJOR,
                       kind=DivergenceKind.ROUTINE, source_seqs=(1,), proposed_resolution="按时间排序",
                       reopen_if="用户反馈找不到课程")
        blocking = replace(chosen, issue_id="I-2", severity=Severity.BLOCKING)
        value = replace(chosen, issue_id="I-3", kind=DivergenceKind.VALUE)
        session.issues = {issue.issue_id: issue for issue in (chosen, blocking, value)}
        for forbidden in (blocking, value):
            self.assertFalse(self.engine.decide_routine(session, (chosen.issue_id, forbidden.issue_id)).ok)
            self.assertEqual(chosen.status.value, "open")
        self.assertTrue(self.engine.decide_routine(session, (chosen.issue_id,)).ok)
        self.assertEqual(chosen.status.value, "closed")
        self.assertIn("重开条件：用户反馈找不到课程", session.messages[-1].text)
        self.assertEqual(session.messages[-1].source_seqs, (1,))

    def test_repeated_objection_is_only_reopened_with_new_evidence(self) -> None:
        session = build_session(self.engine)
        original = Issue("old", "T1", Role.CHALLENGER, "重复预约？", Severity.MAJOR,
                         closure_condition="只保留一条记录。", source_seqs=(1,), draft_refs=("module-a",))
        session.issues[original.issue_id] = original
        same = replace(original, issue_id="same", summary="重复预约", closure_condition="只保留一条记录")
        new_evidence = replace(same, issue_id="new", source_seqs=(1, 2))
        output = SpeakerOutput("task", session.session_id, Role.CHALLENGER, TaskKind.CHALLENGE,
                               session.input_version, session.snapshot_ref, session.round_no, "T1", text="复核风险",
                               raised_issues=(same, new_evidence))
        filtered = self.engine._remove_repeated_objections(session, output)
        self.assertEqual(filtered.raised_issues, (new_evidence,))
        self.assertIn("没有新证据", filtered.text)
        escalation = replace(same, severity=Severity.BLOCKING)
        filtered = self.engine._remove_repeated_objections(session, replace(output, raised_issues=(escalation,)))
        self.assertEqual(filtered.raised_issues, (replace(original, severity=Severity.BLOCKING),))
        decision = self.engine._append(session, Role.HOST, MessageKind.DECISION, "采用防重复方案")
        session.issues[original.issue_id] = replace(original, status=IssueStatus.CLOSED, closed_by_seq=decision.seq)
        echo = self.engine._append(session, Role.HOST, MessageKind.INTEGRATION, "继续核对重复预约",
                                   source_seqs=(decision.seq,))
        evidence = self.engine._append(session, Role.USER, MessageKind.USER_INPUT, "实测两次预约均成功")
        restated = replace(new_evidence, issue_id="echo", source_seqs=(echo.seq,))
        paraphrased = replace(restated, issue_id="restated", summary="预约出现了多条同样的记录")
        post_closure = replace(new_evidence, issue_id="later", source_seqs=(evidence.seq,))
        filtered = self.engine._remove_repeated_objections(
            session, replace(output, raised_issues=(same, new_evidence, restated, paraphrased, post_closure)),
        )
        self.assertEqual(filtered.raised_issues, (post_closure,))

        change = self.engine._append(session, Role.HOST, MessageKind.INTEGRATION, "发布模块的新方案")
        session.initial_draft = DraftRevision("updated", 1, session.input_version, {}, publication_seq=change.seq,
                                              working_changes={"touched_target_ids": ["module-a"]})
        changed = replace(same, issue_id="draft-change", source_seqs=(change.seq,))
        filtered = self.engine._remove_repeated_objections(session, replace(output, raised_issues=(changed,)))
        self.assertEqual(filtered.raised_issues, (changed,))

    def test_deferred_issue_does_not_reopen_from_reworded_agent_claim(self) -> None:
        session = build_session(self.engine)
        decision = self.engine._append(session, Role.HOST, MessageKind.DECISION, "暂缓")
        issue = Issue("old", "T1", Role.CHALLENGER, "重复预约", Severity.MAJOR,
                      source_seqs=(1,), status=IssueStatus.DEFERRED, closed_by_seq=decision.seq)
        session.issues[issue.issue_id] = issue
        echo = self.engine._append(session, Role.ARCHITECT, MessageKind.STATEMENT, "预约可能重复",
                                   source_seqs=(1,))
        repeated = replace(issue, issue_id="later", status=IssueStatus.OPEN, source_seqs=(echo.seq,))
        output = SpeakerOutput("task", session.session_id, Role.CHALLENGER, TaskKind.CHALLENGE,
                               session.input_version, session.snapshot_ref, session.round_no, "T1",
                               text="再次检查", raised_issues=(repeated,))
        self.assertEqual(self.engine._remove_repeated_objections(session, output).raised_issues, ())
        evidence = self.engine._append(session, Role.USER, MessageKind.USER_INPUT, "并发测试写入两条记录")
        with_evidence = replace(repeated, source_seqs=(echo.seq, evidence.seq))
        self.assertEqual(self.engine._remove_repeated_objections(session, replace(output, raised_issues=(with_evidence,)))
                         .raised_issues, (with_evidence,))

    def test_same_objection_text_on_a_different_module_is_independent(self) -> None:
        session = build_session(self.engine)
        original = Issue("old", "T1", Role.CHALLENGER, "缺少并发校验", Severity.MAJOR,
                         source_seqs=(1,), draft_refs=("module-a", "flow-1"))
        session.issues[original.issue_id] = original
        equivalent = replace(original, issue_id="repeated", draft_refs=("flow-1", "module-a"))
        separate = replace(original, issue_id="separate", draft_refs=("flow-1", "module-b"))
        output = SpeakerOutput("task", session.session_id, Role.CHALLENGER, TaskKind.CHALLENGE,
                               session.input_version, session.snapshot_ref, session.round_no, "T1", text="复核模块",
                               raised_issues=(equivalent, separate))
        self.assertEqual(self.engine._remove_repeated_objections(session, output).raised_issues, (separate,))

    def test_directed_round_stops_at_limit(self) -> None:
        session = build_session(self.engine)
        session.tasks.clear()
        session.waiting_for = WaitingFor.HOST_DECISION
        session.directed_rounds = session.max_directed_rounds = 2

        decision = self.engine.start_directed_round(
            session, {Role.PRODUCT: ("I-1",)}, "继续补充"
        )

        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, ReasonCode.ROUND_LIMIT)
        self.assertEqual(decision.detail["max_directed_rounds"], session.max_directed_rounds)

    def test_revision_limit_waits_without_inventing_questions(self) -> None:
        session = build_session(self.engine)
        session.tasks.clear()
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        session.revision_rounds = session.max_revision_rounds = 2
        draft = DraftRevision(
            draft_id="s-guard-v1",
            version=1,
            input_version=session.input_version,
            content={"requirements": [{"id": "FR-01"}]},
            source_seqs=(1,),
        )
        session.drafts.append(draft)
        review = ReviewResult(
            review_id="r-1",
            session_id=session.session_id,
            draft_id=draft.draft_id,
            input_version=session.input_version,
            verdict=Verdict.REVISE,
            findings=(
                ReviewFinding(
                    finding_id="F-1",
                    severity=Severity.BLOCKING,
                    target_item="FR-01",
                    summary="验收条件不可观察",
                    close_condition="补充可执行的验收条件",
                    responsible_role=Role.PRODUCT,
                    source_seqs=(1,),
                ),
            ),
        )

        decision = self.engine.submit_review(session, review)

        self.assertTrue(decision.ok, decision.code)
        self.assertEqual(session.status, SessionStatus.AWAITING_CONFIRMATION)
        self.assertEqual(decision.detail["stop_reason"], "revision_limit")
        self.assertFalse(session.messages[-1].clarification_questions)
        from backend.discussions.codec import dump_session, load_session
        self.assertEqual(load_session(dump_session(session)).reviews[-1].stop_reason, "revision_limit")
        for ceiling, expected in ((None, None), (0, "auto_disabled"), (1, "revision_limit"), (2, None)):
            session.revision_rounds, session.max_revision_rounds = 1, ceiling
            self.assertEqual(self.engine._revision_stop(session, draft, review, True), expected)

    def test_same_target_and_condition_keep_both_review_keys(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        draft = DraftRevision("same-target", 1, session.input_version, {"requirements": [{"id": "FR-01"}]})
        session.drafts.append(draft)
        findings = tuple(ReviewFinding(key, Severity.BLOCKING, "FR-01", key, "断网可预约",
                                      Role.PRODUCT, source_seqs=(1,)) for key in ("I-07", "I-08"))
        review = ReviewResult("same-review", session.session_id, draft.draft_id,
                              session.input_version, Verdict.REVISE, findings=findings)
        result = self.engine.submit_review(session, review, auto_revise=True)
        self.assertTrue(result.ok)
        self.assertEqual({key for task in result.tasks for key in task.issue_ids}, {"I-07", "I-08"})

    def test_incomplete_combined_response_and_unverified_pass_are_rejected(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.waiting_for = WaitingFor.HOST_DECISION
        for issue_id in ("blocking-A", "blocking-B"):
            session.issues[issue_id] = Issue(issue_id, "T1", Role.REVIEWER, "需要验证",
                                             Severity.BLOCKING, source_seqs=(1,))
        dispatched = self.engine.name_responses(session, {Role.PRODUCT: tuple(session.issues)})
        task, = dispatched.tasks
        first = IssueResponse("blocking-A", "已处理 A", "验证 A 的输出", (1,))
        output = SpeakerOutput(task.task_id, session.session_id, task.role, task.kind, task.input_version,
                               task.snapshot_ref, task.round_no, task.topic_id, text="修改两个问题",
                               issue_ids=("blocking-A",), responses=(first,))
        self.assertFalse(self.engine.submit_output(session, output).ok)
        self.assertTrue(all(issue.status.value == "open" for issue in session.issues.values()))
        second = IssueResponse("blocking-B", "已处理 B", "检查 B 的结果", (1,))
        accepted = replace(output, issue_ids=("blocking-A", "blocking-B"), responses=(first, second))
        self.assertTrue(self.engine.submit_output(session, accepted).ok)
        self.assertTrue(all(issue.status.value == "answered" for issue in session.issues.values()))
        session.tasks.clear()
        draft = DraftRevision("d-proof", 1, session.input_version, {})
        session.drafts.append(draft)
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        review = ReviewResult("r-proof", session.session_id, draft.draft_id, session.input_version, Verdict.PASS)
        self.assertFalse(self.engine.submit_review(session, review).ok)
        findings = tuple(
            ReviewFinding(issue_id, Severity.BLOCKING, "FR-1", "已核对冻结草稿", "结果可观察",
                          Role.PRODUCT, issue_id=issue_id, source_seqs=(1,))
            for issue_id in session.issues
        )
        unrelated = (replace(findings[0], source_seqs=(2,)), findings[1])
        rejected = self.engine.submit_review(session, replace(review, verified_findings=unrelated))
        self.assertEqual(rejected.code, ReasonCode.CROSS_SESSION_REFERENCE)
        self.assertFalse(session.reviews)
        self.assertTrue(all(issue.status.value == "answered" for issue in session.issues.values()))
        self.assertTrue(self.engine.submit_review(session, replace(review, verified_findings=findings)).ok)
        self.assertTrue(all(issue.status.value == "closed" for issue in session.issues.values()))
        self.assertEqual(session.messages[-1].source_seqs, (1,))
        self.assertTrue(all(issue.closed_by_seq == session.messages[-1].seq for issue in session.issues.values()))

    def test_reassessment_cannot_omit_or_downgrade_a_finding_from_the_parent_candidate(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        parent = DraftRevision("parent", 1, session.input_version, {}, current=False)
        draft = DraftRevision("candidate", 2, session.input_version, {}, parent_id=parent.draft_id)
        session.drafts.extend((parent, draft))
        finding = ReviewFinding("F1", Severity.BLOCKING, "FR-1", "冲突处理缺失", "验证重复提交", Role.ARCHITECT,
                                source_seqs=(1,))
        session.reviews.append(ReviewResult("first-review", session.session_id, parent.draft_id, session.input_version,
                                            Verdict.NEEDS_INPUT, (finding,)))
        review = ReviewResult("second-review", session.session_id, draft.draft_id, session.input_version, Verdict.PASS)
        self.assertFalse(self.engine.submit_review(session, review).ok)
        lowered = replace(finding, severity=Severity.MAJOR)
        self.assertFalse(self.engine.submit_review(session, replace(review, verified_findings=(lowered,))).ok)
        self.assertEqual(draft.review_id, None)
        self.assertTrue(self.engine.submit_review(session, replace(review, verified_findings=(finding,))).ok)

    def test_answered_blocker_requires_a_frozen_requirement_with_treatment_evidence(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        reply = self.engine._append(session, Role.ARCHITECT, MessageKind.RESPONSE, "第二个请求收到冲突提示。")
        issue = Issue("BLOCK-1", "T1", Role.CHALLENGER, "需要避免重复预约", Severity.BLOCKING,
                      status=IssueStatus.ANSWERED, source_seqs=(1,), response_seq=reply.seq,
                      response=IssueResponse("BLOCK-1", reply.text, "同时提交两个请求", (1,)),
                      closure_condition="第二个请求收到冲突提示。")
        session.issues[issue.issue_id] = issue
        draft = DraftRevision("frozen", 1, session.input_version, {"schema_version": "1.0", "requirements": [
            {"id": "FR-old", "text": "显示预约记录", "acceptance_criteria": ["显示名称"], "source_seqs": [1]},
            {"id": "FR-fixed", "text": "避免重复预约", "acceptance_criteria": [issue.closure_condition],
             "source_seqs": [1, reply.seq]},
        ]})
        session.drafts.append(draft)
        finding = ReviewFinding(issue.issue_id, Severity.BLOCKING, "FR-fixed", "已核对冻结规格",
                                issue.closure_condition, issue_id=issue.issue_id, source_seqs=(reply.seq,))
        review = ReviewResult("r-frozen", session.session_id, draft.draft_id, session.input_version, Verdict.PASS)
        for invalid in (replace(finding, target_item="schema_version"), replace(finding, target_item="FR-old"),
                        replace(finding, source_seqs=(1,))):
            result = self.engine.submit_review(session, replace(review, verified_findings=(invalid,)))
            self.assertFalse(result.ok)
            self.assertEqual(issue.status, IssueStatus.ANSWERED)
        self.assertTrue(self.engine.submit_review(session, replace(review, verified_findings=(finding,))).ok)
        self.assertEqual(issue.status, IssueStatus.CLOSED)


    def test_returning_a_passed_draft_creates_a_targeted_user_revision(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        draft = DraftRevision("d-approved", 1, session.input_version, {})
        session.drafts.append(draft)
        review = ReviewResult("r-approved", session.session_id, draft.draft_id, session.input_version, Verdict.PASS)
        self.assertTrue(self.engine.submit_review(session, review).ok)
        self.assertFalse(self.engine.require_changes(session, "", draft_id=draft.draft_id).ok)

        returned = self.engine.require_changes(session, "增加并发冲突提示", draft_id=draft.draft_id)
        self.assertTrue(returned.ok)
        task, = returned.tasks
        issue_id, = task.issue_ids
        issue = session.issues[issue_id]
        self.assertEqual(issue.raised_by, Role.USER)
        self.assertEqual(issue.summary, "增加并发冲突提示")
        self.assertEqual(session.messages[-1].item_refs, (draft.draft_id,))
        self.assertEqual(session.round_kind, RoundKind.REVISION)

    def test_returning_a_draft_keeps_review_suggestions_and_adds_user_feedback(self):
        session = build_session(self.engine)
        session.tasks.clear()
        session.status = SessionStatus.REVIEWING
        session.waiting_for = WaitingFor.REVIEW
        draft = DraftRevision("d-with-suggestions", 1, session.input_version, {})
        session.drafts.append(draft)
        finding = ReviewFinding("F1", Severity.MAJOR, "FR-1", "补齐冲突验收条件", "可复现冲突", Role.ARCHITECT)
        review = ReviewResult("r-with-suggestions", session.session_id, draft.draft_id,
                              session.input_version, Verdict.REVISE, findings=(finding,))
        self.assertTrue(self.engine.submit_review(session, review).ok)

        feedback = "增加冲突后的备选时间提示"
        returned = self.engine.require_changes(session, feedback, draft_id=draft.draft_id)
        self.assertTrue(returned.ok, returned.code)
        assigned = {task.role: [session.issues[issue_id].summary for issue_id in task.issue_ids]
                    for task in returned.tasks}
        self.assertEqual(assigned, {Role.ARCHITECT: [finding.summary], Role.PRODUCT: [feedback]})
        self.assertIn(feedback, session.messages[-1].text)
        self.assertEqual(session.issues["F1"].closure_condition, finding.close_condition)

    def test_renumbering_same_unfixed_condition_does_not_buy_another_round(self):
        session = build_session(self.engine)
        for version in (1, 2):
            draft = DraftRevision(f"d{version}", version, session.input_version,
                                  {"requirements": [{"id": "A", "text": "预约会议室"}]})
            finding = ReviewFinding(f"local{version}", Severity.BLOCKING, "A", "遗漏并发验收",
                                    "并发时仅一次成功", Role.PRODUCT, issue_id=f"new{version}", source_seqs=(1,))
            review = ReviewResult(f"r{version}", session.session_id, draft.draft_id, session.input_version,
                                  Verdict.REVISE, findings=(finding,))
            session.drafts.append(draft)
            if version == 1:
                session.reviews.append(review)
        self.assertTrue(self.engine._revision_stalled(session, draft, review))
        different = replace(review, findings=(replace(finding, close_condition="权限不足时拒绝"),))
        self.assertFalse(self.engine._revision_stalled(session, draft, different))

    def test_cosmetic_changes_stall_but_new_acceptance_rules_do_not(self):
        session = build_session(self.engine)
        finding = ReviewFinding("issue-1", Severity.BLOCKING, "FR-1", "验收含糊", "说明验收条件", Role.PRODUCT)
        for version in (1, 2, 3):
            draft = DraftRevision(
                f"draft-{version}", version, session.input_version,
                {"product_name": f"项目 {version}", "requirements": [
                    {"id": "FR-1", "text": "预约会议室", "acceptance_criteria": ["确认成功。"]},
                ]},
            )
            review = ReviewResult(
                f"review-{version}", session.session_id, draft.draft_id, session.input_version, Verdict.REVISE,
                findings=(replace(finding, finding_id=f"issue-{version}"),),
            )
            session.drafts.append(draft)
            if version < 3:
                session.reviews.append(review)
        self.assertTrue(self.engine._revision_stalled(session, draft, review))
        draft.content["requirements"][0]["acceptance_criteria"] = ["并发时只能产生一个有效预约。"]
        self.assertFalse(self.engine._revision_stalled(session, draft, review))

        # A -> B -> A is also a stall, even if the reviewer renumbers findings
        # and the recorder changes an unrelated specification field.
        session.drafts[1].content["requirements"][0]["acceptance_criteria"] = ["一次只允许预订一间。"]
        draft.content["requirements"][0]["acceptance_criteria"] = ["确认成功。"]
        draft.content["technical_constraints"] = ["使用不同缓存键。"]
        self.assertTrue(self.engine._revision_stalled(session, draft, review))


class ValueDivergenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = DiscussionEngine()

    def test_value_issue_blocks_draft_and_cannot_be_named(self) -> None:
        session = build_session(self.engine)
        item = session.current_item()
        session.covered_statements = {item.topic_id: set(item.required_roles)}
        session.challenged_topics = {item.topic_id}
        session.issues["I-V"] = Issue(
            issue_id="I-V",
            topic_id=item.topic_id,
            raised_by=Role.CHALLENGER,
            summary="是否优先支持匿名预约",
            severity=Severity.MAJOR,
            kind=DivergenceKind.VALUE,
            source_seqs=(1,),
            input_version=session.input_version,
        )

        self.assertIn(ReasonCode.VALUE_DIVERGENCE_UNRESOLVED, draft_blockers(session))
        problem = validate_assignments(session, {Role.PRODUCT: ("I-V",)})
        self.assertIsNotNone(problem)
        self.assertEqual(problem[0], ReasonCode.ISSUE_NEEDS_USER)

    def test_challenger_value_issue_is_marked_for_user(self) -> None:
        session = build_session(self.engine)
        issue = Issue(
            issue_id="I-V",
            topic_id="T1",
            raised_by=Role.CHALLENGER,
            summary="免费与付费的取舍",
            severity=Severity.MAJOR,
            kind=DivergenceKind.VALUE,
            source_seqs=(1,),
        )
        task = SpeakerTask(
            task_id="t-challenge",
            session_id=session.session_id,
            role=Role.CHALLENGER,
            kind=TaskKind.CHALLENGE,
            phase=Phase.CHALLENGE,
            round_kind=RoundKind.FIRST,
            round_no=1,
            topic_id="T1",
            snapshot_ref=session.snapshot_ref,
            input_version=session.input_version,
        )
        output = SpeakerOutput(
            task_id=task.task_id,
            session_id=session.session_id,
            role=Role.CHALLENGER,
            kind=TaskKind.CHALLENGE,
            input_version=session.input_version,
            snapshot_ref=session.snapshot_ref,
            round_no=1,
            topic_id="T1",
            text="需要用户决定",
            source_seqs=(1,),
            raised_issues=(issue,),
        )

        self.engine._bookkeep(session, task, output, 2)

        self.assertTrue(session.issues["I-V"].needs_user)


class DraftDivergenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = DiscussionEngine()

    def test_draft_keeps_divergence_record(self) -> None:
        session = build_session(self.engine)
        item = session.current_item()
        session.covered_statements = {item.topic_id: set(item.required_roles)}
        session.challenged_topics = {item.topic_id}
        session.phase = Phase.DRAFTING
        session.waiting_for = WaitingFor.ROLE_RESULTS
        task = SpeakerTask(
            task_id="t-draft",
            session_id=session.session_id,
            role=Role.RECORDER,
            kind=TaskKind.DRAFT,
            phase=Phase.DRAFTING,
            round_kind=RoundKind.FIRST,
            round_no=1,
            topic_id="T1",
            snapshot_ref=session.snapshot_ref,
            input_version=session.input_version,
        )
        session.tasks[task.task_id] = task
        output = SpeakerOutput(
            task_id=task.task_id,
            session_id=session.session_id,
            role=Role.RECORDER,
            kind=TaskKind.DRAFT,
            input_version=session.input_version,
            snapshot_ref=session.snapshot_ref,
            round_no=1,
            topic_id="T1",
            source_seqs=(1,),
            item_refs=("FR-01",),
            draft_content={"schema_version": "1.0", "requirements": [{"id": "FR-01"}]},
            agreements=("首版只做查空闲与预约",),
            alternatives=("按楼层分时段开放",),
            disagreements=("是否支持匿名预约尚未达成一致",),
        )

        self.assertFalse(self.engine.submit_output(session, output).ok)
        output = replace(output, draft_content={"schema_version": "1.0", "requirements": [
            {"id": "FR-01", "text": "预约会议室", "source_seqs": [1]}]})
        decision = self.engine.submit_output(session, output)

        self.assertTrue(decision.ok, decision.code)
        draft = session.current_draft
        self.assertIsNotNone(draft)
        self.assertEqual(draft.agreements, ("首版只做查空闲与预约",))
        self.assertEqual(draft.alternatives, ("按楼层分时段开放",))
        self.assertEqual(draft.disagreements, ("是否支持匿名预约尚未达成一致",))


if __name__ == "__main__":
    unittest.main()
