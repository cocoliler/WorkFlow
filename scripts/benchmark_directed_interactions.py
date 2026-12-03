"""Measure directed interactions against a local SimulationProvider and temporary SQLite."""

import argparse
import asyncio
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, create_app
from backend.roles.simulation import SimulationProvider


IDEA = "名称：园区会议室预约。用户：行政人员。目标：避免同一时段重复预约。约束：首版只覆盖总部。"


def post(client, path, body):
    response = client.post(path, json=body, headers={"Idempotency-Key": str(uuid4())})
    response.raise_for_status()
    return response.json()


def read(client, path):
    response = client.get(path)
    response.raise_for_status()
    return response.json()


def create(client):
    session = post(client, f"/api/v1/projects/{uuid4()}/discussions", {"idea": IDEA})
    return f"/api/v1/discussions/{session['id']}"


def ask(client, path, kind, **targets):
    state = read(client, path)
    return post(client, path + "/interactions", {
        "interaction_type": kind, "content": "避免并发冲突的依据和适用边界是什么？",
        "expected_input_version": state["input_version"], "expected_state_version": state["state_version"],
        **targets,
    })


def describe(client, path, name, task, before):
    state = read(client, path)
    attempts = [row for row in read(client, path + "/draft-metrics")["attempts"]
                if row["logical_task_id"] == task["task_id"]]
    metrics = [row["prompt"] for row in attempts if row["prompt"]]

    def interval(start, finish):
        if start and finish:
            return round((datetime.fromisoformat(finish) - datetime.fromisoformat(start)).total_seconds() * 1000, 1)
        return None

    queued = task.get("queued_at")
    start = attempts[0]["started_at"] if attempts else None
    finish = attempts[-1]["finished_at"] if attempts else None
    return {
        "scenario": name, "provider": "simulation", "calls": len(metrics),
        "estimated_prompt_tokens": sum(row["estimated_prompt_tokens"] for row in metrics),
        "input_tokens": None, "output_tokens": None, "cache_hit_rate": None, "api_cost_usd": None,
        "queue_ms": interval(queued, start), "end_to_end_ms": interval(queued, finish),
        "execution_ms": interval(start, finish),
        "input_version_changed": state["input_version"] != before["input_version"],
        "working_draft_changed": state["initial_draft"] != before["initial_draft"],
        "status": state["status"],
    }


def queued_case(client):
    entered = threading.Event()
    release = threading.Event()
    sessions = set()
    original = SimulationProvider.complete

    async def hold(provider, request, messages):
        if request.kind == "statement" and not request.focus:
            sessions.add(request.session_id)
            entered.set()
            if not await asyncio.to_thread(release.wait, 10):
                raise RuntimeError("main simulation batch did not resume")
        return await original(provider, request, messages)

    with patch.object(SimulationProvider, "complete", hold), ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(create, client)
        try:
            if not entered.wait(10):
                raise RuntimeError("main simulation batch did not start")
            session, = sessions
            path = f"/api/v1/discussions/{session}"
            before = read(client, path)
            response = ask(client, path, "focused_analysis", target_role="architect")
            if response["session"]["directed_tasks"][0]["execution_status"] != "QUEUED":
                raise RuntimeError("expected to enqueue during the active batch")
        finally:
            release.set()
        running.result(timeout=20)
    task, = read(client, path)["directed_tasks"]
    return describe(client, path, "active_batch", task, before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ.update(DISCUSSION_AGENT_MODE="simulation", DISCUSSION_INITIAL_DRAFT_MODE="draft_first",
                      DISCUSSION_INITIAL_CONSTRAINTS="[]", DISCUSSION_SIMULATE_DIVERGENCE="",
                      DISCUSSION_ROUTING_MODE="shadow")
    with TemporaryDirectory() as directory, TestClient(create_app(
        build_service(Path(directory) / "directed.sqlite3"), with_agents=True,
    )) as client:
        path = create(client)
        thread = read(client, path + "/messages")["items"]
        reference = next(row["seq"] for row in thread if row["kind"] == "statement" and row["role"] != "architect")
        review = next(row["seq"] for row in thread if row["kind"] == "review")
        cases = [
            ("legacy_analysis", "directed_analysis", {"target_role": "architect", "target_message_seq": reference}),
            ("ask_evidence", "ask_agent", {"target_role": "architect", "target_message_seq": reference}),
            ("deep_analysis", "focused_analysis", {"target_role": "architect"}),
            ("second_opinion", "request_second_opinion", {"target_role": "architect", "target_message_seq": reference}),
            ("review_finding", "team_delegation", {"target_message_seq": review}),
            ("option_comparison", "compare_options", {"target_role": "architect", "options": ["悲观锁", "唯一约束"]}),
        ]
        rows = []
        for name, kind, targets in cases:
            before = read(client, path)
            reply = ask(client, path, kind, **targets)
            task = (reply["tasks"][0] if kind == "directed_analysis" else read(client, path)["directed_tasks"][-1])
            rows.append(describe(client, path, name, task, before))
        before = read(client, path)
        task = before["directed_tasks"][-1]
        post(client, path + "/actions", {"type": "submit_directed_to_host", "expected_state_version": before["state_version"],
             "payload": {"interaction_id": task["interaction_id"], "expected_input_version": before["input_version"]}})
        after = read(client, path)
        rows.append({"scenario": "submit_to_host", "provider": "simulation", "calls": 0,
                     "input_version_changed": after["input_version"] != before["input_version"],
                     "working_draft_changed": after["initial_draft"] != before["initial_draft"],
                     "status": after["status"]})
        rows.append(queued_case(client))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    for row in rows:
        print(row["scenario"], row["calls"], row.get("estimated_prompt_tokens"), row.get("queue_ms"), row.get("end_to_end_ms"))


if __name__ == "__main__":
    main()
