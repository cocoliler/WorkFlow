"""Versioned downstream feedback through the in-process engineering boundary and browser routes."""

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import Response
from pydantic import ValidationError
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from backend.discussions import execution_feedback
from backend.discussions.errors import ApiError
from backend.discussions.routes import build_service, create_app
from backend.roles.simulation import SimulationProvider
from spec_handoff.export import content_hash
from spec_handoff.handoff import Attempt, SubmissionStatus
from test_delivery_targets import delivery_room
from test_design_observability import bind, feed
from test_engineering_handoff import SCHEMA, act, check, endpoint, room
from test_spec_patch import apply, key, manual_preview, operation, sign


def uid():
    return str(uuid4())


def publish(client, path, state, report, project, expected):
    response = act(client, endpoint(path, state), state, report, "submit", project_id=project, expected_revision=expected)
    assert response.status_code == 200, response.text
    return response.json()["submission"]


def sign_and_publish(client, path, state, project, expected):
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    receipt = publish(client, path, state, report, project, expected)
    assert receipt["status"] == "SUCCEEDED", receipt
    return state, receipt


def intake(service, data):
    try:
        status, result = execution_feedback.receive(service, execution_feedback.ExecutionFeedback.model_validate(data))
        return Response(status, json=result)
    except (ApiError, ValidationError) as exc:
        return Response(exc.status if isinstance(exc, ApiError) else 422, json={"detail": str(exc)})


def verify(service, state, item, data):
    try:
        body = execution_feedback.FeedbackVerification.model_validate(data)
        return Response(200, json=execution_feedback.verify(service, state["id"], item["feedback_id"], body))
    except (ApiError, ValidationError) as exc:
        return Response(exc.status if isinstance(exc, ApiError) else 422, json={"detail": str(exc)})


def feedback(client, path, state, receipt, *, evidence=b"offline-storage fixture failure", **updates):
    run = uid()
    draft = state["active_draft"]
    link = bind(client, path, run, receipt["project_id"], relation="artifact_reference", artifact_id=draft["draft_id"])
    assert link.status_code == 200, link.text
    revision = uid()
    result = {
        "schema_version": "design-room.execution-feedback/v1", "feedback_id": uid(), "discussion_id": state["id"],
        "source": "testing", "project_id": receipt["project_id"], "workflow_run_id": run,
        "plan_revision_id": revision, "task_id": "offline-storage", "attempt_id": "test-attempt-1", "draft_id": draft["draft_id"],
        "source_spec_revision_id": receipt["spec_revision_id"], "source_spec_content_hash": receipt["spec_hash"],
        "issue_key": "offline-storage", "category": "technology_infeasible", "severity": "major",
        "affected_requirement_ids": [draft["content"]["requirements"][0]["id"]],
        "summary": "离线环境中的保存操作失败，现有实现需要网络服务。",
        "suggested_action": "检查是否能改用本地存储。",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "evidence_refs": [{"kind": "test_result", "ref_id": "offline-storage/result", "sha256": hashlib.sha256(evidence).hexdigest()}],
    }
    return {**result, **updates}


class FixtureEngineeringModule:
    destination_id = "a4-local-test"

    def __init__(self):
        self.unavailable = False
        self.plans = {}
        self.attempts = {}
        self.specs = {}

    def submit_spec(self, submission):
        if self.unavailable:
            raise TimeoutError
        if previous := self.specs.get(submission.idempotency_key):
            return previous
        submission.spec_revision_id = uid()
        submission.spec_revision = submission.expected_revision + 1
        submission.spec_hash = content_hash(submission.handoff.content)
        submission.status = SubmissionStatus.SUCCEEDED
        submission.attempts.append(Attempt(1, None, "ok"))
        self.specs[submission.idempotency_key] = submission
        return submission

    def read_plan(self, revision_id):
        if self.unavailable:
            raise TimeoutError
        return self.plans.get(str(revision_id))

    read_planning_run = read_plan

    def read_attempt(self, run_id, task_id, attempt_id):
        return self.attempts.get((str(run_id), task_id, attempt_id))


@pytest.fixture
def publisher(delivery_room):
    client, service = delivery_room
    module = FixtureEngineeringModule()
    service.engineering = module
    return client, service, module


def decide(client, url, state, item, action, description=None):
    return client.post(f"{url}/{item['feedback_id']}/decision", json={
        "action": action, "expected_revision": item["revision"], "expected_state_version": state["state_version"],
        **({"analysis_request": description} if description else {}),
    })


def known_plan(service, request, *, status="failed"):
    service.engineering.plans[request["plan_revision_id"]] = {
        "id": request["plan_revision_id"], "spec_revision_id": request["source_spec_revision_id"],
        "tasks": [{"task_id": request["task_id"]}],
    }
    service.engineering.attempts[(request["workflow_run_id"], request["task_id"], request["attempt_id"])] = {
        "plan_revision_id": request["plan_revision_id"], "status": status, "evidence_refs": request["evidence_refs"],
    }


def test_feedback_can_reference_a_blocked_planning_run(publisher, monkeypatch):
    client, service, _ = publisher
    path, state = room(client, monkeypatch)
    state, receipt = sign_and_publish(client, path, state, state["project_id"], 0)
    planning_run = uid()
    payload = feedback(client, path, state, receipt, source="planning", category="requirement_ambiguity",
                       planning_run_id=planning_run, plan_revision_id=None, task_id=None, attempt_id=None)
    payload["evidence_refs"][0]["kind"] = "planning_diagnostic"
    service.engineering.plans[planning_run] = {"id": planning_run, "spec_revision_id": receipt["spec_revision_id"],
                                       "status": "NEEDS_INPUT", "proposal": None, "evidence_refs": payload["evidence_refs"]}
    response = intake(service, payload)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending" and response.json()["task_id"] is None


def test_feedback_routing_validation_and_idempotency(publisher, monkeypatch):
    client, service, fault = publisher
    path, state = room(client, monkeypatch)
    state, receipt = sign_and_publish(client, path, state, state["project_id"], 0)
    url = path + "/execution-feedback"
    request = feedback(client, path, state, receipt, summary="UNTRUSTED-SUMMARY", suggested_action="UNTRUSTED-DIRECTIVE")
    known_plan(service, request)
    assert client.post(url, json=request).status_code == 405
    for changes, code in (
        ({"discussion_id": uid()}, 404), ({"project_id": uid()}, 409), ({"source_spec_content_hash": "0" * 64}, 409),
        ({"workflow_run_id": uid()}, 409), ({"source_spec_revision_id": uid()}, 409),
        ({"task_id": "foreign-task"}, 409),
        ({"affected_requirement_ids": ["missing-id"]}, 422),
        ({"evidence_refs": [{**request["evidence_refs"][0], "ref_id": "https://external.example/log"}]}, 422),
        ({"summary": "x" * 1201}, 422),
    ):
        response = intake(service, {**request, **changes})
        assert response.status_code == code, response.text
    fault.unavailable = True
    assert intake(service, request).status_code == 503
    assert client.get(url).json()["items"] == []
    fault.unavailable = False

    async def unexpected(*args, **kwargs):
        raise AssertionError("Feedback intake and decisions must not call the model")

    monkeypatch.setattr(SimulationProvider, "complete", unexpected)
    sent = intake(service, request)
    assert sent.status_code == 201, sent.text
    item = sent.json()
    assert item["status"] == "pending"
    replay = intake(service, {**request, "feedback_id": uid()})
    assert replay.status_code == 200 and replay.json() == item
    assert intake(service, {**request, "summary": "changed"}).status_code == 409
    routing = [("development", "code_error", "routed_to_execution"), ("planning", "missing_task", "routed_to_planning")]
    for source, category, status in routing:
        report = {**request, "feedback_id": uid(), "issue_key": category, "source": source,
                  "category": category, "summary": "Python SyntaxError" if source == "development" else "任务遗漏",
                  "evidence_refs": []}
        routed = intake(service, report)
        assert routed.status_code == 201 and routed.json()["status"] == status
        assert decide(client, url, state, routed.json(), "accept", "修改规格").status_code == 409
    first = client.get(url, params={"limit": 1}).json()
    tail = client.get(url, params={"before": first["next_before"]}).json()
    assert len(tail["items"]) == 2 and first["items"][0] not in tail["items"]
    assert decide(client, url, state, item, "accept").status_code == 422
    deferred = decide(client, url, state, item, "defer").json()
    assert deferred["status"] == "deferred"
    assert decide(client, url, state, item, "reject").status_code == 409
    assert decide(client, url, state, deferred, "reject").json()["status"] == "rejected"
    assert client.get(path + "/changes").json()["items"] == []
    assert client.get(path).json() == state
    assert service.repo.get_signed_draft(state["id"], request["draft_id"])["content_hash"] == receipt["spec_hash"]
    events, _ = feed(client, path)
    types = [event["type"] for event in events if event["type"].startswith("feedback.")]
    assert types.count("feedback.received") == 3 and types[-2:] == ["feedback.deferred", "feedback.rejected"]
    assert "UNTRUSTED-" not in json.dumps(events)
    with TestClient(create_app(build_service(service.repo.db_path))) as restarted:
        assert restarted.get(url + "/" + request["feedback_id"]).json()["status"] == "rejected"
        assert [e for e in feed(restarted, path)[0] if e["type"].startswith("feedback.")] == [
            e for e in events if e["type"].startswith("feedback.")]


def test_feedback_revision_closure(publisher, monkeypatch):
    client, service, fault = publisher
    path, state = room(client, monkeypatch)
    project = state["project_id"]
    state, receipt = sign_and_publish(client, path, state, project, 0)
    url = path + "/execution-feedback"
    draft = state["active_draft"]
    original_export = client.get(path + "/export").content
    request = feedback(client, path, state, receipt)
    known_plan(service, request)
    sent = intake(service, request)
    assert sent.status_code == 201, sent.text
    item = sent.json()
    if ui_db := os.getenv("A4_TEST_UI_DB"):
        with sqlite3.connect(service.repo.db_path) as source, sqlite3.connect(ui_db) as target:
            source.backup(target)
    future = intake(service, {**request, "feedback_id": uid(), "issue_key": "pending-other"})
    assert future.status_code == 201, future.text
    req = draft["content"]["requirements"][0]
    accepted = decide(client, url, state, item, "accept", f"细化 `{req['id']}` 的离线保存与验收条件。")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "linked"
    assert decide(client, url, state, item, "accept", "再次分析").status_code == 409
    change = path + "/changes/" + accepted.json()["change_id"]
    assert client.get(change).json()["source_ref"] == request["feedback_id"]
    assert client.post(change + "/actions", headers=key(), json={
        "action": "submit", "expected_state_version": state["state_version"],
    }).status_code == 409
    impact = client.post(change + "/impact", headers=key(), json={"expected_state_version": state["state_version"]})
    assert impact.status_code == 200, impact.text
    impact = impact.json()
    assert impact["analysis_status"] == "ready", impact
    assert req["id"] in {entry["object_id"] for entry in impact["directly_affected"]}
    confirm = client.post(change + f"/impact/{impact['report_id']}/actions", headers=key(),
                          json={"action": "confirm", "expected_state_version": state["state_version"]})
    assert confirm.status_code == 200, confirm.text
    generated = client.post(change + "/patches/generate", headers=key(),
                            json={"expected_state_version": state["state_version"]})
    assert generated.status_code == 409 and generated.json()["error"]["message"] == "no_effective_changes"
    plan = client.get(change + "/execution").json()["plan"]
    assert 0 < len(plan["tasks"]) < 6 and any(task["execution_attempt"] for task in plan["tasks"])
    criterion = "断开网络后保存有效金额 20 元，重启软件后仍能查看该笔金额。"
    preview = manual_preview(client, change, state, (
        operation("offline-storage", req["kind"] == "nonfunctional" and "nonfunctional_requirement" or "requirement",
                  "UPDATE_FIELD", req["id"], field="acceptance_criteria", expected=req["acceptance_criteria"],
                  value=[*req["acceptance_criteria"], criterion]),
    ))
    assert preview["preview"]["can_merge"], preview
    assert apply(client, change, state, preview).json()["decision"]["ok"]
    revised = client.get(path).json()
    result_draft = revised["active_draft"]
    assert result_draft["parent_id"] == draft["draft_id"] and result_draft["review_verdict"] == "pass"
    assert result_draft["content"]["requirements"][1:] == draft["content"]["requirements"][1:]
    assert result_draft["content"]["requirements"][0]["id"] == req["id"]
    assert client.get(url + "/" + future.json()["feedback_id"]).json()["status"] == "stale"
    old = intake(service, {**request, "feedback_id": uid(), "issue_key": "old-version"})
    assert old.json()["status"] == "stale"
    assert decide(client, url, revised, old.json(), "accept", "修改旧规格").status_code == 409

    report = check(client, path, revised)
    assert sign(client, path, revised)["decision"]["ok"]
    revised = client.get(path).json()
    assert client.get(path + "/export", params={"draft_id": draft["draft_id"]}).content == original_export
    assert client.get(url + "/" + request["feedback_id"]).json()["status"] == "linked"
    bundle_url = endpoint(path, revised)
    fault.unavailable = True
    pending = publish(client, path, revised, report, project, 1)
    assert pending["status"] == "PENDING"
    assert client.get(bundle_url + "/bundle").status_code == 200
    fault.unavailable = False
    new_receipt = publish(client, path, revised, report, project, 1)
    assert new_receipt["status"] == "SUCCEEDED", new_receipt
    assert pending["submission_id"] == new_receipt["submission_id"]
    assert len(fault.specs) == 2
    bundle = client.get(bundle_url + "/bundle").json()
    Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).validate(bundle)
    lineage = bundle["manifest"]["revision_feedback"]
    assert lineage["previous_content_hash"] == receipt["spec_hash"] and lineage["feedback_id"] == item["feedback_id"]
    assert lineage["diff"] == [{"target_id": req["id"], "field_path": "acceptance_criteria", "category": "modified"}]
    duplicate = feedback(client, path, revised, new_receipt)
    known_plan(service, duplicate)
    repeated = intake(service, duplicate)
    assert repeated.status_code == 201 and repeated.json()["status"] == "manual_review"
    assert decide(client, url, revised, repeated.json(), "accept", "再改一次").status_code == 409
    verified = {
        **{name: duplicate[name] for name in ("source", "project_id", "workflow_run_id", "plan_revision_id", "task_id",
                                            "attempt_id", "draft_id", "source_spec_revision_id", "source_spec_content_hash",
                                            "created_at")},
        "schema_version": "design-room.execution-feedback-verification/v1", "verification_id": uid(), "outcome": "passed",
        "attempt_id": "test-attempt-2",
        "evidence_refs": [{"kind": "test_result", "ref_id": "offline-storage/fixture-pass",
                           "sha256": hashlib.sha256(b"simulated passing downstream fixture").hexdigest()}],
    }
    assert verify(service, state, item, {**verified, "outcome": "failed"}).status_code == 422
    assert verify(service, state, item, {**verified, "evidence_refs": request["evidence_refs"]}).status_code == 422
    known_plan(service, verified)
    assert verify(service, state, item, verified).status_code == 409
    known_plan(service, verified, status="passed")
    response = verify(service, state, item, verified)
    assert response.status_code == 200 and response.json()["status"] == "resolved", response.text
    assert verify(service, state, item, verified).json() == response.json()
    events, _ = feed(client, path)
    kinds = [entry["type"] for entry in events if entry["data"].get("feedback_id") == item["feedback_id"]]
    assert kinds == ["feedback.received", "feedback.accepted", "feedback.change_created", "feedback.impact_analyzed",
                     "feedback.resolution_proposed", "feedback.spec_revised",
                     "feedback.spec_signed", "feedback.handoff_completed", "feedback.resolved"], kinds
    assert len(client.get(path + "/changes").json()["items"]) == 1
    if output := os.getenv("A4_TEST_ARTIFACT_DIR"):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        samples = {"feedback-request": request, "feedback-received": item, "feedback-linked": accepted.json(),
                   "revision-manifest": bundle["manifest"], "fixture-v1-receipt": receipt, "fixture-v2-receipt": new_receipt,
                   "events": [event for event in events if event["type"].startswith("feedback.")],
                   "verification-contract-test": response.json()}
        for name, value in samples.items():
            (folder / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
