"""Regression checks for automatic discussion convergence and the shared budget."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest

from backend.discussions.agent_execution import AgentExecution
from backend.discussions.routes import build_service
from backend.initial_drafts.collaboration import DraftEntry, WorkingDraftReview
from backend.platform.config import ModelSettings
from backend.roles.provider import DeepSeekProvider
from discussion_orchestration import (
    Agenda, AgendaItem, DiscussionEngine, Issue, IssueStatus, MessageKind, Role, SessionStatus,
    ReasonCode, RoundKind, Severity, SpeakerOutput, TaskKind, WaitingFor,
)
from discussion_orchestration.enums import DivergenceKind, Phase, Verdict
from discussion_orchestration.models import DraftRevision, ReviewFinding, ReviewResult


def discussion_with_topics(*topics):
    engine = DiscussionEngine()
    session = engine.create_session(session_id=str(uuid4()), project_id=str(uuid4()), idea="保留退款依据")
    session.adaptive_convergence = True
    assert engine.submit_agenda(session, Agenda(summary="支付与退款", items=topics)).ok
    session.tasks.clear()
    session.waiting_for = WaitingFor.HOST_DECISION
    return engine, session


def completed_checks(session, topic):
    session.covered_statements[topic.topic_id] = set(topic.required_roles)
    session.challenged_topics.add(topic.topic_id)



def competing_reviews(engine, session, source):
    batch = engine._begin_round(session, RoundKind.FIRST).tasks
    for task in batch:
        proposals = ()
        if task.role != Role.DESIGNER:
            proposals = ({
                "target_id": "module-payment", "draft_id": "working", "source_seqs": (source,),
                "operation": "update" if task.role == Role.PRODUCT else "delete",
                "proposed_change": "保留收到付款的通知" if task.role == Role.PRODUCT else "删除付款通知",
            },)
        decision = engine.submit_output(session, SpeakerOutput(
            task.task_id, session.session_id, task.role, task.kind, task.input_version,
            task.snapshot_ref, task.round_no, task.topic_id, text="核对付款通知", source_seqs=(source,),
            draft_suggestions=proposals, disposition="suggestion" if proposals else "no_new_input",
        ))
        assert decision.ok, decision.message
    return decision.tasks


def test_repeated_conflict_needs_new_effective_evidence_for_another_peer_check():
    topic = AgendaItem("payment", "支付", "如何恢复")
    engine, session = discussion_with_topics(topic)
    session.focused_collaboration = True
    session.initial_draft = DraftRevision("working", 1, session.input_version, {}, working_schema_version=2)

    peer, = competing_reviews(engine, session, 1)
    assert peer.peer_review_refs == ("module-payment",)
    challenge, = engine.skip_peer_review(session, peer.task_id).tasks
    assert challenge.kind == TaskKind.CHALLENGE
    session.tasks.clear()
    echo = engine._append(session, Role.PRODUCT, MessageKind.STATEMENT, "重复上一轮观察", source_seqs=(1,))
    ordinary, = competing_reviews(engine, session, echo.seq)
    assert ordinary.kind == TaskKind.CHALLENGE
    session.tasks.clear()
    new_evidence = engine._append(session, Role.USER, MessageKind.USER_INPUT, "确认回单须保留通知记录。")
    recheck, = competing_reviews(engine, session, new_evidence.seq)
    assert recheck.peer_review_refs == peer.peer_review_refs
    assert recheck.role == peer.role


def test_two_specialists_can_leave_competing_writes_to_the_challenger():
    topic = AgendaItem("payment", "支付", "如何恢复", required_roles=(Role.PRODUCT, Role.ARCHITECT))
    engine, session = discussion_with_topics(topic)
    session.focused_collaboration = True
    session.initial_draft = DraftRevision("working", 1, session.input_version, {}, working_schema_version=2)

    task, = competing_reviews(engine, session, 1)

    assert task.kind == TaskKind.CHALLENGE
    assert not any(message.role == Role.DESIGNER for message in session.messages)


def discussion_after_replacing_answer():
    topic = AgendaItem("payment", "支付", "如何处理支付失败")
    engine, session = discussion_with_topics(topic)
    prompt = engine.ask_user(session, ("支付失败时怎么处理？",)).seq
    assert engine.note_user_input(session, "支付失败时自动重试。", reply_to_seq=prompt).ok
    replaced = next(message for message in session.messages if message.reply_to_seq == prompt)
    assert engine.note_user_input(session, "支付失败时由用户重试。", reply_to_seq=prompt,
                                  replaces_answer_seq=replaced.seq).ok
    active = next(message for message in session.messages if message.replaces_answer_seq == replaced.seq)
    statements = engine.submit_agenda(session, Agenda(summary="核对恢复约定", items=(topic,))).tasks
    return engine, session, topic, replaced.seq, active.seq, statements


@pytest.mark.parametrize("citation", ("output", "objection"))
def test_challenge_cannot_cite_a_replaced_answer_as_evidence(citation):
    engine, session, topic, replaced, active, statements = discussion_after_replacing_answer()
    for statement in statements:
        decision = engine.submit_output(session, SpeakerOutput(
            statement.task_id, session.session_id, statement.role, statement.kind, statement.input_version,
            statement.snapshot_ref, statement.round_no, statement.topic_id, text="核对失败后恢复流程",
            disposition="no_new_input",
        ))
        assert decision.ok
    challenge, = decision.tasks
    refs = (1, active)
    issue = Issue("recovery", topic.topic_id, Role.CHALLENGER, "银行重复扣款后需要谁发起退款？",
                  Severity.BLOCKING, kind=DivergenceKind.VALUE,
                  source_seqs=(replaced,) if citation == "objection" else refs,
                  user_question="重复扣款后需要谁发起退款？")
    output = SpeakerOutput(
        challenge.task_id, session.session_id, challenge.role, challenge.kind, challenge.input_version,
        challenge.snapshot_ref, challenge.round_no, challenge.topic_id, text="核对需要用户裁决的事项",
        source_seqs=(replaced,) if citation == "output" else refs, raised_issues=(issue,),
    )

    rejected = engine.submit_output(session, output)

    assert not rejected.ok and rejected.code == ReasonCode.CROSS_SESSION_REFERENCE
    assert challenge.task_id in session.tasks
    assert issue.issue_id not in session.issues
    assert any(message.seq == replaced for message in session.messages)

    fresh = replace(output, source_seqs=refs, raised_issues=(replace(issue, source_seqs=refs),))
    assert engine.submit_output(session, fresh).ok
    saved = session.issues[issue.issue_id]
    assert saved.needs_user
    assert set(refs) <= set(saved.source_seqs)


@pytest.mark.parametrize("section", ("requirements", "design_decisions"))
def test_candidate_cannot_freeze_with_nested_replaced_evidence(section):
    engine, session, topic, replaced, active, _ = discussion_after_replacing_answer()
    session.tasks.clear()
    session.waiting_for = WaitingFor.HOST_DECISION
    completed_checks(session, topic)
    relay = engine._append(session, Role.HOST, MessageKind.INTEGRATION, "落实用户发起支付重试",
                           source_seqs=(1, active))
    task, = engine.submit_candidate_draft(session).tasks
    entry = {"id": "retry", "source_seqs": [replaced]}
    output = SpeakerOutput(
        task.task_id, session.session_id, task.role, task.kind, task.input_version,
        task.snapshot_ref, task.round_no, task.topic_id, source_seqs=(active,),
        draft_content={section: [entry]},
    )

    rejected = engine.submit_output(session, output)

    assert not rejected.ok and rejected.code == ReasonCode.CROSS_SESSION_REFERENCE
    assert session.current_draft is None and task.task_id in session.tasks
    entry["source_seqs"] = [1, relay.seq]
    assert engine.submit_output(session, output).ok
    assert session.current_draft.content[section][0]["source_seqs"] == [1, relay.seq]


@pytest.mark.parametrize("section", ("requirements", "design_decisions"))
def test_review_cannot_publish_on_a_legacy_candidate_with_replaced_evidence(section):
    engine, session, _, replaced, active, _ = discussion_after_replacing_answer()
    session.tasks.clear()
    session.status = SessionStatus.REVIEWING
    session.waiting_for = WaitingFor.REVIEW
    historical = DraftRevision("historical", 1, session.input_version - 1, {},
                               source_seqs=(replaced,), current=False, review_id="historical-review")
    session.drafts.append(historical)
    finding = ReviewFinding("retry-check", Severity.MINOR, "retry", "核对重试入口",
                            "重试须由用户发起", source_seqs=(replaced,))
    historical_review = ReviewResult(historical.review_id, session.session_id, historical.draft_id,
                                     historical.input_version, Verdict.REVISE, findings=(finding,))
    session.reviews.append(historical_review)
    relay = engine._append(session, Role.HOST, MessageKind.INTEGRATION, "落实用户发起支付重试",
                           source_seqs=(1, active))
    entry = {"id": "retry", "source_seqs": [replaced]}
    draft = DraftRevision("legacy-candidate", 2, session.input_version, {section: [entry]},
                          source_seqs=(active,), parent_id=historical.draft_id)
    session.drafts.append(draft)
    review = ReviewResult("review", session.session_id, draft.draft_id, session.input_version,
                          Verdict.PASS, source_seqs=(relay.seq,),
                          verified_findings=(replace(finding, source_seqs=(relay.seq,)),))

    rejected = engine.submit_review(session, review)

    assert not rejected.ok and rejected.code == ReasonCode.CROSS_SESSION_REFERENCE
    assert session.status == SessionStatus.REVIEWING and session.reviews == [historical_review]
    entry["source_seqs"] = [1, relay.seq]
    for stale in (replace(review, findings=(finding,), verified_findings=()),
                  replace(review, verified_findings=(finding,))):
        assert engine.submit_review(session, stale).code == ReasonCode.CROSS_SESSION_REFERENCE
    assert engine.submit_review(session, review).ok
    assert historical.source_seqs == (replaced,) and historical.review_id == historical_review.review_id
    assert historical_review.findings[0].source_seqs == (replaced,)


def test_signoff_rejects_an_already_reviewed_legacy_candidate_with_replaced_evidence():
    engine, session, topic, replaced, active, _ = discussion_after_replacing_answer()
    session.tasks.clear()
    completed_checks(session, topic)
    session.status = SessionStatus.AWAITING_CONFIRMATION
    session.waiting_for = WaitingFor.USER_INPUT
    historical = DraftRevision("signed-before-replacement", 1, session.input_version - 1, {},
                               source_seqs=(replaced,), current=False, review_id="historic-review")
    previous_signoff = engine._append(session, Role.USER, MessageKind.DECISION, "签收历史稿",
                                     item_refs=(historical.draft_id, historical.review_id))
    stale = DraftRevision("legacy-candidate", 2, session.input_version,
                          {"requirements": [{"id": "retry", "source_seqs": [replaced]}]},
                          parent_id=historical.draft_id, review_id="legacy-review")
    session.drafts.extend((historical, stale))
    session.reviews.append(ReviewResult(stale.review_id, session.session_id, stale.draft_id,
                                        stale.input_version, Verdict.PASS, source_seqs=(active,)))

    rejected = engine.confirm(session, draft_id=stale.draft_id, input_version=stale.input_version)

    assert not rejected.ok and rejected.code == ReasonCode.CROSS_SESSION_REFERENCE
    assert session.status == SessionStatus.AWAITING_CONFIRMATION
    assert [message for message in session.messages if message.kind == MessageKind.DECISION] == [previous_signoff]
    session.drafts[-1] = replace(stale, content={"requirements": [{"id": "retry", "source_seqs": [active]}]})
    assert engine.confirm(session, draft_id=stale.draft_id, input_version=stale.input_version).ok
    assert historical.source_seqs == (replaced,) and previous_signoff in session.messages


def test_waiting_topics_do_not_move_back_and_forth(tmp_path):
    payment = AgendaItem("payment", "支付", "谁能付款", depends_on=())
    refund = AgendaItem("refund", "退款", "谁能退款", depends_on=())
    engine, session = discussion_with_topics(payment, refund)
    for topic in (payment, refund):
        completed_checks(session, topic)
        issue = Issue(topic.topic_id, topic.topic_id, Role.CHALLENGER, topic.question, Severity.BLOCKING,
                      kind=DivergenceKind.VALUE, needs_user=True, source_seqs=(1,))
        session.issues[issue.issue_id] = issue

    decision = engine.move_to_next_topic(session)

    assert not decision.ok and session.topic_id == payment.topic_id
    assert {i.issue_id for i in session.open_issues()} == {"payment", "refund"}
    service = build_service(tmp_path / "wait.sqlite3")
    service.repo.create_session(session, agent_mode="simulation")
    asyncio.run(AgentExecution(ModelSettings("simulation", "fixture", "")).run(service, session.session_id))
    saved, _ = service.repo.load_state(session.session_id)
    assert saved.status == SessionStatus.CLARIFYING
    assert saved.waiting_for == WaitingFor.USER_INPUT
    assert {i.issue_id for i in saved.open_issues()} == {"payment", "refund"}


@pytest.mark.parametrize(("new_summary", "refs"), [
    ("恢复后应核对支付状态。", ()),
    ("系统重启后检查款项是否到账", ("module-payment",)),
])
def test_echoed_role_evidence_does_not_dispatch_the_same_response_again(new_summary, refs):
    engine, session = discussion_with_topics(AgendaItem("payment", "支付", "如何恢复"))
    first = Issue("first", "payment", Role.CHALLENGER, "恢复后应核对支付状态", Severity.MAJOR,
                  source_seqs=(1,), closure_condition="通过断点注入验证", draft_refs=refs)
    session.issues[first.issue_id] = first
    assert engine.name_responses(session, {Role.ARCHITECT: ("first",)}).tasks

    # The model gives the same advice with a new message and issue ID, still citing the original fact.
    echo = engine._append(session, Role.ARCHITECT, MessageKind.RESPONSE, first.summary, source_seqs=(1,))
    session.issues["first"] = replace(first, status=IssueStatus.ANSWERED, response_seq=echo.seq)
    repeated = replace(first, issue_id="repeated", summary=new_summary, source_seqs=(echo.seq,))
    session.issues[repeated.issue_id] = repeated
    session.tasks.clear()
    session.waiting_for = WaitingFor.HOST_DECISION
    decision = engine.name_responses(session, {Role.ARCHITECT: ("repeated",)})

    assert not decision.tasks
    assert session.status == SessionStatus.CLARIFYING
    assert session.messages[-1].issue_ids == ("repeated",)
    assert engine.note_user_input(session, "恢复演练出现了重复扣款", substantive=True).ok


def test_changed_working_acceptance_allows_a_focused_response_with_the_same_user_source():
    target = "module-payment"
    engine, session = discussion_with_topics(AgendaItem("payment", "支付", "如何恢复"))
    first = Issue("first", "payment", Role.CHALLENGER, "恢复后应核对支付状态", Severity.MAJOR,
                  source_seqs=(1,), closure_condition="通过断点注入验证", draft_refs=(target,))
    session.issues[first.issue_id] = first
    content = {"content": {"modules": [{"id": target, "acceptance_criteria": ["状态一致"]}]}}
    session.initial_draft = DraftRevision("working", 0, session.input_version, content,
                                          current=False, working_schema_version=2)
    assert engine.name_responses(session, {Role.ARCHITECT: ("first",)}).tasks

    session.tasks.clear()
    session.waiting_for = WaitingFor.HOST_DECISION
    revised = {"content": {"modules": [{"id": target, "acceptance_criteria": ["恢复后没有重复扣款"]}]}}
    session.initial_draft = replace(session.initial_draft, content=revised,
                                    working_changes={"touched_target_ids": [target]})
    session.issues["first"] = replace(first, status=IssueStatus.ANSWERED)
    session.issues["next"] = replace(first, issue_id="next")

    decision = engine.name_responses(session, {Role.ARCHITECT: ("next",)})

    assert decision.ok and len(decision.tasks) == 1
    assert decision.tasks[0].issue_ids == ("next",)


def test_independent_finding_allows_one_focused_response_with_the_same_user_source():
    target = "module-payment"
    engine, session = discussion_with_topics(AgendaItem("payment", "支付", "如何恢复"))
    issue = Issue("first", "payment", Role.CHALLENGER, "恢复后应核对支付状态", Severity.MAJOR,
                  source_seqs=(1,), closure_condition="通过断点注入验证", draft_refs=(target,))
    session.issues[issue.issue_id] = issue
    assert engine.name_responses(session, {Role.ARCHITECT: (issue.issue_id,)}).tasks
    issue.status = IssueStatus.ANSWERED
    finding = ReviewFinding("finding", Severity.MAJOR, target, "冻结稿没有恢复步骤", "注明何时锁定款项",
                            source_seqs=(1,))
    review = ReviewResult("review", session.session_id, "draft", session.input_version, Verdict.REVISE,
                          findings=(finding,))

    for ordinal in range(2):
        session.tasks.clear()
        session.waiting_for = WaitingFor.HOST_DECISION
        session.reviews.append(replace(review, review_id=f"review-{ordinal}"))
        message = engine._append(session, Role.REVIEWER, MessageKind.REVIEW, "独立评审发现缺项",
                                 item_refs=(target,), source_seqs=(1,))
        next_issue = replace(issue, issue_id=f"next-{ordinal}", source_seqs=(message.seq,), status=IssueStatus.OPEN)
        session.issues[next_issue.issue_id] = next_issue
        decision = engine.name_responses(session, {Role.ARCHITECT: (next_issue.issue_id,)})
        next_issue.status = IssueStatus.ANSWERED

        if ordinal == 0:
            assert decision.tasks
        else:
            assert not decision.tasks
            assert session.waiting_for == WaitingFor.USER_INPUT


def test_automatic_topic_switches_share_the_step_limit(tmp_path):
    payment = AgendaItem("payment", "支付", "确认支付结果", depends_on=())
    refund = AgendaItem("refund", "退款", "谁能退款", depends_on=())
    _, session = discussion_with_topics(payment, refund)
    for topic in (payment, refund):
        completed_checks(session, topic)
    dispute = Issue("dispute", refund.topic_id, Role.CHALLENGER, refund.question, Severity.BLOCKING,
                    kind=DivergenceKind.VALUE, needs_user=True, source_seqs=(1,))
    session.issues[dispute.issue_id] = dispute
    service = build_service(tmp_path / "steps.sqlite3")
    service.repo.create_session(session, agent_mode="simulation")
    execution = AgentExecution(ModelSettings("simulation", "fixture", ""))
    execution.MAX_AUTO_BATCHES = 1

    asyncio.run(execution.run(service, session.session_id))
    saved, _ = service.repo.load_state(session.session_id)

    assert saved.status == SessionStatus.PAUSED
    assert saved.topic_id == refund.topic_id
    assert saved.issues[dispute.issue_id].needs_user


def optional_review_fixture(tmp_path, module_count):
    topic = AgendaItem("payment", "支付", "如何恢复")
    _, session = discussion_with_topics(topic)
    service = build_service(tmp_path / "sections.sqlite3")
    execution = AgentExecution(ModelSettings("real", "deepseek-flash", "mock-key"))
    job = execution._job(session, session.messages, "保留退款依据", "architect", "statement", topic.topic_id)
    modules = [{"id": f"module-{n}"} for n in range(module_count)]
    session.initial_draft = DraftRevision("working", 0, session.input_version, {"content": {"modules": modules}},
                                          current=False, working_schema_version=2)
    provider = DeepSeekProvider(api_key="mock-key", model="deepseek-flash")
    return session, lambda: execution._can_review_optionally(service, session, job, provider)


def test_optional_review_reserves_modules_drafting_and_review(tmp_path):
    session, allowed = optional_review_fixture(tmp_path, 4)
    session.call_budget = 17
    assert not allowed()
    session.call_budget = 18
    assert not allowed()  # 17 mandatory calls and a continuation page.
    session.call_budget = 20
    assert not allowed()  # One recoverable retry in each segmented stage.
    session.call_budget = 21
    assert allowed()


def test_optional_review_reserves_each_known_inherited_requirement_page(tmp_path):
    session, allowed = optional_review_fixture(tmp_path, 4)
    session.call_budget = 21
    inherited = [{"id": f"REQ-{index}", "module_ids": ["module-0"]} for index in range(8)]
    session.drafts.append(DraftRevision("candidate", 1, session.input_version, {"requirements": inherited}))
    assert allowed()

    inherited.append({"id": "REQ-8", "module_ids": ["module-0"]})
    assert not allowed()  # The ninth inherited requirement needs its own page.
    session.call_budget = 22
    assert allowed()


def test_optional_review_reserves_global_inherited_pages_without_a_parent(tmp_path):
    session, allowed = optional_review_fixture(tmp_path, 4)
    inherited = [
        {"id": f"REQ-{index}", "module_ids": [f"module-{index // 8}"] if index < 32 else []}
        for index in range(40)
    ]
    session.drafts.append(DraftRevision("previous", 1, session.input_version, {"requirements": inherited}))
    session.call_budget = 24
    assert not allowed()  # Without a selected parent, all 40 IDs can enter the global pages.
    session.call_budget = 25
    assert allowed()


def test_optional_review_reserves_segmented_review_for_small_module_index(tmp_path):
    session, allowed = optional_review_fixture(tmp_path, 2)
    session.call_budget = 16
    inherited = [{"id": f"REQ-{index}"} for index in range(36)]
    session.drafts.append(DraftRevision("candidate", 1, session.input_version, {"requirements": inherited}))
    assert allowed()

    inherited.append({"id": "REQ-36"})
    assert not allowed()  # Same drafting page count, but two more module reviews and review retry headroom.
    session.call_budget = 17
    assert allowed()


def test_optional_review_reserves_tokens_for_segmented_page_and_retry_headroom(tmp_path):
    session, allowed = optional_review_fixture(tmp_path, 4)
    session.token_budget = 210_000  # Above the old minimum and below the page/retry reserve.
    assert not allowed()
    session.token_budget = 300_000
    assert allowed()


@pytest.mark.parametrize("requirements", [
    None,
    [None, {}, {"id": "legacy", "module_ids": None}],
    [{"id": "legacy", "module_ids": ["module-0"], "scope": []}],
])
def test_optional_review_can_estimate_legacy_candidate_without_scope_metadata(tmp_path, requirements):
    session, allowed = optional_review_fixture(tmp_path, 4)
    session.call_budget = 21
    session.drafts.append(DraftRevision("legacy", 1, session.input_version, {"requirements": requirements}))
    assert allowed()


def test_optional_review_retry_cannot_spend_required_calls(tmp_path, monkeypatch):
    topic = AgendaItem("payment", "支付", "如何恢复", required_roles=(Role.ARCHITECT,))
    engine, session = discussion_with_topics(topic)
    # A focused peer task is dispatched in the normal statement phase.
    decision = engine._enter_phase(session, Phase.STATEMENTS)
    task, = decision.tasks
    task = replace(task, peer_review_refs=("module-payment",))
    session.tasks[task.task_id] = task
    session.call_budget = 5  # One optional attempt and four estimated mandatory calls.

    service = build_service(tmp_path / "optional.sqlite3")
    service.repo.create_session(session, agent_mode="real")
    execution = AgentExecution(ModelSettings("real", "deepseek-flash", "mock-key"))
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(503)

    def provider(**args):
        return DeepSeekProvider(**args, transport=httpx.MockTransport(respond))

    monkeypatch.setattr("backend.discussions.agent_execution.DeepSeekProvider", provider)
    owner = "test-owner"
    assert service.repo.claim_run(session.session_id, "real", owner, 120)
    projection = WorkingDraftReview(draft_id="draft-payment", revision=1, product_name="支付",
                                    topic_refs=("module-payment",), goals=(), constraints=(), assumptions=(),
                                    entries=(DraftEntry(target_id="module-payment", section="modules", content={}),))
    job = execution._job(session, session.messages, "保留退款依据", "architect", "statement", topic.topic_id,
                         task=task, working_projection=projection)
    monkeypatch.setattr(execution, "_jobs", lambda current: [job] if task.task_id in current.tasks else [])
    asyncio.run(execution._drive(service, session.session_id, owner))
    saved, _ = service.repo.load_state(session.session_id)

    assert len(calls) == service.repo.charged_model_calls(session.session_id) == 1
    assert saved.phase == Phase.CHALLENGE
    assert task.task_id not in saved.tasks


def test_legacy_scoring_does_not_claim_new_coverage_for_unassigned_tradeoffs():
    engine, session = discussion_with_topics(AgendaItem("payment", "支付", "如何恢复"))
    issue = Issue("open-tradeoff", "payment", Role.CHALLENGER, "恢复取舍", Severity.MAJOR,
                  kind=DivergenceKind.TRADEOFF, source_seqs=(1,), closure_condition="比较恢复方案")
    session.issues[issue.issue_id] = issue
    task, = engine._dispatch_scoring(session, ()).tasks

    job, = AgentExecution(ModelSettings("simulation", "deepseek-flash", ""))._jobs(session)

    assert task.issue_ids == ()
    assert job.kind == "scoring"
    assert not job.request.issues


def test_optional_review_accounts_for_user_evidence_in_both_required_stages(tmp_path):
    topic = AgendaItem("payment", "交易", "如何验收")
    _, session = discussion_with_topics(topic)
    service = build_service(tmp_path / "reserve.sqlite3")
    execution = AgentExecution(ModelSettings("real", "deepseek-flash", "mock-key"))
    session.messages[0] = replace(session.messages[0], text="禁止跨租户检索。" * 1800)
    job = execution._job(session, session.messages, session.messages[0].text, "architect", "statement", topic.topic_id)
    provider = DeepSeekProvider(api_key="mock-key", model="deepseek-flash")
    from backend.roles.prompt_builder import estimate_prompt_tokens
    from backend.roles.contracts import build_messages
    quote = estimate_prompt_tokens(build_messages(job.request)) + provider.output_budget(job.request)
    session.token_budget = quote + 50_000
    assert not execution._can_review_optionally(service, session, job, provider)
    session.token_budget = quote + 220_000
    assert execution._can_review_optionally(service, session, job, provider)


def test_repeated_question_keeps_both_issue_ids_and_decision_scope():
    from backend.discussions.codec import dump_session, load_session
    engine, s = discussion_with_topics(AgendaItem("time", "时间", "哪个时段"))
    for key in ("A", "B"):
        s.issues[key] = Issue(key, "time", Role.PRODUCT, "候选范围", Severity.MAJOR, DivergenceKind.VALUE,
                              source_seqs=(1,), user_question="是否允许跨日？")
        s.issues[key].user_decision_scope = "product_scope"
    assert engine.ask_user(s, ("是否允许跨日？", "是否允许跨日?", "是否允许跨房间？"), ("A", "B")).ok
    saved = load_session(dump_session(s))
    assert saved.messages[-1].clarification_questions == ("是否允许跨日？", "是否允许跨房间？")
    assert saved.messages[-1].issue_ids == ("A", "B")
    assert saved.issues["B"].user_decision_scope == "product_scope"


@pytest.mark.parametrize("mode,expected", [
    ("local", {"A"}), ("interface", set()), ("global", set()), ("new_dependency", set()), ("unbound", set()),
    ("evidence_changed", set()), ("missing_proof", set()), ("pending", set()), ("replaced", set()),
])
def test_local_answer_reuses_only_attested_unchanged_completed_topics(mode, expected):
    from backend.discussions.codec import dump_session, load_session
    items = tuple(AgendaItem(t, t, "检查模块", required_roles=(Role.PRODUCT,), draft_refs=(t,),
                             depends_on=("B",) if t == "D" else ()) for t in "ABD")
    engine, s = discussion_with_topics(*items)
    def outline(version, modules, **fields):
        return DraftRevision(f"work-{version}", 0, version, {
            "content": {"modules": modules, **fields}, "session_id": s.session_id, "snapshot_ref": s.snapshot_ref,
            "generation_strategy": "incremental"}, current=False, working_schema_version=2,
            parent_id="work-1" if version == 2 else None, quality_gate_result={"can_publish": True})

    modules = [{"id": t, "text": "初始要求", "source_seqs": [1]} for t in "ABD"]
    s.initial_draft = outline(1, modules)
    for item in items:
        completed_checks(s, item)
        if item.topic_id == "B":
            continue
        s.closed_topics.add(item.topic_id)
        for role, kind in ((Role.PRODUCT, MessageKind.STATEMENT), (Role.CHALLENGER, MessageKind.CHALLENGE),
                           (Role.HOST, MessageKind.INTEGRATION)):
            if mode != "missing_proof" or kind != MessageKind.CHALLENGE:
                engine._append(s, role, kind, "已检查", source_seqs=(1,), topic_id=item.topic_id)
    s.topic_id = "B"
    if mode == "pending":
        s.issues["open"] = Issue("open", "A", Role.PRODUCT, "待核实", Severity.BLOCKING)
    s.issues["choice"] = Issue("choice", "B", Role.PRODUCT, "文案", Severity.MAJOR, DivergenceKind.VALUE,
                               source_seqs=(1,), draft_refs=() if mode == "unbound" else ("B",))
    assert engine.ask_user(s, ("空状态用什么文案？",), ("choice",)).ok
    prompt = s.last_seq
    if mode == "replaced":
        engine._append(s, Role.USER, MessageKind.USER_INPUT, "旧文案", reply_to_seq=prompt)
    assert engine.note_user_input(s, "空状态展示暂无可用记录", reply_to_seq=prompt,
                                  replaces_answer_seq=s.last_seq if mode == "replaced" else None).ok
    s = load_session(dump_session(s))
    changed = [dict(m) for m in modules]
    changed[1].update(text="暂无可用记录", source_seqs=[1, s.last_seq-1])
    if mode == "interface":
        changed[1]["interfaces"] = ["公开完整用户信息"]
    if mode == "new_dependency":
        changed[0]["depends_on"] = ["B"]
    if mode == "evidence_changed":
        changed[0]["source_seqs"] = [s.last_seq-1]
    new = outline(2, changed, **({"constraints": [{"id": "global"}]} if mode == "global" else {}))
    result = engine.submit_agenda(s, Agenda(summary="更新", items=items, working_draft=new))
    assert result.ok, result.message
    assert s.closed_topics == expected
    assert s.challenged_topics == expected
    assert set(s.covered_statements) == expected
    assert all(task.input_version == 2 and task.topic_id not in expected for task in result.tasks)
    assert s.topic_id == ("B" if expected else "A")
    if expected:
        assert set(s.topic_evidence["A"]) == {m.seq for m in s.messages if m.topic_id=="A"
                                              and m.kind in {MessageKind.STATEMENT, MessageKind.CHALLENGE,
                                                             MessageKind.INTEGRATION}}
        assert "D" not in s.closed_topics


def test_challenger_sees_only_unresolved_questions_from_the_selected_statement():
    engine, s = discussion_with_topics(AgendaItem("time", "预约", "确认范围"))
    m = replace(s.messages[-1], role=Role.ARCHITECT, kind=MessageKind.STATEMENT, issue_ids=("Q", "old"))
    for key in m.issue_ids:
        s.issues[key] = Issue(key, "time", Role.ARCHITECT, "候选范围", Severity.MAJOR, DivergenceKind.VALUE,
                              input_version=s.input_version, source_seqs=(1, m.seq), user_question="允许跨部门吗？")
    s.issues["old"].status = IssueStatus.CLOSED
    notes = AgentExecution._message_analysis(m, pending=s.issues)
    from backend.roles.contracts import build_messages
    s.messages[-1] = m
    job = AgentExecution._job(s, list(s.messages), s.messages[0].text, "challenger", "challenge", "time")
    prompt = build_messages(job.request)
    selected = next(row for row in job.request.messages if row.seq == m.seq)
    assert selected.analysis == notes
    assert notes["open_user_questions"] == ["允许跨部门吗？"]
    assert "允许跨部门吗？" in prompt[-1]["content"]
    assert "open_user_questions" not in (AgentExecution._message_analysis(m) or {})
    s.issues["Q"].input_version += 1
    assert "open_user_questions" not in (AgentExecution._message_analysis(m, pending=s.issues) or {})
