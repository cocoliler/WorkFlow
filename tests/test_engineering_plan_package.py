from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
import pytest

from backend.discussions.errors import ApiError
from backend.execution.compiler import RESOURCE, compile_package, deepseek_resource, digest
from backend.main import create_app
from backend.planning.package_contracts import EngineeringPlanPackage
from backend.planning import provider as fixtures
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from backend.planning.se_contracts import sha256_hex
from backend.planning.se_contracts.generated import WorkflowDefinition, workflow_hash
from test_incremental_planning import IncrementalProvider, freeze_run, latest_spec, start_replan
from test_native_execution import wait_run
from test_planning_changes import open_draft
from test_planning_service import await_status, key, load_fixture, run_job, seed
from test_runtime_workflow import rag_fixture
from test_staged_planning import campus_spec, start

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-package-provider-key")
    provider = IncrementalProvider()
    return create_app(tmp_path / "package.sqlite3", planning_provider_factory=provider.factory), provider


def package_route(base, plan):
    return base + f"/planning-plans/{plan['id']}/engineering-plan-package"


def read_package(client, route):
    response = client.get(route)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    payload = response.json()
    assert payload["package_hash"] == sha256_hex(payload["content"])
    assert not payload["handoff"]["execution_ready"] and payload["handoff"]["execution_binding"] is None
    return payload


def register_package(client, route, payload):
    return client.post(route, json={"expected_package_hash": payload["package_hash"]})


def test_simple_todo_package_is_flat_and_compatible_with_execution_preparation(scenario, tmp_path, monkeypatch):
    app, provider = scenario
    capability = "engineering.implementation"
    spec = campus_spec()
    requirement = {"id": "R1", "kind": "functional", "priority": "must", "text": "保存并显示新增待办。",
                   "acceptance_criteria": ["添加买牛奶后，待办列表立即显示这一条。"]}
    spec.update(product_name="待办 Web", background="为个人提供轻量待办管理。", goals=["跟踪待办"],
                target_users=["个人使用者"], requirements=[requirement], technical_constraints=[],
                development_constraints=[], delivery_requirements=["交付本地 Web 应用"],
                acceptance_criteria=requirement["acceptance_criteria"])
    template = load_fixture("course-selection")
    task = template["tasks"][0]
    task.update(task_id="Todo", name="实现添加待办", description=requirement["text"],
                acceptance_criteria=requirement["acceptance_criteria"])
    template["tasks"] = [task]
    fixture = tmp_path / "todo.json"
    fixture.write_text(json.dumps(template, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setitem(fixtures.FIXTURES, "todo-p6", fixture)
    with TestClient(app) as client:
        base, signed = seed(client, app, spec)
        run = await_status(client, base, run_job(client, base, signed, fixture="todo-p6"))
        assert run["status"] == "SUCCEEDED", run
        assert client.get(package_route(base, run)).status_code == 404
        parent = freeze_run(client, base, run)
        route = package_route(base, parent)
        payload = read_package(client, route)
        download = client.get(route, params={"download": "true"})
        assert download.headers["Content-Disposition"] == 'attachment; filename="engineering-plan-v1.json"'
        assert download.json() == payload
        content = payload["content"]
        assert content["source_spec"]["content"] == spec
        assert content["frozen_plan"]["content_hash"] == parent["plan_hash"]
        assert content["source_spec"]["content_hash"] == signed["content_hash"]
        assert content["blueprint"]["basis"] == "DIRECT" and content["modules"] == []
        assert content["engineering_workflow"]["definition"]["modules"] == []
        assert content["capability_requirements"] == {
            "engineering": [{"task_id": "Todo", "capability": capability}], "runtime": [],
        }
        assert content["tasks"] == parent["proposal"]["tasks"]
        assert content["derivation"] == parent["derivation"]
        assert payload["handoff"]["reasons"] == ["TEST_PLAN"]
        assert register_package(client, route, payload).status_code == 409
        assert read_package(client, route) == payload and provider.calls == []
        old_route = payload["handoff"]["execution_preparation_path"]
        legacy = client.post(old_route).json()
        legacy_schema = json.loads((ROOT / "tech/artifacts/schema/execution-preparation.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator(legacy_schema).validate(legacy)
        assert legacy["tasks"] == content["tasks"] and legacy["status"] == "PREVIEW_ONLY"
        schema = app.openapi()
        Draft202012Validator({"$ref": "#/components/schemas/EngineeringPlanPackage",
                              "components": schema["components"]}).validate(payload)
        other = f"/api/v1/projects/{uuid4()}/planning-plans/{parent['id']}/engineering-plan-package"
        assert client.get(other).status_code == 404
        assert register_package(client, other, payload).status_code == 404


def test_campus_delivery_validates_artifacts_and_registers_once_under_concurrency(scenario):
    app, _ = scenario
    with TestClient(app) as client:
        base, signed = seed(client, app, campus_spec())
        job = await_status(client, base, start(client, base, signed))
        assert job["status"] == "SUCCEEDED", job
        parent = freeze_run(client, base, job)
        route = package_route(base, parent)
        payload = read_package(client, route)
        content = payload["content"]
        assert content["blueprint"]["basis"] == "STAGED"
        assert [row["id"] for row in content["modules"]] == ["Core", "Audit", "Delivery"]
        assert content["blueprint"]["milestones"]["integration"] == {"package_id": "Delivery", "output_id": "release"}
        assert [(row["package_id"], row["output_id"]) for row in content["work_package_artifacts"]] == [
            ("Core", "release"), ("Audit", "release"), ("Delivery", "release"),
        ]
        workflow = content["engineering_workflow"]
        definition = workflow["definition"]
        assert workflow["content_hash"] == workflow_hash(WorkflowDefinition.model_validate(definition))
        assert [module["name"] for module in definition["modules"]] == ["Core", "Audit", "Delivery"]
        assert {(row["source_task_id"], row["target_task_id"]) for row in definition["execution_policy"]["boundary_edges"]} == {
            (edge["source"], edge["target"]) for edge in parent["derivation"]["edges"]
        }
        produced = {(item["task_id"], item["deliverable_id"]) for item in content["work_package_artifacts"]}
        delivery = content["tasks"][-1]
        assert all((item["task_id"], item["deliverable_id"]) in produced for item in delivery["inputs"] if item["kind"] == "task")
        assert payload["handoff"]["status"] == "AWAITING_EXECUTION_BINDING"
        assert not payload["handoff"]["registered"]
        assert client.post(route, json={"expected_package_hash": "0" * 64}).status_code == 409
        with ThreadPoolExecutor(max_workers=3) as executor:
            responses = list(executor.map(lambda _: register_package(client, route, payload), range(3)))
        assert all(response.status_code == 200 for response in responses)
        assert all(response.json() == responses[0].json() for response in responses)
        assert read_package(client, route)["handoff"]["registered"]
        events = client.get(base + "/events?limit=100").json()["items"]
        [event] = [event for event in events if event["event_type"] == "planning.package_prepared"]
        assert event["payload"]["package_hash"] == payload["package_hash"]
        software = client.post(base + "/workflow-drafts/from-plan", json={"plan_revision_id": parent["id"]})
        assert software.status_code == 200, software.text
        assert software.json()["content_hash"] == workflow["content_hash"]
        assert read_package(client, route)["package_hash"] == payload["package_hash"]

        fork = client.post(base + "/planning-drafts", json={"parent_plan_id": parent["id"]}).json()
        freeze = client.post(base + f"/planning-drafts/{fork['id']}/freeze",
                             json={"expected_draft_revision": 1, "expected_revision": 1})
        assert freeze.status_code == 200, freeze.text
        newer = freeze.json()
        history = read_package(client, route)
        assert history["package_hash"] == payload["package_hash"]
        assert history["handoff"]["reasons"] == ["SUPERSEDED_PLAN"]
        assert register_package(client, route, history).status_code == 409
        newer_route = package_route(base, newer)
        assert client.patch(base, json={"archived": True}).status_code == 200
        archived = read_package(client, newer_route)
        assert archived["handoff"]["reasons"] == ["ARCHIVED_PROJECT"]
        assert register_package(client, newer_route, archived).status_code == 409
        with app.state.planning.repo.store._write() as conn:
            conn.execute("UPDATE plan_revision_refs SET plan_hash=? WHERE id=?", ("0" * 64, newer["id"]))
        assert client.get(newer_route).status_code == 409
        assert client.get(archived["handoff"]["execution_preparation_path"]).status_code == 409


def test_rag_keeps_runtime_requirements_separate_from_engineering_tasks(scenario):
    app, _ = scenario
    with TestClient(app) as client:
        spec, design = rag_fixture()
        source_flow = design["design"]["business_flows"][1]
        design["design"]["business_flows"].append({**source_flow, "id": "broken"})
        malformed = json.loads(design["design"]["custom_sections"]["runtime_workflows"][0])
        malformed["flow_id"] = "broken"
        malformed["steps"][0]["output_fields"] = []
        design["design"]["custom_sections"]["runtime_workflows"].append(json.dumps(malformed))
        base, signed = seed(client, app, spec, design_package=design)
        job = await_status(client, base, run_job(client, base, signed, fixture="course-selection"))
        parent = freeze_run(client, base, job)
        route = package_route(base, parent)
        content = read_package(client, route)["content"]
        assert content["source_spec"]["design_package_hash"] == parent["planning_context"]["design_package_hash"]
        assert content["engineering_workflow"]["definition"]["workflow_type"] == "software_development"
        flows = {row["flow_id"]: row for row in content["runtime_workflows"]}
        assert {key: row["status"] for key, row in flows.items()} == {
            "qa": "PROJECTED", "search": "PROJECTED", "opaque": "UNDECLARED", "broken": "INVALID",
        }
        assert flows["opaque"]["workflow"] is None
        assert flows["broken"]["issues"][0]["code"] == "RUNTIME_PROJECTION"
        graph = flows["qa"]["workflow"]["definition"]
        assert graph["workflow_type"] == "application_runtime"
        assert any(binding["source"] == {"kind": "node_output", "node_id": "step-1", "field": "passages"}
                   for binding in graph["data_bindings"])
        assert all(not node["task_refs"] for node in graph["nodes"])
        assert {(item["flow_id"], item["capability"], item["resource_ref"])
                for item in content["capability_requirements"]["runtime"]} == {
            ("qa", "runtime.knowledge", "knowledge-docs"), ("qa", "runtime.model", "answer-model"),
            ("search", "runtime.knowledge", "knowledge-docs"),
        }
        assert len(content["capability_requirements"]["engineering"]) == len(content["tasks"])


def test_multi_agent_package_carries_repaired_artifacts_and_incremental_approval(scenario):
    app, provider = scenario
    spec = campus_spec()
    roles = [("Planning", "需求分解"), ("Broker", "任务调度"), ("Worker", "协作开发"), ("Review", "验证汇总")]
    spec.update(product_name="多 Agent 工程协作系统", background="按模块组织计划、任务派发和验收。",
                goals=["工程任务在交付前取得独立验证证据"])
    spec["requirements"] = [
        {"id": f"R{i}", "kind": "functional", "priority": "must", "text": f"{name}需要形成可追溯记录。",
         "acceptance_criteria": [f"提交{label}后，可查阅该模块记录与对应证据。"]}
        for i, ((_, name), label) in enumerate(zip(roles, ("规格", "计划", "产物", "验收")), start=1)
    ]
    modules = [{"id": mid, "name": name, "objective": f"交付{name}并关联验收记录", "requirement_ids": [f"R{i}"],
                "parent_id": None, "child_ids": [], "depends_on": [], "interacts_with": [],
                "status": "confirmed", "interfaces": [f"{mid} 引用工件 ID"], "local_constraints": [],
                "scenario_ids": [], "flow_ids": [], "external_dependency_ids": [], "boundary_ids": [],
                "risk_ids": [], "decision_ids": []} for i, (mid, name) in enumerate(roles, start=1)]
    design = {"schema_version": "1.0", "modules": modules, "decisions": [],
              "design": {key: [] for key in ("business_flows", "scenarios", "constraints", "external_dependencies",
                                             "boundaries", "risks", "open_questions")},
              "traceability": {"requirements": {f"R{i}": {"scope": "modules", "module_ids": [mid], "source_seqs": [1]}
                                                for i, (mid, _) in enumerate(roles, start=1)}}}
    with TestClient(app) as client:
        base, signed = seed(client, app, spec, design_package=design)
        provider.invalid_core = True
        generated = await_status(client, base, start(client, base, signed, strategy="auto"))
        assert generated["status"] == "SUCCEEDED" and generated["strategy"] == "STAGED", generated
        assert any("validation_feedback" in material for material, _ in provider.calls)
        parent = freeze_run(client, base, generated)
        parent_route = package_route(base, parent)
        old = read_package(client, parent_route)
        assert {mid for row in old["content"]["modules"] for mid in row["design_module_ids"]} == {mid for mid, _ in roles}
        assert {interface for row in old["content"]["modules"] for interface in row["interfaces"]} == {
            f"{mid} 引用工件 ID" for mid, _ in roles
        }
        assert old["content"]["implementation_constraints"]
        updated_design = deepcopy(design)
        updated_design["modules"][0]["local_constraints"] = ["规划结果需附带评审关联标识。"]
        newest = latest_spec(client, app, base, spec, design_package=updated_design)
        stale = read_package(client, parent_route)
        assert stale["package_hash"] == old["package_hash"] and "STALE_SPEC" in stale["handoff"]["reasons"]
        assert register_package(client, parent_route, old).status_code == 409
        accepted = start_replan(client, base + f"/planning-plans/{parent['id']}", newest)
        assert accepted.status_code == 202, accepted.text
        replanned = await_status(client, base, accepted.json())
        assert replanned["status"] == "SUCCEEDED", replanned
        draft_route, _ = open_draft(client, base, replanned)
        diff = client.get(draft_route + "/version-diff").json()
        result = client.post(draft_route + "/freeze", json={"expected_draft_revision": 1, "expected_revision": 1,
                                                            "expected_diff_hash": diff["diff_hash"]})
        assert result.status_code == 200, result.text
        child = result.json()
        payload = read_package(client, package_route(base, child))
        content = payload["content"]
        assert content["frozen_plan"]["incremental_review"]["diff_hash"] == diff["diff_hash"]
        assert content["frozen_plan"]["parent_plan_id"] == parent["id"]
        assert content["source_spec"]["revision_id"] == newest["id"]
        assert payload["handoff"]["status"] == "AWAITING_EXECUTION_BINDING"
        assert content["confirmed_assumption_ids"] == child["confirmed_assumption_ids"]
        assert "规划结果需附带评审关联标识。" in [value for row in content["modules"] for value in row["local_constraints"]]
        assert payload["package_hash"] != old["package_hash"]


def test_incomplete_engineering_graph_cannot_register_for_handoff(scenario):
    app, _ = scenario
    with TestClient(app) as client:
        base, signed = seed(client, app, campus_spec())
        job = await_status(client, base, start(client, base, signed))
        route, draft = open_draft(client, base, job)
        originals = draft["proposal"]["tasks"]
        tasks = []
        for index in range(99):
            task = originals[index % len(originals)]
            tasks.append({**task, "task_id": f"Task{index}", "name": f"工程任务 {index}", "stage": f"Stage{index}",
                          "inputs": [item for item in task["inputs"] if item["kind"] == "spec"],
                          "dependencies": [], "deliverables": [{"id": "output", "text": f"验证产物 {index}"}]})
        response = client.post(route + "/tasks", json={"expected_revision": 1, "proposal": {**draft["proposal"], "tasks": tasks}})
        assert response.status_code == 200, response.text
        response = client.post(route + "/freeze", json={"expected_draft_revision": 2, "expected_revision": 0})
        assert response.status_code == 200, response.text
        package = package_route(base, response.json())
        preview = read_package(client, package)
        assert preview["content"]["engineering_workflow"] is None
        assert len(preview["content"]["tasks"]) == 99
        assert preview["handoff"]["status"] == "BLOCKED"
        assert register_package(client, package, preview).status_code == 409


def test_staged_package_and_native_execution_share_frozen_source(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-package-provider-key")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    provider = IncrementalProvider()
    app = create_app(tmp_path / "integration.sqlite3", planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, signed = seed(client, app, campus_spec())
        job = await_status(client, base, start(client, base, signed))
        assert job["status"] == "SUCCEEDED", job
        plan = freeze_run(client, base, job)
        route = package_route(base, plan)
        package = read_package(client, route)
        assert register_package(client, route, package).status_code == 200

        binding_path = base + "/execution-bindings"
        args = {"plan_revision_id": plan["id"], "expected_package_hash": package["package_hash"]}
        compatibility_path = base + f"/planning-plans/{plan['id']}/execution-compatibility"
        status = client.get(compatibility_path).json()
        assert status["registered"] and not status["bound"] and status["work_package_count"] == 3
        wrong = client.post(binding_path, json={**args, "expected_package_hash": "0" * 64})
        assert wrong.status_code == 409
        response = client.post(binding_path, json=args)
        assert response.status_code == 200, response.text
        binding = response.json()
        assert client.post(binding_path, json=args).json()["id"] == binding["id"]
        assert client.get(compatibility_path).json()["bound"]
        saved = EngineeringPlanPackage.model_validate(package)
        ir = compile_package(saved, RESOURCE)
        assert binding["ir"] == ir and binding["ir_hash"] == digest(ir)
        assert ir["source"]["package_hash"] == package["package_hash"]
        assert ir["max_parallel"] == 2
        assert len(ir["nodes"]) == len(package["content"]["tasks"])
        assert any(ref["type"] == "artifact_ref" for ref in ir["data_bindings"])
        assert {(edge["from"], edge["to"]) for edge in ir["control_edges"]} == {
            (edge["source"], edge["target"]) for edge in package["content"]["derivation"]["edges"]
        }
        assert all(len(node["task_context"]["modules"]) == 1 for node in ir["nodes"])

        corrupted = deepcopy(package)
        graph = corrupted["content"]["engineering_workflow"]
        graph["definition"]["execution_policy"]["boundary_edges"].pop()
        graph["content_hash"] = workflow_hash(WorkflowDefinition.model_validate(graph["definition"]))
        corrupted["package_hash"] = sha256_hex(corrupted["content"])
        with pytest.raises(ApiError) as mismatch:
            compile_package(EngineeringPlanPackage.model_validate(corrupted), RESOURCE)
        assert mismatch.value.code == "INVALID_EXECUTION_GRAPH"

        incompatible = deepcopy(package)
        incompatible["content"]["capability_requirements"]["engineering"][0]["capability"] = "engineering.release"
        incompatible["package_hash"] = sha256_hex(incompatible["content"])
        with pytest.raises(ApiError) as unsupported:
            compile_package(EngineeringPlanPackage.model_validate(incompatible), deepseek_resource("deepseek-flash"))
        assert unsupported.value.code == "EXECUTION_CAPABILITY_UNSUPPORTED"
        assert binding["ir"]["source"]["plan_hash"] == package["content"]["frozen_plan"]["content_hash"]
        assert binding["ir"]["source"]["spec_hash"] == package["content"]["source_spec"]["content_hash"]
        assert {node["source_task_id"] for node in binding["ir"]["nodes"]} == {
            task["task_id"] for task in package["content"]["tasks"]
        }

        started = client.post(base + "/execution-runs", json={"binding_id": binding["id"]}, headers=key())
        assert started.status_code == 202, started.text
        run_id = started.json()["id"]
        finished = wait_run(client, base + "/execution-runs/" + run_id)
        assert finished["status"] == "SUCCEEDED", finished
        observed = client.get(base + "/runs/" + run_id)
        assert observed.status_code == 200, observed.text
        assert observed.json()["run"]["plan_hash"] == plan["plan_hash"]

        other, _ = seed(client, app, campus_spec())
        assert client.post(other + "/execution-bindings", json={"plan_revision_id": plan["id"]}).status_code == 404
        assert client.get(other + "/runs/" + run_id).status_code == 404
        assert client.get(other + "/execution-runs/" + run_id).status_code == 404
        reread = read_package(client, route)
        assert reread["package_hash"] == package["package_hash"] and reread["handoff"]["registered"]


def test_signed_runtime_flow_never_becomes_host_work(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-package-provider-key")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    spec, design = rag_fixture()
    proposal = load_fixture("course-selection")
    fixture = ProviderResponse(content=json.dumps(proposal, ensure_ascii=False), finish_reason="stop")

    class PlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def provider(*args):
        yield PlanningFixture(fixture_id="rag", fixtures={"rag": fixture})

    app = create_app(tmp_path / "rag.sqlite3", planning_provider_factory=provider)
    with TestClient(app) as client:
        base, signed = seed(client, app, spec, design_package=design)
        job = await_status(client, base, run_job(client, base, signed))
        assert job["status"] == "SUCCEEDED", job
        plan = freeze_run(client, base, job)
        data = read_package(client, package_route(base, plan))
        assert {"runtime.model", "runtime.knowledge"} <= {
            row["capability"] for row in data["content"]["capability_requirements"]["runtime"]
        }
        intent = {"plan_revision_id": plan["id"], "expected_package_hash": data["package_hash"]}
        route = base + "/execution-bindings"
        fixture_binding = client.post(route, json=intent)
        assert fixture_binding.status_code == 200, fixture_binding.text
        ir = fixture_binding.json()["ir"]
        assert {node["source_task_id"] for node in ir["nodes"]} == {task["task_id"] for task in proposal["tasks"]}
        assert all(node["kind"] == "agent" for node in ir["nodes"])
        assert ir["resource_bindings"] == [RESOURCE]
        assert "knowledge-docs" not in json.dumps(ir) and "answer-model" not in json.dumps(ir)


def test_real_planning_blocks_unsupported_task_capability_before_freeze(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-package-provider-key")
    spec, design = rag_fixture()
    proposal = load_fixture("course-selection")
    proposal["tasks"][0].update(category="release")
    fixture = ProviderResponse(content=json.dumps(proposal, ensure_ascii=False), finish_reason="stop")

    class PlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def provider(*args):
        yield PlanningFixture(fixture_id="release", fixtures={"release": fixture})

    app = create_app(tmp_path / "capability.sqlite3", planning_provider_factory=provider)
    with TestClient(app) as client:
        base, signed = seed(client, app, spec, design_package=design)
        job = await_status(client, base, run_job(client, base, signed))
        assert job["status"] == "SUCCEEDED", job
        draft_route, _ = open_draft(client, base, job)
        validation = client.get(draft_route + "/validation").json()
        delivery = next(layer for layer in validation["layers"] if layer["id"] == "delivery")
        assert delivery["status"] == "blocked"
        assert any(item["code"] == "EXECUTION_CAPABILITY_UNSUPPORTED" for item in delivery["issues"])
        assert not validation["can_freeze"]
        frozen = client.post(draft_route + "/freeze",
                             json={"expected_draft_revision": 1, "expected_revision": 0})
        assert frozen.status_code == 409, frozen.text


def test_planner_generated_task_categories_bind_to_native_executor(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-package-provider-key")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    spec, design = rag_fixture()
    proposal = load_fixture("course-selection")
    proposal["tasks"][0].update(category="backend", stage="build")
    proposal["tasks"][0]["deliverables"][0]["target_path"] = "app.py"
    proposal["tasks"][1].update(category="testing", stage="verify")
    proposal["tasks"][1]["deliverables"][0]["target_path"] = "tests/test_app.py"
    fixture = ProviderResponse(content=json.dumps(proposal, ensure_ascii=False), finish_reason="stop")

    class PlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def provider(*args):
        yield PlanningFixture(fixture_id="categories", fixtures={"categories": fixture})

    app = create_app(tmp_path / "categories.sqlite3", planning_provider_factory=provider)
    with TestClient(app) as client:
        base, signed = seed(client, app, spec, design_package=design)
        job = await_status(client, base, run_job(client, base, signed))
        assert job["status"] == "SUCCEEDED", job
        plan = freeze_run(client, base, job)
        data = read_package(client, package_route(base, plan))
        assert data["content"]["capability_requirements"]["engineering"] == [
            {"task_id": "COURSE-1", "capability": "engineering.implementation"},
            {"task_id": "COURSE-2", "capability": "engineering.verification"},
        ]
        bound = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "expected_package_hash": data["package_hash"],
            "mode": "DEEPSEEK", "check": {"kind": "python"},
        })
        assert bound.status_code == 200, bound.text
