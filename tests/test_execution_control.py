"""验收运行控制、安全停点与审批恢复。"""
from contextlib import asynccontextmanager
import json
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.execution import journal, service
from backend.execution.model import ModelReply, ToolCall
from backend.execution.runtime import ExecutionFailure
from backend.main import create_app
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from backend.platform.storage import SQLiteStore
from test_delivery_targets import key
from test_native_execution import freeze, wait_run
from test_planning_service import await_status, run_job
from test_workflow_review import CASES, fixture_file, handed


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-test-key")
    fixtures = {}

    class PlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def provider(*args):
        yield PlanningFixture(fixture_id="control", fixtures=fixtures)

    db = tmp_path / "control.sqlite3"

    def app(**kwargs):
        return create_app(db, planning_provider_factory=provider, **kwargs)

    def frozen(client, *, case=CASES[1], transform=None, **options):
        base, _, spec = handed(client, monkeypatch, case, **options)
        proposal = fixture_file(tmp_path, "control", spec).read_text(encoding="utf-8")
        if transform:
            proposal = json.dumps(transform(json.loads(proposal)), ensure_ascii=False)
        fixtures["control"] = ProviderResponse(content=proposal, finish_reason="stop")
        plan = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
        return base, plan

    return app, frozen


def graph(*, human=True):
    types = [("entry", "start"), ("work", "agent"), ("confirm", "human"), ("exit", "end")]
    if not human:
        types.pop(2)
    return {
        "schema_version": "workflow-definition/v1",
        "nodes": [{"node_id": id_, "kind": kind, **({"source_task_id": "T1"} if kind == "agent" else {})}
                  for id_, kind in types],
        "stages": [{"stage_id": "run", "node_ids": [id_ for id_, _ in types]}],
        "control_edges": [{"from": before[0], "to": after[0]} for before, after in zip(types, types[1:])],
        "data_bindings": ([{"from_node": "work", "from_port": "patch", "to_node": "confirm", "to_port": "candidate"}]
                          if human else []),
    }


def launch(client, base, plan, definition, **options):
    response = client.post(base + "/execution-bindings", json={
        "plan_revision_id": plan["id"], "workflow": definition, **options,
    })
    assert response.status_code == 200, response.text
    response = client.post(base + "/execution-runs", json={"binding_id": response.json()["id"]}, headers=key())
    assert response.status_code == 202, response.text
    return base + "/execution-runs/" + response.json()["id"]


def wait_status(client, path, status):
    until = monotonic() + 8
    while monotonic() < until:
        state = client.get(path).json()
        if state["status"] == status:
            return state
        sleep(.03)
    pytest.fail(f"did not enter {status}: {state}")


def events(client, path):
    return [json.loads(line[6:]) for line in client.get(path + "/events?follow=false").text.splitlines()
            if line.startswith("data: ")]


def command(client, path, run, action, **options):
    return client.post(path + "/commands", json={"command_id": str(uuid4()),
                       "expected_revision": run["control_revision"], "action": action, **options})


@pytest.mark.parametrize("stop_at", ["model", "tool", "publication", "downstream", "child"])
def test_process_exit_reuses_only_committed_work(project, tmp_path, monkeypatch, stop_at):
    app, frozen = project

    async def disabled_worker(self):
        return

    class ConfiguredProvider:
        def __init__(self, api_key, model):
            self.model = model

    if stop_at == "child":
        monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    with monkeypatch.context() as scoped:
        scoped.setattr(service.ExecutionService, "_work", disabled_worker)
        with TestClient(app(execution_provider_factory=ConfiguredProvider)) as client:
            base, plan = frozen(client)
            options = ({"mode": "DEEPSEEK", "allow_delegation": True, "check": {"kind": "python"}}
                       if stop_at == "child" else {})
            path = launch(client, base, plan, graph(human=False), **options)
            queued = client.get(path).json()
            assert queued["status"] == "QUEUED"

    crash_script = """
import json, os, sys
from threading import Event
from fastapi.testclient import TestClient
from backend.execution import runtime, service
from backend.execution.model import ModelReply, ToolCall
from backend.main import create_app

point = sys.argv[2]
class TestProvider:
    def __init__(self, api_key, model):
        self.model = model

    def complete(self, messages, tools, **kwargs):
        if json.loads(messages[1]["content"]).get("agent_profile") == "implementation":
            os._exit(71)
        results = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
        if results:
            call = ToolCall("wait", "wait_agent", {"child_id": results[0]["child_id"]})
        else:
            call = ToolCall("spawn", "spawn_agent", {
                "profile": "implementation", "objective": "Produce the isolated candidate",
                "input_ids": [], "requirement_ids": [], "deliverable_ids": ["patch"], "budget_tokens": 6200,
            })
        return ModelReply("", (call,), 50, 20, 70, "tool_calls")

if point in ("publication", "downstream"):
    finish = service.ExecutionService._finish_node
    def stop_at_publication(self, run, node, *args):
        if node["kind"] == "agent" and point == "publication":
            os._exit(71)
        result = finish(self, run, node, *args)
        if node["kind"] == "agent" and point == "downstream":
            os._exit(71)
        return result
    service.ExecutionService._finish_node = stop_at_publication
elif point == "tool":
    execute = service.execute_node
    def stop_after_intent(workspace, *, emit, **args):
        def stop(kind, payload, activity_id=None):
            emit(kind, payload, activity_id)
            if kind == "tool.started":
                os._exit(71)
        return execute(workspace, emit=stop, **args)
    service.execute_node = stop_after_intent
elif point == "model":
    def stop_inside_fixture_model(*args):
        os._exit(71)
    runtime._FixtureModel.respond = staticmethod(stop_inside_fixture_model)

with TestClient(create_app(sys.argv[1], execution_provider_factory=TestProvider)):
    Event().wait(12)
"""
    db = tmp_path / "control.sqlite3"
    result = subprocess.run([sys.executable, "-B", "-c", crash_script, str(db), stop_at],
                            capture_output=True, timeout=20)
    assert result.returncode == 71, result.stderr.decode(errors="replace")

    store = SQLiteStore(db)
    with TestClient(app(execution_provider_factory=ConfiguredProvider)) as client:
        if stop_at == "downstream":
            done = wait_run(client, path)
            assert done["status"] == "SUCCEEDED", done
            tracked = events(client, path)
            assert any(e["type"] == "run.checkpoint_restored" for e in tracked)
            assert sum(e["type"] == "node.started" and e["node_id"] == "work" for e in tracked) == 1
            assert sum(e["type"] == "artifact.registered" for e in tracked) == 1
            return

        recovered = client.get(path).json()
        assert recovered["status"] == "INTERRUPTED"
        assert recovered["error_code"] == "PROCESS_RESTARTED"
        assert recovered["artifacts"] == []
        if stop_at == "child":
            [child] = [row for row in recovered["agents"] if row["parent_agent_id"] is not None]
            assert child["status"] == "INTERRUPTED"
            assert child["usage"]["model_calls"] == 1 and child["usage"]["total_tokens"] == 0
            assert any(e["type"] == "model.started" and e["agent_id"] == child["id"] for e in events(client, path))
            return
        assert recovered["reconciliation_required"] == (stop_at == "tool")
        with store.connect() as conn:
            [attempt] = conn.execute("SELECT id,status FROM execution_attempts WHERE run_id=? AND node_id='work'",
                                     (queued["id"],)).fetchall()
            assert attempt["status"] == "INTERRUPTED"
            old_attempt_id = attempt["id"]

        if stop_at == "tool":
            denied = command(client, path, recovered, "retry")
            assert denied.status_code == 409
            assert denied.json()["error"]["code"] == "EXECUTION_RECONCILIATION_REQUIRED"
        accepted = command(client, path, recovered, "retry", reconciled=stop_at == "tool")
        assert accepted.status_code == 200, accepted.text
        done = wait_run(client, path)
        assert done["status"] == "SUCCEEDED", done
        [artifact] = done["artifacts"]
        assert old_attempt_id not in artifact["path"]
        tracked = events(client, path)
        assert sum(e["type"] == "node.started" and e["node_id"] == "entry" for e in tracked) == 1
        assert sum(e["type"] == "node.started" and e["node_id"] == "work" for e in tracked) == 2
        assert sum(e["type"] == "artifact.registered" for e in tracked) == 1


@pytest.mark.parametrize("approve", [True, False])
def test_human_gate_is_scoped_to_frozen_inputs_and_survives_restart(project, approve):
    app, frozen = project
    with TestClient(app()) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph())
        waiting = wait_status(client, path, "WAITING_USER")
        [approval] = waiting["approvals"]
        assert approval["status"] == "PENDING"
        assert approval["subject"]["inputs"][0]["sha256"] == waiting["artifacts"][0]["sha256"]
        assert not any(e["node_id"] == "exit" and e["type"] == "node.started" for e in events(client, path))
    with TestClient(app()) as client:
        assert client.get(path).json() == waiting
        approval_path = path + "/approvals/" + approval["id"]
        request = {"subject_hash": approval["subject_hash"], "decision": "approve" if approve else "deny"}
        assert client.post(approval_path, json={**request, "subject_hash": "sha256:" + "a" * 64}).status_code == 409
        assert client.post(approval_path, json=request).status_code == 200
        assert client.post(approval_path, json=request).status_code == 200
        assert client.post(approval_path, json={**request, "decision": "deny" if approve else "approve"}).status_code == 409
        finished = wait_run(client, path)
        assert finished["status"] == ("SUCCEEDED" if approve else "FAILED")
        stream = events(client, path)
        assert sum(e["node_id"] == "work" and e["type"] == "node.started" for e in stream) == 1
        assert sum(e["type"] == "approval.resolved" for e in stream) == 1
        assert any(e["node_id"] == "exit" and e["type"] == "node.started" for e in stream) == approve


def test_pause_drains_current_node_and_duplicate_command_does_not_reschedule(project, monkeypatch):
    app, frozen = project
    entered, unblock = Event(), Event()
    original = service.execute_node

    def gated(*args, **kwargs):
        entered.set()
        assert unblock.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "execute_node", gated)
    with TestClient(app()) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph(human=False))
        try:
            assert entered.wait(8)
            running = client.get(path).json()
            body = {"command_id": str(uuid4()), "expected_revision": running["control_revision"], "action": "pause"}
            response = client.post(path + "/commands", json=body)
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "PAUSING"
            assert client.post(path + "/commands", json=body).status_code == 200
            assert client.post(path + "/commands", json={**body, "action": "resume"}).status_code == 409
            assert command(client, path, running, "cancel").status_code == 409
        finally:
            unblock.set()
        paused = wait_status(client, path, "PAUSED")
        assert [row["status"] for row in paused["nodes"] if row["node_id"] == "exit"] == ["PENDING"]
        assert command(client, path, paused, "resume").status_code == 200
        assert wait_run(client, path)["status"] == "SUCCEEDED"
        stream = events(client, path)
        assert sum(e["type"] == "run.pause_requested" for e in stream) == 1
        assert sum(e["node_id"] == "work" and e["type"] == "node.started" for e in stream) == 1


def test_retry_uses_new_attempt_and_keeps_already_validated_nodes(project, monkeypatch):
    app, frozen = project
    execute = service.execute_node
    tries = 0

    def flaky(*args, **kwargs):
        nonlocal tries
        tries += 1
        if tries == 1:
            raise ExecutionFailure("TEST_RETRYABLE_FAILURE")
        return execute(*args, **kwargs)

    monkeypatch.setattr(service, "execute_node", flaky)
    with TestClient(app()) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph(human=False))
        failed = wait_run(client, path)
        assert failed["error_code"] == "TEST_RETRYABLE_FAILURE"
        assert command(client, path, failed, "retry").status_code == 200
        assert wait_run(client, path)["status"] == "SUCCEEDED"
        stream = events(client, path)
        work_attempts = [e["attempt_id"] for e in stream if e["node_id"] == "work" and e["type"] == "attempt.started"]
        assert len(set(work_attempts)) == 2
        assert sum(e["node_id"] == "entry" and e["type"] == "node.started" for e in stream) == 1


def test_unknown_tool_intent_requires_reconciliation_and_is_not_replayed(project, tmp_path, monkeypatch):
    app, frozen = project
    worker = service.ExecutionService._process_next
    monkeypatch.setattr(service.ExecutionService, "_process_next", lambda self: False)
    with TestClient(app()) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph(human=False))
        pid, rid = base.rsplit("/", 1)[-1], path.rsplit("/", 1)[-1]
        store = SQLiteStore(tmp_path / "control.sqlite3")
        with store._write() as conn:
            run = journal.require_run(conn, pid, rid)
            journal.update_run(conn, run, "RUNNING")
            attempt_id, agent_id = str(uuid4()), str(uuid4())
            conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id=? AND node_id='work'", (rid,))
            conn.execute("INSERT INTO execution_attempts VALUES (?,?,?,?,'RUNNING')", (attempt_id, rid, "work", agent_id))
            journal.track_intent(conn, run, {"id": attempt_id}, "tool.started", {"tool": "write_candidate"}, "unknown-op")

    monkeypatch.setattr(service.ExecutionService, "_process_next", worker)
    with TestClient(app()) as client:
        interrupted = client.get(path).json()
        assert interrupted["status"] == "INTERRUPTED" and interrupted["reconciliation_required"]
        blocked = command(client, path, interrupted, "retry")
        assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "EXECUTION_RECONCILIATION_REQUIRED"
        assert command(client, path, interrupted, "retry", reconciled=True).status_code == 200
        assert wait_run(client, path)["status"] == "SUCCEEDED"
        stream = events(client, path)
        assert sum(e["type"] == "run.reconciled" for e in stream) == 1
        assert not any(e["type"] == "tool.started" and e["activity_id"] == "unknown-op" for e in stream)
        with store.connect() as conn:
            old = conn.execute("SELECT status FROM execution_attempts WHERE id=?", (attempt_id,)).fetchone()
            assert old["status"] == "INTERRUPTED"


def test_running_instruction_is_injected_at_next_model_turn(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    entered, unblock = Event(), Event()
    received = []

    class Model:
        def __init__(self, key, model):
            self.model = model

        def complete(self, messages, tools, **kwargs):
            if len(messages) == 2:
                entered.set()
                assert unblock.wait(8)
                calls = (ToolCall("discover", "list_workspace", {}),)
            else:
                received.extend(row["content"] for row in messages if row["role"] == "user")
                calls = (ToolCall("write", "write_candidate", {
                    "deliverable_id": "patch", "expected_sha256": None, "content": "def title(): return 'work'\n",
                }), ToolCall("submit", "submit", {}))
            return ModelReply("", calls, 50, 20, 70, "tool_calls")

    with TestClient(app(execution_provider_factory=Model)) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph(human=False), mode="DEEPSEEK",
                      check={"kind": "python", "required_names": ["title"]})
        try:
            assert entered.wait(8)
            body = {"instruction_id": str(uuid4()), "scope": "node", "target_id": "work",
                    "text": "请使用简洁命名", "kind": "guidance"}
            assert client.post(path + "/instructions", json={**body, "instruction_id": str(uuid4()),
                        "kind": "change_request"}).status_code == 409
            assert client.post(path + "/instructions", json=body).status_code == 202
            assert client.post(path + "/instructions", json=body).status_code == 202
        finally:
            unblock.set()
        assert wait_run(client, path)["status"] == "SUCCEEDED"
        assert any(body["text"] in message for message in received)
        stream = events(client, path)
        [applied] = [e for e in stream if e["type"] == "instruction.applied"]
        assert applied["node_id"] == "work"
        assert sum(e["type"] == "instruction.received" and e["payload"]["instruction_id"] == body["instruction_id"]
               for e in stream) == 1
