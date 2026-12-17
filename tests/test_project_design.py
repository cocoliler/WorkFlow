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
from backend.planning.se_contracts import TokenUsage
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


@pytest.mark.parametrize(("name", "modules", "criterion"), [
    ("计数器", ["计数"], "点击加一后显示当前计数加一，点击重置后显示 0。"),
    ("活动报名 Web", ["活动列表", "报名表"], "提交有效报名信息后显示报名编号。"),
    ("RAG 知识库", ["文档摄取", "权限过滤", "混合检索", "答案生成", "引用展示"],
     "提交问题后显示答案及原文出处。"),
])
def test_default_discussion_first_reaches_review_and_signoff(database, monkeypatch, name, modules, criterion):
    monkeypatch.delenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT")
    monkeypatch.delenv("DISCUSSION_INITIAL_DRAFT_MODE")
    use_fixture_provider(monkeypatch, modules, criterion)
    simulate = SimulationProvider.complete
    simple, rag = len(modules) == 1, len(modules) == 5
    observed = []

    async def discuss(self, request, messages):
        completion = await simulate(self, request, messages)
        output = json.loads(completion.content)
        observed.append(request)
        if request.kind == "initial_outline":
            output["target_roles"] = ["product"] if simple else ["product", "architect", "designer"]
        elif request.kind == "statement" and len(modules) == 2 and request.role == "product":
            output["disposition"] = "no_new_input"
        elif request.kind == "challenge":
            roles = {"product", "architect"} if rag else {"designer"}
            cited = [message.seq for message in request.messages if message.role in roles]
            output = {"text": "核对本轮专业方案。", "source_seqs": cited or [1], "no_new_issues": simple}
            if not simple:
                issue = {
                    "description": ("比较先做权限过滤与先检索再过滤的召回率和泄露风险。"
                                    if rag else "设计师提出提交失败后保留输入，核对重复提交是否会生成两个报名编号。"),
                    "verification": ("比较两个方案在权限撤销和结果稀疏时的表现。"
                                     if rag else "并发提交同一报名，检查两次响应与数据库中报名记录。"),
                    "severity": "major", "owner_role": "architect",
                    "source_seqs": cited, "divergence": "tradeoff" if rag else "fact",
                }
                output["objections"] = [issue] if rag else [
                    issue, {**issue, "description": issue["description"].removesuffix("。") + "？"},
                ]
        return Completion(json.dumps(output, ensure_ascii=False), completion.usage)

    monkeypatch.setattr(SimulationProvider, "complete", discuss)
    with TestClient(create_app(database)) as client:
        project = create_project(client, name)
        delivery = "目标平台：Windows；交付形式：EXE。" if simple else "目标平台：Web；交付形式：可部署 Web 应用。"
        idea = f"名称：{name}。用户：个人用户。目标：{criterion}{delivery}"
        if rag:
            idea += "\n" + "\n".join(f"模块：{module}" for module in modules)
            idea += "\n业务流程：导入文档、权限过滤、检索、生成并引用。\n技术风险：权限变更后仍返回失效引用。"
        created = client.post(f"/api/v1/projects/{project}/discussions", json={"idea": idea}, headers=key())
        assert created.status_code == 201, created.text
        path = f"/api/v1/discussions/{created.json()['id']}"
        state = client.get(path).json()
        assert not state["awaiting_draft_direction"]
        assert state["status"] == "awaiting_confirmation", state
        assert state["initial_draft"]["generation_strategy"] == "single"
        assert state["initial_draft"]["revision"] == 1
        messages = client.get(path + "/messages").json()["items"]
        assert {"statement", "challenge", "review"} <= {message["kind"] for message in messages}
        attempts = client.get(path + "/draft-metrics").json()["attempts"]
        assert sum(entry["task_kind"] == "initial_outline" for entry in attempts) == 1
        if simple:
            assert [entry["task_kind"] for entry in attempts] == [
                "initial_outline", "statement", "challenge", "integration", "draft", "review",
            ]
        elif rag:
            assert {request.role for request in observed if request.kind == "stance"} == {"product", "architect"}
            assert state["scorecard"]["chosen_option_id"]
        else:
            response, = [request for request in observed if request.kind == "response"]
            issue, = response.issues
            assert response.role == "architect"
            assert {message.role for message in response.messages if message.seq in issue.source_seqs} >= {"designer", "critic"}
            assert {message["role"] for message in messages if message["kind"] == "statement"} == {"architect", "designer"}
            assert any(message["kind"] == "integration" for message in messages)
        candidate = state["active_draft"]
        design = client.get(f"{path}/drafts/{candidate['draft_id']}/design-package").json()
        if rag:
            assert [module["name"] for module in design["modules"]] == modules
            assert len(design["review"]["module_reviews"]) == len(modules)
        note = client.post(path + "/messages", headers=key(), json={
            "text": "我倾向于先验证首版主流程。", "input_version": state["input_version"],
            "expected_state_version": state["state_version"],
        })
        assert note.status_code == 200 and note.json()["decision"]["ok"], note.text
        assert note.json()["new_messages"][0]["substantive"] is False, note.json()["new_messages"]
        assert client.get(path + "/draft-metrics").json()["attempts"] == attempts
        state = note.json()["session"]
        question = client.post(path + "/interactions", headers=key(), json={
            "interaction_type": "question", "content": "为什么采用当前方案？",
            "expected_input_version": state["input_version"], "expected_state_version": state["state_version"],
        })
        assert question.status_code == 200 and question.json()["decision"]["ok"], question.text
        state = client.get(path).json()
        assert state["input_version"] == 1 and state["active_draft"] == candidate
        assert not client.get(path + "/changes").json()["items"]
        assert not client.get(path + "/impact-reports").json()["items"]
        report = check(client, path, state)
        assert sign(client, path, state)["decision"]["ok"]
        assert client.get(path + "/export").json()["product_name"] == name
        signed = client.get(path).json()
        prepared = act(client, endpoint(path, signed), signed, report)
        assert prepared.status_code == 200, prepared.text


def test_local_working_name_patch_skips_execution_graph(database, monkeypatch):
    name, modules, criterion = "计数器", ["计数"], "点击加一后显示当前计数加一。"
    use_fixture_provider(monkeypatch, modules, criterion)
    with TestClient(create_app(database)) as client:
        path, state = open_design(client, create_project(client, name), name, modules, criterion)
        work = state["initial_draft"]
        proposal = client.post(path + "/changes", headers=key(), json={
            "source": "requirement_change", "scope": "local",
            "target": {"kind": "working_draft", "item_id": "@product_name"},
            "description": "将产品名称改为桌面计数器", "base_draft_id": work["draft_id"],
            "base_revision": work["revision"], "input_version": state["input_version"],
            "expected_state_version": state["state_version"], "analysis_required": True,
        })
        assert proposal.status_code == 201, proposal.text
        url = path + "/changes/" + proposal.json()["change_id"]
        version = {"expected_state_version": state["state_version"]}
        report = client.post(url + "/impact", headers=key(), json=version)
        assert report.status_code == 200 and report.json()["usage"]["model_calls"] == 0, report.text
        confirmed = client.post(f"{url}/impact/{report.json()['report_id']}/actions",
                                headers=key(), json={**version, "action": "confirm"})
        assert confirmed.status_code == 200, confirmed.text
        response = client.post(url + "/patches/generate", headers=key(), json=version)
        assert response.status_code == 201 and response.json()["preview"]["can_merge"], response.text
        assert client.get(url + "/execution").json()["plan"] is None
        applied = apply(client, url, state, response.json())
        assert applied.status_code == 200 and applied.json()["decision"]["ok"], applied.text
        current = client.get(path).json()
        updated = current["initial_draft"]["working_draft"]["content"]
        assert updated["product_name"] == "桌面计数器"
        assert updated["modules"] == work["working_draft"]["content"]["modules"]
        assert current["input_version"] == state["input_version"]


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
            assert not scoped.get("module_topic")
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
            from backend.discussions.project_design import markdown
            package = {**candidate, "design": json.loads(files.read(prefix + "design.json"))}
            modules = [json.loads(files.read(prefix + file))["module"] for file in manifest["module_paths"].values()]
            assert md.splitlines().count("## 模块") == int(bool(modules))
            for module in modules:
                assert md.splitlines().count(f"### {module['name']} · {module['id']}") == 1
            assert "## 模块" not in markdown({**package, "spec": spec, "modules": []}).splitlines()
            if modules:
                other = dict(modules[0], id="same-name", depends_on=[modules[0]["id"]])
                sample = markdown({**package, "spec": spec, "modules": [modules[0], other]})
                assert sample.splitlines().count("## 模块") == 1
                assert f"### {other['name']} · same-name" in sample and f"依赖 · {modules[0]['id']}" in sample
            with ZipFile(BytesIO(client.get(url + "/archive").content)) as repeated:
                assert repeated.read(prefix + "project-spec.md").decode() == md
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
                return ProviderResponse(content="{", finish_reason="length",
                                        usage=TokenUsage(prompt_tokens=100, completion_tokens=1, total_tokens=101))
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


@pytest.mark.parametrize("outcome", ["resolved", "blocked", "decision", "invalid_reference"])
def test_counter_design_review_converges_and_preserves_handoff(database, monkeypatch, outcome):
    name, names = "计数器", ["计数"]
    criterion = "点击加一后显示原计数加一，点击重置后显示 0。"
    use_fixture_provider(monkeypatch, names, criterion)
    base = SimulationProvider.complete
    focused = []
    question = "重置后是否保留历史计数？"

    class CounterPlanningProvider(FixtureProvider):
        async def complete_json(self, *, messages, **kwargs):
            material = json.loads(messages[1]["content"])
            ids = [item["id"] for item in material["spec"]["requirements"]]
            task = load_fixture("course-selection")["tasks"][0]
            task.update(name="实现并验收计数功能", description="验证加一和重置。",
                        source_requirement_ids=ids, inputs=[{"kind": "spec", "requirement_id": rid} for rid in ids])
            return ProviderResponse(content=json.dumps({
                "schema_version": "1.0", "tasks": [task], "blocking_questions": [],
            }), finish_reason="stop")

    @asynccontextmanager
    async def planning_provider(settings, mode, fixture):
        yield CounterPlanningProvider(fixture_id=fixture, fixtures={
            fixture: ProviderResponse(content="{}", finish_reason="stop"),
        })

    async def complete(self, request, messages):
        result = await base(self, request, messages)
        body = json.loads(result.content)
        if request.kind == "draft" and not request.draft:
            target = body["content"]["requirements"][0]
            target.update(text=criterion, kind=" Functional ", priority=" MUST ", acceptance_criteria=[])
            body["requirement_scopes"][target["id"]]["module_ids"] = [
                "UNKNOWN-COUNTER-MODULE" if outcome == "invalid_reference"
                else working_module_id(request.session_id, names[0]).lower() + " ",
            ]
            target["id"] = f" {target['id']} "
        if request.kind == "draft" and request.draft:
            focused.append(request.revision_focus)
            target = request.revision_focus[0]
            issue = next(item for item in request.issues if item.issue_id == "COUNTER-ACCEPTANCE")
            response_seq = max(issue.source_seqs)
            body["content"] = {"requirements": [{"id": target, "acceptance_criteria": [
                criterion, "连续点击两次加一后重置，显示 0。" if request.draft.revision == 1 else "重置后点击加一显示 1。",
            ]}]}
            body["source_map"] = {target: sorted({*request.draft.source_map[target], response_seq})}
        if request.kind == "review":
            target = next(iter(request.draft.source_map))
            assert request.draft.content["requirements"][0]["acceptance_criteria"][0] == criterion
            finding = dict(issue_id="COUNTER-ACCEPTANCE", target_item=target, severity="blocking",
                           owner_role="product", status="open", description="重置后的计数行为需要具体验收。",
                           closure_condition="给出重置后的计数状态及可观察结果。", source_seqs=[1])
            body.update(verdict="REVISE", findings=[finding], questions=[])
            if outcome == "decision":
                body.update(verdict="NEEDS_INPUT", questions=[question],
                            question_options={question: ["只清零当前计数", "清零并移除历史计数"]})
            if outcome == "resolved" and request.draft.revision > 1:
                proof = max(request.draft.source_map[target])
                assert proof > 1
                body["findings"] = [{**finding, "status": "closed", "source_seqs": [proof]},
                                    {**finding, "issue_id": "COUNTER-COPY", "severity": "advisory",
                                     "description": "可简化重置按钮文案。"}]
        return Completion(json.dumps(body, ensure_ascii=False), result.usage)

    monkeypatch.setattr(SimulationProvider, "complete", complete)
    with TestClient(create_app(database, planning_provider_factory=planning_provider)) as client:
        pid = create_project(client, name)
        path, state = open_design(client, pid, name, names, criterion)
        state = start_discussion(client, path, state)
        draft = state["active_draft"]
        if outcome == "invalid_reference":
            assert draft is None
            assert not state["reviews"]
            assert any(item["error_code"] == "invalid_output" for item in state["participants"])
            return
        assert draft["content"]["requirements"][0]["module_ids"] == [working_module_id(state["id"], names[0])]
        if outcome == "decision":
            assert not focused
            assert state["clarification"]["questions"] == [question]
            assert draft["delivery_status"] == "blocked_review"
            return
        assert not state["clarification"]
        assert all(focused)
        if outcome == "blocked":
            assert len(focused) == 2
            assert [item["verdict"] for item in state["reviews"]] == ["revise"] * 3
            assert draft["delivery_status"] == "blocked_review"
            assert not sign(client, path, state)["decision"]["ok"]
            return
        assert len(focused) == 1
        assert state["reviews"][-1]["verified_findings"][0]["issue_id"] == "COUNTER-ACCEPTANCE"
        assert draft["delivery_status"] == "ready"
        report = check(client, path, state)
        signed = sign(client, path, state)
        assert signed["decision"]["ok"], signed
        handoff_url = endpoint(path, signed["session"])
        prepared = act(client, handoff_url, signed["session"], report)
        assert prepared.status_code == 200, prepared.text
        forwarded = act(client, handoff_url, signed["session"], report, action="submit", expected_revision=0)
        assert forwarded.status_code == 200, forwarded.text
        planning = forwarded.json()["submission"]["planning"]["input_path"]
        planning_input = client.get(planning).json()
        assert planning_input["spec_content"]["product_name"] == name
        project = f"/api/v1/projects/{pid}"
        job = run_job(client, project, planning_input["revision"], fixture="campus")
        assert await_status(client, project, job)["status"] == "SUCCEEDED"


def test_independent_module_blocker_prevents_signoff_and_reviews_run_in_parallel(database, monkeypatch):
    name, names, criterion = CASES[-1]
    use_fixture_provider(monkeypatch, names, criterion)
    base = SimulationProvider.complete
    active = maximum = 0

    async def complete(self, request, messages):
        nonlocal active, maximum
        assert ":topic:" not in request.logical_task_id
        if request.kind == "review" and ":module:" in request.logical_task_id:
            active += 1
            maximum = max(active, maximum)
            try:
                await asyncio.sleep(0.01)
                result = await base(self, request, messages)
            finally:
                active -= 1
        else:
            result = await base(self, request, messages)
        if request.kind == "review" and request.issues:
            body = json.loads(result.content)
            body.update(verdict="REVISE", findings=[{
                "issue_id": issue.issue_id, "severity": issue.severity, "source_seqs": issue.source_seqs,
                "description": issue.description, "owner_role": issue.owner_role, "target_item": issue.target_item,
                "closure_condition": issue.closure_condition, "status": "open",
            } for issue in request.issues])
            return Completion(json.dumps(body, ensure_ascii=False))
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


@pytest.mark.parametrize("change_kind, expected", [
    ("rename", 1), ("isolated", 2), ("broken", 5), ("model", 5), ("missing", 5),
])
def test_rename_reuses_verified_modules(database, monkeypatch, change_kind, expected):
    from backend.discussions import agent_execution
    from test_spec_patch import app_plan, generate
    name, names, criterion = CASES[1]
    use_fixture_provider(monkeypatch, names, criterion)
    original = SimulationProvider.complete
    calls = []

    async def counted(self, request, messages):
        if request.kind == "review":
            calls.append(request.logical_task_id)
        return await original(self, request, messages)

    # Change the child snapshot before serialization so both module and global
    # reviewers receive the same evidence. Never change the parent or a sent prompt.
    review_context = agent_execution.review_context

    def revised_context(session, draft):
        context = review_context(session, draft)
        if (draft.patch_metadata or {}).get("review_scope") == "targeted":
            module = context["module_details"][-1]
            if change_kind == "isolated":
                module["text"] += "核对出处。"
            elif change_kind == "broken":
                module["depends_on"] = ["unknown"]
            elif change_kind == "missing":
                module["source_seqs"] = []
        return context

    monkeypatch.setattr(agent_execution, "review_context", revised_context)
    monkeypatch.setattr(SimulationProvider, "complete", counted)
    with TestClient(create_app(database)) as client:
        path, state = open_design(client, create_project(client, name), name, names, criterion)
        state = start_discussion(client, path, state)
        assert len(calls) == 5
        calls.clear()
        if change_kind == "model":
            monkeypatch.setattr(SimulationProvider, "model", "different-model", raising=False)
        change = app_plan(client, path, state, "将产品名称改为知识助手")
        patch = generate(client, change, state)
        assert not calls
        assert apply(client, change, state, patch).status_code == 200
        revised = client.get(path).json()
        assert revised["status"] == "awaiting_confirmation"
        assert len(calls) == expected and calls[-1].endswith(":agent:review")
        url = path + "/drafts/" + revised["active_draft"]["draft_id"] + "/design-package"
        assert len(client.get(url).json()["review"]["module_reviews"]) == 4


def test_removed_requirements_are_unlinked_only_from_inherited_decisions():
    from backend.discussions.project_design import retain_design_links

    parent = {"requirements": [{"id": "old"}, {"id": "kept"}], "design_decisions": [
        {"id": "A", "requirement_ids": ["old", "kept"]},
        {"id": "B", "requirement_ids": ["old"]},
    ]}
    revision = {"requirements": [{"id": "kept"}], "design_decisions": [
        {"id": "A", "requirement_ids": []}, {"id": "C", "requirement_ids": ["old"]},
    ]}
    result = retain_design_links(revision, parent, {"A"})
    assert {d["id"]: d["requirement_ids"] for d in result["design_decisions"]} == {
        "A": ["kept"], "B": [], "C": ["old"],
    }
    assert parent["design_decisions"][0]["requirement_ids"] == ["old", "kept"]
