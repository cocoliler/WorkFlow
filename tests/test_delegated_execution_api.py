"""真实执行入口的按需委派、隔离与可恢复账本。"""
from contextlib import asynccontextmanager
import json

from fastapi.testclient import TestClient
import pytest

from backend.execution.delegation import _child_tokens
from backend.execution.model import ModelReply, ToolCall
from backend.main import create_app
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from test_delivery_targets import key
from test_native_execution import freeze, wait_run
from test_planning_service import await_status, run_job
from test_workflow_review import CASES, fixture_file, handed


def reply(*calls):
    return ModelReply("", tuple(calls), 50, 20, 70, "tool_calls")


def write(port, name):
    return ToolCall("write-" + port, "write_candidate", {
        "deliverable_id": port, "expected_sha256": None, "content": f"def {name}():\n    return 42\n",
    })


@pytest.mark.parametrize("scenario", ["simple", "delegated", "forbidden_child_write"])
def test_dynamic_delegation_and_session_scope(tmp_path, monkeypatch, scenario):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-execution-delegation-key")
    replies = {}
    responses = []

    class PlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def planning_provider(settings, mode, fixture_id):
        yield PlanningFixture(fixture_id="delegation", fixtures=replies)

    class Model:
        def __init__(self, api_key, model):
            self.model = model

        def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
            allowed = {item["function"]["name"] for item in tools}
            task = json.loads(messages[1]["content"])
            results = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
            outputs = set(task["workspace"]["outputs"])
            context = json.dumps(messages, ensure_ascii=False)
            responses.append((outputs, allowed, context))
            submit = ToolCall("submit", "submit", {})
            if "spawn_agent" not in allowed:
                assert outputs == {"helper"}
                assert "PARENT_ONLY_CONTEXT" not in context
                assert not task["requirements"]
                port = "patch" if scenario == "forbidden_child_write" else "helper"
                return reply(write(port, "helper"), submit)
            if scenario == "simple":
                return reply(write("patch", "main"), submit)
            if not results:
                return reply(ToolCall("spawn", "spawn_agent", {
                    "profile": "implementation", "objective": "Implement the helper only",
                    "requirement_ids": [], "input_ids": [], "deliverable_ids": ["helper"], "budget_tokens": 6200,
                }), write("patch", "main"))
            if len(results) == 2:
                return reply(ToolCall("wait", "wait_agent", {"child_id": results[0]["child_id"]}))
            if scenario == "forbidden_child_write":
                assert results[-1]["status"] == "FAILED"
                return reply(write("helper", "fallback"), submit)
            if len(results) == 3:
                [artifact] = results[-1]["artifacts"]
                return reply(ToolCall("inspect", "read_content", {"source_kind": "input", "id": artifact["id"]}))
            assert results[-1]["content"] == "def helper():\n    return 42\n"
            return reply(ToolCall("adopt", "adopt_agent_output", {
                "child_id": results[0]["child_id"], "deliverable_id": "helper", "expected_sha256": None,
            }), submit)

    db = tmp_path / "delegation.sqlite3"
    with TestClient(create_app(db, planning_provider_factory=planning_provider,
                               execution_provider_factory=Model)) as client:
        base, _, spec = handed(client, monkeypatch, CASES[1])
        proposal = json.loads(fixture_file(tmp_path, "delegation", spec).read_text(encoding="utf-8"))
        task = proposal["tasks"][0]
        task["description"] = "PARENT_ONLY_CONTEXT"
        if scenario != "simple":
            task["deliverables"].append({"id": "helper", "text": "Separate Python helper"})
        replies["delegation"] = ProviderResponse(content=json.dumps(proposal), finish_reason="stop")
        frozen = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
        result = client.post(base + "/execution-bindings", json={
            "plan_revision_id": frozen["id"], "mode": "DEEPSEEK", "allow_delegation": True,
            "check": {"kind": "python"},
        })
        assert result.status_code == 200, result.text
        binding = result.json()
        started = client.post(base + "/execution-runs", json={"binding_id": binding["id"]}, headers=key())
        assert started.status_code == 202, started.text
        run_id = started.json()["id"]
        run_path = base + "/execution-runs/" + run_id
        snapshot = wait_run(client, run_path)
        assert snapshot["status"] == "SUCCEEDED", snapshot
        agents = snapshot["agents"]
        [parent] = [agent for agent in agents if agent["parent_agent_id"] is None]
        children = [agent for agent in agents if agent["parent_agent_id"] == parent["id"]]
        events = [json.loads(line[6:]) for line in client.get(run_path + "/events?follow=false").text.splitlines()
                  if line.startswith("data: ")]
        assert [event["seq"] for event in events] == list(range(1, snapshot["snapshot_seq"] + 1))
        assert sum(agent["usage"]["total_tokens"] for agent in agents) <= parent["budget"]["total_tokens"]
        if scenario == "simple":
            assert not children
            assert len(responses) == 1
            assert "agent.spawned" not in {event["type"] for event in events}
        else:
            [child] = children
            # 宿主按子会话自己的调用轮次给足额度，调用方请求的 6200 只是下限。
            assert child["budget"]["total_tokens"] == _child_tokens("implementation", {"helper"}, 6200)
            assert child["budget"]["total_tokens"] >= 6200
            # 额度不再因过小而在第一次调用后耗尽，被拒写入的子会话会再试一次才失败。
            assert child["usage"]["model_calls"] >= 1 and child["usage"]["total_tokens"] > 0
            assert child["status"] == ("SUCCEEDED" if scenario == "delegated" else "FAILED")
            child_events = [event for event in events if event["agent_id"] == child["id"]]
            assert all(event["parent_agent_id"] == parent["id"] for event in child_events)
            assert "model.completed" in {event["type"] for event in child_events}
            assert child_events[0]["type"] == "agent.spawned"
            assert "agent.joined" in {event["type"] for event in child_events}
            assert ("agent.output.adopted" in {event["type"] for event in child_events}) == (scenario == "delegated")
            child_root = tmp_path / "delegation.sqlite3.execution" / run_id / "agents" / child["id"]
            assert child_root.is_dir()
            assert len(list(child_root.glob("candidate-*.py"))) == (1 if scenario == "delegated" else 0)
            registered = {artifact["deliverable_id"] for artifact in snapshot["artifacts"]}
            assert registered == {"patch", "helper"}

    with TestClient(create_app(db)) as client:
        assert client.get(run_path).json() == snapshot
