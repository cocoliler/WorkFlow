import asyncio
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from backend.discussions.observation_store import append_exchange, provider_context
from backend.discussions.routes import build_service, install
from backend.roles.provider import DeepSeekProvider, ProviderError
from backend.roles.telemetry import PriceBook
from test_delivery_targets import delivery_room, open_room
from test_engineering_handoff import act, check, endpoint, room, sign
from test_spec_patch import app_plan, apply, generate, key


def feed(client, path, *, size=20, start=None, workflow_run_id=None, route="events"):
    url = f"{path}/observability/{route}"
    parameters = {"limit": size, **({"cursor": start} if start else {}),
                  **({"workflow_run_id": workflow_run_id} if workflow_run_id else {})}
    items = []
    while True:
        reply = client.get(url, params=parameters)
        assert reply.status_code == 200, reply.text
        page = reply.json()
        items.extend(page["items"])
        parameters["cursor"] = page["next_cursor"]
        if not page["has_more"]:
            return items, page["next_cursor"]


def bind(client, path, run, project, *, relation="execution", artifact_id=None, action="link"):
    return client.post(path + "/observability/links", json={"workflow_run_id": run, "global_project_id": project,
                       "relation": relation, "artifact_id": artifact_id, "action": action})


def test_incremental_feed_lifecycle_and_remediation(delivery_room, monkeypatch):
    client, service = delivery_room
    path, state = room(client, monkeypatch)
    head, cursor = feed(client, path, size=2)
    schema = Path("tech/artifacts/schema/design-room-observation.schema.json")
    Draft202012Validator(json.loads(schema.read_text(encoding="utf-8"))).validate(
        client.get(path + "/observability/events", params={"limit": 200}).json())
    assert len(head) == len({event["id"] for event in head})
    assert [event["sequence"] for event in head] == sorted(event["sequence"] for event in head)
    types = {event["type"] for event in head}
    assert {"discussion.created", "spec.outline_published", "agent.task_dispatched",
            "spec.candidate_frozen", "spec.review_completed", "agent.attempt_result"} <= types
    assert not any(event["type"].startswith("model.call") for event in head)
    assert feed(client, path, start=cursor) == ([], cursor)
    assert feed(client, path, size=200)[0] == head
    assert client.get(path + "/observability/trace", params={"cursor": cursor}).status_code == 422
    assert client.get(path + "/observability/events", params={"limit": 201}).status_code == 422
    assert client.get(path + "/observability").json()["status"] == state["status"]
    assert client.get(path + "/observability/metrics").json()["model"]["known_token_subtotals"]["prompt_tokens"] is None
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    signed = client.get(path).json()
    assert act(client, endpoint(path, signed), signed, report).status_code == 200
    change = app_plan(client, path, signed, "将产品名称改为记账新版")
    patch = generate(client, change, signed)
    assert apply(client, change, signed, patch).status_code == 200
    tail, _ = feed(client, path, size=3, start=cursor)
    assert not set(event["id"] for event in head).intersection(event["id"] for event in tail)
    types = {event["type"] for event in tail}
    assert {"spec.gaps_checked", "spec.signed", "handoff.bundle_frozen", "spec.change_proposed", "spec.impact_assessed",
            "spec.impact_resolved", "spec.patch_previewed", "spec.patch_applied", "spec.review_completed"} <= types
    first_id = signed["active_draft"]["draft_id"]
    artifact = client.get(path + "/observability/artifacts", params={"draft_id": first_id}).json()
    assert artifact["artifact_id"] == first_id and artifact["signed_at"]
    assert artifact["requirements"][0]["source_seqs"] and artifact["evidence"]
    assert artifact["content_hash"] == client.get(path + "/export", params={"draft_id": first_id}).headers["X-Content-Hash"]
    restarted = FastAPI()
    install(restarted, build_service(service.repo.db_path), with_agents=False, with_export=True)
    with TestClient(restarted) as after:
        assert feed(after, path, start=cursor)[0] == tail


def test_run_windows_are_exclusive_and_references_do_not_attribute_source_calls(delivery_room, monkeypatch):
    client, service = delivery_room
    path, _ = open_room(client, "名称：小工具。目标：保存一笔记录。")
    global_project, run, second = (str(uuid4()) for _ in range(3))
    first = bind(client, path, run, global_project)
    assert first.status_code == 200, first.text
    assert first.json() == bind(client, path, run, global_project).json()
    assert bind(client, path, second, global_project).status_code == 409
    sid = path.rsplit("/", 1)[-1]
    call_id = str(uuid4())
    append_exchange(service.repo, sid, call_id, "started", "2025-01-01T00:00:00+00:00", {
        "call_id": call_id,
        "execution_mode": "real",
    })
    assert [event["type"] for event in feed(client, path, workflow_run_id=run)[0]] == ["model.call_started"]
    assert bind(client, path, run, global_project, action="close").status_code == 200
    assert bind(client, path, second, global_project).status_code == 200
    append_exchange(service.repo, sid, call_id, "result", "2025-01-01T00:00:02+00:00", {
        "call_id": call_id, "execution_mode": "real", "status": "succeeded",
    })
    assert feed(client, path, workflow_run_id=second)[0] == []
    assert any(event["type"] == "model.call_result" for event in feed(client, path)[0])

    path, state = room(client, monkeypatch)
    assert sign(client, path, state)["decision"]["ok"]
    artifact_id = state["active_draft"]["draft_id"]
    for linked in (run, second):
        reply = bind(client, path, linked, global_project, relation="artifact_reference", artifact_id=artifact_id)
        assert reply.status_code == 200, reply.text
        assert reply.json()["start_after"] is None
        assert client.get(path + "/observability/events", params={"workflow_run_id": linked}).status_code == 404
    assert len(client.get(path + "/observability/artifacts", params={"draft_id": artifact_id}).json()["links"]) == 2


def test_physical_calls_privacy_and_parallel_clock(delivery_room):
    client, service = delivery_room
    path, state = open_room(client, "名称：Secret design body。目标：保存一笔记录。")
    sid = state["id"]
    secret = "sk-NeverExportThisCredential"
    responses = iter([
        httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "private agent output"}}],
                                  "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15,
                                            "prompt_cache_hit_tokens": 7, "prompt_cache_miss_tokens": 5}}),
        httpx.Response(402, json={"error": {"message": secret}}),
    ])
    provider = DeepSeekProvider(api_key=secret, model="deepseek-chat",
                                transport=httpx.MockTransport(lambda _: next(responses)))
    price = PriceBook({"version": "test-1", "models": {"deepseek-chat": {"cache_hit": 1, "cache_miss": 2, "output": 3}}})

    async def run():
        with provider_context(service.repo, sid, logical_task_id="task-1", attempt_no=1, price_book=price):
            await provider.complete(None, [{"role": "system", "content": "Complete secret prompt"}])
        with provider_context(service.repo, sid, logical_task_id="task-1", attempt_no=2):
            with pytest.raises(ProviderError):
                await provider.complete(None, [{"role": "system", "content": "Complete secret prompt"}])

    asyncio.run(run())
    for index, (started, finished) in enumerate((("00", "04"), ("01", "05")), 1):
        call = str(uuid4())
        fields = {"call_id": call, "execution_mode": "real", "logical_task_id": f"parallel-{index}",
                  "attempt_no": 1, "error_code": secret, "diagnostic": secret, "prompt": secret}
        for phase, second in (("started", started), ("result", finished)):
            append_exchange(service.repo, sid, call, phase, f"2025-01-01T00:00:{second}+00:00",
                            {**fields, **({"status": "succeeded", "elapsed_seconds": 4} if phase == "result" else {})})
    interrupted = str(uuid4())
    append_exchange(service.repo, sid, interrupted, "started", "2025-01-01T00:00:01+00:00", {
        "call_id": interrupted, "execution_mode": "real",
    })
    items, _ = feed(client, path, route="trace")
    calls = [event for event in items if event["type"].startswith("model.call")]
    assert len({event["data"]["call_id"] for event in calls}) == 5
    payload = json.dumps(items) + json.dumps(feed(client, path)[0])
    assert all(value not in payload for value in (secret, "private agent output", "Complete secret prompt", "Secret design body"))
    model = client.get(path + "/observability/metrics").json()["model"]
    assert model["observed_real_calls"] == 5 and model["unknown"] == 1 and model["failed"] == 1
    assert model["known_token_subtotals"]["prompt_tokens"] == 12 and model["token_observed_calls"]["prompt_tokens"] == 1
    assert model["priced_calls"] == 1 and model["price_versions"] == ["test-1"]
    assert model["cumulative_seconds"] > model["active_wall_seconds"]
    starts = [event for event in calls if event["data"].get("logical_task_id") == "task-1" and event["type"] == "model.call_started"]
    assert len({event["parent_span_id"] for event in starts}) == 2


def test_old_database_backfills_only_known_facts(tmp_path, monkeypatch):
    db = tmp_path / "migration.sqlite"
    monkeypatch.setenv("DISCUSSION_OBSERVABILITY", "off")
    before = FastAPI()
    service = build_service(db)
    install(before, service, with_agents=False, with_export=True)
    with TestClient(before) as client:
        path, state = open_room(client, "旧会话")
        assert feed(client, path)[0] == []
    monkeypatch.setenv("DISCUSSION_OBSERVABILITY", "on")
    for _ in range(2):
        after = FastAPI()
        service = build_service(db)
        install(after, service, with_agents=False, with_export=True)
        with TestClient(after) as client:
            assert client.get(path).json()["id"] == state["id"]
            results, _ = feed(client, path)
            assert {event["type"] for event in results} == {
                "discussion.created", "user.input_recorded", "discussion.milestone_recorded",
            }
            assert all(event["origin"] == "historical" for event in results)
            assert len(results) == 3


@pytest.mark.skipif(not os.getenv("A3_TEST_SE_LIB_URL"), reason="requires running SE-lib")
def test_actual_se_lib_handoff_is_referenced_by_two_runs(delivery_room, monkeypatch):
    client, _ = delivery_room
    base = os.environ["A3_TEST_SE_LIB_URL"]
    monkeypatch.setenv("SE_LIB_BASE_URL", base)
    path, state = room(client, monkeypatch)
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    request = Request(base + "/api/v1/projects", data=json.dumps({"name": f"A3 trace test {uuid4()}"}).encode(),
                      headers={**key(), "Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        project = json.load(response)["id"]
    response = act(client, endpoint(path, state), state, report, "submit", project_id=project, expected_revision=0)
    assert response.status_code == 200, response.text
    receipt = response.json()["submission"]
    assert receipt["status"] == "SUCCEEDED", receipt
    draft_id = state["active_draft"]["draft_id"]
    global_id = str(uuid4())
    for _ in range(2):
        assert bind(client, path, str(uuid4()), global_id, relation="artifact_reference", artifact_id=draft_id).status_code == 200
    detail = client.get(path + "/observability/artifacts", params={"draft_id": draft_id}).json()
    assert len(detail["links"]) == 2 and detail["downstream"][0]["spec_revision_id"] == receipt["spec_revision_id"]
    assert detail["content_hash"] == receipt["spec_hash"]
    if output := os.getenv("A3_TEST_ARTIFACT_DIR"):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        for name, value in (("artifact", detail), ("events", client.get(path + "/observability/events").json()),
                            ("trace", client.get(path + "/observability/trace").json()),
                            ("metrics", client.get(path + "/observability/metrics").json())):
            (folder / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
