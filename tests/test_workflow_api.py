"""工作流草稿、冻结版本与画布布局的 API 验收（schema v3）。"""

import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.platform.contracts import timestamp
from backend.planning.workflow_service import scope_id


def task_node(node_id="T1", name="设计"):
    return {
        "type": "task", "node_id": node_id, "name": name, "task_refs": [node_id],
        "inputs": [{"port": "in"}], "outputs": [{"port": "result", "fields": [f"D-{node_id}"]}],
        "config": {"description": f"{node_id} 的描述", "assigned_role": "architect", "priority": "medium",
                   "deliverables": [{"id": f"D-{node_id}", "text": "交付"}], "acceptance_criteria": ["可验收"]},
    }


def graph(*, task_name="设计", extra_edges=()):
    return {
        "nodes": [
            {"type": "start", "node_id": "start", "name": "开始", "config": {"inputs": []},
             "outputs": [{"port": "out"}]},
            task_node(name=task_name),
            {"type": "end", "node_id": "end", "name": "结束", "config": {"outputs": []},
             "inputs": [{"port": "in"}]},
        ],
        "edges": [
            {"source_node_id": "start", "target_node_id": "T1", "source_port": "out", "target_port": "in"},
            {"source_node_id": "T1", "target_node_id": "end", "source_port": "result", "target_port": "in"},
            *extra_edges,
        ],
    }


class WorkflowApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._client = TestClient(create_app(Path(self._tmp.name) / "workflow.sqlite3"))
        self.client = self._client.__enter__()
        self.addCleanup(self._client.__exit__, None, None, None)
        response = self.client.post("/api/v1/projects", json={"name": "工作流测试"}, headers=self.key())
        self.base = f"/api/v1/projects/{response.json()['id']}"

    def key(self):
        return {"Idempotency-Key": str(uuid4())}

    def create(self, definition=None, **overrides):
        body = {"definition": definition or graph(), **overrides}
        return self.client.post(self.base + "/workflow-drafts", json=body, headers=self.key())

    def save(self, workflow_id, definition, revision, **overrides):
        body = {"expected_revision": revision, "definition": definition, **overrides}
        return self.client.post(self.base + f"/workflow-drafts/{workflow_id}", json=body, headers=self.key())

    def test_create_reports_structure_and_readiness(self):
        response = self.create()
        assert response.status_code == 200, response.text
        draft = response.json()
        assert draft["revision"] == 1
        assert draft["workflow_type"] == "software_development"
        assert draft["validation"]["valid"] is True
        assert draft["validation"]["errors"] == []
        readiness = draft["validation"]["readiness"]
        assert readiness["structure_valid"] is True
        assert readiness["execution_ready"] is False

    def test_definition_identity_is_injected_by_server(self):
        draft = self.create().json()
        assert draft["definition"]["workflow_id"] == draft["id"]
        assert draft["definition"]["revision"] == draft["revision"]

    def test_same_scope_overwrites_in_place(self):
        first = self.create().json()
        second = self.create(graph(task_name="设计（改）")).json()
        assert second["id"] == first["id"]
        assert second["revision"] == 2
        assert second["definition"]["nodes"][1]["name"] == "设计（改）"

    def test_workflow_type_is_part_of_identity(self):
        first = self.create().json()
        runtime = self.create(workflow_type="application_runtime").json()
        assert runtime["id"] != first["id"]

    def test_unknown_plan_revision_is_rejected(self):
        response = self.create(plan_revision_id=str(uuid4()))
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "VALIDATION_FAILED"
        assert response.json()["error"]["issues"][0]["path"] == "/plan_revision_id"

    def test_unchanged_content_does_not_bump_revision(self):
        draft = self.create().json()
        again = self.save(draft["id"], graph(), draft["revision"])
        assert again.status_code == 200, again.text
        assert again.json()["revision"] == draft["revision"]

    def test_save_requires_current_revision(self):
        draft = self.create().json()
        assert self.save(draft["id"], graph(task_name="第二次"), 1).json()["revision"] == 2
        stale = self.save(draft["id"], graph(task_name="第三次"), 1)
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "REVISION_CONFLICT"
        assert stale.json()["error"]["detail"]["current_revision"] == 2

    def test_freeze_creates_readonly_version(self):
        draft = self.create().json()
        frozen = self.client.post(self.base + f"/workflow-drafts/{draft['id']}/versions",
                                  json={"expected_revision": draft["revision"], "name": "初版"}, headers=self.key())
        assert frozen.status_code == 200, frozen.text
        version = frozen.json()
        assert version["revision"] == 1
        assert version["name"] == "初版"
        assert version["definition"]["nodes"] == draft["definition"]["nodes"]

        listed = self.client.get(self.base + f"/workflow-drafts/{draft['id']}/versions").json()
        assert [item["revision"] for item in listed] == [1]
        fetched = self.client.get(self.base + f"/workflow-drafts/{draft['id']}/versions/{version['id']}")
        assert fetched.json()["content_hash"] == version["content_hash"]

    def test_freeze_is_idempotent_for_same_content(self):
        draft = self.create().json()
        first = self.client.post(self.base + f"/workflow-drafts/{draft['id']}/versions",
                                 json={"expected_revision": draft["revision"]}, headers=self.key()).json()
        second = self.client.post(self.base + f"/workflow-drafts/{draft['id']}/versions",
                                  json={"expected_revision": draft["revision"]}, headers=self.key()).json()
        assert first["id"] == second["id"]

    def test_freeze_rejects_structural_errors(self):
        broken = graph(extra_edges=[{"source_node_id": "T1", "target_node_id": "ghost",
                                     "source_port": "result", "target_port": "in"}])
        draft = self.create(broken).json()
        assert draft["validation"]["valid"] is False
        assert [item["code"] for item in draft["validation"]["errors"]] == ["EDGE_UNKNOWN_TARGET"]
        rejected = self.client.post(self.base + f"/workflow-drafts/{draft['id']}/versions",
                                    json={"expected_revision": draft["revision"]}, headers=self.key())
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "RESULT_NOT_READY"
        assert rejected.json()["error"]["issues"][0]["path"] == "/edges/2"

    def test_layout_defaults_and_cas(self):
        draft = self.create().json()
        empty = self.client.get(self.base + f"/workflow-layouts/{draft['id']}").json()
        assert empty["revision"] == 0
        assert empty["positions"] == {}

        payload = {"expected_revision": 0, "positions": {"main:T1": {"x": 12, "y": 34}},
                   "viewport": {"x": 0, "y": 0, "zoom": 1}}
        saved = self.client.post(self.base + f"/workflow-layouts/{draft['id']}", json=payload, headers=self.key())
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 1
        assert saved.json()["positions"] == {"main:T1": {"x": 12.0, "y": 34.0}}
        assert saved.json()["viewport"]["zoom"] == 1.0

        stale = self.client.post(self.base + f"/workflow-layouts/{draft['id']}", json=payload, headers=self.key())
        assert stale.status_code == 409

    def test_layout_does_not_touch_draft_revision(self):
        draft = self.create().json()
        self.client.post(self.base + f"/workflow-layouts/{draft['id']}",
                         json={"expected_revision": 0, "positions": {"main:T1": {"x": 1, "y": 1}}},
                         headers=self.key())
        assert self.client.get(self.base + f"/workflow-drafts/{draft['id']}").json()["revision"] == 1

    def test_unknown_workflow_is_not_found(self):
        missing = uuid4()
        assert self.client.get(self.base + f"/workflow-drafts/{missing}").status_code == 404
        assert self.client.get(self.base + f"/workflow-layouts/{missing}").status_code == 404

    def test_unknown_project_is_not_found(self):
        response = self.client.get(f"/api/v1/projects/{uuid4()}/workflow-drafts")
        assert response.status_code == 404

    def test_duplicate_node_id_is_rejected_by_contract(self):
        definition = graph()
        definition["nodes"].append(task_node(node_id="T1", name="重复"))
        response = self.create(definition)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "VALIDATION_FAILED"
        assert response.json()["error"]["issues"]


class ScopeIdentityTest(unittest.TestCase):
    def test_scope_identity_is_stable_and_type_specific(self):
        pid = str(uuid4())
        assert scope_id(pid, "software_development") == scope_id(pid, "software_development")
        assert scope_id(pid, "software_development") != scope_id(pid, "application_runtime")
        assert scope_id(pid, "software_development") != scope_id(pid, "software_development", str(uuid4()))


def plan_task(task_id, *, stage="build", dependencies=()):
    return {
        "task_id": task_id, "name": f"任务 {task_id}", "description": f"{task_id} 的描述",
        "category": "development", "stage": stage, "priority": "medium", "assigned_role": "developer",
        "dependencies": list(dependencies), "inputs": [],
        "deliverables": [{"id": f"D-{task_id}", "text": f"{task_id} 的交付"}],
        "acceptance_criteria": [f"{task_id} 可验收"], "source_requirement_ids": ["R-01"],
        "rationale": "依据规格安排", "assumptions": [], "estimated_effort": None,
    }


def seed_plan(app, project_id, tasks):
    """直接落一份冻结计划：生成工作流只需要 plan_json 与引用行。"""

    spec_id, plan_id, run_id, now = str(uuid4()), str(uuid4()), str(uuid4()), timestamp()
    with app.state.planning.repo.store._write() as conn:
        conn.execute("""INSERT INTO project_spec_revisions
            (id,project_id,session_id,draft_id,review_id,revision,confirmed_at,content_hash,content_json)
            VALUES (?,?,?,?,?,?,?,?,?)""",
                     (spec_id, project_id, str(uuid4()), "draft-1", "review-1", 1, now, "a" * 64, "{}"))
        conn.execute("INSERT INTO plan_revision_refs(id,project_id,spec_revision_id,plan_hash) VALUES (?,?,?,?)",
                     (plan_id, project_id, spec_id, "b" * 64))
        conn.execute("""INSERT INTO planning_jobs
            (id,project_id,spec_revision_id,spec_hash,mode,fixture_id,config_json,status,command_key,
             request_hash,request_id,retry_of,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (run_id, project_id, spec_id, "a" * 64, "REAL", None, "{}", "SUCCEEDED",
                      "seed-" + run_id, "c" * 64, "seed", None, now))
        plan = {"id": plan_id, "project_id": project_id, "run_id": run_id, "mode": "REAL", "revision": 1,
                "spec_revision_id": spec_id,
                "proposal": {"schema_version": "1.0", "tasks": tasks, "blocking_questions": []}}
        conn.execute("""INSERT INTO planning_frozen_revisions
            (id,project_id,run_id,mode,revision,apply_hash,plan_json,draft_id) VALUES (?,?,?,?,?,?,?,?)""",
                     (plan_id, project_id, run_id, "REAL", 1, "d" * 64, json.dumps(plan), None))
    return plan_id


class FromPlanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.app = create_app(Path(self._tmp.name) / "from-plan.sqlite3")
        self._client = TestClient(self.app)
        self.client = self._client.__enter__()
        self.addCleanup(self._client.__exit__, None, None, None)
        response = self.client.post("/api/v1/projects", json={"name": "工作流生成"}, headers={
            "Idempotency-Key": str(uuid4())})
        self.pid = response.json()["id"]
        self.base = f"/api/v1/projects/{self.pid}"

    def from_plan(self, plan_id, **overrides):
        body = {"plan_revision_id": plan_id, **overrides}
        return self.client.post(self.base + "/workflow-drafts/from-plan", json=body,
                                headers={"Idempotency-Key": str(uuid4())})

    def test_small_plan_compiles_flat(self):
        plan_id = seed_plan(self.app, self.pid, [
            plan_task("T1"), plan_task("T2", dependencies=("T1",)),
            plan_task("T3", dependencies=("T1", "T2")),
        ])
        response = self.from_plan(plan_id)
        assert response.status_code == 200, response.text
        draft = response.json()
        assert draft["plan_revision_id"] == plan_id
        assert draft["validation"]["valid"] is True
        assert [node["type"] for node in draft["definition"]["nodes"]] == ["start", "task", "task", "task", "end"]
        assert draft["definition"]["modules"] == []

    def test_regenerating_same_plan_is_idempotent(self):
        plan_id = seed_plan(self.app, self.pid, [plan_task("T1"), plan_task("T2", dependencies=("T1",))])
        first = self.from_plan(plan_id).json()
        second = self.from_plan(plan_id).json()
        assert second["id"] == first["id"]
        # 同一个冻结计划编译出的内容必然相同，因此不制造新版本
        assert second["revision"] == first["revision"]
        assert second["content_hash"] == first["content_hash"]

    def test_large_plan_folds_into_modules(self):
        tasks = [plan_task(f"D{i}", stage="design") for i in range(1, 5)]
        tasks += [plan_task(f"B{i}", stage="build", dependencies=("D1",)) for i in range(1, 5)]
        tasks += [plan_task(f"E{i}", stage="test", dependencies=("B1",)) for i in range(1, 4)]
        draft = self.from_plan(seed_plan(self.app, self.pid, tasks)).json()
        assert [module["module_id"] for module in draft["definition"]["modules"]]
        assert any(node["type"] == "subflow" for node in draft["definition"]["nodes"])
        assert draft["validation"]["valid"] is True

    def test_runtime_type_is_a_separate_draft(self):
        plan_id = seed_plan(self.app, self.pid, [plan_task("T1")])
        build_time = self.from_plan(plan_id).json()
        runtime = self.from_plan(plan_id, workflow_type="application_runtime").json()
        assert runtime["id"] != build_time["id"]
        assert runtime["workflow_type"] == "application_runtime"

    def test_unknown_plan_is_not_found(self):
        response = self.from_plan(str(uuid4()))
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


class NodeSpecCatalogTest(unittest.TestCase):
    def test_catalog_matches_contract_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_app(Path(tmp) / "catalog.sqlite3")) as client:
                response = client.get("/api/v1/workflow-node-specs")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert len(payload["items"]) == 15
        types = {item["type"] for item in payload["items"]}
        assert {"start", "task", "llm", "condition", "merge", "subflow", "end"} <= types
        task_spec = next(item for item in payload["items"] if item["type"] == "task")
        assert task_spec["input_ports"] == ["in"]
        assert task_spec["output_ports"] == ["result"]
        assert task_spec["execution_support"] == "declared"
