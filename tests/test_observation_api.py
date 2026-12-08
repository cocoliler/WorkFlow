"""项目级 Run 读契约：归属校验、观测可用性降级与客户端错误映射。"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.discussions.errors import ApiError
from backend.main import create_app
from backend.observation.client import ObservatoryClient
from observatory.prototype.wf_observe.server import ApiHandler, Application


def headers():
    return {"Idempotency-Key": str(uuid4())}


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.delenv("WORKFLOW_OBSERVATORY_URL", raising=False)


def seed(db: Path) -> dict:
    """写入项目、签收规格与冻结计划引用，只保留观测读路径需要的最小数据。"""
    project_id, spec_id, plan_id, run_id = (str(uuid4()) for _ in range(4))
    app = create_app(db)
    with TestClient(app):
        with app.state.services.projects.store._write() as conn:
            conn.execute("INSERT INTO projects(id, name, created_at, updated_at) VALUES (?,?,?,?)",
                         (project_id, "观测项目", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
            conn.execute("""INSERT INTO project_spec_revisions
                            (id, project_id, session_id, draft_id, review_id, revision, confirmed_at, content_hash, content_json)
                            VALUES (?,?,?,?,?,?,?,?,?)""",
                         (spec_id, project_id, str(uuid4()), str(uuid4()), str(uuid4()), 1,
                          "2026-01-01T00:00:00Z", "a" * 64, "{}"))
            conn.execute("INSERT INTO plan_revision_refs(id, project_id, spec_revision_id, plan_hash) VALUES (?,?,?,?)",
                         (plan_id, project_id, spec_id, "b" * 64))
    return {"app": app, "project_id": project_id, "plan_id": plan_id, "run_id": run_id}


class FakeObservation:
    def __init__(self, *, runs=None, snapshot=None, events=None, report=None, evidence=None, error=None):
        self.runs = runs or []
        self._snapshot = snapshot
        self._events = events or []
        self._report = report
        self._evidence = evidence
        self.error = error
        self.calls = []

    def _guard(self):
        if self.error is not None:
            raise self.error

    def list_runs(self):
        self.calls.append("list")
        self._guard()
        return self.runs

    def snapshot(self, run_id, at_seq=None):
        self.calls.append(("snapshot", run_id, at_seq))
        self._guard()
        result = json.loads(json.dumps(self._snapshot))
        result["run"]["id"] = run_id
        if at_seq is not None:
            result["run"]["snapshot_seq"] = min(at_seq, result["run"]["snapshot_seq"])
        return result

    def events(self, run_id, after_seq, limit):
        self.calls.append(("events", run_id, after_seq, limit))
        self._guard()
        return self._events[:limit]

    def report(self, run_id):
        self.calls.append(("report", run_id))
        self._guard()
        return dict(self._report)

    def evidence(self, run_id, at_seq=None):
        self.calls.append(("evidence", run_id, at_seq))
        self._guard()
        return dict(self._evidence)


def summary(run_id, plan_id):
    return {"id": run_id, "status": "RUNNING", "profile_id": "profile.v1", "created_at": "2026-01-02T00:00:00Z",
            "plan_revision_id": plan_id, "plan_hash": "sha256:" + "b" * 64,
            "source": "execution", "mode": "MOCK",
            "started_at": "2026-01-02T00:00:01Z", "ended_at": None, "correlation_id": "prj-1",
            "snapshot_seq": 7, "progress": 50,
            "counters": {"total": 4, "pending": 0, "running": 2, "waiting_approval": 0,
                         "completed": 2, "failed": 0, "blocked": 0, "retrying": 0}}


def snapshot(run_id, plan_id):
    return {"schema_version": "1.0",
            "run": {"id": run_id, "status": "RUNNING", "snapshot_seq": 7, "created_at": "2026-01-02T00:00:00Z",
                    "plan_revision_id": plan_id, "plan_hash": "b" * 64},
            "tasks": [{"task_id": "prepare", "name": "准备", "status": "SUCCEEDED", "dependencies": [],
                       "attempt_count": 1, "artifact_ids": []}],
            "attempts": [], "tools": [], "approvals": [], "artifacts": [],
            "counters": {"total": 1, "pending": 0, "running": 0, "waiting_approval": 0,
                         "completed": 1, "failed": 0, "blocked": 0, "retrying": 0}}


def test_registered_run_is_scoped_to_project(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    app.state.observation.client = FakeObservation(
        runs=[{**summary(run_id, plan_id), "native": True}], snapshot=snapshot(run_id, plan_id),
        report={"run_id": run_id, "facts": []},
    )
    with TestClient(app) as client:
        created = client.post(f"/api/v1/projects/{project_id}/runs",
                              json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())
        assert created.status_code == 201, created.text
        assert created.json()["observed"] is True
        assert created.json()["status"] == "RUNNING"
        assert created.json()["spec_revision"] == 1

        listed = client.get(f"/api/v1/projects/{project_id}/runs").json()
        assert listed["observatory"] == "ok"
        assert [item["run_id"] for item in listed["items"]] == [run_id]
        assert listed["items"][0]["counters"]["total"] == 4
        assert "native" not in created.json() and "native" not in listed["items"][0]

        other = client.post("/api/v1/projects", json={"name": "另一个项目"}, headers=headers()).json()
        assert client.get(f"/api/v1/projects/{other['id']}/runs").json()["items"] == []
        for suffix in ("", "/events", "/report"):
            assert client.get(f"/api/v1/projects/{other['id']}/runs/{run_id}{suffix}").status_code == 404
        assert client.get(f"/api/v1/projects/{project_id}/runs/{uuid4()}").status_code == 404


def test_snapshot_events_and_report_passthrough(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    fake = FakeObservation(runs=[summary(run_id, plan_id)], snapshot=snapshot(run_id, plan_id),
                           events=[{"run_id": run_id, "event_id": f"event-{index}", "seq": index,
                                    "type": "task.started", "payload": {}} for index in range(1, 4)],
                           report={"run_id": run_id, "completion": {"total": 1}})
    app.state.observation.client = fake
    with TestClient(app) as client:
        client.post(f"/api/v1/projects/{project_id}/runs",
                    json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())

        latest = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}").json()
        assert latest["run"]["id"] == run_id
        assert latest["link"]["plan_revision_id"] == plan_id
        assert latest["link"]["plan_hash"] == "b" * 64
        assert latest["at_seq"] is None

        replay = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}?at_seq=3").json()
        assert replay["at_seq"] == 3
        assert ("snapshot", run_id, 3) in fake.calls

        page = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/events?after_seq=0&limit=2").json()
        assert page["has_more"] is True and page["next_cursor"] == 2 and len(page["items"]) == 2
        assert ("events", run_id, 0, 3) in fake.calls

        report = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/report").json()
        assert report["completion"] == {"total": 1} and report["link"]["run_id"] == run_id


def test_evidence_is_project_scoped_and_keeps_replay_position(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    app.state.observation.client = FakeObservation(
        runs=[summary(run_id, plan_id)], snapshot=snapshot(run_id, plan_id),
        evidence={"run_id": run_id, "at_seq": 3, "generated_at": "2026-01-02T00:00:02Z",
                  "evidence": {"summary": {"replay_matches_snapshot": True}, "bottlenecks": {},
                               "failure_tree": [], "artifact_lineage": []}},
    )
    with TestClient(app) as client:
        client.post(f"/api/v1/projects/{project_id}/runs",
                    json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())
        response = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/evidence?at_seq=3")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["at_seq"] == 3
        assert body["evidence"]["summary"]["replay_matches_snapshot"] is True
        assert body["link"]["project_id"] == project_id

        other = client.post("/api/v1/projects", json={"name": "另一个项目"}, headers=headers()).json()
        assert client.get(f"/api/v1/projects/{other['id']}/runs/{run_id}/evidence").status_code == 404


def test_evidence_rejects_an_upstream_run_mismatch(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    app.state.observation.client = FakeObservation(
        runs=[summary(run_id, plan_id)], snapshot=snapshot(run_id, plan_id),
        evidence={"run_id": "another-run", "evidence": {}},
    )
    with TestClient(app) as client:
        client.post(f"/api/v1/projects/{project_id}/runs",
                    json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())
        response = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/evidence")
    assert response.status_code == 502


def test_flowstudio_reads_real_observatory_snapshot_events_report_and_evidence(tmp_path):
    seeded = seed(tmp_path / "flowstudio.sqlite3")
    app, project_id, plan_id = (seeded[key] for key in ("app", "project_id", "plan_id"))
    original = Application(data_dir=tmp_path / "original", step_delay=0)
    original_run = original.list_runs()[0]["id"]
    data = tmp_path / "observatory"
    data.mkdir()
    events = [json.loads(line) for line in (tmp_path / "original" / f"{original_run}.jsonl").read_text(encoding="utf-8").splitlines()]
    events[0]["payload"].update(plan_revision_id=plan_id, plan_hash="sha256:" + "b" * 64)
    (data / f"{original_run}.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    observatory = Application(data_dir=data, step_delay=0)
    run_id = observatory.list_runs()[0]["id"]
    handler = type("BoundObservatoryHandler", (ApiHandler,), {
        "app": observatory,
        "log_message": lambda self, *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app.state.observation.client = ObservatoryClient(f"http://127.0.0.1:{server.server_port}")
    try:
        with TestClient(app) as client:
            created = client.post(f"/api/v1/projects/{project_id}/runs",
                                  json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())
            assert created.status_code == 201, created.text
            assert created.json()["source"] == "simulation"
            assert created.json()["binding_status"] == "verified"

            snapshot_response = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}")
            assert snapshot_response.status_code == 200, snapshot_response.text
            assert snapshot_response.json()["run"]["id"] == run_id

            event_response = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/events?limit=2")
            assert event_response.status_code == 200, event_response.text
            assert event_response.json()["has_more"] is True
            assert [item["seq"] for item in event_response.json()["items"]] == [1, 2]

            report_response = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/report")
            assert report_response.status_code == 200, report_response.text
            assert report_response.json()["run_id"] == run_id

            evidence_response = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}/evidence")
            assert evidence_response.status_code == 200, evidence_response.text
            evidence = evidence_response.json()["evidence"]
            assert evidence["summary"]["replay_matches_snapshot"] is True
            assert "bottlenecks" in evidence and "failure_tree" in evidence
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_mismatched_run_cannot_be_registered_or_read_under_frozen_plan(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    wrong_plan = str(uuid4())
    fake = FakeObservation(runs=[summary(run_id, wrong_plan)], snapshot=snapshot(run_id, wrong_plan))
    app.state.observation.client = fake
    base = f"/api/v1/projects/{project_id}/runs"
    body = {"run_id": run_id, "plan_revision_id": plan_id}
    with TestClient(app) as client:
        rejected = client.post(base, json=body, headers=headers())
        assert rejected.status_code == 409
        assert client.get(base).json()["items"] == []
        app.state.services.execution.register({"id": run_id, "project_id": project_id, "plan_revision_id": plan_id})
        item = client.get(base).json()["items"][0]
        assert item["binding_status"] == "mismatch" and not item["observed"]
        for suffix in ("", "/events", "/report", "/evidence"):
            assert client.get(f"{base}/{run_id}{suffix}").status_code == 409
        fake.runs[0] = {**summary(run_id, plan_id), "plan_hash": "c" * 64}
        fake._snapshot = snapshot(run_id, plan_id)
        fake._snapshot["run"]["plan_hash"] = "c" * 64
        assert client.get(base).json()["items"][0]["binding_status"] == "mismatch"
        assert client.get(f"{base}/{run_id}").status_code == 409


def test_run_list_cursor_and_registration_idempotency(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id = (seeded[key] for key in ("app", "project_id", "plan_id"))
    run_ids = ["run_page_a", "run_page_b", "run_page_c"]
    fake = FakeObservation(runs=[summary(run_id, plan_id) for run_id in run_ids])
    app.state.observation.client = fake
    with TestClient(app) as client:
        for index, run_id in enumerate(run_ids):
            app.state.services.execution.register(
                {"id": run_id, "project_id": project_id, "plan_revision_id": plan_id}, f"seed-{index}")
        first = client.get(f"/api/v1/projects/{project_id}/runs?limit=2").json()
        assert [item["run_id"] for item in first["items"]] == [run_ids[2], run_ids[1]]
        assert first["has_more"] is True
        second = client.get(f"/api/v1/projects/{project_id}/runs?limit=2&after={first['next_cursor']}").json()
        assert [item["run_id"] for item in second["items"]] == [run_ids[0]]
        assert second["has_more"] is False

        new_run_id = "run_idempotent_1"
        body = {"run_id": new_run_id, "plan_revision_id": plan_id}
        key = str(uuid4())
        path = f"/api/v1/projects/{project_id}/runs"
        one = client.post(path, json=body, headers={"Idempotency-Key": key})
        fake.runs.append({**summary(new_run_id, plan_id), "status": "SUCCEEDED"})
        two = client.post(path, json=body, headers={"Idempotency-Key": key})
        assert one.status_code == two.status_code == 201
        assert one.json()["run_id"] == two.json()["run_id"] == new_run_id
        assert one.json() == two.json()
        conflict = client.post(path, json={**body, "run_id": "run_different"},
                               headers={"Idempotency-Key": key})
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_observatory_outage_keeps_registered_runs_visible(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    app.state.observation.client = FakeObservation(
        error=ApiError("OBSERVATORY_UNAVAILABLE", "观测服务不可用", status=503))
    with TestClient(app) as client:
        client.post(f"/api/v1/projects/{project_id}/runs",
                    json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())

        page = client.get(f"/api/v1/projects/{project_id}/runs").json()
        assert page["observatory"] == "unavailable"
        assert page["items"][0]["observed"] is False and page["items"][0]["status"] is None
        assert client.get(f"/api/v1/projects/{project_id}/runs/{run_id}").status_code == 503


def test_register_requires_idempotency_key(tmp_path):
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id, run_id = (seeded[key] for key in ("app", "project_id", "plan_id", "run_id"))
    with TestClient(app) as client:
        response = client.post(f"/api/v1/projects/{project_id}/runs",
                               json={"run_id": run_id, "plan_revision_id": plan_id})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"


def test_observatory_style_run_id_is_accepted(tmp_path):
    """观测服务的运行号是 ``run_<时间>_<随机>``，不是 UUID，也要能登记与读取。"""
    seeded = seed(tmp_path / "db.sqlite3")
    app, project_id, plan_id = (seeded[key] for key in ("app", "project_id", "plan_id"))
    run_id = "run_20261204T120000_ab12cd"
    app.state.observation.client = FakeObservation(runs=[summary(run_id, plan_id)], snapshot=snapshot(run_id, plan_id),
                                                   report={"run_id": run_id})
    with TestClient(app) as client:
        created = client.post(f"/api/v1/projects/{project_id}/runs",
                              json={"run_id": run_id, "plan_revision_id": plan_id}, headers=headers())
        assert created.status_code == 201, created.text
        assert created.json()["run_id"] == run_id
        assert client.get(f"/api/v1/projects/{project_id}/runs/{run_id}").status_code == 200
        assert client.get(f"/api/v1/projects/{project_id}/runs/{'x' * 200}").status_code == 422


class _Stub(BaseHTTPRequestHandler):
    routes: dict = {}

    def do_GET(self):  # noqa: N802 - http.server 接口
        status, body = self.routes.get(self.path.split("?")[0], (404, {"error": {"code": "NOT_FOUND"}}))
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # 静默
        return


@pytest.fixture
def stub_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", _Stub
    finally:
        server.shutdown()
        server.server_close()


def test_client_maps_transport_and_http_errors(stub_server):
    base, handler = stub_server
    handler.routes = {"/api/v1/runs": (200, {"runs": [{"id": "run-1"}]}),
                      "/api/v1/runs/run-1": (200, {"run": {"id": "run-1"}}),
                      "/api/v1/runs/run-1/export": (200, {"run_id": "run-1", "evidence": {}})}
    client = ObservatoryClient(base)
    assert client.list_runs() == [{"id": "run-1"}]
    assert client.snapshot("run-1")["run"]["id"] == "run-1"
    assert client.evidence("run-1")["run_id"] == "run-1"

    missing = ObservatoryClient(base)
    with pytest.raises(ApiError) as error:
        missing.snapshot("run-missing")
    assert error.value.code == "NOT_FOUND" and error.value.status == 404

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    with pytest.raises(ApiError) as offline:
        ObservatoryClient(f"http://127.0.0.1:{closed_port}", timeout=0.5).list_runs()
    assert offline.value.code == "OBSERVATORY_UNAVAILABLE" and offline.value.status == 503

    for bad in (
        "ftp://127.0.0.1:8010", "http://user:secret@127.0.0.1:8010", "http://127.0.0.1:8010/?a=1",
        "http://example.com:8010", "http://127.0.0.1:8010/proxy", "http://127.0.0.1:bad",
        "http://[::1",
    ):
        with pytest.raises(ApiError) as invalid:
            ObservatoryClient(bad).list_runs()
        assert invalid.value.code == "OBSERVATORY_UNAVAILABLE"
        assert "secret" not in str(invalid.value)
