import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
from pathlib import Path
from threading import Event
from time import monotonic, sleep

from fastapi.testclient import TestClient
import pytest

from backend.main import create_app
from backend.planning.orchestration.graph import reduce_control_dependencies
from backend.planning.pm import staged
from backend.planning.pm.staged_contracts import ModulePlan, StageIssue, WorkPackage
from backend.planning.pm.types import ModelLimits, ProviderFailure, ProviderFailureKind, ProviderResponse
from backend.planning.se_contracts import PlanningConfig, PlanningMode, Task, TokenUsage
from backend.planning.se_contracts.planning import PlanningPolicy
from test_planning_service import await_status, key, load_fixture, seed
from test_project_design import CASES, create_project, open_design, use_fixture_provider
from test_delivery_targets import start_discussion
from test_engineering_handoff import act, check, endpoint
from test_spec_patch import sign


def campus_spec():
    file = Path(__file__).resolve().parents[1] / "spec_handoff/samples/campus-meeting.spec.json"
    spec = json.loads(file.read_text(encoding="utf-8"))
    return {**spec, "requirements": spec["requirements"][:3]}


def start(client, base, spec, *, strategy="staged"):
    response = client.post(base + "/planning-runs", headers=key(), json={
        "spec_revision_id": spec["id"], "mode": "REAL", "strategy": strategy,
    })
    assert response.status_code == 202, response.text
    return response.json()


def retry(client, base, run, headers=None):
    return client.post(base + f"/planning-runs/{run['id']}/retry", headers=headers or key())


class ScriptedProvider:
    mode = PlanningMode.REAL
    fixture_id = None

    def __init__(self):
        self.calls = []
        self.fail_audit = False
        self.invalid_core = False
        self.block_audit = False
        self.global_repair = False
        self.block_blueprint = False
        self.mixed_blueprint = False
        self.category_constraints = False
        self.critical_packages = set()
        self.question_packages = set()
        self.path_conflict = False
        self.cross_path_conflict = False
        self.foreign_path_conflict = False
        self.auto_dependency_packages = set()
        self.overspend = False
        self.audit_entered = Event()
        self.audit_canceled = Event()
        self.running = self.peak = 0

    async def complete_json(self, *, messages, max_tokens, **kwargs):
        material = json.loads(messages[1]["content"])
        self.calls.append((material, max_tokens))
        data = material["data"]
        if material["stage"] == "blueprint":
            ids = [row["id"] for row in data["requirements"]]
            design = data["design"] or {}
            module_ids = [row["id"] for row in design.get("module_index", [])]
            root_ids = ("Core", "Audit")
            refs = [{"package_id": value, "output_id": "release"} for value in root_ids]
            output = {"understanding": {"project_kind": "modular_system", "summary": "实现预约并验证交付"},
                      "packages": [{
                          "id": name, "name": name, "objective": f"实现 {name} 并交付可验收成果",
                          "requirement_ids": ids[index::3], "design_module_ids": module_ids[index::3],
                          "inputs": refs if name == "Delivery" else [],
                          "outputs": [{"id": "release", "text": f"{name} 交付件",
                                       **({"target_path": f"docs/{name.lower()}.md"}
                                          if self.foreign_path_conflict else {})}],
                      } for index, name in enumerate((*root_ids, "Delivery"))],
                      "integration_strategy": "集成预约和审计能力", "delivery_strategy": "交付已验证的版本",
                      "milestones": {"integration": {"package_id": "Delivery", "output_id": "release"},
                                     "verification": refs[1], "delivery": {"package_id": "Delivery", "output_id": "release"}}}
            if self.block_blueprint:
                output = {"understanding": output["understanding"], "packages": [],
                          "blocking_questions": ["请确认发布环境。"]}
            if self.mixed_blueprint:
                output["blocking_questions"] = ["请确认发布环境。"]
        else:
            package = data["work_package"]
            name = package["id"]
            self.running += 1
            self.peak = max(self.peak, self.running)
            try:
                await asyncio.sleep(0.015)
                if name == "Audit":
                    self.audit_entered.set()
                    if self.block_audit:
                        try:
                            await asyncio.sleep(60)
                        except asyncio.CancelledError:
                            self.audit_canceled.set()
                            raise
                    if self.fail_audit:
                        self.fail_audit = False
                        raise ProviderFailure(ProviderFailureKind.NETWORK)
                ids = package["requirement_ids"]
                task = load_fixture("course-selection")["tasks"][0]
                task.update(task_id="T1", name=f"{name} 实现与验收", source_requirement_ids=ids,
                            inputs=[{"kind": "spec", "requirement_id": rid} for rid in ids],
                            deliverables=[{"id": "artifact", "text": f"{name} 验收材料"}])
                if self.path_conflict and name == "Core":
                    fixed = "TARGET_PATH_DUPLICATE" in material.get("validation_feedback", "")
                    task["deliverables"] = [
                        {"id": "artifact", "text": "Core 验收材料", "target_path": "docs/core.md"},
                        {"id": "notes", "text": "Core 补充说明",
                         "target_path": "docs/core-notes.md" if fixed else "docs/core.md"},
                    ]
                elif self.cross_path_conflict and name in {"Core", "Audit"}:
                    fixed = bool(data.get("repair")) or "已被工作包" in material.get("validation_feedback", "")
                    task["deliverables"] = [{"id": "artifact", "text": f"{name} 验收材料",
                                             "target_path": "docs/audit.md" if fixed else "docs/shared.md"}]
                elif self.foreign_path_conflict and name in {"Core", "Audit", "Delivery"}:
                    fixed = "已被工作包" in material.get("validation_feedback", "")
                    task["deliverables"] = [{"id": "artifact", "text": f"{name} 验收材料",
                                             "target_path": (f"docs/{name.lower()}.md"
                                                             if name != "Core" or fixed else "docs/audit.md")}]
                if self.global_repair and name == "Delivery":
                    task["stage"] = "verification" if data.get("repair") else "release"
                if name in self.critical_packages:
                    task["assumptions"] = [{"id": "A-1", "text": f"{name} 的范围在启动前确认。", "impact": "critical"}]
                bad = name == "Core" and self.invalid_core and "validation_feedback" not in material
                questions = [f"请确认 {name} 的边界。"] if name in self.question_packages else []
                tasks = [task]
                if name in self.auto_dependency_packages:
                    task["dependencies"] = []
                    task["inputs"] = [*task["inputs"],
                                      {"kind": "task", "task_id": "T2", "deliverable_id": "artifact2"}]
                    tasks.append({**task, "task_id": "T2", "name": f"{name} 第二任务", "dependencies": [],
                                  "inputs": [{"kind": "spec", "requirement_id": rid} for rid in ids],
                                  "deliverables": [{"id": "artifact2", "text": f"{name} 第二材料"}]})
                output = {"proposal": {"schema_version": "1.0", "tasks": tasks, "blocking_questions": questions},
                          "imports": [{"task_id": "T1", **item} for item in package["inputs"]],
                          "exports": [{"output_id": "release", "task_id": "missing" if bad else "T1",
                                       "deliverable_id": "artifact"}],
                          "implementation_constraints": (
                              {"security": ["日志脱敏"]} if self.category_constraints
                              else {"T1": ["保留签收验收标准"]})}
            finally:
                self.running -= 1
        prompt_tokens = 1_000_000 if self.overspend else 480
        return ProviderResponse(content=json.dumps(output, ensure_ascii=False), finish_reason="stop",
                                usage=TokenUsage(prompt_tokens=prompt_tokens, completion_tokens=120,
                                                 total_tokens=prompt_tokens + 120))

    def model_limits(self, model):
        return ModelLimits(40_000, 8192)

    @asynccontextmanager
    async def factory(self, settings, mode, fixture):
        yield self

    def units(self):
        return [material["data"].get("work_package", {}).get("id", "blueprint") for material, _ in self.calls]


@pytest.fixture
def app_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-staged-provider-test-secret")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    return tmp_path / "staged.sqlite3", ScriptedProvider()


def test_stage_retry_keeps_validated_modules_and_resolves_exact_artifacts(app_inputs):
    db, provider = app_inputs
    provider.invalid_core = provider.fail_audit = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        source = app.state.spec_handoff.planning_source(base.rsplit("/", 1)[-1], spec["id"])
        assert staged.choose_strategy(source, "REAL", "auto") == "DIRECT"
        job = await_status(client, base, start(client, base, spec))
        assert job["result"]["error"]["code"] == "MODEL_NETWORK", job
        assert job["stage_progress"]["completed_packages"] == ["Core"]
        assert provider.peak == 2
        replay = key()
        created = retry(client, base, job, replay)
        assert created.status_code == 202, created.text
        assert retry(client, base, job, replay).json()["id"] == created.json()["id"]
        assert retry(client, base, job).status_code == 409
        done = await_status(client, base, created.json())
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 2, "Audit": 2, "Delivery": 1}
        assert max(tokens for _, tokens in provider.calls) < 8192
        result = done["result"]
        tasks = result["proposal"]["tasks"]
        assert len({task["task_id"] for task in tasks}) == 3
        assert tasks[-1]["dependencies"] == [task["task_id"] for task in tasks[:2]]
        assert [item["deliverable_id"] for item in tasks[-1]["inputs"] if item["kind"] == "task"] == ["artifact", "artifact"]
        assert result["staged_plan"]["task_packages"][tasks[-1]["task_id"]] == "Delivery"
        assert result["staged_plan"]["implementation_constraints"][tasks[-1]["task_id"]]
        assert done["stage_progress"]["accounted_tokens"] >= 5 * 600
        frozen = client.post(base + f"/planning-runs/{done['id']}/apply", json={"expected_revision": 0})
        assert frozen.status_code == 200, frozen.text
        plan = frozen.json()
        assert plan["staged_plan"] == result["staged_plan"]
        response = client.post(base + "/workflow-drafts/from-plan", json={"plan_revision_id": plan["id"]})
        assert response.status_code == 200, response.text
        workflow = response.json()
        definition = workflow["definition"]
        assert [item["name"] for item in definition["modules"]] == ["Core", "Audit", "Delivery"]
        policy = definition["execution_policy"]
        assert policy["module_edges"] == "overview_only"
        assert [(edge["source_task_id"], edge["target_task_id"]) for edge in policy["boundary_edges"]] == [
            (task["task_id"], tasks[-1]["task_id"]) for task in tasks[:2]
        ]
        persisted = client.post(base + f"/workflow-drafts/{workflow['id']}/versions",
                                json={"expected_revision": workflow["revision"]})
        assert persisted.status_code == 200, persisted.text
        events = client.get(base + "/events?limit=100").json()["items"]
        stages = [event["payload"] for event in events if event["event_type"] == "planning.stage"]
        assert any(row["phase"] == "reconciliation" and row["state"] == "validating" for row in stages)


@pytest.mark.parametrize("stop", ["cancel", "restart"])
def test_recovers_after_cancel_or_restart(app_inputs, stop):
    db, provider = app_inputs
    provider.block_audit = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        job = start(client, base, spec)
        assert provider.audit_entered.wait(5)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = client.get(base + f"/planning-runs/{job['id']}").json()["stage_progress"]
            if "Core" in state["completed_packages"]:
                break
            sleep(0.02)
        assert "Core" in state["completed_packages"]
        if stop == "cancel":
            assert client.post(base + f"/planning-runs/{job['id']}/cancel").json()["status"] == "CANCELED"
            assert provider.audit_canceled.wait(5)
    assert provider.audit_canceled.is_set()
    provider.block_audit = False
    restarted = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(restarted) as client:
        response = retry(client, base, job)
        assert response.status_code == 202, response.text
        done = await_status(client, base, response.json())
        assert done["status"] == "SUCCEEDED", done
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 2, "Delivery": 1}
        assert done["result"]["usage"]["total_tokens"] is None


def test_global_budget_is_not_reset_on_retry(app_inputs, monkeypatch):
    db, provider = app_inputs
    monkeypatch.setattr(staged, "MAX_CALLS", 1)
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        job = await_status(client, base, start(client, base, spec))
        assert job["result"]["error"]["code"] == "MODEL_BUDGET"
        again = retry(client, base, job)
        assert again.status_code == 202
        done = await_status(client, base, again.json())
        assert done["result"]["error"]["code"] == "MODEL_BUDGET"
        assert provider.units() == ["blueprint"]


def test_reconciliation_repairs_only_the_consumer(app_inputs):
    db, provider = app_inputs
    provider.global_repair = True
    app = create_app(db)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        pid = base.rsplit("/", 1)[-1]
        source = app.state.spec_handoff.planning_source(pid, spec["id"])
        model = app.state.planning._revision_model(source.revision)
        policy = PlanningPolicy.model_validate({"schema_version": "1.0", "rules_version": "1.0",
                                                "allowed_categories": None, "allowed_roles": None,
                                                "allowed_stages": None, "required_categories": [],
                                                "allowed_stage_edges": [{"from": "implementation", "to": "verification"}]})
        config = PlanningConfig.model_validate({"model": "fixture", "granularity": "standard",
                                                "planning_constraints": [], "policy": policy})
        kept = []
        runner = staged.StagedPlanner(source, model, config, provider, None,
                                      lambda _expected, state, unit, event: kept.append((unit, event)), secret="")
        status, result = asyncio.run(runner.run())
        assert status == "SUCCEEDED", result
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 1, "Delivery": 2}
        assert provider.calls[-1][0]["data"]["repair"]["diagnostics"]
        assert ("Delivery", "repair_requested") in kept


def test_needs_input_stops_before_any_module(app_inputs):
    db, provider = app_inputs
    provider.block_blueprint = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "NEEDS_INPUT", done
        assert done["result"]["proposal"]["blocking_questions"] == ["请确认发布环境。"]
        assert provider.units() == ["blueprint"]


def test_blueprint_with_packages_ignores_nonblocking_questions(app_inputs):
    db, provider = app_inputs
    provider.mixed_blueprint = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert done["result"]["proposal"]["blocking_questions"] == []


def test_module_blockers_finish_all_packages_and_review_can_confirm_and_freeze(app_inputs):
    db, provider = app_inputs
    provider.critical_packages = {"Core", "Delivery"}
    provider.question_packages = {"Audit"}
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "NEEDS_INPUT", done
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 1, "Delivery": 1}
        result = done["result"]
        tasks = result["proposal"]["tasks"]
        assert len(tasks) == 3
        questions = "\n".join(result["proposal"]["blocking_questions"])
        assert "请确认 Audit 的边界。" in questions
        assert "Core 的范围在启动前确认。" in questions
        assert "Delivery 的范围在启动前确认。" in questions
        assert set(result["staged_plan"]["task_packages"]) == {task["task_id"] for task in tasks}
        assert result["uncovered_requirement_ids"] == []
        assert {issue["code"] for issue in result["validation_report"]["errors"]} == {"CRITICAL_ASSUMPTION"}

        created = client.post(base + "/planning-drafts", json={"run_id": done["id"]})
        assert created.status_code == 200, created.text
        draft = created.json()
        assert {row["code"] for row in draft["derivation"]["validation_report"]["errors"]} == {"CRITICAL_ASSUMPTION"}
        assert len(draft["work_packages"]) == 3
        proposal = draft["proposal"]
        for task in proposal["tasks"]:
            for assumption in task["assumptions"]:
                if assumption["impact"] == "critical":
                    assumption["impact"] = "low"
        proposal["blocking_questions"] = []
        saved = client.post(base + f"/planning-drafts/{draft['id']}/tasks",
                            json={"expected_revision": draft["revision"], "proposal": proposal})
        assert saved.status_code == 200, saved.text
        updated = saved.json()
        low_ids = sorted({item["id"] for task in updated["proposal"]["tasks"]
                          for item in task["assumptions"] if item["impact"] == "low"})
        assert len(low_ids) == 2
        frozen = client.post(base + f"/planning-drafts/{draft['id']}/freeze", json={
            "expected_draft_revision": updated["revision"], "expected_revision": 0,
            "confirmed_assumption_ids": low_ids})
        assert frozen.status_code == 200, frozen.text
        assert frozen.json()["staged_plan"] == result["staged_plan"]


def test_module_questions_are_aggregated_after_all_packages_expand(app_inputs):
    db, provider = app_inputs
    provider.question_packages = {"Audit"}
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "NEEDS_INPUT", done
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 1, "Delivery": 1}
        result = done["result"]
        assert len(result["proposal"]["tasks"]) == 3
        assert result["proposal"]["blocking_questions"] == ["请确认 Audit 的边界。"]
        assert result["validation_report"]["valid"] is True
        assert result["uncovered_requirement_ids"] == []


def test_category_keyed_constraints_are_ignored(app_inputs):
    db, provider = app_inputs
    provider.category_constraints = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert done["result"]["staged_plan"]["implementation_constraints"] == {}


def test_duplicate_identical_exports_are_allowed_but_conflicting_exports_rejected():
    template = load_fixture("course-selection")["tasks"][0]
    task = {**template, "task_id": "T1", "source_requirement_ids": ["R1"],
            "inputs": [{"kind": "spec", "requirement_id": "R1"}],
            "deliverables": [{"id": "D1", "text": "交付一"}, {"id": "D2", "text": "交付二"}]}
    package = WorkPackage.model_validate({"id": "P1", "name": "包", "objective": "实现包", "requirement_ids": ["R1"],
                                         "outputs": [{"id": "O1", "text": "输出一"}, {"id": "O2", "text": "输出二"}]})
    exports = [{"output_id": "O1", "task_id": "T1", "deliverable_id": "D1"},
               {"output_id": "O1", "task_id": "T1", "deliverable_id": "D1"},
               {"output_id": "O2", "task_id": "T1", "deliverable_id": "D2"}]
    plan = ModulePlan.model_validate({
        "proposal": {"schema_version": "1.0", "tasks": [task], "blocking_questions": []},
        "imports": [], "exports": exports, "implementation_constraints": {}})
    plan.check(package)
    conflicting = json.loads(json.dumps(exports))
    conflicting[1]["deliverable_id"] = "D2"
    plan = ModulePlan.model_validate({
        "proposal": {"schema_version": "1.0", "tasks": [task], "blocking_questions": []},
        "imports": [], "exports": conflicting, "implementation_constraints": {}})
    with pytest.raises(StageIssue) as caught:
        plan.check(package)
    assert "O1" in str(caught.value)
    assert "T1/D1" in str(caught.value) and "T1/D2" in str(caught.value)


def test_duplicate_target_paths_are_rejected_in_module(app_inputs):
    db, provider = app_inputs
    provider.path_conflict = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 2, "Audit": 1, "Delivery": 1}
        core = [material for material, _ in provider.calls
                if material["stage"] == "module" and material["data"]["work_package"]["id"] == "Core"]
        assert "TARGET_PATH_DUPLICATE" in core[1]["validation_feedback"]


def test_duplicate_target_paths_across_packages_are_repaired_in_owner(app_inputs):
    db, provider = app_inputs
    provider.cross_path_conflict = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 2, "Delivery": 1}
        audit = [material for material, _ in provider.calls
                 if material["stage"] == "module" and material["data"]["work_package"]["id"] == "Audit"]
        assert ("已被工作包" in audit[1].get("validation_feedback", "")
                or audit[1]["data"]["repair"]["diagnostics"][0]["code"] == "TARGET_PATH_DUPLICATE")


def test_foreign_output_target_path_is_rejected_and_fixed_in_module(app_inputs):
    db, provider = app_inputs
    provider.foreign_path_conflict = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 2, "Audit": 1, "Delivery": 1}
        core = [material for material, _ in provider.calls
                if material["stage"] == "module" and material["data"]["work_package"]["id"] == "Core"]
        assert "已被工作包" in core[1]["validation_feedback"]


def test_missing_same_package_dependency_is_completed_before_validation(app_inputs):
    db, provider = app_inputs
    provider.auto_dependency_packages = {"Core"}
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 1, "Delivery": 1}
        tasks = done["result"]["proposal"]["tasks"]
        assert len(tasks) == 4
        first = next(task for task in tasks if task["task_id"].startswith("T1-"))
        assert any(dependency.startswith("T2-") for dependency in first["dependencies"])


def test_redundant_control_edges_are_removed_without_touching_data_bindings():
    template = load_fixture("course-selection")["tasks"][0]
    tasks = [Task.model_validate({**template, "task_id": item, "inputs": [], "dependencies": deps})
             for item, deps in (("A", []), ("B", ["A"]), ("C", ["A", "B"]), ("D", ["A", "B"]))]
    raw = tasks[-1].model_dump(mode="json")
    raw["inputs"] = [{"kind": "task", "task_id": "A", "deliverable_id": template["deliverables"][0]["id"]}]
    tasks[-1] = Task.model_validate(raw)
    assert [task.dependencies for task in reduce_control_dependencies(tasks)] == [[], ["A"], ["B"], ["A", "B"]]


def test_overreported_usage_is_recorded_without_token_budget_cap(app_inputs):
    db, provider = app_inputs
    provider.overspend = True
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        done = await_status(client, base, start(client, base, spec))
        assert done["status"] == "SUCCEEDED", done["result"].get("error")
        assert Counter(provider.units()) == {"blueprint": 1, "Core": 1, "Audit": 1, "Delivery": 1}
        assert done["result"]["usage"]["total_tokens"] == 4 * 1_000_120
        assert done["stage_progress"]["accounted_tokens"] == 4 * 1_000_120


def test_invalid_target_path_message_names_the_reason():
    from backend.planning.se_contracts import TaskProposal
    from backend.planning.validation import target_path_findings
    template = load_fixture("course-selection")["tasks"][0]

    def findings(path):
        task = {**template, "task_id": "T1", "source_requirement_ids": ["R1"],
                "inputs": [{"kind": "spec", "requirement_id": "R1"}],
                "deliverables": [{"id": "D1", "text": "交付一", "target_path": path}]}
        proposal = TaskProposal.model_validate({"schema_version": "1.0", "tasks": [task], "blocking_questions": []})
        return list(target_path_findings(proposal))

    trailing = findings("app/modules/booking/")
    assert trailing[0]["code"] == "TARGET_PATH_INVALID" and "结尾" in trailing[0]["message"]
    double = findings("app//modules/booking")
    assert double[0]["code"] == "TARGET_PATH_INVALID" and "连续" in double[0]["message"]
    parent = findings("app/../booking")
    assert parent[0]["code"] == "TARGET_PATH_INVALID" and ".." in parent[0]["message"]


def test_auto_stages_rag_design_and_reads_only_assigned_module_slices(app_inputs, monkeypatch):
    db, provider = app_inputs
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DISCUSSION_INITIAL_CONSTRAINTS", "[]")
    name, names, criterion = CASES[1]
    use_fixture_provider(monkeypatch, names, criterion)
    app = create_app(db, planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        pid = create_project(client, name)
        path, state = open_design(client, pid, name, names, criterion)
        state = start_discussion(client, path, state)
        report = check(client, path, state)
        assert sign(client, path, state)["decision"]["ok"]
        signed = client.get(path).json()
        response = act(client, endpoint(path, signed), signed, report, "submit", expected_revision=0)
        assert response.status_code == 200, response.text
        base = f"/api/v1/projects/{pid}"
        spec = client.get(base + "/spec-revisions").json()[0]
        result = await_status(client, base, start(client, base, spec, strategy="auto"))
        assert result["strategy"] == "STAGED"
        assert result["status"] == "SUCCEEDED", result["result"].get("error")
        blueprint = provider.calls[0][0]["data"]
        assert [item["name"] for item in blueprint["design"]["module_index"]] == names
        assert "acceptance_criteria" not in blueprint["requirements"][0]
        for material, _ in provider.calls[1:]:
            data = material["data"]
            assert [item["module"]["id"] for item in data["design_slices"]] == data["work_package"]["design_module_ids"]
            assert [item["id"] for item in data["requirements"]] == data["work_package"]["requirement_ids"]
            assert all("module_topic" not in item for item in data["design_slices"])
