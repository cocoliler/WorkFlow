"""Sample handoff injection: stage 2 planning and stage 3 execution without discussion."""

from contextlib import asynccontextmanager
import json
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.planning import provider as planning_provider
from backend.planning.pm.types import ModelLimits, ProviderResponse
from backend.planning.se_contracts import PlanningMode
from backend.planning.se_contracts.constants import MAX_OUTPUT_TOKENS, MODEL_CONTEXT_TOKENS


def key():
    return {"Idempotency-Key": str(uuid4())}


def wait(client, path):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        body = client.get(path).json()
        if body["status"] not in ("QUEUED", "RUNNING"):
            return body
        sleep(0.05)
    raise AssertionError("job did not finish")


def test_injected_design_package_drives_plan_and_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE", "e2e-handoff")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    with TestClient(create_app(tmp_path / "sample.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "样本流程"}, headers=key()).json()["id"]
        base = "/api/v1/projects/" + pid

        first = client.post(base + "/planning-samples", json={"sample": "e2e"}, headers=key())
        assert first.status_code == 200, first.text
        spec = first.json()["spec_revision"]
        context = first.json()["planning_context"]
        assert context["mode"] == "DESIGN_PACKAGE" and context["module_count"] == 2
        assert context["design_package_hash"]

        planning = base + f"/spec-revisions/{spec['id']}/planning-input"
        full = client.get(planning).json()
        assert [item["id"] for item in full["design"]["modules"]] == ["mod-store", "mod-sync"]
        summary = client.get(planning, params={"summary": True}).json()
        assert "requirements" not in summary["spec_content"]
        assert "requirements" not in summary["design"]["traceability"]
        assert summary["planning_context"] == context
        detail = client.get(planning + "/modules/mod-sync").json()
        assert detail["module"]["id"] == "mod-sync"
        assert {item["id"] for item in detail["requirements"]} == {"R2", "R3"}
        assert detail["planning_context"] == context

        again = client.post(base + "/planning-samples", json={"sample": "e2e"}, headers=key())
        assert again.json()["spec_revision"]["id"] == spec["id"]
        assert len(client.get(base + "/spec-revisions").json()) == 1

        options = client.get(base + "/planning-options").json()
        assert options["real_configured"] and options["offline_real_fixture"] == "e2e-handoff"

        job = client.post(base + "/planning-runs", json={
            "spec_revision_id": spec["id"], "mode": "REAL", "strategy": "direct",
        }, headers=key())
        assert job.status_code == 202, job.text
        run = wait(client, base + "/planning-runs/" + job.json()["id"])
        assert run["status"] == "SUCCEEDED", run
        assert run["planning_context"]["mode"] == "DESIGN_PACKAGE"
        covered = {item["id"] for item in spec["content"]["requirements"]}
        assert {ref for task in run["result"]["proposal"]["tasks"]
                for ref in task["source_requirement_ids"]} == covered

        frozen = client.post(base + "/planning-runs/" + job.json()["id"] + "/apply", json={
            "expected_revision": 0, "confirmed_assumption_ids": [],
        }, headers=key())
        assert frozen.status_code == 200, frozen.text
        plan = frozen.json()
        assert plan["mode"] == "REAL"
        assert client.get(base + "/planning-plans?mode=REAL").json()[0]["id"] == plan["id"]

        compatibility = client.get(base + f"/planning-plans/{plan['id']}/execution-compatibility").json()
        assert compatibility["status"] == "AWAITING_EXECUTION_BINDING"
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "executor": "engineering.native", "mode": "FIXTURE",
        }, headers=key())
        assert binding.status_code == 200, binding.text
        started = client.post(base + "/execution-runs", json={
            "binding_id": binding.json()["id"],
        }, headers=key())
        assert started.status_code == 202, started.text
        execution = wait(client, base + "/execution-runs/" + started.json()["id"])
        assert execution["status"] == "SUCCEEDED", execution


def test_design_context_reaches_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE", "e2e-handoff")
    observed = []

    @asynccontextmanager
    async def capturing_provider(settings, mode, fixture_id):
        class Capturing:
            mode = PlanningMode.REAL
            fixture_id = None

            def model_limits(self, model):
                return ModelLimits(MODEL_CONTEXT_TOKENS, MAX_OUTPUT_TOKENS)

            async def complete_json(self, *, messages, model, max_tokens, timeout_seconds):
                observed.append(json.loads(messages[1]["content"]))
                content = planning_provider.FIXTURES["e2e-handoff"].read_text(encoding="utf-8")
                return ProviderResponse(content=content, finish_reason="stop")

        yield Capturing()

    app = create_app(tmp_path / "context.sqlite3", planning_provider_factory=capturing_provider)
    with TestClient(app) as client:
        pid = client.post("/api/v1/projects", json={"name": "样本流程"}, headers=key()).json()["id"]
        base = "/api/v1/projects/" + pid
        spec = client.post(base + "/planning-samples", json={"sample": "e2e"}, headers=key()).json()["spec_revision"]
        job = client.post(base + "/planning-runs", json={
            "spec_revision_id": spec["id"], "mode": "REAL", "strategy": "direct",
        }, headers=key()).json()
        assert wait(client, base + "/planning-runs/" + job["id"])["status"] == "SUCCEEDED"

    design = observed[0]["design_context"]
    assert design["design"]["project_type"] == "离线桌面应用"
    assert [item["id"] for item in design["design"]["module_index"]] == ["mod-store", "mod-sync"]
    assert design["design"]["global_requirement_ids"] == ["R3"]
    assert design["design"]["nonfunctional_requirement_ids"] == ["R3"]
    assert {item["id"] for item in design["design"]["confirmed_decisions"]} == {"dec-storage", "dec-idempotent"}
    assert design["design"]["interface_refs"]


def test_spec_only_sample_still_works(tmp_path):
    with TestClient(create_app(tmp_path / "spec-only.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "样本流程"}, headers=key()).json()["id"]
        base = "/api/v1/projects/" + pid
        result = client.post(base + "/planning-samples", json={"sample": "spec-only"}, headers=key()).json()
        assert result["planning_context"]["mode"] == "SPEC_ONLY"
        assert result["planning_context"]["reason"] == "MISSING_DESIGN_PACKAGE"
        assert result["planning_context"]["module_count"] == 0
        assert client.get(base + f"/spec-revisions/{result['spec_revision']['id']}/planning-input").status_code == 200


def test_ledger_sample_installs_small_design_package(tmp_path):
    with TestClient(create_app(tmp_path / "ledger-sample.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "记账本"}, headers=key()).json()["id"]
        base = "/api/v1/projects/" + pid
        assert "ledger" in client.get(base + "/planning-samples").json()["samples"]
        result = client.post(base + "/planning-samples", json={"sample": "ledger"}, headers=key())
        assert result.status_code == 200, result.text
        spec = result.json()["spec_revision"]
        context = result.json()["planning_context"]
        assert context["mode"] == "DESIGN_PACKAGE" and context["module_count"] == 3
        assert len(spec["content"]["requirements"]) == 4
        design = client.get(base + f"/spec-revisions/{spec['id']}/planning-input").json()["design"]
        assert [item["id"] for item in design["modules"]] == ["mod-ledger", "mod-report", "mod-cli"]
        assert set(design["traceability"]["requirements"]) == {"R1", "R2", "R3", "R4"}
        constraints = spec["content"]["technical_constraints"]
        contract = [line for line in constraints if line.startswith("接口契约：")]
        assert len(contract) >= 20 and len(constraints) <= 30 and all(len(line) <= 120 for line in constraints)
        assert design["design"]["custom_sections"]["interface_contract"] == contract
        module = client.get(base + f"/spec-revisions/{spec['id']}/planning-input/modules/mod-cli").json()
        assert module["interface_contract"] == contract


def test_unknown_sample_is_rejected(tmp_path):
    with TestClient(create_app(tmp_path / "unknown.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "样本流程"}, headers=key()).json()["id"]
        response = client.post("/api/v1/projects/" + pid + "/planning-samples",
                               json={"sample": "missing"}, headers=key())
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


def test_campus_sample_produces_complex_plan_and_executes(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE", "campus")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    with TestClient(create_app(tmp_path / "campus.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "园区预约"}, headers=key()).json()["id"]
        base = "/api/v1/projects/" + pid

        assert "campus" in client.get(base + "/planning-samples").json()["samples"]
        result = client.post(base + "/planning-samples", json={"sample": "campus"}, headers=key())
        assert result.status_code == 200, result.text
        spec = result.json()["spec_revision"]
        context = result.json()["planning_context"]
        assert context["mode"] == "DESIGN_PACKAGE" and context["module_count"] == 7
        assert len(spec["content"]["requirements"]) == 8
        modules = client.get(base + f"/spec-revisions/{spec['id']}/planning-input").json()["design"]["modules"]
        assert [item["id"] for item in modules] == [
            "mod-room", "mod-booking", "mod-recurring", "mod-approval", "mod-visitor", "mod-notify", "mod-audit",
        ]

        job = client.post(base + "/planning-runs", json={
            "spec_revision_id": spec["id"], "mode": "REAL", "strategy": "direct",
        }, headers=key())
        assert job.status_code == 202, job.text
        run = wait(client, base + "/planning-runs/" + job.json()["id"])
        assert run["status"] == "SUCCEEDED", run
        tasks = run["result"]["proposal"]["tasks"]
        assert len(tasks) == 9
        covered = {item["id"] for item in spec["content"]["requirements"]}
        assert {ref for task in tasks for ref in task["source_requirement_ids"]} == covered
        assert run["result"]["validation_report"]["valid"] is True

        frozen = client.post(base + "/planning-runs/" + job.json()["id"] + "/apply", json={
            "expected_revision": 0, "confirmed_assumption_ids": [],
        }, headers=key())
        assert frozen.status_code == 200, frozen.text
        plan = frozen.json()
        compatibility = client.get(base + f"/planning-plans/{plan['id']}/execution-compatibility").json()
        assert compatibility["task_count"] == 9

        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "executor": "engineering.native", "mode": "FIXTURE",
        }, headers=key())
        assert binding.status_code == 200, binding.text
        started = client.post(base + "/execution-runs", json={"binding_id": binding.json()["id"]}, headers=key())
        assert started.status_code == 202, started.text
        execution = wait(client, base + "/execution-runs/" + started.json()["id"])
        assert execution["status"] == "SUCCEEDED", execution
