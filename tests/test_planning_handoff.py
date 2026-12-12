import copy
import sqlite3
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.discussions.errors import ApiError
from backend.main import create_app
from backend.planning.spec_handoff import validate_content
from spec_handoff import check_export, content_hash
from test_delivery_targets import key
from test_engineering_handoff import act, check, endpoint, room
from test_spec_patch import app_plan, apply, generate, sign


@pytest.mark.parametrize("relative", [
    "spec_handoff/samples/campus-meeting.spec.json",
    "backend/fixtures/meeting-discussion-spec.json",
    "tests/fixtures/se-lib-design-spec.json",
])
def test_original_contract_examples(relative):
    data = json.loads((Path(__file__).parents[1] / relative).read_text(encoding="utf-8"))
    assert not check_export(data)
    model = validate_content(data, content_hash(data))
    assert model.model_dump(mode="json") == data
    assert model.requirement_ids == [item["id"] for item in data["requirements"]]


def test_contract_diagnostics_preserve_field_paths():
    raw = json.loads((Path(__file__).parents[1] / "tests/fixtures/se-lib-design-spec.json").read_text(encoding="utf-8"))
    invalid = copy.deepcopy(raw)
    invalid["requirements"][0]["kind"] = "unknown"
    invalid["requirements"][0]["acceptance_criteria"] = []
    with pytest.raises(ApiError) as error:
        validate_content(invalid, content_hash(invalid))
    assert error.value.code == "PLANNING_SPEC_INCOMPATIBLE"
    assert {item["path"] for item in error.value.issues} == {"/requirements/0/kind", "/requirements/0/acceptance_criteria"}
    raw["product_name"] += " "
    with pytest.raises(ApiError) as changed:
        validate_content(raw, content_hash(raw))
    assert changed.value.code == "PLANNING_SPEC_HASH_MISMATCH"
    assert changed.value.issues[0]["path"] == "/product_name"


def test_gate_idempotence_history_and_project_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    db = tmp_path / "handoff.sqlite3"
    with TestClient(create_app(db)) as client:
        pid = client.post("/api/v1/projects", json={"name": "工程验收"}, headers=key()).json()["id"]
        other = client.post("/api/v1/projects", json={"name": "另一项目"}, headers=key()).json()["id"]
        specs = f"/api/v1/projects/{pid}/spec-revisions"
        path, state = room(client, monkeypatch, project_id=pid)
        report = check(client, path, state)
        url = endpoint(path, state)
        assert act(client, url, state, report, "submit", expected_revision=0).status_code == 409
        assert client.get(specs).json() == []

        assert sign(client, path, state)["decision"]["ok"]
        state = client.get(path).json()
        original = client.get(specs).json()[0]
        read = specs + f"/{original['id']}/planning-input"
        assert client.get(read).status_code == 409
        assert client.delete(path).status_code == 409
        assert client.get(path).json() == state
        assert act(client, url, state, report, "submit", project_id=other, expected_revision=0).status_code == 422
        assert client.get(url + "/bundle").status_code == 404
        first = act(client, url, state, report, "submit", expected_revision=0)
        assert first.status_code == 200, first.text
        receipt = first.json()["submission"]
        assert receipt["status"] == "SUCCEEDED"
        assert act(client, url, state, report, "submit", expected_revision=0).json()["submission"] == receipt
        assert client.get(specs).json() == [original]
        planning_input = client.get(read).json()
        assert planning_input["revision"]["content"] == client.get(path + "/export").json() == original["content"]
        assert planning_input["signoff"]["review_id"] == original["review_id"]
        assert planning_input["signoff"]["content_hash"] == original["content_hash"]
        assert planning_input["signoff"]["draft_version"] == state["active_draft"]["version"]
        assert planning_input["submission"]["submission_id"] == receipt["submission_id"]
        assert set(planning_input["requirement_sources"]) == {item["id"] for item in original["content"]["requirements"]}
        assert any(planning_input["requirement_sources"].values())
        assert client.get(read.replace(pid, other)).status_code == 404

        change = app_plan(client, path, state, "将产品名称改为记账新版")
        patch = generate(client, change, state)
        assert apply(client, change, state, patch).status_code == 200
        revised = client.get(path).json()
        new_report = check(client, path, revised)
        assert sign(client, path, revised)["decision"]["ok"]
        revised = client.get(path).json()
        response = act(client, endpoint(path, revised), revised, new_report, "submit", expected_revision=1)
        assert response.status_code == 200, response.text
        assert response.json()["submission"]["spec_revision"] == 2
        assert client.get(specs).json()[0] == original
        assert client.get(read).json() == planning_input
        # A newer receipt cannot compensate for missing evidence on the first revision.
        with sqlite3.connect(db) as conn:
            sql = "UPDATE engineering_handoff_bundles SET bundle=? WHERE draft_id=?"
            draft = original["draft_id"]
            bundle = conn.execute("SELECT bundle FROM engineering_handoff_bundles WHERE draft_id=?", (draft,)).fetchone()[0]
            conn.execute(sql, ("{}", draft))
            conn.commit()
            assert client.delete(path).status_code == 409
            assert client.get(specs).json()[0] == original
            from scripts.audit_pending_signoffs import audit
            conn.execute("UPDATE discussion_sessions SET deleted_at='legacy' WHERE id=?", (state["id"],))
            conn.commit()
            assert list(audit(db)) == [{"project_id": pid, "session_id": state["id"], "draft_id": draft}]
            conn.execute("UPDATE discussion_sessions SET deleted_at=NULL WHERE id=?", (state["id"],))
            conn.execute(sql, (bundle, draft))
        assert client.delete(path).status_code == 200
        assert client.delete(path).status_code == 200
    with TestClient(create_app(db)) as client:
        assert client.get(read).json() == planning_input


def test_web_delivery_survives_planning_without_apk(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    with TestClient(create_app(tmp_path / "web.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "Web 记账"}, headers=key()).json()["id"]
        idea = ("名称：在线记账。用户：个人用户。目标：保存有效金额并显示当前余额。"
                "首版不生成 APK，只交付 Web 应用。交付形式：可部署的 Web 应用。")
        path, state = room(client, monkeypatch, project_id=pid, idea=idea)
        report = check(client, path, state)
        assert sign(client, path, state)["decision"]["ok"]
        state = client.get(path).json()
        result = act(client, endpoint(path, state), state, report, "submit", expected_revision=0)
        assert result.status_code == 200, result.text
        planning = client.get(result.json()["submission"]["planning"]["input_path"])
        assert planning.status_code == 200
        spec = planning.json()["revision"]["content"]
        assert spec == client.get(path + "/export").json()
        targets = " ".join(spec["delivery_requirements"] + spec["technical_constraints"])
        assert "Web" in targets and "APK" not in targets


@pytest.mark.parametrize("phase", ["sign", "submit"])
def test_delete_race_never_orphans_a_revision(tmp_path, monkeypatch, phase):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    with TestClient(create_app(tmp_path / "race.sqlite3")) as client:
        pid = client.post("/api/v1/projects", json={"name": "并发验收"}, headers=key()).json()["id"]
        path, state = room(client, monkeypatch, project_id=pid)
        report = check(client, path, state)
        if phase == "submit":
            assert sign(client, path, state)["decision"]["ok"]
            state = client.get(path).json()
        barrier = Barrier(2)

        def advance():
            barrier.wait(timeout=10)
            if phase == "submit":
                return act(client, endpoint(path, state), state, report, "submit", expected_revision=0)
            return client.post(path + "/confirm", headers=key(), json={
                "draft_id": state["active_draft"]["draft_id"], "input_version": state["input_version"],
                "expected_state_version": state["state_version"],
            })

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(advance)
            barrier.wait(timeout=10)
            deleted = client.delete(path)
            result = future.result(timeout=20)
        revisions = client.get(f"/api/v1/projects/{pid}/spec-revisions").json()
        assert deleted.status_code in (200, 409)
        if phase == "sign" and deleted.status_code == 200:
            assert result.status_code in (404, 409) and not revisions
            return
        assert result.status_code == 200 and len(revisions) == 1
        if phase == "sign":
            assert deleted.status_code == 409 and client.get(path).status_code == 200
        else:
            planning = client.get(result.json()["submission"]["planning"]["input_path"])
            assert planning.status_code == 200
            assert planning.json()["revision"]["content_hash"] == revisions[0]["content_hash"]
