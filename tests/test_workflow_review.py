import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient
import jsonschema
import pytest

from backend.main import create_app
from backend.planning import provider
from test_delivery_targets import key
from test_engineering_handoff import act, check, endpoint, room
from test_planning_service import await_status, run_job
from test_spec_patch import app_plan, apply, generate, sign

ROOT = Path(__file__).parents[1]
CASES = [
    ("离线记账", "个人用户", "保存有效金额并显示当前余额", "输入有效金额 20 元并保存后，界面显示包含该笔金额的余额。"),
    ("离线待办", "办公人员", "保存待办并显示更新后列表", "点击新增并保存「买牛奶」后，列表显示这条待办。"),
]


def handed(client, monkeypatch, case, *, delivery="目标平台：Windows；交付形式：EXE；运行环境：离线。"):
    name, user, goal, criteria = case
    response = client.post("/api/v1/projects", json={"name": name}, headers=key())
    assert response.status_code == 201
    pid = response.json()["id"]
    idea = f"名称：{name}。用户：{user}。目标：{goal}。{delivery}"
    path, candidate = room(client, monkeypatch, idea=idea, project_id=pid, criteria=criteria)
    report = check(client, path, candidate)
    assert sign(client, path, candidate)["decision"]["ok"]
    final = client.get(path).json()
    submit = act(client, endpoint(path, final), final, report, "submit", expected_revision=0)
    assert submit.status_code == 200, submit.text
    assert submit.json()["submission"]["status"] == "SUCCEEDED", submit.text
    base = f"/api/v1/projects/{pid}"
    spec = client.get(base + "/spec-revisions").json()[0]
    return base, path, spec


def fixture_file(tmp_path, name, spec):
    tasks = []
    for index, requirement in enumerate(spec["content"]["requirements"]):
        tasks.append({
            "task_id": "T" + str(index + 1), "name": f"{name} · {requirement['id']}",
            "description": requirement["text"], "category": "development", "stage": "build", "priority": "high",
            "assigned_role": "developer", "dependencies": ["T" + str(index)] if index else [],
            "source_requirement_ids": [requirement["id"]], "inputs": [{"kind": "spec", "requirement_id": requirement["id"]}],
            "acceptance_criteria": requirement["acceptance_criteria"],
            "deliverables": [{"id": "patch", "text": f"{name} 功能补丁"}], "assumptions": [], "rationale": "",
            "estimated_effort": None,
        })
    f = tmp_path / (name + ".json")
    f.write_text(json.dumps({"schema_version": "1.0", "tasks": tasks, "blocking_questions": []}, ensure_ascii=False),
                 encoding="utf-8")
    return f


@pytest.mark.parametrize("case", CASES)
def test_project_closure(tmp_path, monkeypatch, case):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    db = tmp_path / "closure.sqlite3"
    with TestClient(create_app(db)) as client:
        base, discussion, spec = handed(client, monkeypatch, case)
        monkeypatch.setitem(provider.FIXTURES, "s33-case", fixture_file(tmp_path, case[0], spec))
        job = await_status(client, base, run_job(client, base, spec, fixture="s33-case"))
        assert job["status"] == "SUCCEEDED", job
        candidate = client.post(base + "/planning-drafts", json={"run_id": job["id"]})
        assert candidate.status_code == 200, candidate.text
        draft = candidate.json()
        url = base + "/planning-drafts/" + draft["id"]
        assert client.post(base + "/planning-drafts", json={"run_id": job["id"]}).json()["id"] == draft["id"]
        broken = copy.deepcopy(draft["proposal"])
        broken["tasks"][0]["dependencies"] = ["UNKNOWN"]
        rejected = client.post(url + "/tasks", json={"expected_revision": 1, "proposal": broken}).json()
        assert rejected["revision"] == 2 and not rejected["derivation"]["validation_report"]["valid"], rejected
        assert client.post(url + "/freeze", json={"expected_revision": 0, "expected_draft_revision": 2}).status_code == 409
        revised = copy.deepcopy(draft["proposal"])
        revised["tasks"][0]["name"] += " · 人工审核"
        assert client.post(url + "/tasks", json={"expected_revision": 1, "proposal": revised}).status_code == 409
        saved = client.post(url + "/tasks", json={"expected_revision": 2, "proposal": revised}).json()
        assert saved["derivation"]["validation_report"]["valid"]
        assert client.post(url + "/tasks", json={"expected_revision": 2, "proposal": revised}).json()["revision"] == 3
        layout = base + "/planning-layouts/" + draft["id"]
        view = {"expected_revision": 0, "positions": {"T1": {"x": 120, "y": 150}}, "notes": [],
                "viewport": {"x": -60, "y": 0, "zoom": 1}}
        assert client.post(layout, json=view).json()["revision"] == 1
        assert client.post(layout, json={**view, "positions": {"T1": {"x": 10, "y": 20}}}).status_code == 409
        body = {"expected_revision": 0, "expected_draft_revision": 3}
        response = client.post(url + "/freeze", json=body)
        assert response.status_code == 200, response.text
        frozen = response.json()
        assert frozen["proposal"] == saved["proposal"] and frozen["spec_hash"] == spec["content_hash"]
        assert client.post(url + "/freeze", json=body).json() == frozen
        assert client.post(url + "/tasks", json={"expected_revision": 3, "proposal": revised}).status_code == 409
        assert client.get(base + "/planning-layouts/" + frozen["id"]).json()["positions"]["T1"]["x"] == 120
        fork = client.post(base + "/planning-drafts", json={"parent_plan_id": frozen["id"]}).json()
        assert fork["parent_plan_id"] == frozen["id"]
        fork_url = base + f"/planning-drafts/{fork['id']}"
        reduced = copy.deepcopy(fork["proposal"])
        removed = copy.deepcopy(reduced["tasks"][-1])
        extra = {**removed, "task_id": "T_EXTRA", "source_requirement_ids": [],
                 "dependencies": [], "inputs": []}
        reduced["tasks"].append(extra)
        added = client.post(fork_url + "/tasks", json={"expected_revision": 1, "proposal": reduced})
        assert added.status_code == 200 and added.json()["derivation"]["validation_report"]["valid"], added.text
        reduced["tasks"] = [task for task in reduced["tasks"] if task["task_id"] != removed["task_id"]]
        deleted = client.post(fork_url + "/tasks", json={"expected_revision": 2, "proposal": reduced})
        assert deleted.status_code == 200, deleted.text
        assert any(issue["code"] == "REQUIREMENT_COVERAGE"
                   for issue in deleted.json()["derivation"]["validation_report"]["errors"])
        removed["task_id"] += "_NEW"
        reduced["tasks"].append(removed)
        added = client.post(fork_url + "/tasks", json={"expected_revision": 3, "proposal": reduced})
        assert added.status_code == 200 and added.json()["derivation"]["validation_report"]["valid"], added.text
        frozen2 = client.post(fork_url + "/freeze",
                              json={"expected_revision": 1, "expected_draft_revision": 4}).json()
        assert frozen2["revision"] == 2 and frozen2["id"] != frozen["id"]
        latest = base + f"/planning-plans/{frozen2['id']}"
        prepared = client.post(latest + "/execution-preparation").json()
        schema = json.loads((ROOT / "tech/artifacts/schema/execution-preparation.schema.json").read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator(schema).validate(prepared)
        assert prepared["plan_hash"] == frozen2["plan_hash"] and prepared["execution_binding"] is None
        assert prepared["status"] == "PREVIEW_ONLY"
        assert prepared["spec_revision"] == spec["revision"] and prepared["plan_revision"] == 2
        assert client.post(latest + "/execution-preparation").json() == prepared
        different = client.post("/api/v1/projects", json={"name": "隔离项目"}, headers=key()).json()["id"]
        assert client.get(f"/api/v1/projects/{different}/planning-plans/{frozen2['id']}/execution-preparation").status_code == 404

        unfinished = client.post(base + "/planning-drafts", json={"parent_plan_id": frozen2["id"]}).json()
        state = client.get(discussion).json()
        change = app_plan(client, discussion, state, f"将产品名称改为{case[0]}新版")
        patch = generate(client, change, state)
        assert apply(client, change, state, patch).status_code == 200
        revised_state = client.get(discussion).json()
        assert sign(client, discussion, revised_state)["decision"]["ok"]
        impact = client.get(latest + "/impact").json()
        assert impact["stale"] and impact["global_change"] and impact["affected_task_ids"]
        old_draft_url = base + f"/planning-drafts/{fork['id']}"
        assert client.get(old_draft_url).json()["frozen_plan_id"] == frozen2["id"]
        assert client.get(latest + "/execution-preparation").json()["stale"]
        late_freeze = client.post(base + f"/planning-drafts/{unfinished['id']}/freeze",
                                  json={"expected_revision": 2, "expected_draft_revision": 1})
        assert late_freeze.status_code == 409
        events = [row["event_type"] for row in client.get(base + "/events?limit=500").json()["items"]]
        assert {"spec.handed_off", "planning.started", "planning.finished", "planning.tasks_changed",
                "planning.validated", "planning.frozen", "planning.execution_prepared", "planning.stale"} <= set(events)
        assert events.count("planning.execution_prepared") == 1
    with TestClient(create_app(db)) as client:
        assert client.get(latest).json() == frozen2
        assert client.get(latest + "/execution-preparation").json()["stale"]
