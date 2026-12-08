from contextlib import asynccontextmanager
from copy import deepcopy
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.main import create_app
from backend.planning.pm.types import ProviderResponse
from backend.planning.provider import open_provider
from test_planning_service import await_status, key, load_fixture, run_job, seed
from test_staged_planning import ScriptedProvider, campus_spec, start


class ChangeProvider(ScriptedProvider):
    def __init__(self):
        super().__init__()
        self.change_action = "update"
        self.change_calls = []

    async def complete_json(self, *, messages, max_tokens, **kwargs):
        material = json.loads(messages[1]["content"])
        if "scope" not in material:
            return await super().complete_json(messages=messages, max_tokens=max_tokens, **kwargs)
        self.change_calls.append(material)
        target = deepcopy(material["scope"][0])
        target["acceptance_criteria"].append("验证一条新的回归场景。")
        response = {"explanation": "根据签收需求补齐验收和依赖说明。", "upserts": [target], "remove_task_ids": []}
        if self.change_action == "outside":
            response["upserts"] = [load_fixture("course-selection")["tasks"][1]]
        if self.change_action == "delete":
            response.update(upserts=[], remove_task_ids=[target["task_id"]])
        if self.change_action == "explain":
            response["upserts"] = []
        if self.change_action == "add":
            target.update(task_id="T-New", name="验证边界条件", inputs=[], dependencies=[],
                          deliverables=[{"id": "evidence", "text": "边界条件验证记录"}])
        return ProviderResponse(content=json.dumps(response, ensure_ascii=False), finish_reason="stop")

    @asynccontextmanager
    async def factory(self, settings, mode, fixture):
        if mode == "TEST":
            async with open_provider(settings, mode, fixture) as selected:
                yield selected
        else:
            yield self


@pytest.fixture
def planning_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-planning-change-secret")
    provider = ChangeProvider()
    return create_app(tmp_path / "changes.sqlite3", planning_provider_factory=provider.factory), provider


def open_draft(client, base, run):
    result = client.post(base + "/planning-drafts", json={"run_id": run["id"]})
    assert result.status_code == 200, result.text
    draft = result.json()
    return base + f"/planning-drafts/{draft['id']}", draft


def course_draft(client, app):
    spec = campus_spec()
    spec["requirements"] = [{**item, "id": f"R{index}"} for index, item in enumerate(spec["requirements"][:2], 1)]
    base, revision = seed(client, app, spec)
    run = await_status(client, base, run_job(client, base, revision, fixture="course-selection"))
    assert run["status"] == "SUCCEEDED", run
    return base, run, *open_draft(client, base, run)


def preview(client, route, revision, target="COURSE-1", *, kind="task", intent="change"):
    return client.post(route + "/change-previews", json={
        "expected_revision": revision, "target_kind": kind, "target_id": target,
        "instruction": "补齐验收", "intent": intent,
    })


def confirm(client, route, change, revision):
    return client.post(route + f"/change-previews/{change['id']}/apply", json={"expected_revision": revision})


def test_task_preview_requires_confirmation_and_uses_same_graph_and_cas(planning_app):
    app, provider = planning_app
    with TestClient(app) as client:
        base, run, route, original = course_draft(client, app)
        response = preview(client, route, 1)
        assert response.status_code == 200, response.text
        change = response.json()
        assert change["can_apply"] and change["base_revision"] == 1
        before, after = change["changes"][0]["before"], change["changes"][0]["after"]
        assert before == original["proposal"]["tasks"][0]
        assert len(after["acceptance_criteria"]) == len(before["acceptance_criteria"]) + 1
        assert client.get(route).json() == original
        request = provider.change_calls[0]
        assert len(request["scope"]) == 1 and request["scope"][0]["task_id"] == "COURSE-1"
        assert request["neighbor_contracts"][0]["task_id"] == "COURSE-2"
        assert "description" not in request["neighbor_contracts"][0]
        confirmed = confirm(client, route, change, 1)
        assert confirmed.status_code == 200, confirmed.text
        updated = confirmed.json()
        assert updated["revision"] == 2 and updated["proposal"]["tasks"] == [after, original["proposal"]["tasks"][1]]
        assert confirm(client, route, change, 1).json() == updated
        projection = client.get(route + "/workflow-preview").json()
        assert projection["revision"] == 2 and projection["plan_revision_id"] is None
        projected = next(node for node in projection["nodes"] if node["node_id"] == "COURSE-1")
        assert projected["config"]["acceptance_criteria"] == after["acceptance_criteria"]
        assert client.get(base + "/workflow-drafts").json() == []
        page = client.get(base + f"/planning-runs/{run['id']}/activity", params={"limit": 2}).json()
        assert len(page["items"]) == 2 and page["has_more"]
        next_page = client.get(base + f"/planning-runs/{run['id']}/activity", params={"after": page["next_cursor"]}).json()
        assert [item["event_type"] for item in next_page["items"]] == ["planning.finished"]
        wrong = f"/api/v1/projects/{uuid4()}/planning-runs/{run['id']}/activity"
        assert client.get(wrong).status_code == 404


def test_out_of_scope_new_errors_stale_and_explanations_are_not_applied(planning_app):
    app, provider = planning_app
    with TestClient(app) as client:
        _, _, route, draft = course_draft(client, app)
        provider.change_action = "outside"
        assert preview(client, route, 1).status_code == 422
        provider.change_action = "explain"
        explained = preview(client, route, 1, intent="explain").json()
        assert explained["changes"] == [] and not explained["can_apply"]
        assert confirm(client, route, explained, 1).status_code == 409
        provider.change_action = "delete"
        blocked = preview(client, route, 1).json()
        assert not blocked["validation_report"]["valid"] and not blocked["can_apply"]
        assert confirm(client, route, blocked, 1).status_code == 409
        provider.change_action = "update"
        stale = preview(client, route, 1).json()
        draft["proposal"]["tasks"][1]["name"] = "当前用户保存的任务"
        status = client.post(route + "/tasks", json={"expected_revision": 1, "proposal": draft["proposal"]})
        assert status.status_code == 200
        assert confirm(client, route, stale, 1).status_code == 409
        frozen = client.post(route + "/freeze", json={"expected_draft_revision": 2, "expected_revision": 0})
        assert frozen.status_code == 200, frozen.text
        assert preview(client, route, 2).status_code == 409
        assert len(provider.change_calls) == 4


def test_package_change_assigns_generated_tasks_and_preserves_other_packages(planning_app):
    app, provider = planning_app
    with TestClient(app) as client:
        base, spec = seed(client, app, campus_spec())
        run = await_status(client, base, start(client, base, spec))
        assert run["status"] == "SUCCEEDED", run
        route, draft = open_draft(client, base, run)
        provider.change_action = "add"
        response = preview(client, route, 1, "Core", kind="package")
        assert response.status_code == 200, response.text
        proposed = response.json()
        assert proposed["can_apply"] and proposed["package_id"] == "Core"
        response = confirm(client, route, proposed, 1)
        assert response.status_code == 200, response.text
        updated = response.json()
        assert updated["proposal"]["tasks"][:-1] == draft["proposal"]["tasks"]
        assert updated["work_packages"][0]["task_ids"][-1] == "T-New"
        graph = client.get(route + "/workflow-preview").json()
        core = next(item for item in graph["modules"] if item["name"] == "Core")
        assert "T-New" in core["task_refs"]
