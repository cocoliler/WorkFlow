"""通过持久化讨论验证 Host 的可选分流。"""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.discussions.agent_execution import AgentExecution
from backend.discussions.routes import build_service, create_app
from backend.initial_drafts.contracts import WorkingDraft, working_draft_id
from backend.platform.config import ModelSettings
from backend.roles.contracts import RoleRequest
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.runner import RoleRunner
from backend.roles.simulation import SimulationProvider
from discussion_orchestration import (
    Agenda, AgendaItem, DiscussionEngine, Issue, IssueStatus, MessageKind, Phase, Role, SessionStatus, Severity,
    SpeakerOutput, WaitingFor,
)


@pytest.fixture
def host_context():
    engine = DiscussionEngine()
    idea = "目标：完成访客登记。硬性约束：只在本机保存凭证。"
    correction = "凭证必须保留七天。"
    session = engine.create_session(session_id="host-context", project_id="visitors", idea=idea)
    outdated = engine._append(session, Role.USER, MessageKind.USER_INPUT, "凭证保留三天。")
    valid = engine._append(session, Role.USER, MessageKind.USER_INPUT, correction, replaces_answer_seq=outdated.seq)
    item = AgendaItem("receipt", "收据", "怎样核对办理结果", draft_refs=("receipt",))
    engine.submit_agenda(session, Agenda("办理记录", (item,)))
    origin = engine._append(session, Role.CHALLENGER, MessageKind.CHALLENGE, "处理结果还缺少凭证。",
                            topic_id=item.topic_id, issue_ids=("receipt-lost",))
    decision = engine._append(session, Role.HOST, MessageKind.DECISION, "保留人工核对入口。",
                              topic_id=item.topic_id, item_refs=("receipt",), source_seqs=(valid.seq,))
    unrelated = engine._append(session, Role.DESIGNER, MessageKind.STATEMENT, "调整员工头像。", topic_id="profile")
    version = {"id": "policy", "version": 1}
    working = WorkingDraft(
        session_id=session.session_id, draft_id=working_draft_id(session.session_id, 1, 1),
        revision=1, input_version=1, source_seqs=(1, valid.seq), template_ref=version, policy_ref=version,
        created_at="2026-01-01T00:00:00Z",
        content={"product_name": "访客登记", "goals": [
            {"id": "registered", "text": "完成访客登记", "status": "confirmed", "source_seqs": [1]},
        ], "constraints": [
            {"id": "local", "text": "只在本机保存凭证", "origin": "user", "source_seqs": [1]},
            {"id": "retention", "text": correction, "origin": "user", "source_seqs": [valid.seq]},
        ], "modules": [
            {"id": "visit", "name": "登记", "text": "保存登记流水", "status": "proposed", "source_seqs": [1]},
            {"id": "receipt", "name": "收据", "text": "打印凭证", "status": "proposed", "depends_on": ["visit"],
             "source_seqs": [1]},
            {"id": "profile", "name": "档案", "text": "管理头像", "status": "proposed", "source_seqs": [unrelated.seq]},
        ]},
    )
    session.initial_draft = working.as_working_revision()
    issue = Issue("receipt-lost", item.topic_id, Role.CHALLENGER, "处理结果还缺少凭证。",
                  Severity.MAJOR, source_seqs=(origin.seq,), draft_refs=("receipt",),
                  closure_condition="确认何种凭证可证明操作完成。")
    return session, item, issue, (1, valid.seq, origin.seq, decision.seq)


def test_host_decision_carries_effective_user_input_and_scoped_working_evidence(host_context):
    session, item, issue, expected = host_context
    request = AgentExecution._host_decision_job(session, item, issue, {"product": [issue.issue_id]}).request

    assert request.user_input == "目标：完成访客登记。硬性约束：只在本机保存凭证。\n凭证必须保留七天。"
    assert request.topic == "收据｜怎样核对办理结果"
    assert request.working_review.draft_id == session.initial_draft.draft_id
    assert request.working_review.revision == 1
    assert [entry.target_id for entry in request.working_review.goals] == ["registered"]
    assert [entry.target_id for entry in request.working_review.constraints] == ["local", "retention"]
    assert request.working_review.target_ids == {"registered", "local", "retention", "receipt", "visit"}
    assert {message.seq for message in request.messages} == set(expected)
    assert set(request.protected_source_seqs) == set(expected)
    assert request.issues[0].source_seqs == list(issue.source_seqs)
    assert request.issues[0].closure_condition == issue.closure_condition


def test_reregistering_same_issue_does_not_create_another_host_task(host_context):
    session, item, issue, _ = host_context

    def task_id(issue):
        return AgentExecution._host_decision_job(session, item, issue, {"product": [issue.issue_id]}).request.logical_task_id

    evidence_seq = 1
    existing = task_id(replace(issue, source_seqs=(evidence_seq, *issue.source_seqs)))
    reopened = "receipt-reopened"
    engine = DiscussionEngine()
    echo = engine._append(session, Role.CHALLENGER, MessageKind.CHALLENGE, issue.summary, topic_id=item.topic_id,
                          source_seqs=(evidence_seq,), issue_ids=(reopened,))
    repeated = replace(issue, issue_id=reopened, source_seqs=(evidence_seq, echo.seq))
    assert task_id(repeated) == existing

    independent = engine._append(session, Role.USER, MessageKind.USER_INPUT, "凭证也可以用盖章记录核对。")
    assert task_id(replace(repeated, source_seqs=(*repeated.source_seqs, independent.seq))) != existing


@pytest.mark.parametrize("removed", ["user_input", "constraints", "direct_evidence"])
def test_host_decision_rejects_serialized_context_loss_before_provider(host_context, monkeypatch, removed):
    from backend.roles import runner

    session, item, issue, _ = host_context
    request = AgentExecution._host_decision_job(session, item, issue, {"product": [issue.issue_id]}).request
    build = runner.build_messages

    def incomplete(request, **kwargs):
        messages = build(request, **kwargs)
        body = json.loads(messages[1]["content"])
        if removed == "direct_evidence":
            body["messages"] = [message for message in body["messages"] if message["seq"] not in issue.source_seqs]
        elif removed == "constraints":
            body["working_review"].pop(removed)
        else:
            body.pop(removed)
        messages[1]["content"] = json.dumps(body)
        return messages

    monkeypatch.setattr(runner, "build_messages", incomplete)
    host = RoleRunner(session.session_id, SimulationProvider(), mode="simulation")
    result = asyncio.run(host.run(request, max_attempts=1))
    assert result.error == "context_evidence_missing"
    assert host.calls_used == 0


def test_host_decision_missing_snapshot_evidence_preserves_open_issue(host_context, tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_ROUTING_MODE", "active")
    session, _, issue, _ = host_context
    session.focused_collaboration = True
    session.phase = Phase.CHALLENGE
    session.round_challenged = True
    session.waiting_for = WaitingFor.HOST_DECISION
    session.tasks.clear()
    session.issues[issue.issue_id] = replace(issue, source_seqs=(9999,))
    service = build_service(tmp_path / "host-evidence.sqlite3")
    service.repo.create_session(session, agent_mode="simulation")

    execution = AgentExecution(ModelSettings("simulation", "deepseek-flash", None))
    asyncio.run(execution.run(service, session.session_id))

    saved, _ = service.repo.load_state(session.session_id)
    attempts = service.repo.list_attempts(session.session_id)
    attempt, = attempts
    assert attempt["task_kind"] == "host_decision"
    assert attempt["status"] == "FAILED" and attempt["error"]["code"] == "context_evidence_missing"
    assert saved.waiting_for == WaitingFor.HOST_DECISION and not saved.tasks
    assert saved.issues[issue.issue_id].status == IssueStatus.OPEN
    assert saved.current_draft is None


@pytest.mark.parametrize(("enabled", "known_owner", "outcome", "expected_role"), [
    (True, False, "assign", "designer"),
    (True, False, "ask_user", None),
    (True, False, "failure", "product"),
    (True, False, "invalid", "product"),
    (True, False, "unknown_source", "product"),
    (True, False, "out_of_scope", "product"),
    (True, False, "known_capability", "designer"),
    (True, False, "minor", "product"),
    (False, False, "disabled", "product"),
    (True, True, "owned", "product"),
])
def test_only_ambiguous_serious_facts_get_one_host_decision(tmp_path, monkeypatch, enabled, known_owner, outcome, expected_role):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "discussion_first")
    monkeypatch.setenv("DISCUSSION_ROUTING_MODE", "active")
    monkeypatch.setenv("DISCUSSION_FOCUSED_COLLABORATION", "1" if enabled else "0")
    complete = SimulationProvider.complete
    requests = []

    async def model_fixture(provider, request, messages):
        requests.append(request)
        if request.kind == "host_decision":
            issue, = request.issues
            if outcome == "failure":
                raise ProviderError("test_unavailable", retryable=True)
            output = {
                "action": "ask_user" if outcome == "ask_user" else "name_responses",
                "issue_id": "not-visible" if outcome == "invalid" else issue.issue_id,
                "text": "需要逐步核对办理人员看到的异常状态。",
                "source_seqs": [9999] if outcome == "unknown_source" else issue.source_seqs,
            }
            if outcome == "ask_user":
                output["question"] = "哪些凭证可以作为办理成功的依据？"
            else:
                output["target_role"] = "market" if outcome == "out_of_scope" else "designer"
            return Completion(json.dumps(output), None)
        response = await complete(provider, request, messages)
        payload = json.loads(response.content)
        if request.kind == "agenda":
            payload["target_roles"] = ["product", "designer"]
        if request.kind == "challenge":
            source = next(message.seq for message in request.messages if message.role == "user")
            payload = {
                "text": "成功的判定依据仍需核对。",
                "source_seqs": [source],
                "objections": [{
                    "description": "收据遗失后，无法核对操作是否已经完成。",
                    "owner_role": "product" if known_owner else None,
                    "severity": "minor" if outcome == "minor" else "major",
                    "divergence": "fact", "source_seqs": [source],
                    "verification": "确认何种界面反馈可证明操作完成。" if outcome == "known_capability"
                    else "确认何种凭证可证明操作完成。",
                }],
            }
        return Completion(json.dumps(payload), response.usage)

    monkeypatch.setattr(SimulationProvider, "complete", model_fixture)
    service = build_service(tmp_path / "host.sqlite3")
    with TestClient(create_app(service, with_agents=True)) as client:
        response = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={
            "idea": "名称：访客记录。用户：前台。目标：登记来访信息并显示成功。约束：只在本机运行。",
        }, headers={"Idempotency-Key": str(uuid4())})
        response.raise_for_status()
        session_id = response.json()["id"]

    supervision = [request for request in requests if request.kind == "host_decision"]
    attempts = [row for row in service.repo.list_attempts(session_id) if row["task_kind"] == "host_decision"]
    proposals = [event["payload"] for event in service.repo.list_events(session_id) if event["action"] == "propose"]
    state, _ = service.repo.load_state(session_id)
    if outcome in {"disabled", "owned", "known_capability", "minor"}:
        assert supervision == attempts == []
    else:
        check, = supervision
        attempt, = attempts
        assert check.role == "host" and check.draft is None and check.working_review is None
        assert set(check.issues[0].source_seqs) <= {message.seq for message in check.messages}
        assert {"user", "critic"} <= {message.role for message in check.messages}
        assert attempt["status"] == (
            "FAILED" if outcome in {"failure", "invalid", "unknown_source", "out_of_scope"} else "SUCCEEDED"
        )
    responses = [request for request in requests if request.kind == "response"]
    if outcome == "ask_user":
        assert state.waiting_for.value == "user_input"
        assert state.messages[-1].clarification_questions == ("哪些凭证可以作为办理成功的依据？",)
        assert not responses
        assert next(proposal for proposal in proposals if proposal["action"] == "ask_user")["issue_ids"] == [check.issues[0].issue_id]
    else:
        assert responses[0].role == expected_role
        assert any(request.kind == "integration" for request in requests)
        dispatch = next(proposal for proposal in proposals if proposal["action"] == "name_responses")
        if outcome in {"failure", "invalid", "unknown_source", "out_of_scope"}:
            assert dispatch["routing"]["host_decision"]["status"] == "FAILED"


def test_unopposed_integration_records_blocking_gap_and_asks_user(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "discussion_first")
    monkeypatch.setenv("DISCUSSION_ROUTING_MODE", "active")
    monkeypatch.setenv("DISCUSSION_FOCUSED_COLLABORATION", "1")
    complete = SimulationProvider.complete
    stages = []
    question = "访客凭证需要由前台还是值班主管审批？"

    async def model_fixture(provider, request, messages):
        stages.append(request.kind)
        response = await complete(provider, request, messages)
        payload = json.loads(response.content)
        if request.kind == "agenda":
            payload["target_roles"] = ["product", "designer"]
        if request.kind == "challenge":
            source = next(message.seq for message in request.messages if message.role == "user")
            payload = {"text": "本轮没有新增异议。", "source_seqs": [source], "no_new_issues": True, "objections": []}
        if request.kind == "integration":
            source = next(message.seq for message in request.messages if "先审批" in message.text)
            payload["objections"] = [{
                "description": "发放凭证前要求审批，但草案缺少审批责任人。",
                "owner_role": "product", "severity": "blocking", "divergence": "value", "source_seqs": [source],
                "verification": "明确审批岗位并核对审批记录。", "user_decision_scope": "business_policy",
                "user_question": question,
            }]
        return Completion(json.dumps(payload), response.usage)

    monkeypatch.setattr(SimulationProvider, "complete", model_fixture)
    service = build_service(tmp_path / "integration-coverage.sqlite3")
    with TestClient(create_app(service, with_agents=True)) as client:
        response = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={
            "idea": "名称：访客记录。用户：前台。目标：登记访客并发放凭证。约束：发放凭证前必须先审批。",
        }, headers={"Idempotency-Key": str(uuid4())})
        response.raise_for_status()
        session_id = response.json()["id"]

    state, _ = service.repo.load_state(session_id)
    gap, = state.issues.values()
    assert gap.raised_by == Role.HOST and gap.severity == Severity.BLOCKING and gap.status == IssueStatus.OPEN
    assert gap.source_seqs == (1, next(message.seq for message in state.messages if message.kind == MessageKind.INTEGRATION))
    assert state.waiting_for == WaitingFor.USER_INPUT
    assert state.messages[-1].clarification_questions == (question,)
    assert stages.count("challenge") == stages.count("integration") == 1
    assert not {"host_decision", "draft"}.intersection(stages)


@pytest.mark.parametrize(("call_budget", "token_budget"), [(5, 600_000), (96, 40_000)])
def test_host_decision_is_not_skipped_by_legacy_session_limits(tmp_path, monkeypatch, call_budget, token_budget):
    monkeypatch.setenv("DISCUSSION_ROUTING_MODE", "active")
    engine = DiscussionEngine()
    topic = AgendaItem("receipt", "收据", "怎样核对办理结果", required_roles=(Role.PRODUCT,))
    session = engine.create_session(session_id=str(uuid4()), project_id=str(uuid4()),
                                    idea="名称：访客记录。用户：前台。目标：登记来访信息并显示成功。")
    session.focused_collaboration = True
    session.call_budget = call_budget
    session.token_budget = token_budget
    statement, = engine.submit_agenda(session, Agenda(summary="办理记录", items=(topic,))).tasks

    def result(task, text, **fields):
        return SpeakerOutput(task.task_id, task.session_id, task.role, task.kind, task.input_version,
                             task.snapshot_ref, task.round_no, task.topic_id, text=text, source_seqs=(1,), **fields)

    challenge, = engine.submit_output(session, result(statement, "先核对办理结果。")).tasks
    issue = Issue("receipt-lost", topic.topic_id, Role.CHALLENGER, "收据遗失后，无法核对操作是否已经完成。",
                  Severity.MAJOR, source_seqs=(1,), closure_condition="确认何种凭证可证明操作完成。")
    assert engine.submit_output(session, result(challenge, issue.summary, raised_issues=(issue,))).ok

    service = build_service(tmp_path / "host-budget.sqlite3")
    service.repo.create_session(session, agent_mode="real")
    requests = []

    async def model(request):
        prompt = json.loads(request.content)["messages"]
        body = json.loads(prompt[1]["content"])
        if "没有负责人的重大事实问题" in prompt[0]["content"]:
            requests.append("host_decision")
            output = dict(action="name_responses", issue_id="receipt-lost", target_role="product",
                          text="由产品角色核对收据", source_seqs=[1])
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(output)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
        body.pop("_task_constraints", None)
        role_request = RoleRequest.model_validate_json(json.dumps(body))
        requests.append(role_request.kind)
        response = await SimulationProvider().complete(role_request, prompt)
        output = json.loads(response.content)
        if role_request.kind == "review":
            output.update(verdict="PASS", findings=[], questions=[])
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(output)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        })

    def provider(**settings):
        return DeepSeekProvider(**settings, transport=httpx.MockTransport(model))

    monkeypatch.setattr("backend.discussions.agent_execution.DeepSeekProvider", provider)
    execution = AgentExecution(ModelSettings("real", "deepseek-flash", "mock-key"))
    asyncio.run(execution.run(service, session.session_id))

    saved, _ = service.repo.load_state(session.session_id)
    assert saved.status == SessionStatus.AWAITING_CONFIRMATION, service.repo.list_attempts(session.session_id)
    assert requests == ["host_decision", "response", "integration", "draft", "review"], [a["error"] for a in service.repo.list_attempts(session.session_id)]
    assert service.repo.charged_model_calls(session.session_id) == 5
    attempt, = [row for row in service.repo.list_attempts(session.session_id) if row["task_kind"] == "host_decision"]
    assert (attempt["error"] or {}).get("code") != "OPTIONAL_BUDGET_RESERVE"
