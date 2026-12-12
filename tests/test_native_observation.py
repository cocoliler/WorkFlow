"""工程运行观测直接消费持久化 Run 事件。"""
from hashlib import sha256
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.platform.storage import SQLiteStore

from test_execution_control import events, graph, launch, project, wait_status
from test_native_execution import wait_run


def test_native_observation_and_replay_share_event_ids_without_legacy_service(project):
    app, frozen = project
    with TestClient(app()) as client:
        base, plan = frozen(client)
        execution = launch(client, base, plan, graph())
        waiting = wait_status(client, execution, "WAITING_USER")
        run_id = waiting["id"]
        observed = base + "/runs/" + run_id
        first = client.get(execution).json()
        approval = first["approvals"][0]
        response = client.post(execution + "/approvals/" + approval["id"], json={
            "decision": "approve", "subject_hash": approval["subject_hash"],
        })
        assert response.status_code == 200
        done = wait_run(client, execution)
        assert done["status"] == "SUCCEEDED"
        listing = client.get(base + "/runs").json()
        [row] = [row for row in listing["items"] if row["run_id"] == run_id]
        assert row["observed"] is True and row["native"] is True
        snapshot = client.get(observed).json()
        assert snapshot["run"]["snapshot_seq"] == done["snapshot_seq"]
        assert snapshot["run"]["status"] == done["status"]
        by_two = client.get(observed + "/events", params={"limit": 2}).json()
        rest = client.get(observed + "/events", params={"after_seq": by_two["next_cursor"]}).json()
        actual = by_two["items"] + rest["items"]
        assert [row["event_id"] for row in actual] == [row["event_id"] for row in events(client, execution)]
        assert client.get(observed + "/events", params={"after_seq": done["snapshot_seq"] + 1}).status_code == 422

        history = client.get(observed, params={"at_seq": waiting["snapshot_seq"]}).json()
        assert history["run"]["status"] == "WAITING_USER"
        assert history["approvals"][0]["status"] == "PENDING"
        assert not history["run"].get("ended_at")
        assert client.get(observed, params={"at_seq": done["snapshot_seq"] + 1}).status_code == 422
        report = client.get(observed + "/report").json()
        assert report["event_range"]["last_seq"] == done["snapshot_seq"]
        assert report["actual"]["human_interventions"] == 1
        assert report["metrics"]["token_input"] is None
        raw_evidence = client.get(observed + "/evidence").json()["evidence"]
        assert raw_evidence["summary"]["artifacts"]["validated"] == 1
        assert raw_evidence["summary"]["replay_matches_snapshot"] is True
        historic_evidence = client.get(observed + "/evidence", params={"at_seq": waiting["snapshot_seq"]})
        assert historic_evidence.json()["evidence"]["summary"]["replay_matches_snapshot"] is None
        assert client.get(execution).json() == done


def test_artifact_download_checks_scope_time_and_content_hash(project, tmp_path):
    app, frozen = project
    with TestClient(app()) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph(human=False))
        state = wait_run(client, path)
        [artifact] = state["artifacts"]
        url = path + "/artifacts/" + artifact["id"]
        early = client.get(url, params={"at_seq": 1})
        assert early.status_code == 404
        response = client.get(url, params={"download": "true"})
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert sha256(response.content).hexdigest() == artifact["sha256"]
        other = "/api/v1/projects/" + str(uuid4()) + "/execution-runs/" + state["id"] + "/artifacts/" + artifact["id"]
        assert client.get(other).status_code == 404

        from backend.execution.runtime import _io_path
        artifact_path = _io_path(tmp_path / "control.sqlite3.execution" / state["id"] / artifact["path"])
        artifact_path.write_text("tampered", encoding="utf-8")
        assert client.get(url, params={"download": True}).status_code == 409


def test_observation_exposes_evidence_disagreement_and_rejects_a_journal_gap(project, tmp_path):
    app, frozen = project
    with TestClient(app()) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, graph(human=False))
        state = wait_run(client, path)
        assert state["status"] == "SUCCEEDED"
        run_id = state["id"]
        observed = base + "/runs/" + run_id
        store = SQLiteStore(tmp_path / "control.sqlite3")
        with store._write() as conn:
            conn.execute("DELETE FROM execution_evidence WHERE run_id=?", (run_id,))
        evidence = client.get(observed + "/evidence").json()["evidence"]
        assert evidence["summary"]["replay_matches_snapshot"] is False

        with store._write() as conn:
            conn.execute("DELETE FROM run_events WHERE run_id=? AND seq=2", (run_id,))
        for endpoint in (observed, observed + "/events", path + "/events?follow=false"):
            response = client.get(endpoint)
            assert response.status_code == 500
            assert response.json()["error"]["code"] == "EXECUTION_JOURNAL_INVALID"
