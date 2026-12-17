"""Planning and execution from the built-in sample without running discussion."""

from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.main import create_app


def key():
    return {"Idempotency-Key": str(uuid4())}


def wait(client, path, *, timeout=15):
    deadline = monotonic() + timeout
    state = None
    while monotonic() < deadline:
        state = client.get(path).json()
        if state["status"] not in {"QUEUED", "RUNNING"}:
            return state
        sleep(0.05)
    raise AssertionError(state)


def create_project(client):
    response = client.post("/api/v1/projects", json={"name": "样例流程"}, headers=key())
    assert response.status_code == 201, response.text
    return "/api/v1/projects/" + response.json()["id"]


def test_sample_import_plan_freeze_and_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE", "e2e-handoff")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    with TestClient(create_app(tmp_path / "sample.sqlite3")) as client:
        base = create_project(client)

        installed = client.post(base + "/planning-samples", json={"sample": "e2e"}, headers=key())
        assert installed.status_code == 200, installed.text
        sample = installed.json()
        spec = sample["spec_revision"]
        context = sample["planning_context"]
        assert context["mode"] == "DESIGN_PACKAGE"
        assert context["module_count"] == 2

        planning_input = client.get(
            base + f"/spec-revisions/{spec['id']}/planning-input"
        )
        assert planning_input.status_code == 200, planning_input.text
        assert [item["id"] for item in planning_input.json()["design"]["modules"]] == [
            "mod-store", "mod-sync",
        ]

        again = client.post(base + "/planning-samples", json={"sample": "e2e"}, headers=key())
        assert again.status_code == 200, again.text
        assert again.json()["spec_revision"]["id"] == spec["id"]

        options = client.get(base + "/planning-options").json()
        assert options["real_configured"]
        assert options["offline_real_fixture"] == "e2e-handoff"
        assert "e2e-handoff" in options["fixtures"]

        started = client.post(base + "/planning-runs", json={
            "spec_revision_id": spec["id"],
            "mode": "REAL",
            "strategy": "direct",
        }, headers=key())
        assert started.status_code == 202, started.text
        run = wait(client, base + "/planning-runs/" + started.json()["id"])
        assert run["status"] == "SUCCEEDED", run
        covered = {
            requirement_id
            for task in run["result"]["proposal"]["tasks"]
            for requirement_id in task["source_requirement_ids"]
        }
        assert covered == {"R1", "R2", "R3"}

        frozen = client.post(base + "/planning-runs/" + run["id"] + "/apply", json={
            "expected_revision": 0,
            "confirmed_assumption_ids": [],
        }, headers=key())
        assert frozen.status_code == 200, frozen.text
        plan = frozen.json()
        assert plan["mode"] == "REAL"

        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"],
            "executor": "engineering.native",
            "mode": "FIXTURE",
        }, headers=key())
        assert binding.status_code == 200, binding.text
        execution_started = client.post(base + "/execution-runs", json={
            "binding_id": binding.json()["id"],
        }, headers=key())
        assert execution_started.status_code == 202, execution_started.text
        execution = wait(
            client,
            base + "/execution-runs/" + execution_started.json()["id"],
            timeout=30,
        )
        assert execution["status"] == "SUCCEEDED", execution


def test_spec_only_sample_and_unknown_sample(tmp_path):
    with TestClient(create_app(tmp_path / "samples.sqlite3")) as client:
        base = create_project(client)
        installed = client.post(
            base + "/planning-samples", json={"sample": "spec-only"}, headers=key()
        )
        assert installed.status_code == 200, installed.text
        assert installed.json()["planning_context"]["mode"] == "SPEC_ONLY"

        unknown = client.post(
            base + "/planning-samples", json={"sample": "missing"}, headers=key()
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "NOT_FOUND"
