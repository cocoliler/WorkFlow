"""v3.0 的复杂议题覆盖及跨模块分歧处置。"""

import json
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, create_app
from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider


@pytest.mark.parametrize(("project", "modules"), [
    ("多租户知识库", ("文档导入", "租户权限", "检索问答", "本地部署")),
    ("订单交易台", ("订单受理", "库存预留", "支付确认", "对账与退款")),
    ("采集服务", ("协议接入", "消息去重", "状态查询", "故障恢复")),
])
def test_complex_case_covers_module_topics_with_the_persisted_engine(tmp_path, monkeypatch, project, modules):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "1")
    monkeypatch.setenv("DISCUSSION_ADAPTIVE_CONVERGENCE", "1")
    monkeypatch.setenv("DISCUSSION_FOCUSED_COLLABORATION", "1")
    complete = SimulationProvider.complete

    async def model_fixture(provider, request, messages):
        response = await complete(provider, request, messages)
        if request.kind == "challenge" and request.topic_id.endswith("-M1"):
            sources = [message.seq for message in request.messages if message.role in request.allowed_roles]
            if sources and request.working_review.topic_refs:
                return Completion(json.dumps({
                    "text": "需要决定模块之间同步校验还是延后处理。",
                    "source_seqs": sources[:2],
                    "objections": [{
                        "description": "前一模块失败时，不同处理顺序会影响后一模块状态。",
                        "owner_role": request.allowed_roles[0],
                        "source_seqs": sources[:2],
                        "verification": "比较失败恢复方案，并明确后继模块何时允许继续。",
                        "divergence": "tradeoff",
                        "draft_refs": [request.working_review.topic_refs[0]],
                    }],
                }), response.usage)
        if request.kind != "initial_outline":
            return response
        payload = json.loads(response.content)
        content = payload["content"]
        for entry, title in zip(content["modules"], modules):
            entry.update(name=title, text=title)
        previous = content["modules"][-1]["id"]
        content["modules"].append({
            "id": "module-acceptance", "text": modules[-1], "name": modules[-1],
            "status": "proposed", "depends_on": [previous],
        })
        content["business_flows"][0]["steps"].append({
            "id": "step-acceptance", "text": f"检查{modules[-1]}",
            "actor_id": "actor", "module_id": "module-acceptance", "outcome": "显示验收结果",
            "status": "proposed",
        })
        return Completion(json.dumps(payload), response.usage)

    monkeypatch.setattr(SimulationProvider, "complete", model_fixture)
    service = build_service(tmp_path / "matrix.sqlite3")
    with TestClient(create_app(service, with_agents=True)) as client:
        response = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={
            "idea": f"名称：{project}。用户：团队管理员。目标：完成{'、'.join(modules)}。约束：首版只覆盖总部。",
        }, headers={"Idempotency-Key": str(uuid4())})
        response.raise_for_status()
        path = f"/api/v1/discussions/{response.json()['id']}"
        view = client.get(path).json()
        assert view["status"] == "awaiting_confirmation", view
        session, _ = service.repo.load_state(view["id"])
        assert len(session.agenda.items) == 3
        coverage = {target for topic in session.agenda.items for target in topic.draft_refs}
        assert {item["id"] for item in session.initial_draft.content["content"]["modules"]} <= coverage
        for topic in session.agenda.items:
            assert set(topic.required_roles) <= session.covered_statements[topic.topic_id]
            assert topic.topic_id in session.challenged_topics
        tradeoff, = [issue for issue in session.issues.values() if issue.kind.value == "tradeoff"]
        assert tradeoff.draft_refs and tradeoff.closed_by_seq
        assert any(card.topic_id == tradeoff.topic_id and card.chosen_option_id for card in session.scorecards)
        assert view["active_draft"]["review_verdict"] in {"pass", "revise"}



@pytest.mark.parametrize("handling", ["unassigned", "assigned", "challenger", "indirect"])
def test_direct_dependency_risk_uses_at_most_one_scoped_specialist(tmp_path, monkeypatch, handling):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "1")
    monkeypatch.setenv("DISCUSSION_FOCUSED_COLLABORATION", "1")
    complete = SimulationProvider.complete
    targets, ordered = [], []

    async def fixture(provider, request, messages):
        response = await complete(provider, request, messages)
        output = json.loads(response.content)
        if request.kind == "initial_outline":
            modules = output["content"]["modules"]
            # Simulation generates a three-module dependency chain.
            targets[:] = [modules[0]["id"], modules[2 if handling == "indirect" else 1]["id"]]
            output.update(target_roles=["product", "architect"], discussion_targets=targets)
        elif request.peer_review_refs:
            ordered.append(request)
            output.update(disposition="no_new_input", draft_suggestions=[], objections=[])
        elif request.kind == "statement":
            ordered.append(request)
            if request.role == "product":
                output.update(disposition="objection", objections=[{
                    "description": "预约流程依赖通知状态，超时后可能显示错误结果。",
                    "owner_role": "architect" if handling == "assigned" else None,
                    "source_seqs": [1],
                    "verification": "模拟通知超时并核对预约结果。",
                    "divergence": "fact", "severity": "major", "draft_refs": targets,
                }])
        elif request.kind == "challenge":
            ordered.append(request)
            if len([call for call in ordered if call.kind == "challenge"]) == 1 and handling == "challenger":
                source = next(m.seq for m in request.messages if m.role == "product")
                output = {"text": "两个模块的状态需要定向核对。", "source_seqs": [source], "objections": [{
                    "description": "请核对通知超时对应的预约状态。",
                    "owner_role": "architect", "source_seqs": [source],
                    "verification": "模拟通知超时并核对预约结果。",
                    "divergence": "fact", "severity": "major", "draft_refs": targets,
                }]}
            else:
                output = {"text": "常规审查没有新增异议。", "source_seqs": [1], "no_new_issues": True}
        return Completion(json.dumps(output), response.usage)

    monkeypatch.setattr(SimulationProvider, "complete", fixture)
    service = build_service(tmp_path / "dependency-peer.sqlite3")
    with TestClient(create_app(service, with_agents=True)) as client:
        result = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={
            "idea": "名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。",
        }, headers={"Idempotency-Key": str(uuid4())})
        result.raise_for_status()
        state = client.get(f"/api/v1/discussions/{result.json()['id']}").json()
    assert state["status"] == "awaiting_confirmation", state
    checks = [request for request in ordered if request.peer_review_refs]
    challenges = [request for request in ordered if request.kind == "challenge"]
    assert len(challenges) == 1
    if handling == "unassigned":
        peer, = checks
        assert peer.role == "architect"
        assert set(peer.peer_review_refs) == set(targets)
        assert set(peer.peer_review_refs) <= peer.working_review.target_ids
        assert {message.role for message in peer.messages} >= {"product", "architect", "critic"}
        issue, = peer.issues
        assert set(issue.draft_refs) == set(targets)
        assert set(issue.source_seqs) <= {message.seq for message in peer.messages}
        assert ordered.index(challenges[0]) < ordered.index(peer)
    else:
        assert checks == []


def test_simple_case_uses_same_role_calls_with_v3_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "1")
    idea = "名称：访客记录。用户：前台。目标：登记来访信息并显示成功。约束：只在本机运行。"
    service = build_service(tmp_path / "simple.sqlite3")
    counts = []
    with TestClient(create_app(service, with_agents=True)) as client:
        for setting in ("0", "1"):
            monkeypatch.setenv("DISCUSSION_ADAPTIVE_CONVERGENCE", setting)
            monkeypatch.setenv("DISCUSSION_FOCUSED_COLLABORATION", setting)
            response = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={"idea": idea},
                                   headers={"Idempotency-Key": str(uuid4())})
            response.raise_for_status()
            path = f"/api/v1/discussions/{response.json()['id']}"
            view = client.get(path).json()
            deadline = monotonic() + 12
            # 后台评审可先触发修订，再评审新冻结的草稿。
            while view["status"] in {"discussing", "reviewing"} and monotonic() < deadline:
                sleep(0.05)
                view = client.get(path).json()
            assert view["status"] == "awaiting_confirmation", view
            counts.append({kind: data["calls"] for kind, data in view["usage"]["by_task"].items()})
    assert counts[0] == counts[1] and counts[1]["review"] >= 1


@pytest.mark.parametrize(("missing_first_implementation", "challenger_failure"), [
    (False, None), (True, None),
    pytest.param(False, "resume", id="resume-failed-challenger"),
    pytest.param(False, "malformed", id="recover-malformed-challenger"),
])
def test_answered_blocker_is_checked_before_and_after_freezing(tmp_path, monkeypatch, missing_first_implementation,
                                                              challenger_failure):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "1")
    complete = SimulationProvider.complete
    criterion = "当第二次提交同一条登记时，显示重复提示并保留一条记录。"
    calls = []
    rechecks = []

    async def fixture(provider, request, messages):
        calls.append(request)
        result = await complete(provider, request, messages)
        if request.kind == "challenge":
            source_seqs = [message.seq for message in request.messages if message.role == "user"]
            output = {"text": "核对登记时的重复处理。", "source_seqs": source_seqs}
            if request.issues:
                issue = request.issues[0]
                assert issue.treatment == criterion
                output.update(no_new_issues=True, source_seqs=[
                    message.seq for message in request.messages if message.seq in issue.source_seqs
                    and message.role == "architect" and criterion in message.text
                ])
                if challenger_failure == "resume":
                    rechecks.append((request, messages))
                    raw = json.dumps({**output, "text": "核对整改原文。\n验收已覆盖重复登记。"}, ensure_ascii=False)
                    # 先制造两次无法安全转义的返回，手动恢复后复现实际的裸换行问题。
                    return Completion(raw.replace(r"\n", "\x00" if len(rechecks) <= 2 else "\n"), result.usage)
                if challenger_failure == "malformed":
                    # 模拟质疑输出漏分隔逗号并重复同值字段，正文及复核结论保持原样。
                    output["text"] = "验收已覆盖重复登记。"
                    raw = json.dumps(output, ensure_ascii=False)
                    return Completion(raw[:-1] + ' "text": "验收已覆盖重复登记。"}', result.usage)
            else:
                output["objections"] = [{
                    "description": "重复登记缺少处理规则。", "owner_role": "architect",
                    "severity": "blocking", "source_seqs": source_seqs, "verification": criterion,
                }]
            return Completion(json.dumps(output), result.usage)
        if request.kind == "draft":
            output = json.loads(result.content)
            requirement = output["content"]["requirements"][0]
            issue = next(issue for issue in request.issues if issue.severity == "blocking")
            missing_treatment = missing_first_implementation and sum(call.kind == "draft" for call in calls) == 1
            check = "当用户提交有效登记时，显示登记成功。" if missing_treatment else criterion
            if check not in requirement["acceptance_criteria"]:
                requirement["acceptance_criteria"].append(check)
            response_seqs = [message.seq for message in request.messages
                             if message.seq in issue.source_seqs and criterion in message.text
                             and message.role == "architect"]
            assert response_seqs
            refs = output["source_map"][requirement["id"]]
            output["source_map"][requirement["id"]] = list(dict.fromkeys([*refs, *response_seqs]))
            output["source_seqs"] = list(dict.fromkeys([*output["source_seqs"], *response_seqs]))
            return Completion(json.dumps(output), result.usage)
        return result

    monkeypatch.setattr(SimulationProvider, "complete", fixture)
    service = build_service(tmp_path / "answered-blocker.sqlite3")
    with TestClient(create_app(service, with_agents=True)) as client:
        response = client.post(f"/api/v1/projects/{uuid4()}/discussions", headers={"Idempotency-Key": str(uuid4())},
                               json={"idea": "名称：访客记录。用户：前台。目标：登记来访信息并显示成功。"})
        response.raise_for_status()
        path = f"/api/v1/discussions/{response.json()['id']}"
        state = client.get(path).json()
        if challenger_failure == "resume":
            assert state["waiting_for"] == "role_results"
            task, = state["pending_tasks"]
            assert task["kind"] == "challenge"
            assert state["active_draft"] is None and state["reviews"] == []
            previous, _ = service.repo.load_state(state["id"])
            pending_issue, = previous.issues.values()
            assert pending_issue.status.value == "answered"
            assert pending_issue.response_seq is not None
            before = len(calls)
            retry = client.post(f"{path}/actions", headers={"Idempotency-Key": str(uuid4())}, json={
                "type": "run_agents", "expected_state_version": state["state_version"],
            })
            retry.raise_for_status()
            assert retry.json()["decision"]["ok"]
            state = client.get(path).json()
            assert [request.kind for request in calls[before:]] == ["challenge", "integration", "draft", "review"]
            assert len(rechecks) == 3 and all(request == rechecks[0][0] for request, _ in rechecks)
            assert "format_instruction" in json.loads(rechecks[2][1][-1]["content"])
            assert r"\u0000" in json.loads(rechecks[2][1][-1]["content"])["format_instruction"]
            attempts = [row for row in service.repo.list_attempts(state["id"])
                        if row["logical_task_id"] == task["task_id"]]
            assert [row["status"] for row in attempts] == ["FAILED", "FAILED", "SUCCEEDED"]
            restored, _ = service.repo.load_state(state["id"])
            assert restored.messages[:len(previous.messages)] == previous.messages
            assert restored.issues[pending_issue.issue_id].response_seq == pending_issue.response_seq
        assert state["status"] == "awaiting_confirmation", ([request.kind for request in calls], state)
        stages = [request.kind for request in calls if request.kind in {"challenge", "response", "draft", "review"}]
        expected = ["challenge", "response", "challenge", "draft", "review"]
        if challenger_failure == "resume":
            expected[3:3] = ["challenge", "challenge"]
        if missing_first_implementation:
            expected.extend(["response", "draft", "review"])
        assert stages == expected
        session, _ = service.repo.load_state(state["id"])
        if missing_first_implementation:
            assert session.reviews[0].findings[0].severity.value == "blocking"
            assert session.current_draft.parent_id == session.reviews[0].draft_id
            first_req = session.drafts[0].content["requirements"][0]
            assert criterion not in first_req["acceptance_criteria"]
            assert any(message.role.value == "architect" and criterion in message.text
                       and message.seq in first_req["source_seqs"] for message in session.messages)
        issue, = session.issues.values()
        assert issue.status.value == "closed"
        finding, = session.reviews[-1].verified_findings
        assert issue.response_seq in finding.source_seqs
        assert any(item["id"] == finding.target_item for item in session.current_draft.content["requirements"])
        signed = client.post(f"{path}/confirm", headers={"Idempotency-Key": str(uuid4())}, json={
            "draft_id": session.current_draft.draft_id, "input_version": state["input_version"],
            "expected_state_version": state["state_version"],
        })
        signed.raise_for_status()
        assert signed.json()["decision"]["ok"], signed.text


def test_conflicting_updates_need_user_choice_and_resume_after_explicit_correction(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "1")
    monkeypatch.setenv("DISCUSSION_ADAPTIVE_CONVERGENCE", "1")
    service = build_service(tmp_path / "conflict.sqlite3")
    with TestClient(create_app(service, with_agents=True)) as client:
        def headers():
            return {"Idempotency-Key": str(uuid4())}

        response = client.post(f"/api/v1/projects/{uuid4()}/discussions", headers=headers(), json={
            "idea": "名称：访客记录。用户：前台。目标：登记来访信息并显示成功。约束：首版必须离线运行。",
        })
        response.raise_for_status()
        path = f"/api/v1/discussions/{response.json()['id']}"
        state = client.get(path).json()

        def update(text, state, reply_to_seq=None):
            response = client.post(f"{path}/messages", headers=headers(), json={
                "text": text, "substantive": True, "reply_to_seq": reply_to_seq,
                "input_version": state["input_version"], "expected_state_version": state["state_version"],
            })
            response.raise_for_status()
            return client.get(path).json()

        calls = state["usage"]["calls"]
        waiting = update("约束：必须联网。", state)
        assert waiting["waiting_for"] == "user_input"
        assert waiting["usage"]["calls"] == calls
        assert waiting["active_draft"] is None
        session, _ = service.repo.load_state(waiting["id"])
        repaired = update("运行环境改为必须离线。", waiting, session.last_seq)
        assert repaired["status"] == "awaiting_confirmation"
        assert repaired["active_draft"]["review_verdict"] in {"pass", "revise"}
        current, _ = service.repo.load_state(repaired["id"])
        assert not any("必须联网" in item["text"] for item in current.initial_draft.content["content"]["constraints"])


def test_network_requirements_distinguish_global_launch_from_local_operations():
    from backend.initial_drafts.delivery import delivery_values, network_requirements
    from discussion_orchestration import Message, MessageKind, Role

    text = "首次登录时必须联网；离线作业时禁止联网。"
    message = Message(1, Role.USER, MessageKind.USER_INPUT, text, 1, 0)
    assert network_requirements([message]) == (False, None)
    assert "environment" not in delivery_values(text)
