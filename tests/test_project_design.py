import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest
from jsonschema import Draft202012Validator

from backend.initial_drafts.contracts import working_module_id
from backend.initial_drafts.generation import initial_strategy
from backend.main import create_app
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider
from backend.discussions.project_design import validate_design
from backend.initial_drafts.contracts import WorkingDraftContent
from backend.initial_drafts.validation import InitialDraftQualityGate
from spec_handoff import content_hash
from test_delivery_targets import start_discussion
from test_engineering_handoff import act, check, endpoint
from test_planning_service import await_status, load_fixture, run_job
from test_spec_patch import apply, key, sign


CASES = [
    ("计算器", ["计算"], "提交 2 加 3 后显示 5。"),
    ("RAG 知识库", ["文档管理", "检索", "模型服务", "问答界面"], "提交问题后显示答案及原文出处。"),
    ("即时通信", ["通信", "消息投递", "会话", "账户", "设备"], "接收方重连后显示离线期间发送的消息。"),
]


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DISCUSSION_INITIAL_CONSTRAINTS", "[]")
    return tmp_path / "design.sqlite"


def create_project(client, name):
    response = client.post("/api/v1/projects", json={"name": name}, headers=key())
    assert response.status_code == 201, response.text
    return response.json()["id"]


def use_fixture_provider(monkeypatch, names, criterion):
    simulate = SimulationProvider.complete

    async def complete(self, request, messages):
        completion = await simulate(self, request, messages)
        data = json.loads(completion.content)
        ids = [working_module_id(request.session_id, name) for name in names]
        if request.kind == "initial_outline" and data.get("action") == "CREATE_OUTLINE":
            modules = [{"id": ident, "name": name, "text": f"负责{name}的用户操作与结果反馈。",
                        "status": "proposed", "source_seqs": [1], "acceptance_criteria": [criterion],
                        "interfaces": [f"{name}的业务接口"]}
                       for ident, name in zip(ids, names)]
            if len(modules) > 1:
                modules[1]["parent_id"] = ids[0]
                modules[1]["depends_on"] = [ids[0]]
                modules[0]["interacts_with"] = [ids[1]]
                modules[1]["interacts_with"] = [ids[0]]
            data["content"]["modules"] = modules
            for flow in data["content"]["business_flows"]:
                for index, step in enumerate(flow["steps"]):
                    step["module_id"] = ids[index % len(ids)]
        elif request.kind == "draft":
            scoped = data["content"]["requirements"][0]
            data["requirement_scopes"] = {scoped["id"]: {"module_ids": ids[:2]}}
            for item in data["content"]["requirements"]:
                item["acceptance_criteria"] = [criterion]
            if len(names) > 1:
                data["design_decisions"] = [{
                    "id": "ADR-01", "topic": "核心流程的职责边界", "conclusion": f"由{names[1]}维护业务结果。",
                    "rationale": "保留明确的结果责任归属。", "alternatives": ["调用方维护结果"],
                    "tradeoffs": ["调用方需要获取结果状态"], "module_ids": [ids[1]],
                    "requirement_ids": [scoped["id"]], "source_seqs": [1], "status": "proposed",
                }]
        elif request.kind == "review":
            data.update(verdict="PASS", findings=[], questions=[])
        return Completion(json.dumps(data, ensure_ascii=False), completion.usage)

    monkeypatch.setattr(SimulationProvider, "complete", complete)


def open_design(client, project_id, name, names, criterion):
    idea = f"名称：{name}。用户：个人用户。目标：{criterion}目标平台：Windows；交付形式：EXE。"
    if len(names) > 4:
        idea += "\n" + "\n".join(f"模块：{item}" for item in names)
        idea += "\n业务流程：连接后投递并确认。\n技术风险：重连时重复交付。"
    response = client.post(f"/api/v1/projects/{project_id}/discussions", json={"idea": idea}, headers=key())
    assert response.status_code == 201, response.text
    path = f"/api/v1/discussions/{response.json()['id']}"
    state = client.get(path).json()
    assert state["awaiting_draft_direction"], state
    assert state["initial_draft"]["generation_strategy"] == ("staged" if len(names) > 4 else "single")
    assert len(state["initial_draft"]["working_draft"]["content"]["modules"]) == len(names)
    return path, state


@pytest.mark.parametrize(("name", "names", "criterion"), CASES)
def test_design_freeze_export_planning_and_restart(database, monkeypatch, name, names, criterion):
    use_fixture_provider(monkeypatch, names, criterion)
    with TestClient(create_app(database)) as client:
        pid = create_project(client, name)
        path, state = open_design(client, pid, name, names, criterion)
        state = start_discussion(client, path, state)
        assert state["status"] == "awaiting_confirmation", state
        assert len(state["reviews"]) == 1
        draft_id = state["active_draft"]["draft_id"]
        url = f"{path}/drafts/{draft_id}/design-package"
        assert client.get(url + "/archive").status_code == 404
        candidate = client.get(url).json()
        assert candidate["status"] == "candidate" and candidate["review"]["status"] == "PASS"
        assert [item["name"] for item in candidate["modules"]] == names
        module_id = candidate["modules"][0]["id"]
        scoped = client.get(f"{url}/modules/{module_id}").json()
        assert scoped["requirements"][0]["acceptance_criteria"] == [criterion]
        assert scoped["module"]["acceptance_criteria"] == [criterion]
        if len(names) > 1:
            child = candidate["modules"][1]
            assert child["id"] in scoped["module"]["child_ids"]
            assert child["interacts_with"] == [module_id]
            assert candidate["decisions"][0]["status"] == "proposed"
        if len(names) >= 4:
            assert scoped["module_topic"]["text"]
            assert scoped["module_review"]["verdict"] == "PASS"
            assert len(candidate["review"]["module_reviews"]) == len(names)
        report = check(client, path, state)
        signed = sign(client, path, state)
        assert signed["decision"]["ok"], signed
        state = signed["session"]
        archive = client.get(url + "/archive")
        assert archive.status_code == 200, archive.text
        spec = client.get(path + "/export").json()
        with ZipFile(BytesIO(archive.content)) as files:
            prefix = "design-package/"
            manifest = json.loads(files.read(prefix + "manifest.json"))
            schema = Path(__file__).resolve().parents[1] / "tech/artifacts/schema/project-design-manifest.schema.json"
            Draft202012Validator(json.loads(schema.read_text(encoding="utf-8"))).validate(manifest)
            assert json.loads(files.read(prefix + "project-spec.json")) == spec
            md = files.read(prefix + "project-spec.md").decode()
            assert all(item["text"] in md for item in spec["requirements"])
            assert all(sha256(files.read(prefix + file)).hexdigest() == digest for file, digest in manifest["files"].items())
            assert manifest["content_hash"] == content_hash(spec)
        revision = client.get(f"/api/v1/projects/{pid}/spec-revisions").json()[0]
        planning = f"/api/v1/projects/{pid}/spec-revisions/{revision['id']}/planning-input"
        assert client.get(planning).status_code == 409
        assert client.get(planning + f"/modules/{module_id}").status_code == 409
        handoff_url = endpoint(path, state)
        prepared = act(client, handoff_url, state, report)
        assert prepared.status_code == 200, prepared.text
        assert prepared.json()["manifest"]["design_package_hash"] == manifest["design_package_hash"]
        forwarded = act(client, handoff_url, state, report, action="submit", expected_revision=0)
        assert forwarded.status_code == 200, forwarded.text
        assert forwarded.json()["submission"]["planning"]["input_path"] == planning
        response = client.get(planning).json()
        assert response["spec_content"] == spec and response["design"]["modules"] == candidate["modules"]
        assert response["revision"]["content"] == spec
        summary = client.get(planning, params={"summary": True}).json()
        assert "requirements" not in summary["spec_content"]
        assert "requirements" not in summary["design"]["traceability"]
        assert summary["planning_context"]["design_package_hash"] == manifest["design_package_hash"]
        detail = client.get(planning + f"/modules/{module_id}").json()
        assert detail["module"] == scoped["module"]
        assert detail["planning_context"] == summary["planning_context"]
        assert detail["confirmed_decisions"] == []
        if len(names) > 1:
            peer = detail["related_interfaces"][0]
            assert peer["id"] == child["id"] and peer["interfaces"]
            assert peer["relations"] == ["downstream", "interface_peer"]
        foreign = create_project(client, "其他项目")
        assert client.get(planning.replace(pid, foreign)).status_code == 404
        assert client.get(planning + "/modules/unknown").status_code == 404
    app = create_app(database)
    with TestClient(app) as client:
        assert client.get(url + "/archive").content == archive.content
        assert client.get(planning).json()["spec_content"] == spec
        with app.state.discussion.repo.connect() as conn:
            receipt = forwarded.json()["submission"]
            receipt["planning"]["api_path"] = receipt["planning"].pop("input_path")
            conn.execute("UPDATE engineering_handoff_submissions SET record=? WHERE submission_id=?",
                         (json.dumps(receipt), receipt["submission_id"]))
        assert client.get(planning).json()["spec_content"] == spec
        with app.state.discussion.repo.connect() as conn:
            conn.execute("UPDATE project_design_packages SET content='{}' WHERE draft_id=?", (draft_id,))
        assert client.get(planning).status_code == 409
        refused = client.post(f"/api/v1/projects/{pid}/planning-runs", headers=key(), json={
            "spec_revision_id": revision["id"], "mode": "TEST", "fixture_id": "campus",
        })
        assert refused.status_code == 409
        assert client.get(url + "/archive").status_code == 409
        assert client.get(path + "/export").json() == spec


def test_module_discussion_and_local_patch(database, monkeypatch):
    name, names, criterion = CASES[-1]
    use_fixture_provider(monkeypatch, names, criterion)
    with TestClient(create_app(database)) as client:
        path, state = open_design(client, create_project(client, name), name, names, criterion)
        work = state["initial_draft"]
        before = work["working_draft"]["content"]["modules"]
        target = before[-1]["id"]
        interaction = {"interaction_type": "team_delegation", "content": "核对当前模块的职责与失败边界。",
                       "draft_item_id": target, "target_draft_id": work["draft_id"], "base_revision": work["revision"],
                       "expected_input_version": state["input_version"], "expected_state_version": state["state_version"]}
        rejected = client.post(path + "/interactions", json={**interaction, "draft_item_id": "foreign"}, headers=key())
        assert rejected.status_code == 422, rejected.text
        accepted = client.post(path + "/interactions", json=interaction, headers=key())
        assert accepted.status_code == 200 and accepted.json()["decision"]["ok"], accepted.text
        state = client.get(path).json()
        assert state["directed_tasks"][-1]["draft_item_id"] == target
        description = "修改设备职责为只维护当前用户的登录设备"
        body = {"source": "requirement_change", "scope": "local", "target": {"kind": "working_draft", "item_id": target},
                "description": description, "base_draft_id": work["draft_id"], "base_revision": work["revision"],
                "input_version": state["input_version"], "expected_state_version": state["state_version"],
                "analysis_required": True}
        proposal = client.post(path + "/changes", json=body, headers=key())
        assert proposal.status_code == 201, proposal.text
        change_url = path + "/changes/" + proposal.json()["change_id"]
        version = {"expected_state_version": state["state_version"]}
        impact = client.post(change_url + "/impact", json=version, headers=key())
        assert impact.status_code == 200, impact.text
        report = impact.json()
        confirmed = client.post(change_url + f"/impact/{report['report_id']}/actions",
                                json={**version, "action": "confirm"}, headers=key())
        assert confirmed.status_code == 200, confirmed.text
        response = client.post(change_url + "/patches", json={**version, "operations": [{
            "operation_id": "module-update", "operation_type": "UPDATE_FIELD", "object_type": "module",
            "target_id": target, "field_path": "text", "value": "只维护当前用户的登录设备", "reason": description,
            "expected_value": before[-1]["text"],
        }]}, headers=key())
        assert response.status_code == 201, response.text
        assert response.json()["preview"]["can_merge"], response.json()["preview"]
        applied = apply(client, change_url, state, response.json())
        assert applied.status_code == 200, applied.text
        after = client.get(path).json()["initial_draft"]["working_draft"]["content"]["modules"]
        assert after[:-1] == before[:-1] and after[-1]["id"] == target
        assert after[-1]["text"] == "只维护当前用户的登录设备"


def test_complexity_uses_explicit_design_signals():
    assert initial_strategy(["个人工具。" * 300]) == "single"
    assert initial_strategy(["模块：A\n模块：B\n模块：C\n模块：D\n业务流程：协作\n技术风险：掉线"]) == "staged"


def test_only_business_interactions_allow_cycles_and_references_are_local():
    def module(id, **fields):
        return {"id": id, "name": id, "text": id, "status": "proposed", **fields}

    findings = []
    valid = WorkingDraftContent(modules=(module("A", interacts_with=("B",)), module("B", interacts_with=("A",))))
    InitialDraftQualityGate._check_graph(valid, lambda rule, path, *_: findings.append((rule, path)))
    assert not findings
    invalid = WorkingDraftContent(modules=(module("A", parent_id="B", risk_ids=("external",)),
                                           module("B", parent_id="A")))
    InitialDraftQualityGate._check_graph(invalid, lambda rule, path, *_: findings.append((rule, path)))
    assert ("modules.cycle", "/content/modules/parent_id") in findings
    assert ("reference.unknown_id", "/content/modules/0/risk_ids") in findings
    with pytest.raises(ValueError, match="module_ids"):
        validate_design({"requirements": [{"id": "FR-1", "module_ids": ["external"]}]}, {"A", "B"}, (), {1})
    with pytest.raises(ValueError, match="decision evidence"):
        validate_design({"design_decisions": [{
            "id": "ADR-1", "topic": "架构", "conclusion": "采用设计 A", "rationale": "可行",
            "source_seqs": [1], "status": "accepted",
        }]}, (), (), {1})


def test_architecture_approval_creates_reviewed_version_with_user_evidence(database, monkeypatch):
    name, names, criterion = CASES[-1]
    use_fixture_provider(monkeypatch, names, criterion)
    observed = []

    class RecordingProvider(FixtureProvider):
        async def complete_json(self, *, messages, **kwargs):
            material = json.loads(messages[1]["content"])
            observed.append(material)
            if len(observed) == 1:
                return ProviderResponse(content="{", finish_reason="length")
            ids = [item["id"] for item in material["spec"]["requirements"]]
            task = load_fixture("course-selection")["tasks"][0]
            task.update(name="通信功能与验收", description="实现并验收项目通信场景。", source_requirement_ids=ids,
                        inputs=[{"kind": "spec", "requirement_id": rid} for rid in ids])
            return ProviderResponse(content=json.dumps({
                "schema_version": "1.0", "tasks": [task], "blocking_questions": [],
            }), finish_reason="stop")

    @asynccontextmanager
    async def provider_factory(settings, mode, fixture):
        yield RecordingProvider(fixture_id=fixture, fixtures={fixture: ProviderResponse(content="{}", finish_reason="stop")})

    app = create_app(database, planning_provider_factory=provider_factory)
    with TestClient(app) as client:
        pid = create_project(client, name)
        path, state = open_design(client, pid, name, names, criterion)
        state = start_discussion(client, path, state)
        old = f"{path}/drafts/{state['active_draft']['draft_id']}/design-package"
        route = old + "/decisions/ADR-01"
        approval = {"action": "accept", "reason": "经团队核对，接受该职责划分。",
                    "expected_state_version": state["state_version"]}
        headers = key()
        first = client.post(route, json=approval, headers=headers)
        assert first.status_code == 200 and first.json()["decision"]["ok"], first.text
        assert client.post(route, json=approval, headers=headers).json() == first.json()
        assert client.post(route, json=approval, headers=key()).status_code == 409
        assert client.get(old).json()["decisions"][0]["status"] == "proposed"
        current = client.get(path).json()
        assert current["status"] == "awaiting_confirmation"
        new = f"{path}/drafts/{current['active_draft']['draft_id']}/design-package"
        result = client.get(new).json()["decisions"][0]
        assert result["status"] == "accepted" and len(result["source_seqs"]) == 2
        report = check(client, path, current)
        assert sign(client, path, current)["decision"]["ok"]
        assert client.get(new).json()["decisions"] == [result]
        state = client.get(path).json()
        handoff = act(client, endpoint(path, state), state, report, "submit", expected_revision=0)
        assert handoff.status_code == 200, handoff.text
        base = f"/api/v1/projects/{pid}"
        spec = client.get(base + "/spec-revisions").json()[0]
        source = app.state.spec_handoff.planning_source(pid, spec["id"])
        summary = source.global_context()
        assert summary["spec_summary"]["goals"] == spec["content"]["goals"]
        assert summary["design"]["project_type"] is None
        assert [row["id"] for row in summary["design"]["confirmed_decisions"]] == ["ADR-01"]
        module_ids = [row["id"] for row in summary["design"]["module_index"]]
        scoped = source.module_context(module_ids[1])
        assert [row["id"] for row in scoped["confirmed_decisions"]] == ["ADR-01"]
        assert scoped["requirements"][0]["id"] in scoped["requirement_sources"]
        assert "module_topic" not in scoped and "review_findings" not in scoped
        unrelated = source.module_context(module_ids[-1])
        assert unrelated["requirements"] == [] and unrelated["confirmed_decisions"] == []

        job = run_job(client, base, spec, fixture="campus")
        run = await_status(client, base, job)
        assert run["status"] == "SUCCEEDED", run
        assert run["mode"] == "TEST" and run["planning_context"] == source.provenance
        first, repair = observed
        assert first["spec"] == spec["content"]
        assert first["design_context"] == repair["design_context"] == source.prompt_context()
        assert repair["repair"]
        assert "business_flows" not in first["design_context"]["design"]
        assert "engineering_context" not in first and "traceability" not in first["design_context"]
        assert "acceptance_criteria" not in first["design_context"]["design"]["module_index"][0]
        apply_url = base + f"/planning-runs/{run['id']}/apply"
        applied = client.post(apply_url, json={"expected_revision": 0})
        assert applied.status_code == 200, applied.text
        plan = applied.json()
        assert plan["planning_context"] == job["planning_context"]
        prepared = client.get(base + f"/planning-plans/{plan['id']}/execution-preparation")
        assert prepared.status_code == 200, prepared.text
        assert prepared.json()["plan_hash"] == plan["plan_hash"]
        assert "planning_context" not in prepared.json()
        with app.state.discussion.repo.connect() as conn:
            wrong = {**job["planning_context"], "design_package_hash": "0" * 64}
            conn.execute("UPDATE planning_jobs SET context_json=? WHERE id=?", (json.dumps(wrong), run["id"]))
        assert client.post(apply_url, json={"expected_revision": 0}).status_code == 409


def test_independent_module_blocker_prevents_signoff_and_topics_run_in_parallel(database, monkeypatch):
    name, names, criterion = CASES[-1]
    use_fixture_provider(monkeypatch, names, criterion)
    base = SimulationProvider.complete
    active = maximum = 0

    async def complete(self, request, messages):
        nonlocal active, maximum
        if ":topic:" in request.logical_task_id:
            active += 1
            maximum = max(active, maximum)
            try:
                await asyncio.sleep(0.01)
                return await base(self, request, messages)
            finally:
                active -= 1
        result = await base(self, request, messages)
        if request.kind != "review" or not request.logical_task_id.endswith(
            ":module:" + working_module_id(request.session_id, names[-1])
        ):
            return result
        body = json.loads(result.content)
        body.update(verdict="REVISE", findings=[{
            "issue_id": "module-blocker", "severity": "blocking", "source_seqs": [1],
            "description": "尚未说明设备会话的隔离规则。", "owner_role": request.allowed_roles[0],
            "target_item": request.draft.design_context["module_index"][0]["id"],
            "closure_condition": "明确不同设备重连时的可观察会话行为。", "status": "open",
        }])
        return Completion(json.dumps(body, ensure_ascii=False))

    monkeypatch.setattr(SimulationProvider, "complete", complete)
    with TestClient(create_app(database)) as client:
        path, state = open_design(client, create_project(client, name), name, names, criterion)
        state = start_discussion(client, path, state)
        assert 2 <= maximum <= 3
        assert state["active_draft"]["review_verdict"] == "revise"
        response = sign(client, path, state)
        assert not response["decision"]["ok"]
