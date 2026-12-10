"""v3.0 的复杂议题覆盖及跨模块分歧处置。"""

import json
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
            view = client.get(f"/api/v1/discussions/{response.json()['id']}").json()
            assert view["status"] == "awaiting_confirmation", view
            counts.append({kind: data["calls"] for kind, data in view["usage"]["by_task"].items()})
    assert counts[0] == counts[1] and counts[1]["review"] >= 1
