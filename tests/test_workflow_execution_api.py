"""从签收规格、冻结计划走到显式工作流的真实文件与事件。"""
from contextlib import asynccontextmanager
import hashlib
import json
from threading import Barrier
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from backend.execution import service as executor_service
from backend.execution.model import ModelReply, ToolCall
from backend.execution.runtime import _io_path
from backend.main import create_app
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from test_delivery_targets import key
from test_execution_control import command
from test_native_execution import freeze, wait_run
from test_planning_service import await_status, run_job
from test_workflow_review import CASES, fixture_file, handed


def graph(variant):
    def node(node_id, kind, **fields):
        return {"node_id": node_id, "kind": kind, **fields}
    def edge(source, target, on="success"):
        return {"from": source, "to": target, "on": on}
    def bind(source, output, target, port):
        return {"from_node": source, "from_port": output, "to_node": target, "to_port": port}

    common = [node("start", "start"), node("design", "agent", source_task_id="T1"),
              node("dev", "agent", source_task_id="T2"), node("build", "build"), node("end", "end", **({"join": "any"} if variant != "parallel" else {}))]
    if variant == "parallel":
        return {"schema_version": "workflow-definition/v1", "nodes": common,
                "stages": [{"stage_id": "work", "node_ids": ["start", "design", "dev"]},
                           {"stage_id": "build", "node_ids": ["build", "end"], "gate": "all_required_succeeded"}],
                "control_edges": [edge("start", "design"), edge("start", "dev"), edge("design", "build"),
                                  edge("dev", "build"), edge("build", "end")],
                "data_bindings": [bind("design", "patch", "build", "design-file"),
                                  bind("dev", "patch", "build", "dev-file")]}
    if variant.startswith("direct"):
        return {
            "schema_version": "workflow-definition/v1",
            "nodes": [*common[:3], node("review", "review", required_names=[
                "task_id" if variant == "direct_pass" else "missing_field",
            ]), node("end", "end")],
            "stages": [{"stage_id": "work", "node_ids": ["start", "design", "review", "dev", "end"]}],
            "control_edges": [edge("start", "design"), edge("design", "review"), edge("review", "dev"), edge("dev", "end")],
            "data_bindings": [bind("design", "patch", "review", "document")],
        }
    return {"schema_version": "workflow-definition/v1",
            "nodes": [*common,
                      node("review", "review", required_names=[{"model": "title", "pass": "task_id"}.get(variant, "missing_field")]),
                      node("route", "condition"), node("test", "tool", required_names=["title" if variant == "model" else "task_id"])],
            "stages": [{"stage_id": "design", "node_ids": ["start", "design"]},
                       {"stage_id": "review", "node_ids": ["review", "route"], "gate": "all_required_succeeded"},
                       {"stage_id": "development", "node_ids": ["dev", "test"], "gate": "all_required_succeeded"},
                       {"stage_id": "build", "node_ids": ["build", "end"], "gate": "all_required_succeeded"}],
            "control_edges": [edge("start", "design"), edge("design", "review"), edge("review", "route"),
                              edge("route", "dev", "pass"), edge("route", "end", "changes_required"),
                              edge("dev", "test"), edge("test", "build"), edge("build", "end")],
            "data_bindings": [bind("design", "patch", "review", "document"), bind("review", "report", "route", "review"),
                              bind("design", "patch", "dev", "approved-design"), bind("dev", "patch", "test", "code"),
                              bind("dev", "patch", "build", "code"), bind("test", "report", "build", "verification")]}


@pytest.mark.parametrize("variant", ["pass", "changes_required", "parallel", "model", "direct_pass", "direct_block"])
def test_bound_workflow_routes_and_packages_verified_artifacts(tmp_path, monkeypatch, variant):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    if variant == "model":
        monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-workflow-planning")
    replies = {}

    class PlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def planning_provider(settings, mode, fixture_id):
        yield PlanningFixture(fixture_id="workflow", fixtures=replies)

    read_inputs = []
    source = "def title():\n    return 'work'\n"

    class ModelFixture:
        def __init__(self, api_key, model):
            self.model = model

        def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
            task = json.loads(messages[1]["content"])
            inputs = task["workspace"]["inputs"]
            prior = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
            if inputs and not prior:
                calls = (ToolCall("read", "read_content", {"source_kind": "input", "id": inputs[0]["id"]}),)
            else:
                if inputs:
                    read_inputs.append(prior[0]["content"])
                    assert task["workspace"]["input_bindings"] == [{"port": "approved-design", "artifact_id": inputs[0]["id"]}]
                calls = (ToolCall("write", "write_candidate", {"deliverable_id": "patch", "expected_sha256": None,
                                                               "content": source}),
                         ToolCall("submit", "submit", {}))
            return ModelReply("", calls, 50, 20, 70, "tool_calls")

    workspaces = set()
    if variant == "parallel":
        rendezvous = Barrier(2, timeout=5)
        execute = executor_service.execute_node

        def simultaneous(workspace, **kwargs):
            workspaces.add(workspace)
            rendezvous.wait()
            return execute(workspace, **kwargs)

        monkeypatch.setattr(executor_service, "execute_node", simultaneous)

    db = tmp_path / "workflow.sqlite3"
    with TestClient(create_app(db, planning_provider_factory=planning_provider,
                               execution_provider_factory=ModelFixture)) as client:
        base, _, spec = handed(client, monkeypatch, CASES[1])
        proposal = json.loads(fixture_file(tmp_path, "workflow", spec).read_text(encoding="utf-8"))
        task = proposal["tasks"][0]
        proposal["tasks"].append({**task, "task_id": "T2", "name": "实现开发产物", "description": "按方案输出待办管理实现"})
        replies["workflow"] = ProviderResponse(content=json.dumps(proposal), finish_reason="stop")
        frozen = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
        request = {"plan_revision_id": frozen["id"], "workflow": graph(variant)}
        if variant == "model":
            request.update(mode="DEEPSEEK", check={"kind": "python", "required_names": ["title"]})
        binding = client.post(base + "/execution-bindings", json=request)
        assert binding.status_code == 200, binding.text
        binding = binding.json()
        assert binding["ir"]["source"]["workflow_revision_id"].startswith("sha256:")
        assert binding["ir"]["source"]["plan_hash"] == frozen["plan_hash"]
        assert client.post(base + "/execution-bindings", json=request).json()["id"] == binding["id"]
        started = client.post(base + "/execution-runs", json={"binding_id": binding["id"]}, headers=key())
        assert started.status_code == 202, started.text
        run_path = base + "/execution-runs/" + started.json()["id"]
        state = wait_run(client, run_path)
        rejected = variant in {"changes_required", "direct_block"}
        assert state["status"] == ("FAILED" if rejected else "SUCCEEDED"), state
        if rejected:
            assert state["error_code"] == "REVIEW_CHANGES_REQUIRED"
            assert state["retry_available"] is False
            retry = command(client, run_path, state, "retry")
            assert retry.status_code == 409 and retry.json()["error"]["code"] == "EXECUTION_REBIND_REQUIRED"
        assert state["stages"] == binding["ir"]["stages"]
        nodes = {row["node_id"]: row for row in state["nodes"]}
        if variant == "parallel":
            assert len(workspaces) == 2
            assert len({path.name for path in workspaces}) == 2
        elif variant.startswith("direct"):
            assert nodes["review"]["outcome"] == ("pass" if variant == "direct_pass" else "changes_required")
        else:
            assert nodes["route"]["outcome"] == ("pass" if variant == "model" else variant)
        events = [json.loads(line[6:]) for line in client.get(run_path + "/events?follow=false").text.splitlines()
                  if line.startswith("data: ")]
        assert [item["seq"] for item in events] == list(range(1, state["snapshot_seq"] + 1))
        assert all(item["agent_id"] is None for item in events if item["node_id"] in {"review", "route", "build"})
        if variant == "changes_required":
            assert [nodes[node]["status"] for node in ("dev", "test", "build")] == ["SKIPPED"] * 3
            assert not any(item["deliverable_id"] == "package" for item in state["artifacts"])
        elif variant.startswith("direct"):
            assert nodes["dev"]["status"] == ("SUCCEEDED" if variant == "direct_pass" else "SKIPPED")
            assert any(item["node_id"] == "review" and item["deliverable_id"] == "report" for item in state["artifacts"])
            if variant == "direct_block":
                assert not any(event["node_id"] == "dev" and event["type"] == "node.started" for event in events)
        else:
            [artifact] = [item for item in state["artifacts"] if item["deliverable_id"] == "package"]
            path = _io_path(tmp_path / "workflow.sqlite3.execution" / state["id"] / artifact["path"])
            assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"]
            with ZipFile(path) as archive:
                assert archive.testzip() is None
                assert "manifest.json" in archive.namelist()
                assert len(archive.namelist()) == 3
        if variant in {"direct_pass", "changes_required"}:
            report = client.get(base + "/runs/" + state["id"] + "/report").json()
            path = report["critical_path"]
            after_review = "dev" if variant == "direct_pass" else "route"
            assert path[path.index("review") + 1] == after_review
        if variant == "model":
            assert read_inputs == [source]
    with TestClient(create_app(db)) as client:
        assert client.get(run_path).json() == state
