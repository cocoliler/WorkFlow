"""收敛打分测试：五维加权、权衡分歧强制打分、评分卡落库与可追溯。"""

from __future__ import annotations

import unittest
from dataclasses import replace

from discussion_orchestration import (
    Agenda,
    AgendaItem,
    DivergenceKind,
    DiscussionEngine,
    Issue,
    MessageKind,
    OptionScore,
    Phase,
    ReasonCode,
    Role,
    Scorecard,
    ScoreDimension,
    SessionStatus,
    Severity,
    SpeakerOutput,
    TaskKind,
    WaitingFor,
    draft_blockers,
)
from discussion_orchestration.models import OptionStance
from discussion_orchestration.scoring import rank_options, validate
from discussion_orchestration.validation import validate_assignments

IDEA = "名称：会议室预约。用户：行政人员。目标：预约会议室。"


def build_session(engine: DiscussionEngine):
    session = engine.create_session(session_id="s-score", project_id="p-score", idea=IDEA)
    agenda = Agenda(
        summary="明确首版范围",
        items=(AgendaItem(topic_id="T1", title="预约与冲突", question="如何避免重复预约？"),),
    )
    decision = engine.submit_agenda(session, agenda)
    assert decision.ok, decision.code
    # 首轮发言与质疑视为已完成，直接进入主持人调度。
    session.tasks.clear()
    session.waiting_for = WaitingFor.HOST_DECISION
    item = session.current_item()
    session.covered_statements = {item.topic_id: set(item.required_roles)}
    session.challenged_topics = {item.topic_id}
    return session


def tradeoff_issue(session) -> Issue:
    return Issue(
        issue_id="I-T",
        topic_id=session.topic_id,
        raised_by=Role.CHALLENGER,
        summary="按楼层分时段开放，还是全量开放",
        severity=Severity.MAJOR,
        kind=DivergenceKind.TRADEOFF,
        source_seqs=(1,),
        input_version=session.input_version,
    )


def scorecard(rationale: str = "优先用户价值") -> Scorecard:
    return Scorecard(
        options=(
            OptionScore(option_id="A", title="全量开放", covered_issue_ids=("I-T",), scores={
                ScoreDimension.USER_VALUE: 5, ScoreDimension.FEASIBILITY: 4,
                ScoreDimension.COST: 3, ScoreDimension.DIFFERENTIATION: 3, ScoreDimension.RISK: 3,
            }),
            OptionScore(option_id="B", title="按楼层分时段开放", scores={
                ScoreDimension.USER_VALUE: 3, ScoreDimension.FEASIBILITY: 5,
                ScoreDimension.COST: 5, ScoreDimension.DIFFERENTIATION: 2, ScoreDimension.RISK: 4,
            }),
        ),
        rationale=rationale,
    )


class ScoringMathTest(unittest.TestCase):
    def test_weighted_ranking_is_deterministic(self) -> None:
        ranked = rank_options(scorecard().options)

        self.assertEqual([item.option_id for item in ranked], ["A", "B"])
        self.assertEqual([item.rank for item in ranked], [1, 2])
        self.assertAlmostEqual(ranked[0].total, 3.85, places=2)
        self.assertAlmostEqual(ranked[1].total, 3.80, places=2)

    def test_invalid_scores_are_rejected(self) -> None:
        bad = Scorecard(options=(
            OptionScore(option_id="A", title="A", scores={ScoreDimension.USER_VALUE: 6}),
            OptionScore(option_id="B", title="B", scores={ScoreDimension.USER_VALUE: 1}),
        ))

        problem = validate(bad.options, bad.weights)

        self.assertIsNotNone(problem)
        self.assertEqual(problem[0], ReasonCode.INVALID_SCORECARD)


class TradeoffScoringFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = DiscussionEngine()
        self.session = build_session(self.engine)
        self.session.issues["I-T"] = tradeoff_issue(self.session)

    def test_tradeoff_issue_cannot_be_named(self) -> None:
        problem = validate_assignments(self.session, {Role.PRODUCT: ("I-T",)})

        self.assertIsNotNone(problem)
        self.assertEqual(problem[0], ReasonCode.SCORING_REQUIRED)
        # 权衡分歧本身不阻断成稿门禁的结构项，但成稿前必须先打分。
        self.assertNotIn(ReasonCode.VALUE_DIVERGENCE_UNRESOLVED, draft_blockers(self.session))

    def test_draft_request_dispatches_scoring_task(self) -> None:
        decision = self.engine.submit_candidate_draft(self.session)

        self.assertTrue(decision.ok, decision.code)
        self.assertEqual(decision.detail["scoring_required"], True)
        self.assertEqual([task.kind for task in decision.tasks], [TaskKind.SCORING])
        self.assertEqual(decision.tasks[0].role, Role.HOST)
        self.assertEqual(self.session.waiting_for, WaitingFor.ROLE_RESULTS)

    def test_scorecard_is_recorded_and_draft_references_it(self) -> None:
        dispatched = self.engine.submit_candidate_draft(self.session)
        task = dispatched.tasks[0]
        output = SpeakerOutput(
            task_id=task.task_id,
            session_id=self.session.session_id,
            role=Role.HOST,
            kind=TaskKind.SCORING,
            input_version=self.session.input_version,
            snapshot_ref=self.session.snapshot_ref,
            round_no=task.round_no,
            topic_id=task.topic_id,
            text="按五维打分",
            source_seqs=(1,),
            scorecard=scorecard(),
        )

        scored = self.engine.submit_output(self.session, output)

        self.assertTrue(scored.ok, scored.code)
        self.assertEqual(len(self.session.scorecards), 1)
        self.assertAlmostEqual(self.session.scorecards[0].weights[ScoreDimension.USER_VALUE], 0.30, places=2)
        self.assertEqual(self.session.issues["I-T"].status.value, "open")
        self.assertEqual(self.session.waiting_for, WaitingFor.ROLE_RESULTS)
        self.assertTrue(scored.tasks)
        for stance_task in scored.tasks:
            self.assertTrue(all(seq < self.session.messages[-1].seq for seq in stance_task.message_seqs))
            stance = replace(output, task_id=stance_task.task_id, role=stance_task.role, kind=TaskKind.STANCE,
                             scorecard=None, stances=tuple(
                                 OptionStance(option.option_id, "conditional", "需明确验证条件", (1,))
                                 for option in self.session.scorecards[0].options
                             ))
            self.assertTrue(self.engine.submit_output(self.session, stance).ok)
        self.assertEqual(self.session.waiting_for, WaitingFor.HOST_DECISION)
        self.assertEqual(set(self.session.scorecards[0].stances), {task.role for task in scored.tasks})
        self.assertEqual(self.session.chosen_option_id, "A")
        self.assertEqual(self.session.issues["I-T"].status.value, "closed")
        self.assertIn("采纳 A", self.session.messages[-1].text)

        drafting = self.engine.submit_candidate_draft(self.session)

        self.assertTrue(drafting.ok, drafting.code)
        self.assertEqual([task.kind for task in drafting.tasks], [TaskKind.DRAFT])
        self.assertEqual(self.session.status, SessionStatus.DISCUSSING)
        self.assertEqual(self.session.phase, Phase.DRAFTING)

    def test_bad_scorecard_is_rejected_without_side_effects(self) -> None:
        dispatched = self.engine.submit_candidate_draft(self.session)
        task = dispatched.tasks[0]
        broken = Scorecard(options=(
            OptionScore(option_id="A", title="A", scores={ScoreDimension.USER_VALUE: 9}),
            OptionScore(option_id="A", title="B", scores={ScoreDimension.USER_VALUE: 1}),
        ))
        output = SpeakerOutput(
            task_id=task.task_id,
            session_id=self.session.session_id,
            role=Role.HOST,
            kind=TaskKind.SCORING,
            input_version=self.session.input_version,
            snapshot_ref=self.session.snapshot_ref,
            round_no=task.round_no,
            topic_id=task.topic_id,
            text="错误评分",
            source_seqs=(1,),
            scorecard=broken,
        )

        rejected = self.engine.submit_output(self.session, output)

        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.code, ReasonCode.INVALID_SCORECARD)
        self.assertEqual(self.session.scorecards, [])
        self.assertIsNone(self.session.chosen_option_id)

    def test_scoring_excludes_conflicted_option_and_keeps_uncovered_tradeoff(self):
        session = self.session
        other = replace(session.issues["I-T"], issue_id="I-other", summary="保留多长审计历史")
        session.issues[other.issue_id] = other
        base = scorecard()
        high, low = base.options
        high = replace(high, constraint_source_seqs=(1,), covered_issue_ids=("I-T", "I-other"))
        low = replace(low, covered_issue_ids=("I-T",))
        session.scorecards.append(replace(base, topic_id=session.topic_id, options=(high, low)))
        result = self.engine._complete_scoring(session)
        self.assertTrue(result.ok, result.code)
        self.assertEqual(session.chosen_option_id, "B")
        self.assertEqual(session.issues["I-T"].status.value, "closed")
        self.assertEqual(other.status.value, "open")

    def test_scoring_only_defers_reversible_uncovered_choice_with_evidence(self):
        session = self.session
        reversible = replace(session.issues["I-T"], issue_id="impl", severity=Severity.MINOR,
                             summary="内部缓存实现", proposed_resolution="先使用现有缓存", reopen_if="性能不达标",
                             source_seqs=(1,), draft_refs=())
        session.issues["impl"] = reversible
        for name in ("other", "second"):
            session.issues[name] = replace(reversible, issue_id=name, user_question="保存多久？")
        session.scorecards.append(replace(scorecard(), topic_id=session.topic_id))
        self.assertTrue(self.engine._complete_scoring(session).ok)
        self.assertEqual(reversible.status.value, "deferred")
        self.assertEqual(session.messages[-1].clarification_questions, ("保存多久？",))
        self.assertEqual(set(session.messages[-1].issue_ids), {"other", "second"})
        self.assertIn("性能不达标", session.messages[-2].text)
        self.assertIsNone(reversible.closed_by_seq)

    def test_uncovered_tradeoff_asks_about_the_complete_decision(self):
        issue = self.session.issues["I-T"]
        issue.summary = "生成引用时需要验证租户与可见性。" * 12 + "旧引用被删除后能否跳到新版？"
        issue.proposed_resolution = "返回统一不可访问提示，不跳转。"
        high, low = scorecard().options
        self.session.scorecards.append(replace(scorecard(), topic_id=self.session.topic_id, options=(
            replace(high, constraint_source_seqs=(1,)), replace(low, constraint_source_seqs=(1,)))))
        self.assertTrue(self.engine._complete_scoring(self.session).ok)
        question, = self.session.messages[-1].clarification_questions
        self.assertIn("旧引用被删除后能否跳到新版", question)
        self.assertIn(issue.proposed_resolution, question)
        self.assertTrue(issue.needs_user)

    def test_scoring_can_cite_still_effective_user_constraint_after_user_supplement(self):
        session = self.session
        session.input_version = 2
        session.issues["I-T"].input_version = 2
        self.engine._append(session, Role.USER, MessageKind.USER_INPUT, "补充时段规则，沿用首版边界")
        task, = self.engine.submit_candidate_draft(session).tasks
        self.assertNotIn(1, task.message_seqs)
        card = scorecard()
        high, low = card.options
        output = SpeakerOutput(
            task.task_id, session.session_id, task.role, task.kind, task.input_version,
            task.snapshot_ref, task.round_no, task.topic_id, text="旧边界仍然有效",
            source_seqs=(1,), scorecard=replace(card, options=(replace(high, constraint_source_seqs=(1,)), low)),
        )
        decision = self.engine.submit_output(session, output)
        self.assertTrue(decision.ok, decision.message)

    def test_specialist_can_exclude_an_option_with_a_user_hard_constraint(self):
        session = self.session
        user_rule = self.engine._append(session, Role.USER, MessageKind.USER_INPUT, "必须按楼层限制访问权限。")
        task, = self.engine.submit_candidate_draft(session).tasks
        high, low = scorecard().options
        low = replace(low, covered_issue_ids=("I-T",))
        high = replace(high, scores={dimension: 5 for dimension in ScoreDimension})
        output = SpeakerOutput(task.task_id, session.session_id, task.role, task.kind, task.input_version,
                               task.snapshot_ref, task.round_no, task.topic_id, text="评分",
                               scorecard=replace(scorecard(), options=(high, low)), source_seqs=(user_rule.seq,))
        decision = self.engine.submit_output(session, output)
        self.assertTrue(decision.ok, decision.message)
        for index, stance_task in enumerate(decision.tasks):
            # 通过公开提交流程验证高分不会抵消有用户依据的冲突。
            conflict = OptionStance("A", "oppose", "全量开放违反楼层限制", source_seqs=(user_rule.seq,),
                                    score_dimension=ScoreDimension.RISK,
                                    constraint_source_seqs=(user_rule.seq,) if index == 0 else ())
            other = OptionStance("B", "support", "保留楼层权限", source_seqs=(user_rule.seq,))
            submitted = replace(output, task_id=stance_task.task_id, role=stance_task.role, kind=TaskKind.STANCE,
                                scorecard=None, stances=(conflict, other))
            self.assertTrue(self.engine.submit_output(session, submitted).ok)
        self.assertEqual(session.chosen_option_id, "B")
        self.assertEqual(session.scorecards[-1].options[0].constraint_source_seqs, (user_rule.seq,))


if __name__ == "__main__":
    unittest.main()
