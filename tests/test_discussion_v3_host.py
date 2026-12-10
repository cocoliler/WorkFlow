"""通过持久化讨论验证 Host 的可选分流。"""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.discussions.agent_execution import AgentExecution
from backend.discussions.routes import build_service, create_app
from backend.platform.config import ModelSettings
from backend.roles.contracts import RoleRequest
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.simulation import SimulationProvider
from discussion_orchestration import Agenda, AgendaItem, DiscussionEngine, Issue, Role, SessionStatus, Severity, SpeakerOutput


@pytest.mark.parametrize(("enabled", "known_owner", "outcome", "expected_role"), [
    (True, False, "assign", "designer"),
    (True, False, "ask_user", None),
    (True, False, "failure", "product"),
    (True, False, "invalid", "product"),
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
                "source_seqs": issue.source_seqs,
            }
            if outcome == "ask_user":
                output["question"] = "哪些凭证可以作为办理成功的依据？"
            else:
                output["target_role"] = "designer"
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
        assert {message.seq for message in check.messages} == set(check.issues[0].source_seqs)
        assert {message.role for message in check.messages} == {"user", "critic"}
        assert attempt["status"] == ("FAILED" if outcome in {"failure", "invalid"} else "SUCCEEDED")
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
        if outcome in {"failure", "invalid"}:
            assert dispatch["routing"]["host_decision"]["status"] == "FAILED"


@pytest.mark.parametrize(("call_budget", "token_budget"), [(5, 600_000), (96, 40_000)])
def test_host_decision_yields_to_required_work_with_limited_budget(tmp_path, monkeypatch, call_budget, token_budget):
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
    assert requests == ["response", "integration", "draft", "review"]
    assert service.repo.charged_model_calls(session.session_id) == 4
    attempt, = [row for row in service.repo.list_attempts(session.session_id) if row["task_kind"] == "host_decision"]
    assert attempt["status"] == "IGNORED" and attempt["error"]["code"] == "OPTIONAL_BUDGET_RESERVE"
