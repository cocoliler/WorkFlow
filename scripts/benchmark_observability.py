"""Compare fresh SQLite databases with observation capture enabled and disabled."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, install


def write(client, url, payload):
    started = perf_counter()
    response = client.post(url, json=payload, headers={"Idempotency-Key": str(uuid4())})
    response.raise_for_status()
    return response.json(), round((perf_counter() - started) * 1000, 3)


def run(mode, location):
    os.environ["DISCUSSION_OBSERVABILITY"] = mode
    db = location / "discussion.sqlite"
    service = build_service(db)
    app = FastAPI()
    install(app, service, with_agents=True, with_export=True)
    with TestClient(app) as client:
        created, create = write(client, f"/api/v1/projects/{uuid4()}/discussions", {
            "idea": "名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。",
        })
        sid = created["id"]
        root = f"/api/v1/discussions/{sid}"
        before = client.get(root).json()
        _, drive = write(client, root + "/actions", {"type": "run_agents", "expected_state_version": before["state_version"]})
        state = client.get(root).json()
        signed = None
        if state["status"] == "awaiting_confirmation":
            signed, _ = write(client, root + "/confirm", {"draft_id": state["active_draft"]["draft_id"],
                                                         "input_version": state["input_version"],
                                                         "expected_state_version": state["state_version"]})
        start = perf_counter()
        response = client.get(root + "/observability/events", params={"limit": 100})
        response.raise_for_status()
        replay = round((perf_counter() - start) * 1000, 3)
        metrics = service.draft_metrics(sid)
        with service.repo.connect() as conn:
            events = conn.execute("SELECT count(*) FROM observation_events").fetchone()[0]
            write_times = []
            for _ in range(40):
                conn.execute("BEGIN IMMEDIATE")
                started = perf_counter()
                conn.execute("INSERT INTO discussion_events(session_id,action,payload,decision_code,created_at)"
                             " VALUES (?,'benchmark','{}','ok','2026-01-01T00:00:00Z')", (sid,))
                write_times.append((perf_counter() - started) * 1000)
                conn.rollback()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {"mode": mode, "initial_api_ms": create, "discussion_api_ms": drive,
                "feed_api_ms": replay, "audit_insert_ms": round(median(write_times), 4),
                "sqlite_bytes": db.stat().st_size, "events": events,
                "attempts": len(metrics["attempts"]), "candidate_status": state["status"],
                "signed": bool(signed and signed["decision"]["ok"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    os.environ.update(DISCUSSION_AGENT_MODE="simulation", DISCUSSION_INITIAL_DRAFT_MODE="draft_first",
                      DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT="0", DISCUSSION_INITIAL_CONSTRAINTS="[]")
    rows = []
    for iteration in range(args.repeat):
        for mode in (("off", "on") if iteration % 2 == 0 else ("on", "off")):
            with TemporaryDirectory() as directory:
                rows.append(run(mode, Path(directory)))
    fields = ("initial_api_ms", "discussion_api_ms", "audit_insert_ms", "feed_api_ms", "sqlite_bytes", "events", "attempts")
    summary = {mode: {name: median(row[name] for row in rows if row["mode"] == mode) for name in fields}
               for mode in ("off", "on")}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"mode": "simulation", "median": summary, "samples": rows}, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
