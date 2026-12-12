import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.main import create_app
from backend.planning.pm.providers.deepseek import DeepSeekProvider
from backend.planning.pm.types import ModelLimits
from backend.planning.se_contracts import PlanningConfig
from backend.planning.se_contracts.constants import MAX_OUTPUT_TOKENS, TOKEN_RESERVE_PER_RUN
from backend.platform.contracts import timestamp
from spec_handoff import content_hash
from spec_handoff.signoff import SpecHandoff, export_handoff_bundle

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "backend/planning/fixtures"


def key():
    return {"Idempotency-Key": str(uuid4())}


def load_fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_text(encoding="utf-8"))


def seed(client, app, content, *, handed=True, design_package=None, project_id=None):
    """Install a signed and frozen test input; the discussion gate has its own end-to-end suite."""
    pid = project_id or client.post("/api/v1/projects", json={"name": content["product_name"]}, headers=key()).json()["id"]
    session = client.post(f"/api/v1/projects/{pid}/discussions", json={"idea": content["background"]},
                          headers=key()).json()
    sid, draft, review = session["id"], "sample-v1", "sample-review"
    digest, now = content_hash(content), timestamp()
    source = SpecHandoff(sid, pid, draft, 1, review, 1, content, digest, now)
    repo = app.state.discussion.repo
    with repo._write() as conn:
        conn.execute("INSERT INTO spec_handoff_versions VALUES (?,?,?,?,?,?,?)",
                     (sid, draft, review, 1, now, digest, json.dumps(content)))
        spec = app.state.services.specs.register_signed(conn, pid, sid, {
            **source.as_dict(), "content_json": json.dumps(content),
        })
        if handed:
            bundle_id, submission_id = str(uuid4()), str(uuid4())
            manifest = {"bundle_id": bundle_id, "project_id": pid, "discussion_id": sid, "draft_id": draft,
                        "review_id": review, "content_hash": digest, "signed_at": now, "draft_version": 1,
                        "input_version": 1, "engineering_context_hash": content_hash({}),
                        "requirement_sources": {item["id"]: [1] for item in content["requirements"]}}
            context = {}
            if design_package:
                package = {
                    **design_package,
                    "source": {"project_id": pid, "session_id": sid, "draft_id": draft,
                               "input_version": 1, "signed_at": now},
                    "review": {"id": review}, "spec": content,
                }
                manifest["design_package_hash"] = content_hash(package)
                context["design_package"] = {field: value for field, value in package.items() if field != "spec"}
                manifest["engineering_context_hash"] = content_hash(context)
                conn.execute("INSERT INTO project_design_packages VALUES (?,?,?,?)",
                             (sid, draft, json.dumps(package), manifest["design_package_hash"]))
            bundle = export_handoff_bundle(source, manifest=manifest, engineering_context=context)
            conn.execute("INSERT INTO engineering_handoff_bundles VALUES (?,?,?)", (sid, draft, bundle))
            receipt = {"status": "SUCCEEDED", "project_id": pid, "spec_revision_id": spec["id"], "spec_revision": spec["revision"],
                       "spec_hash": digest, "bundle_id": bundle_id, "submission_id": submission_id, "planning": {}}
            conn.execute("""INSERT INTO engineering_handoff_submissions
                            (submission_id,session_id,draft_id,destination,project_id,expected_revision,record)
                            VALUES (?,?,?,?,?,0,?)""", (submission_id, sid, draft, "test-local", pid, json.dumps(receipt)))
    return f"/api/v1/projects/{pid}", spec


def run_job(client, base, spec, *, fixture=None, headers=None):
    body = {"spec_revision_id": spec["id"], "mode": "TEST" if fixture else "REAL", "fixture_id": fixture}
    response = client.post(base + "/planning-runs", json=body, headers=headers or key())
    assert response.status_code == 202, response.text
    return response.json()


def await_status(client, base, job, allowed=None):
    url = base + "/planning-runs/" + job["id"]
    deadline = monotonic() + 10
    while monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        state = response.json()
        if allowed and state["status"] in allowed or not allowed and state["status"] not in ("QUEUED", "RUNNING"):
            return state
        sleep(0.05)
    pytest.fail(str(state))


@pytest.fixture
def examples(monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    campus = json.loads((ROOT / "spec_handoff/samples/campus-meeting.spec.json").read_text(encoding="utf-8"))
    course = {**campus, "product_name": "学生选课", "background": "允许学校学生选课和退课。",
              "goals": ["避免重复选课", "退课释放席位"], "target_users": ["学生", "教务"],
              "requirements": [
                  {"id": "R1", "kind": "functional", "priority": "must", "text": "重复选课不得新增记录",
                   "acceptance_criteria": ["同一学生第二次提交时返回已选课"]},
                  {"id": "R2", "kind": "functional", "priority": "should", "text": "退课释放容量",
                   "acceptance_criteria": ["退课后可用席位增加一"]},
              ], "technical_constraints": [], "development_constraints": [], "delivery_requirements": ["交付选退课服务"],
              "acceptance_criteria": ["可演示选课与退课"], "confirmed_assumptions": [],
              "supplemental_text": ""}
    return campus, course


def confirmed(run):
    return sorted({item["id"] for task in run["result"]["proposal"]["tasks"] for item in task["assumptions"]})


def test_two_fixture_projects_apply_and_compare_and_swap(tmp_path, examples):
    app = create_app(tmp_path / "planning.sqlite3")
    with TestClient(app) as client:
        for content, fixture, task_hint in zip(examples, ("campus", "course-selection"), ("预约", "选课")):
            base, spec = seed(client, app, content)
            h = key()
            job = run_job(client, base, spec, fixture=fixture, headers=h)
            assert run_job(client, base, spec, fixture=fixture, headers=h)["id"] == job["id"]
            conflict = client.post(base + "/planning-runs", headers=h, json={
                "spec_revision_id": spec["id"], "mode": "TEST", "fixture_id": "diamond"})
            assert conflict.status_code == 409
            ready = await_status(client, base, job)
            assert ready["status"] == "SUCCEEDED", ready
            assert ready["spec_hash"] == spec["content_hash"] and ready["mode"] == "TEST"
            tasks = ready["result"]["proposal"]["tasks"]
            assert task_hint in " ".join(task["name"] for task in tasks)
            assert {ref for task in tasks for ref in task["source_requirement_ids"]} == {
                item["id"] for item in content["requirements"]}
            assert client.get(base + "/planning-plans?mode=TEST").json() == []
            url = base + f"/planning-runs/{job['id']}/apply"
            body = {"expected_revision": 0, "confirmed_assumption_ids": confirmed(ready)}
            first = client.post(url, json=body)
            assert first.status_code == 200, first.text
            assert client.post(url, json=body).json() == first.json()
            later = await_status(client, base, run_job(client, base, spec, fixture=fixture))
            stale = client.post(base + f"/planning-runs/{later['id']}/apply", json=body)
            assert stale.status_code == 409
            assert client.get(base + "/planning-plans?mode=TEST").json() == [first.json()]
            assert client.get(base + "/planning-plans?mode=REAL").json() == []
            events = [event["event_type"] for event in client.get(base + "/events").json()["items"]]
            assert {"planning.queued", "planning.started", "planning.finished", "planning.applied"} <= set(events)


def test_real_provider_protocol_repairs_and_cancels_without_network(tmp_path, examples, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-transport-secret-only")
    observed = []
    blocked, canceled = Event(), Event()
    mode = {"reply": "repair"}

    async def reply(request):
        document = json.loads(request.content)
        material = json.loads(document["messages"][1]["content"])
        observed.append(material)
        if mode["reply"] == "timeout":
            raise httpx.ReadTimeout("simulated timeout")
        if mode["reply"] == "hold":
            blocked.set()
            try:
                await asyncio.sleep(60)
            finally:
                canceled.set()
        fixture = "course-selection" if material["spec"]["product_name"] == "学生选课" else "campus"
        content = json.dumps(load_fixture(fixture), ensure_ascii=False)
        finish_reason = "stop"
        if mode["reply"] == "repair" and len(observed) == 1:
            content, finish_reason = "{", "length"
        elif mode["reply"] == "invalid":
            content = '{"schema_version":"1.0","tasks":[{}],"blocking_questions":[]}'
        elif mode["reply"] == "incomplete":
            incomplete = load_fixture("course-selection")
            incomplete["tasks"] = incomplete["tasks"][:1]
            content = json.dumps(incomplete)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": finish_reason, "message": {"content": content}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
        })

    @asynccontextmanager
    async def stub_transport(settings, mode, fixture):
        async with DeepSeekProvider(api_key=settings.api_key, allowed_models={
            settings.planning_model: ModelLimits(TOKEN_RESERVE_PER_RUN, MAX_OUTPUT_TOKENS),
        }, transport=httpx.MockTransport(reply)) as provider:
            yield provider

    app = create_app(tmp_path / "real.sqlite3", planning_provider_factory=stub_transport)
    with TestClient(app) as client:
        base, spec = seed(client, app, examples[1])
        result = await_status(client, base, run_job(client, base, spec))
        assert result["status"] == "SUCCEEDED", result
        assert result["mode"] == "REAL" and not result["fixture_id"]
        assert observed[0]["spec"] == examples[1] and observed[1]["repair"]
        assert result["planning_context"]["mode"] == "SPEC_ONLY"
        assert result["planning_context"]["reason"] == "MISSING_DESIGN_PACKAGE"
        assert result["planning_context"]["design_package_hash"] is None
        assert all("design_context" not in material for material in observed)
        assert result["result"]["attempts"][0]["error_code"] == "MODEL_TRUNCATED"

        mode["reply"] = "invalid"
        invalid = await_status(client, base, run_job(client, base, spec))
        assert invalid["status"] == "FAILED" and invalid["result"]["error"]["code"] == "MODEL_SCHEMA"
        mode["reply"] = "timeout"
        timeout = await_status(client, base, run_job(client, base, spec))
        assert timeout["result"]["error"]["code"] == "MODEL_TIMEOUT"
        mode["reply"] = "incomplete"
        missing = await_status(client, base, run_job(client, base, spec))
        assert missing["result"]["error"]["code"] == "REQUIREMENT_COVERAGE"
        assert missing["result"]["uncovered_requirement_ids"] == ["R2"]

        mode["reply"] = "valid"
        campus_base, campus_spec = seed(client, app, examples[0])
        campus = await_status(client, campus_base, run_job(client, campus_base, campus_spec))
        assert campus["status"] == "SUCCEEDED", campus
        assert observed[-1]["spec"] == examples[0]
        assert any("预约" in item["name"] for item in campus["result"]["proposal"]["tasks"])

        mode["reply"] = "hold"
        held = run_job(client, base, spec)
        assert blocked.wait(5)
        response = client.post(base + f"/planning-runs/{held['id']}/cancel")
        assert response.json()["status"] == "CANCELED"
        assert canceled.wait(5)
        mode["reply"] = "valid"
        h = key()
        retry_path = base + f"/planning-runs/{held['id']}/retry"
        retry = client.post(retry_path, headers=h).json()
        assert retry["retry_of"] == held["id"]
        assert client.post(retry_path, headers=h).json()["id"] == retry["id"]
        assert await_status(client, base, retry)["status"] == "SUCCEEDED"


def test_unhanded_spec_cross_project_no_key_and_recovery(tmp_path, examples):
    db = tmp_path / "recovery.sqlite3"
    app = create_app(db)
    with TestClient(app) as client:
        base, ready = seed(client, app, examples[1])
        foreign, pending = seed(client, app, examples[1], handed=False)
        body = {"spec_revision_id": ready["id"], "mode": "REAL"}
        assert client.post(foreign + "/planning-runs", json=body, headers=key()).status_code == 404
        assert client.post(foreign + "/planning-runs", json={**body, "spec_revision_id": pending["id"]},
                           headers=key()).status_code == 409
        failure = await_status(client, base, run_job(client, base, ready))
        assert failure["result"]["error"]["code"] == "MODEL_AUTH"
    repo = app.state.planning.repo
    config = PlanningConfig.model_validate({"model": "fixture", "granularity": "standard", "planning_constraints": []})
    pid = ready["project_id"]
    interrupted = repo.enqueue(pid, ready, "TEST", "course-selection", config, str(uuid4()), "restart-test")
    repo.claim(pid, interrupted["id"])
    queued = repo.enqueue(pid, ready, "TEST", "course-selection", config, str(uuid4()), "restart-test")
    with TestClient(create_app(db)) as client:
        assert await_status(client, base, interrupted)["result"]["error"]["code"] == "PROCESS_INTERRUPTED"
        assert await_status(client, base, queued)["status"] == "SUCCEEDED"
