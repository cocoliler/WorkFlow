from contextlib import asynccontextmanager
from copy import deepcopy
import hashlib
import json
from threading import Event
from time import monotonic, sleep

from fastapi.testclient import TestClient
import pytest

from backend.discussions.errors import ApiError
from backend.execution import service as execution_service
from backend.execution.compiler import RESOURCE, compile_ir, compile_package, digest
from backend.planning.package_contracts import EngineeringPlanPackage
from backend.execution.runtime import ExecutionFailure
from backend.main import create_app
from backend.planning import provider
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from test_delivery_targets import key
from test_planning_service import await_status, run_job
from test_spec_patch import app_plan, apply, generate, sign
from test_workflow_review import CASES, fixture_file, handed


def freeze(client, base, job, *, revision=0):
    assert job["status"] == "SUCCEEDED", job
    response = client.post(base + "/planning-drafts", json={"run_id": job["id"]})
    assert response.status_code == 200, response.text
    draft = response.json()
    result = client.post(base + "/planning-drafts/" + draft["id"] + "/freeze",
                         json={"expected_revision": revision, "expected_draft_revision": 1})
    assert result.status_code == 200, result.text
    return result.json()


def wait_run(client, path):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        body = client.get(path).json()
        if body["status"] not in {"QUEUED", "RUNNING"}:
            return body
        sleep(0.05)
    raise AssertionError("native execution did not finish")


def bind(client, base, plan, executor="engineering.native"):
    return client.post(base + "/execution-bindings", json={"plan_revision_id": plan["id"], "executor": executor})


def test_native_run_uses_signed_frozen_source_and_recovers_events(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture-setting")
    replies = {}

    class RealPlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def plan_provider(settings, mode, fixture_id):
        fixture_id = "native-execution"
        cls = RealPlanningFixture if mode == "REAL" else FixtureProvider
        yield cls(fixture_id=fixture_id, fixtures=replies)

    db = tmp_path / "workflow.sqlite3"
    with TestClient(create_app(db, planning_provider_factory=plan_provider)) as client:
        base, discussion, spec = handed(client, monkeypatch, CASES[1])
        path = fixture_file(tmp_path, "native", spec)
        proposal = json.loads(path.read_text(encoding="utf-8"))
        followup = deepcopy(proposal["tasks"][0])
        followup.update(task_id="T2", name="复核产物", description="读取并复核前置任务产物",
                        dependencies=["T1"], inputs=[{"kind": "task", "task_id": "T1", "deliverable_id": "patch"}])
        proposal["tasks"].append(followup)
        replies["native-execution"] = ProviderResponse(content=json.dumps(proposal), finish_reason="stop")
        monkeypatch.setitem(provider.FIXTURES, "native-execution", path)
        test_plan = freeze(client, base, await_status(client, base, run_job(client, base, spec, fixture="native-execution")))
        assert bind(client, base, test_plan).json()["error"]["code"] == "EXECUTION_SOURCE_NOT_CURRENT"

        frozen = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
        assert bind(client, base, frozen, "coding.codex").json()["error"]["code"] == "EXTERNAL_AGENT_EXECUTOR_REMOVED"
        other = client.post("/api/v1/projects", json={"name": "其他项目"}, headers=key()).json()["id"]
        other_base = f"/api/v1/projects/{other}"
        assert bind(client, other_base, frozen).status_code == 404

        response = bind(client, base, frozen)
        assert response.status_code == 200, response.text
        saved = response.json()
        assert saved["ir"]["schema_version"] == "execution-ir/v1"
        assert saved["ir"]["source"]["plan_hash"] == frozen["plan_hash"]
        assert saved["ir"]["source"]["spec_hash"] == spec["content_hash"]
        assert bind(client, base, frozen).json()["id"] == saved["id"]

        draft = client.post(base + "/planning-drafts", json={"parent_plan_id": frozen["id"]}).json()
        newer = client.post(base + "/planning-drafts/" + draft["id"] + "/freeze",
                            json={"expected_revision": 1, "expected_draft_revision": 1})
        assert newer.status_code == 200, newer.text
        headers = key()
        rejected = client.post(base + "/execution-runs", json={"binding_id": saved["id"]}, headers=headers)
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error"]["code"] == "EXECUTION_SOURCE_NOT_CURRENT"
        frozen = newer.json()
        saved = bind(client, base, frozen).json()
        body = {"binding_id": saved["id"]}
        started, release = Event(), Event()
        original = execution_service.execute_node

        def pause_for_stream(workspace, *, emit, **kwargs):
            def capture(event_type, payload, activity_id=None):
                emit(event_type, payload, activity_id)
                if event_type == "tool.started" and payload.get("tool") == "write_text":
                    started.set()
                    assert release.wait(8)
            return original(workspace, emit=capture, **kwargs)

        with monkeypatch.context() as scoped:
            scoped.setattr(execution_service, "execute_node", pause_for_stream)
            try:
                response = client.post(base + "/execution-runs", json=body, headers=headers)
                assert response.status_code == 202, response.text
                run_id = response.json()["id"]
                run_url = base + "/execution-runs/" + run_id
                assert started.wait(5)
                assert client.get(run_url).json()["status"] == "RUNNING"
                replay = client.get(run_url + "/events?follow=false")
                assert replay.headers["content-type"].startswith("text/event-stream")
                assert '"type":"tool.started"' in replay.text
                assert '"type":"run.succeeded"' not in replay.text
                assert not list((tmp_path / "workflow.sqlite3.execution" / run_id).glob("artifact-*.json"))
                assert client.post(base + "/execution-runs", json=body, headers=headers).json()["id"] == run_id
                assert client.get(other_base + "/execution-runs/" + run_id).status_code == 404
            finally:
                release.set()
            state = wait_run(client, run_url)
        assert state["status"] == "SUCCEEDED", state
        assert all(node["status"] == "SUCCEEDED" for node in state["nodes"])
        assert len(state["artifacts"]) == len(proposal["tasks"])
        for artifact in state["artifacts"]:
            path = tmp_path / "workflow.sqlite3.execution" / run_id / artifact["path"]
            data = path.read_bytes()
            assert hashlib.sha256(data).hexdigest() == artifact["sha256"]
            assert len(data) == artifact["size_bytes"]
            evidence = json.loads(data)
            assert evidence["source"]["plan_hash"] == frozen["plan_hash"]
            assert evidence["task_id"] == artifact["node_id"]
            if artifact["node_id"] == "T2":
                assert evidence["input_artifacts"] == [
                    {key: parent[key] for key in ("id", "sha256")}
                    for parent in state["artifacts"] if parent["node_id"] == "T1"
                ]
        text = client.get(run_url + "/events?follow=false").text
        events = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]
        assert [event["seq"] for event in events] == list(range(1, state["snapshot_seq"] + 1))
        assert all(event["schema_version"] == "run-event/v1" and event["run_id"] == run_id for event in events)
        assert {"tool.started", "tool.completed", "verification.completed", "run.succeeded"} <= {event["type"] for event in events}
        registered = set()
        for event in events:
            if event["type"] == "artifact.registered":
                registered.add(event["payload"]["artifact_id"])
            if event["type"] == "verification.completed":
                assert set(event["payload"]["evidence_refs"]) <= registered
        node_events = [(event["node_id"], event["type"]) for event in events]
        assert node_events.index(("T1", "node.succeeded")) < node_events.index(("T2", "node.started"))
        received = client.get(run_url + "/events?after_seq=1&follow=false", headers={"Last-Event-ID": str(len(events) - 1)})
        assert [json.loads(line[6:]) for line in received.text.splitlines() if line.startswith("data: ")] == events[-1:]
        assert client.get(base + "/execution-runs").json()["items"][0]["id"] == run_id
        assert client.get(other_base + "/execution-runs/" + run_id + "/events").status_code == 404
        assert client.get(run_url + "/events", params={"after_seq": state["snapshot_seq"] + 1}).status_code == 422

        prepared_url = base + "/planning-plans/" + frozen["id"] + "/execution-preparation"
        prepared = client.get(prepared_url).json()
        package = EngineeringPlanPackage.model_validate(
            client.get(prepared_url.replace("execution-preparation", "engineering-plan-package")).json())
        assert digest(compile_package(package, RESOURCE)) == saved["ir_hash"]
        assert saved["ir"]["source"]["package_hash"] == package.package_hash
        invalid = deepcopy(prepared)
        invalid["tasks"][0]["dependencies"] = ["T2"]
        with pytest.raises(ApiError, match="控制依赖存在环"):
            compile_ir(invalid)
        invalid = deepcopy(prepared)
        invalid["tasks"][1]["dependencies"] = []
        with pytest.raises(ApiError, match="缺少有效"):
            compile_ir(invalid)

        def fail_tool(*args, **kwargs):
            raise ExecutionFailure("VERIFICATION_FAILED")

        monkeypatch.setattr(execution_service, "execute_node", fail_tool)
        failed_id = client.post(base + "/execution-runs", json=body, headers=key()).json()["id"]
        failed = wait_run(client, base + "/execution-runs/" + failed_id)
        assert failed["status"] == "FAILED" and failed["error_code"] == "VERIFICATION_FAILED"
        assert [node["status"] for node in failed["nodes"]] == ["FAILED", "BLOCKED"]
        assert failed["artifacts"] == []

        worker_parked = Event()

        def park_worker(self):
            worker_parked.set()
            return False

        monkeypatch.setattr(execution_service.ExecutionService, "_process_next", park_worker)
        # 等到执行线程实际进入替身，避免先前排队的轮询仍能认领新运行。
        assert worker_parked.wait(5)
        queued = client.post(base + "/execution-runs", json=body, headers=key()).json()
        assert queued["status"] == "QUEUED"
        queued_url = base + "/execution-runs/" + queued["id"]

        previous = client.get(discussion).json()
        change = app_plan(client, discussion, previous, "将产品名称改为离线待办新版")
        patch = generate(client, change, previous)
        assert apply(client, change, previous, patch).status_code == 200
        assert sign(client, discussion, client.get(discussion).json())["decision"]["ok"]
        assert bind(client, base, frozen).json()["error"]["code"] == "EXECUTION_SOURCE_NOT_CURRENT"

    monkeypatch.delenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE")
    with TestClient(create_app(db)) as client:
        assert client.get(run_url).json() == state
        interrupted = client.get(queued_url).json()
        assert interrupted["status"] == "INTERRUPTED" and interrupted["error_code"] == "PROCESS_RESTARTED"
        assert not (tmp_path / "workflow.sqlite3.execution" / queued["id"]).exists()
        assert client.get(base + "/execution-runs").json()["enabled"] is False
        response = client.post(base + "/execution-runs", json=body, headers=key())
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "EXECUTION_FIXTURE_DISABLED"
