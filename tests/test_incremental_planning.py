import asyncio
from copy import deepcopy
import json
from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.main import create_app
from backend.planning.pm.types import ProviderResponse
from backend.planning.repository import plan_content_hash
from backend.planning.se_contracts.generated.workflow_nodes import WorkflowDefinition
from backend.planning.workflow_checks import inspect
from test_planning_changes import ChangeProvider, open_draft
from test_planning_service import await_status, key, run_job, seed
from test_runtime_workflow import rag_fixture
from test_staged_planning import campus_spec, start


class IncrementalProvider(ChangeProvider):
    def __init__(self):
        super().__init__()
        self.incremental_calls = []
        self.outside = None
        self.pause = False
        self.entered, self.release = Event(), Event()

    async def complete_json(self, *, messages, max_tokens, **kwargs):
        material = json.loads(messages[1]["content"])
        if not material.get("incremental"):
            return await super().complete_json(messages=messages, max_tokens=max_tokens, **kwargs)
        self.incremental_calls.append(material)
        self.entered.set()
        while self.pause and not self.release.is_set():
            await asyncio.sleep(0.01)
        scoped = deepcopy(material["affected_tasks"])
        operations = {"upserts": [], "keep_task_ids": [task["task_id"] for task in scoped],
                      "remove_task_ids": [], "blocking_questions": []}
        if scoped:
            changed = scoped[0]
            changed["acceptance_criteria"] += ["核对新版签收验收条件。"]
            operations["upserts"] = [changed]
            operations["keep_task_ids"].remove(changed["task_id"])
        if added := material["impact"]["added_requirement_ids"]:
            task = deepcopy(scoped[0]) if scoped else deepcopy(self.template)
            task.update(task_id="NewRequirementTask", name="支持新增验收要求", source_requirement_ids=added,
                        dependencies=[], inputs=[{"kind": "spec", "requirement_id": added[0]}],
                        deliverables=[{"id": "evidence-new", "text": "新增需求的验证记录"}])
            operations["upserts"].append(task)
        if self.outside:
            operations["upserts"].append(self.outside)
        return ProviderResponse(content=json.dumps(operations, ensure_ascii=False), finish_reason="stop")


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-incremental-provider-key")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    provider = IncrementalProvider()
    app = create_app(tmp_path / "incremental.sqlite3", planning_provider_factory=provider.factory)
    return app, provider


def latest_spec(client, app, base, content, **kwargs):
    return seed(client, app, content, project_id=base.split("/")[-1], **kwargs)[1]


def freeze_run(client, base, run):
    route, _ = open_draft(client, base, run)
    response = client.post(route + "/freeze", json={"expected_draft_revision": 1, "expected_revision": 0})
    assert response.status_code == 200, response.text
    return response.json()


def start_replan(client, plan_route, spec, headers=None):
    return client.post(plan_route + "/incremental-replans", headers=headers or key(), json={"spec_revision_id": spec["id"]})


def test_replan_boundary_stable_identity_review_cas_and_immutable_parent(scenario):
    app, provider = scenario
    with TestClient(app) as client:
        content = campus_spec()
        base, origin = seed(client, app, content)
        seed_run = await_status(client, base, start(client, base, origin))
        parent = freeze_run(client, base, seed_run)
        parent_route = base + "/planning-plans/" + parent["id"]
        tasks = {task["name"].split()[0]: task for task in parent["proposal"]["tasks"]}
        parent_layout = base + "/planning-layouts/" + parent["id"]
        assert client.post(parent_layout, json={
            "expected_revision": 0, "positions": {tasks["Audit"]["task_id"]: {"x": 100, "y": 200}}, "notes": [],
        }).status_code == 200
        assert client.get(parent_route + "/validation").json()["handoff_ready"]
        changed = content["requirements"][0]
        changed["acceptance_criteria"].append("系统返回已登记的预约记录。")
        latest = latest_spec(client, app, base, content)
        impact = client.get(parent_route + "/impact").json()
        assert impact["changed_requirement_ids"] == [changed["id"]]
        assert impact["direct_task_ids"] == [tasks["Core"]["task_id"]]
        assert set(impact["affected_task_ids"]) == {tasks[tag]["task_id"] for tag in ("Core", "Delivery")}
        assert impact["preserved_task_ids"] == [tasks["Audit"]["task_id"]]
        assert not client.get(parent_route + "/validation").json()["handoff_ready"]
        assert start_replan(client, parent_route, origin).status_code == 409
        headers = key()
        accepted = start_replan(client, parent_route, latest, headers)
        assert accepted.status_code == 202, accepted.text
        run = await_status(client, base, accepted.json())
        assert run["status"] == "SUCCEEDED", run
        assert start_replan(client, parent_route, latest, headers).json()["id"] == run["id"]
        material, = provider.incremental_calls
        assert material["engineering_contract"] == parent["staged_plan"]["engineering_contract"]
        assert {row["task_id"] for row in material["affected_tasks"]} == set(impact["affected_task_ids"])
        assert material["boundary_contracts"] == [{field: tasks["Audit"][field] for field in ("task_id", "name", "deliverables")}]
        assert client.post(base + f"/planning-runs/{run['id']}/apply", json={"expected_revision": 1}).status_code == 409
        draft_route, draft = open_draft(client, base, run)
        assert draft["parent_plan_id"] == parent["id"] and draft["spec_revision_id"] == latest["id"]
        assert draft["proposal"]["tasks"][1:] == parent["proposal"]["tasks"][1:]
        assert [task["task_id"] for task in draft["proposal"]["tasks"]] == [task["task_id"] for task in parent["proposal"]["tasks"]]
        assert [package["id"] for package in draft["work_packages"]] == ["Core", "Audit", "Delivery"]
        assert client.get(base + "/planning-layouts/" + draft["id"]).json()["positions"][tasks["Audit"]["task_id"]] == {"x": 100, "y": 200}
        validation = client.get(draft_route + "/validation").json()
        assert validation["can_freeze"] and not validation["handoff_ready"] and not validation["execution_ready"]
        assert [layer["id"] for layer in validation["layers"]] == ["structure", "engineering_semantics", "engineering_contract", "delivery"]
        difference = client.get(draft_route + "/version-diff").json()
        assert difference["changes"][0]["fields"] == ["acceptance_criteria"]
        assert difference["changes"][0]["before"] == tasks["Core"]
        body = {"expected_draft_revision": 1, "expected_revision": 1}
        assert client.post(draft_route + "/freeze", json=body).status_code == 409
        assert client.post(draft_route + "/freeze", json={**body, "expected_diff_hash": "1" * 64}).status_code == 409
        response = client.post(draft_route + "/freeze", json={**body, "expected_diff_hash": difference["diff_hash"]})
        assert response.status_code == 200, response.text
        child = response.json()
        assert child["revision"] == 2 and child["plan_hash"] == plan_content_hash(child)
        assert child["incremental_review"]["diff_hash"] == difference["diff_hash"]
        child_route = base + "/planning-plans/" + child["id"]
        assert client.get(child_route + "/version-diff").json() == difference
        assert client.get(child_route + "/validation").json()["handoff_ready"]
        assert client.get(parent_route).json() == parent
        assert client.post(draft_route + "/freeze", json={**body, "expected_diff_hash": difference["diff_hash"]}).json() == child
        fork = client.post(base + "/planning-drafts", json={"parent_plan_id": child["id"]}).json()
        assert "incremental" not in fork
        again = client.post(base + f"/planning-drafts/{fork['id']}/freeze",
                            json={"expected_draft_revision": 1, "expected_revision": 2})
        assert again.status_code == 200 and "incremental_review" not in again.json(), again.text


def test_latest_handoff_and_concurrent_signature_gate(scenario):
    app, provider = scenario
    with TestClient(app) as client:
        content = campus_spec()
        base, spec = seed(client, app, content)
        original = await_status(client, base, start(client, base, spec))
        parent = freeze_run(client, base, original)
        parent_route = base + f"/planning-plans/{parent['id']}"
        content["requirements"][0]["text"] += "返回预约编号。"
        signed = latest_spec(client, app, base, content, handed=False)
        impact = client.get(parent_route + "/impact").json()
        assert impact["replan_unavailable_reason"] == "LATEST_HANDOFF_PENDING"
        assert start_replan(client, parent_route, signed).status_code == 409
        handed = latest_spec(client, app, base, content)
        provider.pause = True
        accepted = start_replan(client, parent_route, handed)
        try:
            assert accepted.status_code == 202, accepted.text
            assert provider.entered.wait(5)
            content["requirements"][0]["text"] += "按当前时区显示。"
            latest_spec(client, app, base, content)
        finally:
            provider.release.set()
        rejected = await_status(client, base, accepted.json())
        assert rejected["status"] == "FAILED" and rejected["result"]["error"]["code"] == "REVISION_CONFLICT"
        assert client.post(base + f"/planning-runs/{rejected['id']}/retry", headers=key()).status_code == 409
        assert client.post(base + "/planning-drafts", json={"run_id": rejected["id"]}).status_code == 409
        other = client.get(f"/api/v1/projects/{uuid4()}/planning-plans/{parent['id']}/impact")
        assert other.status_code == 404


def test_added_requirement_and_outside_scope_are_distinguished(scenario):
    app, provider = scenario
    with TestClient(app) as client:
        content = campus_spec()
        base, spec = seed(client, app, content)
        original = await_status(client, base, start(client, base, spec))
        parent = freeze_run(client, base, original)
        parent_route = base + f"/planning-plans/{parent['id']}"
        provider.template = parent["proposal"]["tasks"][0]
        extra = {**content["requirements"][0], "id": "R-NEW", "text": "为预约记录生成唯一确认编号。"}
        content["requirements"].append(extra)
        newer = latest_spec(client, app, base, content)
        provider.outside = deepcopy(provider.template)
        rejected = await_status(client, base, start_replan(client, parent_route, newer).json())
        assert rejected["status"] == "FAILED" and rejected["result"]["error"]["code"] == "MODEL_SCHEMA"
        provider.outside = None
        generated = await_status(client, base, start_replan(client, parent_route, newer).json())
        assert generated["status"] == "SUCCEEDED", generated
        assert generated["result"]["proposal"]["tasks"][:-1] == parent["proposal"]["tasks"]
        assert generated["result"]["proposal"]["tasks"][-1]["source_requirement_ids"] == ["R-NEW"]


def test_rebase_unchanged_rag_and_report_resource_requirements(scenario):
    app, provider = scenario
    with TestClient(app) as client:
        content, design = rag_fixture()
        base, v1 = seed(client, app, content, design_package=design)
        run = await_status(client, base, run_job(client, base, v1, fixture="course-selection"))
        parent = freeze_run(client, base, run)
        parent_route = base + f"/planning-plans/{parent['id']}"
        response = client.post(base + "/workflow-drafts/from-plan",
                               json={"plan_revision_id": parent["id"], "workflow_type": "application_runtime", "flow_id": "qa"})
        assert response.status_code == 200, response.text
        workflow = response.json()["definition"]
        v2 = latest_spec(client, app, base, content, design_package=design)
        impact = client.get(parent_route + "/impact").json()
        assert impact["replan_available"] and not impact["needs_model"]
        candidate = await_status(client, base, start_replan(client, parent_route, v2).json())
        assert candidate["status"] == "SUCCEEDED" and not candidate["result"]["model_requested"]
        assert candidate["result"]["proposal"] == parent["proposal"] and provider.incremental_calls == []
        route, draft = open_draft(client, base, candidate)
        difference = client.get(route + "/version-diff")
        assert difference.status_code == 200, difference.text
        assert difference.json()["changes"] == []
        assert client.get(route + "/validation").json()["can_freeze"]
        workflow["nodes"][1]["outputs"][0]["field_types"] = {"passages": "text"}
        workflow["nodes"][2]["inputs"][0]["field_types"] = {"context": "object"}
        workflow["resource_bindings"] = [{"binding_id": "resource-1", "node_id": "step-1", "kind": "model", "ref": "wrong"}]
        report = inspect(WorkflowDefinition.model_validate_json(json.dumps(workflow), strict=True))
        assert {row["code"] for row in report["errors"]} == {"BINDING_TYPE", "RESOURCE_DECLARATION"}
        assert {item["kind"] for item in report["required_resources"]} == {"knowledge", "model"}
        assert not report["readiness"]["execution_ready"]


def test_design_only_module_change_sends_impacted_slices(scenario):
    app, provider = scenario
    with TestClient(app) as client:
        content, design = rag_fixture()
        content["requirements"].append({**campus_spec()["requirements"][2], "id": "R3"})
        modules = design["modules"]
        modules.append({**modules[1], "id": "verification", "name": "验证", "requirement_ids": ["R3"]})
        for module in modules:
            module.update(scenario_ids=[], flow_ids=[], external_dependency_ids=[], boundary_ids=[], risk_ids=[],
                          decision_ids=[], objective="交付经过校验的模块", interfaces=[], local_constraints=[])
            for rid in module["requirement_ids"]:
                design["traceability"]["requirements"][rid] = {
                    "scope": "modules", "module_ids": [module["id"]], "source_seqs": [1],
                }
        for key in ("constraints", "scenarios", "external_dependencies", "boundaries", "risks", "open_questions"):
            design["design"][key] = []
        for decision in design["decisions"]:
            decision.update(module_ids=[], requirement_ids=[])
        base, v1 = seed(client, app, content, design_package=design)
        run = await_status(client, base, start(client, base, v1))
        assert run["status"] == "SUCCEEDED", run
        parent = freeze_run(client, base, run)
        route = base + f"/planning-plans/{parent['id']}"
        modules[0]["local_constraints"] = ["只检索已撤销版本之外的文档。"]
        v2 = latest_spec(client, app, base, content, design_package=design)
        impact = client.get(route + "/impact").json()
        assert impact["changed_requirement_ids"] == [] and not impact["global_change"]
        assert impact["changed_module_ids"] == ["retrieval"]
        assert set(impact["affected_module_ids"]) == {"retrieval", "verification"}
        queued = start_replan(client, route, v2)
        assert queued.status_code == 202, queued.text
        result = await_status(client, base, queued.json())
        assert result["status"] == "SUCCEEDED", result
        material, = provider.incremental_calls
        assert [item["module"]["id"] for item in material["modules"]] == ["retrieval", "verification"]
        assert material["global_design"] is None
        assert material["modules"][0]["module"]["local_constraints"] == ["只检索已撤销版本之外的文档。"]
