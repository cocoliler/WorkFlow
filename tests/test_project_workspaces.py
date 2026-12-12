from uuid import uuid4

from fastapi.testclient import TestClient

from backend.main import create_app


def command_key():
    return {"Idempotency-Key": str(uuid4())}


def test_catalog_archive_restore_and_project_scoped_discussions(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    db = tmp_path / "workspaces.sqlite3"
    with TestClient(create_app(db)) as client:
        first = client.post("/api/v1/projects", json={"name": "会议室", "description": "给前台安排预约"}, headers=command_key())
        second = client.post("/api/v1/projects", json={"name": "其他项目"}, headers=command_key())
        assert first.status_code == second.status_code == 201
        assert first.json()["stage"] == "discussion"
        paths = ["/api/v1/projects/" + result.json()["id"] for result in (first, second)]
        for path in paths:
            assert client.post(path + "/discussions", json={"idea": "项目需求"}, headers=command_key()).status_code == 201
        scoped = client.get("/api/v1/discussions", params={"project_id": first.json()["id"]}).json()
        assert [item["project_id"] for item in scoped["items"]] == [first.json()["id"]]
        assert [row["id"] for row in client.get("/api/v1/projects?search=前台").json()] == [first.json()["id"]]
        renamed = client.patch(paths[0], json={"name": "会议空间", "archived": True})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "会议空间" and renamed.json()["archived_at"]
        assert renamed.json()["updated_at"] >= first.json()["updated_at"]
        assert [row["id"] for row in client.get("/api/v1/projects").json()] == [second.json()["id"]]
        assert client.post(paths[0] + "/discussions", json={"idea": "归档后新建"}, headers=command_key()).status_code == 409
    with TestClient(create_app(db)) as client:
        assert [row["name"] for row in client.get("/api/v1/projects?archived=true").json()] == ["会议空间"]
        assert client.patch(paths[0], json={"archived": False}).json()["archived_at"] is None
        restored = client.get("/api/v1/discussions", params={"project_id": first.json()["id"]}).json()
        assert restored == scoped
        assert client.post(paths[0] + "/discussions", json={"idea": "恢复后继续"}, headers=command_key()).status_code == 201
