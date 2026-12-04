import json
import os
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider
from backend.discussions.spec_gaps import engineering_acceptance
from spec_handoff.export import content_hash
from spec_handoff.handoff import HttpResponse
from spec_handoff.schema import check_content
from test_delivery_targets import delivery_room, open_room, start_discussion
from test_spec_patch import app_plan, apply, generate, key, sign


IDEA = ("名称：离线记账。用户：个人用户。目标：保存有效金额并显示当前余额。"
        "目标平台：Windows；交付形式：EXE；运行环境：离线。")
SCHEMA = Path(__file__).resolve().parents[1] / "tech/artifacts/schema/engineering-handoff.schema.json"


def test_engineering_criteria_require_an_observable_result():
    assert not engineering_acceptance("验证 FR-01")
    assert not engineering_acceptance("完成目标：输入后显示金额")
    assert engineering_acceptance("提交两个冲突预约时，系统拒绝第二个预约。")


def check(client, path, state):
    result = client.post(path + "/spec-gaps", headers=key(), json={
        "kind": "candidate", "depth": "handoff_ready", "expected_state_version": state["state_version"],
    })
    assert result.status_code == 200, result.text
    return result.json()


def endpoint(path, state):
    return f"{path}/drafts/{state['active_draft']['draft_id']}/engineering-handoff"


def act(client, url, state, report, action="prepare", **kwargs):
    return client.post(url, headers=key(), json={
        "action": action, "report_id": report["report_id"], "expected_state_version": state["state_version"], **kwargs,
    })


def room(client, monkeypatch, *, acceptance=True, idea=IDEA, advisory_review=False, project_id=None,
         criteria="输入有效金额 20 元并保存后，界面显示包含该笔金额的余额。"):
    raw = SimulationProvider.complete

    async def complete(self, request, messages):
        result = await raw(self, request, messages)
        if request.kind == "draft" and acceptance:
            data = json.loads(result.content)
            for item in data["content"]["requirements"]:
                item["acceptance_criteria"] = [criteria]
            return Completion(json.dumps(data, ensure_ascii=False), result.usage)
        if request.kind == "review":
            data = json.loads(result.content)
            data.update(verdict="PASS", findings=[], questions=[])
            if advisory_review:
                data.update(verdict="REVISE", findings=[{
                    "issue_id": "ENGINEERING-ADVISORY", "target_item": next(iter(request.draft.source_map)),
                    "severity": "advisory", "owner_role": "product", "status": "open", "description": "文案可更清楚",
                    "closure_condition": "核对文案后保留原流程", "source_seqs": [1],
                }])
            return Completion(json.dumps(data, ensure_ascii=False), result.usage)
        return result

    monkeypatch.setattr(SimulationProvider, "complete", complete)
    path, state = open_room(client, idea, project_id)
    state = start_discussion(client, path, state)
    assert state["status"] == "awaiting_confirmation", state
    return path, state


def test_engineering_gate_is_separate_and_can_remediate_signed_spec(delivery_room, monkeypatch):
    client, service = delivery_room
    path, state = room(client, monkeypatch, acceptance=False)
    report = check(client, path, state)
    url = endpoint(path, state)
    view = client.get(url).json()
    assert view["planning_preview"] and view["review_accepted"] and not view["signed"]
    assert view["blockers"][0]["rule_id"] == "engineering.acceptance"
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    signed = client.get(path + "/export").content
    assert act(client, url, state, report).status_code == 409
    assert client.get(path + "/export").content == signed
    gap = next(gap for gap in report["gaps"] if gap["rule_id"] == "engineering.acceptance")
    suggestion = next(item for item in report["suggestions"] if gap["gap_id"] in item["related_gap_ids"])
    body = {"suggestion_ids": [suggestion["suggestion_id"]], "expected_state_version": state["state_version"]}
    answered = client.post(path + f"/spec-gaps/{report['report_id']}/actions", headers=key(), json={
        **body, "action": "answer", "answer": "输入 20 元并保存后，显示包含该笔金额的余额。",
    })
    assert answered.status_code == 200, answered.text
    selected = client.post(path + f"/spec-gaps/{answered.json()['report_id']}/actions", headers=key(),
                           json={**body, "action": "select"})
    assert selected.status_code == 201, selected.text
    change = f"{path}/changes/{selected.json()['change_id']}"
    impact = client.post(change + "/impact", headers=key(), json={"expected_state_version": state["state_version"]})
    assert impact.status_code == 200, impact.text
    confirmed = client.post(change + f"/impact/{impact.json()['report_id']}/actions", headers=key(),
                            json={"action": "confirm", "expected_state_version": state["state_version"]})
    assert confirmed.status_code == 200, confirmed.text
    patch = generate(client, change, state)
    assert patch["preview"]["can_merge"], patch["preview"]
    assert apply(client, change, state, patch).status_code == 200
    updated = client.get(path).json()
    assert client.get(endpoint(path, updated)).json()["report_id"] is None
    renewed = check(client, path, updated)
    assert renewed["reused"] > 0 and renewed["evaluated"] > 0 and renewed["model_calls"] == 0
    assert not client.get(endpoint(path, updated)).json()["blockers"]
    old_id = state["active_draft"]["draft_id"]
    assert client.get(path + "/export", params={"draft_id": old_id}).content == signed


@pytest.mark.parametrize(("idea", "blocked"), [
    (IDEA, set()),
    (IDEA.replace("交付形式：EXE", "交付形式：APK"), {"engineering.compatibility"}),
    ("名称：计算器。用户：个人用户。目标：输入数字后显示和。", {"engineering.platform", "engineering.artifact"}),
])
def test_applicability_and_historical_bundle(delivery_room, monkeypatch, idea, blocked):
    client, _ = delivery_room
    path, state = room(client, monkeypatch, idea=idea)
    report = check(client, path, state)
    assert report["model_calls"] == 0
    url = endpoint(path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    view = client.get(url).json()
    assert {gap["rule_id"] for gap in view["blockers"]} == blocked
    if blocked:
        assert act(client, url, state, report).status_code == 409
        return
    assert view["advisories"] and view["handoff_ready"]
    first = act(client, url, state, report)
    assert first.status_code == 200, first.text
    old = client.get(url + "/bundle")
    bundle = old.json()
    Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).validate(bundle)
    assert not check_content(bundle["spec_content"])
    assert content_hash(bundle["engineering_context"]) == bundle["manifest"]["engineering_context_hash"]
    assert content_hash(client.get(path + "/export").json()) == bundle["manifest"]["content_hash"]
    assert client.get(url + "/bundle").content == old.content
    change = app_plan(client, path, state, "将产品名称改为记账新版")
    patch = generate(client, change, state)
    assert apply(client, change, state, patch).status_code == 200
    updated = client.get(path).json()
    assert check(client, path, updated)["report_id"] != report["report_id"]
    assert client.get(url + "/bundle").content == old.content


def test_downstream_failure_replay_and_version_conflict(delivery_room, monkeypatch):
    client, service = delivery_room
    monkeypatch.setenv("SE_LIB_BASE_URL", "http://example.test")
    monkeypatch.setattr("spec_handoff.handoff.time.sleep", lambda _: None)
    path, state = room(client, monkeypatch)
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    url = endpoint(path, state)
    project = str(uuid4())
    revision_id = str(uuid4())
    requests = []
    mode = {"value": "timeout"}

    def send(request):
        requests.append(request)
        body = json.loads(request.body)
        if mode["value"] == "timeout":
            raise TimeoutError
        if mode["value"] in {"REVISION_CONFLICT", "VALIDATION_FAILED"}:
            code = mode["value"]
            return HttpResponse(409 if code == "REVISION_CONFLICT" else 422, json.dumps({"error": {"code": code}}).encode())
        return HttpResponse(201, json.dumps({"id": revision_id, "revision": body["expected_revision"] + 1,
                                             "hash": content_hash(body["content"]) if mode["value"] == "success" else "invalid"}).encode())

    service.engineering_transport = send
    def submit(expected):
        return act(client, url, state, report, "submit", project_id=project, expected_revision=expected)

    assert submit(0).json()["submission"]["status"] == "PENDING"
    assert len(requests) == 3 and len({item.headers["Idempotency-Key"] for item in requests}) == 1
    assert submit(1).status_code == 409
    mode["value"] = "REVISION_CONFLICT"
    assert submit(0).json()["submission"]["status"] == "CONFLICT"
    assert len({item.headers["Idempotency-Key"] for item in requests}) == 1
    mode["value"] = "VALIDATION_FAILED"
    assert submit(1).json()["submission"]["status"] == "FAILED"
    mode["value"] = "mismatch"
    assert submit(1).json()["submission"]["status"] == "VERIFY_FAILED"
    mode["value"] = "success"
    receipt = submit(1).json()["submission"]
    assert receipt["status"] == "SUCCEEDED" and receipt["spec_revision_id"] == revision_id
    assert requests[0].headers["Idempotency-Key"] != requests[-1].headers["Idempotency-Key"]
    assert len({item.body for item in requests}) == 2
    attempts = len(requests)
    assert submit(2).json()["submission"] == receipt and len(requests) == attempts
    assert client.get(path + "/export").status_code == 200


def test_advisory_revise_preserves_signoff_and_formal_handoff(delivery_room, monkeypatch):
    client, _ = delivery_room
    path, state = room(client, monkeypatch, advisory_review=True)
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    url = endpoint(path, state)
    view = client.get(url).json()
    assert view["review_verdict"] == "revise" and view["handoff_ready"]
    assert act(client, url, state, report).status_code == 200


@pytest.mark.skipif(not os.getenv("A2_TEST_SE_LIB_URL"), reason="explicit integration against running SE-lib")
def test_real_se_lib_round_trip(delivery_room, monkeypatch):
    client, _ = delivery_room
    base = os.environ["A2_TEST_SE_LIB_URL"]
    monkeypatch.setenv("SE_LIB_BASE_URL", base)

    def remote(path, body=None):
        return json.load(urlopen(Request(base + "/api/v1" + path, data=json.dumps(body).encode() if body else None,
                                       headers={"Content-Type": "application/json", **key()}), timeout=10))

    project = remote("/projects", {"name": "A2 integration " + str(uuid4())})["id"]
    path, state = room(client, monkeypatch)
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    assert state["project_id"] != project
    url = endpoint(path, state)
    first = act(client, url, state, report, "submit", project_id=project, expected_revision=0).json()["submission"]
    assert first["status"] == "SUCCEEDED", first
    assert act(client, url, state, report, "submit", project_id=project, expected_revision=0).json()["submission"] == first
    downstream = remote("/spec-revisions/" + first["spec_revision_id"])
    assert downstream["content"] == client.get(path + "/export").json()
    assert downstream["hash"] == first["spec_hash"] == first["content_hash"]
    assert len(remote(f"/projects/{project}/spec-revisions")["items"]) == 1
    if output := os.getenv("A2_TEST_ARTIFACT_DIR"):
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        (output / "engineering-handoff.json").write_bytes(client.get(url + "/bundle").content)
        (output / "design-spec.json").write_bytes(client.get(path + "/export").content)
        (output / "se-lib-receipt.json").write_text(json.dumps(first, indent=2), encoding="utf-8")
