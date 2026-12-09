import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import jsonschema
import pytest

from backend.discussions.errors import ApiError
from backend.discussions.routes import build_service
from backend.main import create_app
from backend.platform.config import Settings
from backend.platform.contracts import ArtifactRegistration, PlanRegistration, RunRegistration
from backend.platform.storage import SQLiteStore
from spec_handoff import content_hash
from spec_handoff.handoff import SubmissionRecord, SubmissionStatus
from spec_handoff.signoff import SpecHandoff


def headers():
    return {"Idempotency-Key": str(uuid4()), "X-Request-Id": "test-s2"}


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")


def create_project(client, name, request_headers=None):
    response = client.post("/api/v1/projects", json={"name": name}, headers=request_headers or headers())
    assert response.status_code == 201, response.text
    return response.json()


def test_missing_execution_key_leaves_projects_available(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    database = tmp_path / "db.sqlite3"
    with TestClient(create_app(database)) as client:
        project = create_project(client, "Local project")
        runs = client.get(f"/api/v1/projects/{project['id']}/execution-runs")
        assert runs.json()["real_enabled"] is False
    assert any("未配置 DEEPSEEK_API_KEY" in record.message for record in caplog.records)
    with TestClient(create_app(database)) as client:
        assert client.get(f"/api/v1/projects/{project['id']}").json() == project


def test_project_authority_and_correlated_errors(tmp_path, monkeypatch):
    secret = "secret-used-only-by-test"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)
    assert secret not in repr(Settings.from_environment())
    with TestClient(create_app(tmp_path / "db.sqlite3")) as client:
        h = headers()
        project = create_project(client, " Test project ", h)
        assert create_project(client, "Test project", h) == project
        assert client.post("/api/v1/projects", json={"name": "Another"}, headers=h).status_code == 409
        path = f"/api/v1/projects/{project['id']}"
        assert client.get(path).json() == project
        assert client.get("/api/v1/projects").json() == [project]
        assert client.post(f"/api/v1/projects/{uuid4()}/discussions", json={"idea": "A discussion"}, headers=headers()).status_code == 404
        for idea in ("First discussion", "Second discussion"):
            command = headers()
            response = client.post(path + "/discussions", json={"idea": idea}, headers=command)
            assert response.status_code == 201
            assert response.json()["project_id"] == project["id"]
            assert client.post(path + "/discussions", json={"idea": idea}, headers=command).json() == response.json()
        rejected = client.post("/api/v1/projects", json={secret: secret}, headers={"X-Request-Id": secret})
        assert rejected.status_code == 422
        assert secret not in rejected.text and secret not in rejected.headers["x-request-id"]
        assert rejected.headers["x-request-id"] == rejected.json()["error"]["request_id"]

        first = client.get(path + "/events?limit=1").json()
        assert first["has_more"]
        assert first["items"][0]["correlation_id"] == "test-s2"
        remaining = client.get(path + f"/events?after={first['next_cursor']}").json()
        events = first["items"] + remaining["items"]
        assert [event["event_type"] for event in events] == ["project.created", "discussion.created", "discussion.created"]
        assert len({event["event_id"] for event in events}) == 3
        schema = client.get(path + "/event-schema").json()
        for event in events:
            jsonschema.validate(event, schema)
            assert event["project_id"] == project["id"]
            assert "First discussion" not in json.dumps(event)


def test_legacy_upgrade_restart_backup_and_resource_isolation(tmp_path):
    db = tmp_path / "legacy.sqlite3"
    legacy = build_service(db)
    pid = str(uuid4())
    _, session = legacy.create(pid, "Existing discussion")
    _, malformed = legacy.create(pid, "Earlier unavailable receipt")
    fixture = Path(__file__).parents[1] / "spec_handoff/samples/campus-meeting.spec.json"
    content = json.loads(fixture.read_text(encoding="utf-8"))
    digest = content_hash(content)
    legacy.repo.record_handoff(session_id=session["id"], draft_id="legacy-v1", review_id="legacy-review",
                               input_version=1, content_hash=digest, content_json=json.dumps(content))
    legacy.repo.record_handoff(session_id=malformed["id"], draft_id="old-incomplete", review_id="legacy-review", input_version=1)
    backup = tmp_path / "before.sqlite3"
    SQLiteStore(db).backup_to(backup)
    with pytest.raises(FileExistsError):
        SQLiteStore(db).backup_to(backup)

    app = create_app(db)
    with TestClient(app) as client:
        path = f"/api/v1/projects/{pid}"
        assert client.get(f"/api/v1/discussions/{session['id']}").json()["project_id"] == pid
        assert client.get(f"/api/v1/discussions/{malformed['id']}").status_code == 200
        assert app.state.migration["legacy_projects"] == app.state.migration["imported_specs"] == 1
        assert app.state.migration["skipped_sources"] == 1
        records = client.get(path + "/spec-revisions").json()
        assert len(records) == 1
        spec = records[0]
        assert spec["content_hash"] == digest and spec["content"] == content
        assert client.get(path + "/spec-revisions/" + spec["id"]).json() == spec

        source = SpecHandoff(session["id"], pid, "legacy-v1", 1, "legacy-review", 1, content, digest, spec["confirmed_at"])
        with pytest.raises(ApiError) as blocked:
            app.state.discussion.engineering.submit_spec(SubmissionRecord(source, 0))
        assert blocked.value.code == "ENGINEERING_NOT_READY"
        assert app.state.discussion.engineering.submit_spec(SubmissionRecord(source, 1)).status == SubmissionStatus.CONFLICT

        other = create_project(client, "Other")
        assert client.get(f"/api/v1/projects/{other['id']}/spec-revisions/{spec['id']}").status_code == 404
        services = app.state.services
        plan = PlanRegistration(id=uuid4(), project_id=pid, spec_revision_id=spec["id"], plan_hash="a" * 64)
        with pytest.raises(ApiError, match="找不到同一项目"):
            services.planning.register(plan.model_copy(update={"project_id": UUID(other["id"])}))
        services.planning.register(plan)
        services.planning.register(plan)
        with pytest.raises(ApiError) as conflict:
            services.planning.register(plan.model_copy(update={"plan_hash": "b" * 64}))
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        run = RunRegistration(id=uuid4(), project_id=pid, plan_revision_id=plan.id)
        services.execution.register(run)
        artifact = ArtifactRegistration(id=uuid4(), project_id=pid, run_id=run.id, kind="manifest", sha256="a" * 64, size_bytes=10)
        services.delivery.register(artifact)
        overview = client.get(path + "/events").json()
        assert [item["event_type"] for item in overview["items"]] == [
            "spec.signed", "plan.registered", "run.registered", "artifact.registered",
        ]

    restarted = create_app(db)
    with TestClient(restarted) as client:
        assert restarted.state.migration == app.state.migration
        assert client.get(path + "/spec-revisions").json() == records
        assert client.get(path + "/events").json() == overview
        assert restarted.state.services.delivery.get(pid, artifact.id)["run_id"] == str(run.id)
    restored = tmp_path / "rollback.sqlite3"
    SQLiteStore(backup).backup_to(restored)
    with SQLiteStore(restored).connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM discussion_sessions").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name='projects'").fetchone()[0] == 0
        assert conn.execute("SELECT content_hash FROM spec_handoffs WHERE session_id=?", (session["id"],)).fetchone()[0] == digest
