from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, install
from backend.initial_drafts.delivery import conflicting_delivery_formats, delivery_values, merge_delivery_constraints
from backend.initial_drafts.policy import DraftPolicy
from spec_handoff.schema import check_content
from test_spec_patch import app_plan, apply, generate, key, sign


@pytest.fixture
def delivery_room(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DISCUSSION_INITIAL_CONSTRAINTS", "[]")
    service = build_service(tmp_path / "delivery.sqlite3")
    app = FastAPI()
    install(app, service, with_agents=True, with_export=True)
    with TestClient(app) as client:
        yield client, service


def open_room(client, idea, project_id=None):
    response = client.post(f"/api/v1/projects/{project_id or uuid4()}/discussions", json={"idea": idea}, headers=key())
    assert response.status_code == 201, response.text
    path = f"/api/v1/discussions/{response.json()['id']}"
    return path, client.get(path).json()


def start_discussion(client, path, state):
    result = client.post(path + "/actions", headers=key(), json={
        "type": "run_agents", "expected_state_version": state["state_version"], "payload": {},
    })
    assert result.status_code == 200, result.text
    # Recovery may claim the run before the HTTP background task.
    deadline = monotonic() + 12
    state = client.get(path).json()
    while state["status"] in {"discussing", "reviewing"}:
        if any(p["status"] == "failed" for p in state["participants"]):
            break  # Negative cases inspect the validation error instead of signing.
        assert monotonic() < deadline, state
        sleep(0.05)
        state = client.get(path).json()
    return state


@pytest.mark.parametrize(("idea", "expected"), [
    ("我想开发一个能帮助大学生管理学习任务的软件。", {}),
    ("开发一个离线运行的 Windows 个人记账软件，最终希望得到一个 EXE 文件。", {
        "delivery-platform": "Windows", "delivery-artifact": "EXE", "delivery-environment": "离线运行",
    }),
    ("开发一个安卓手机上的课程表应用，最终生成 APK。", {"delivery-platform": "安卓", "delivery-artifact": "APK"}),
    ("开发一个简单的桌面计算器。", {}),
])
def test_initial_outline_remains_optional_and_confirmed_values_have_evidence(delivery_room, idea, expected):
    client, service = delivery_room
    path, state = open_room(client, idea)
    assert state["awaiting_draft_direction"]
    assert state["active_draft"] is None
    content = state["initial_draft"]["working_draft"]["content"]
    actual = {item["id"]: item["text"] for item in content["constraints"] if item["id"].startswith("delivery-")}
    assert actual == expected
    for item in content["constraints"]:
        if item["id"] in actual:
            assert item["source_seqs"] == [1] and item["origin"] == "user"
            assert item["text"] in idea
    assert len(service.draft_metrics(state["id"])["attempts"]) == 1
    state = start_discussion(client, path, state)
    assert state["active_draft"], state
    assert {row["role"] for row in service.draft_metrics(state["id"])["attempts"]} >= {"host", "architect"}
    assert not content["external_dependencies"]
    candidate = state["active_draft"]["content"]
    if "delivery-artifact" in expected:
        assert f"交付形式：{expected['delivery-artifact']}" in candidate["delivery_requirements"]
    if expected.get("delivery-environment"):
        assert "运行环境：离线运行" in candidate["technical_constraints"]


@pytest.mark.parametrize("kind", ["working_draft", "candidate"])
def test_platform_change_uses_existing_patch_and_preserves_baseline(delivery_room, kind):
    client, _ = delivery_room
    path, state = open_room(client, "名称：会议室预约。用户：行政人员。目标：预约不得冲突。开发 Windows 桌面软件，最终生成 EXE。")
    assert state["awaiting_draft_direction"]
    if kind == "candidate":
        state = start_discussion(client, path, state)
        receipt = sign(client, path, state)
        assert receipt["decision"]["ok"], receipt["decision"]
        state = client.get(path).json()
        old_id = state["active_draft"]["draft_id"]
        signed = client.get(path + "/export", params={"draft_id": old_id}).content
    approval = ["delivery-platform", "delivery-artifact"] if kind == "working_draft" else []
    url = app_plan(client, path, state, "将 Windows 应用改为 Android 应用，交付形式：APK", kind=kind, constraints=approval)
    report = client.get(url + "/impact").json()["items"][0]
    assert {item["object_id"] for item in report["directly_affected"]} == set(approval or ["delivery_requirements"])
    patch = generate(client, url, state)
    assert patch["preview"]["can_merge"], patch["preview"]
    assert client.get(path).json()["active_draft"] == state["active_draft"]
    result = apply(client, url, state, patch)
    assert result.status_code == 200, result.text
    updated = client.get(path).json()
    if kind == "candidate":
        previous = state["active_draft"]["content"]
        current = updated["active_draft"]["content"]
        assert updated["active_draft"]["parent_id"] == old_id
        assert current["requirements"] == previous["requirements"]
        assert current["delivery_requirements"][:2] == ["目标平台：Android 应用", "交付形式：APK"]
        assert client.get(path + "/export", params={"draft_id": old_id}).content == signed
        assert not check_content(client.get(path + "/export", params={"draft_id": old_id}).json())
    else:
        previous = state["initial_draft"]["working_draft"]["content"]
        current = updated["initial_draft"]["working_draft"]["content"]
        assert current["modules"] == previous["modules"]
        assert current["business_flows"] == previous["business_flows"]
        values = {item["id"]: item["text"] for item in current["constraints"]}
        assert values["delivery-platform"] == "Android 应用" and values["delivery-artifact"] == "APK"


def test_exploration_and_revised_evidence():
    assert not delivery_values("比较 Android 应用与 Windows 桌面软件，是否需要 APK？")
    assert delivery_values("目标平台：Linux；技术栈：Python + PySide；构建要求：无需管理员权限") == {
        "platform": "Linux", "stack": "Python + PySide", "build": "无需管理员权限",
    }
    first = merge_delivery_constraints([SimpleNamespace(seq=1, text="目标平台：Windows；交付形式：EXE")], ())
    second = merge_delivery_constraints([SimpleNamespace(seq=3, text="目标平台：Android；交付形式：待定")], first)
    assert [(item.id, item.text, item.source_seqs) for item in second] == [("delivery-platform", "Android", (3,))]
    assert [item.text for item in first] == ["Windows", "EXE"]
    policies = [DraftPolicy(target_depth=depth) for depth in ("outline", "structured", "detailed", "handoff_ready")]
    assert len({policy.plan().requirements for policy in policies}) == 4


def test_delivery_change_requires_version_bound_approval(delivery_room):
    from dataclasses import replace
    from backend.discussions.errors import ApiError
    from backend.discussions.project_design import assemble

    client, service = delivery_room
    path, state = open_room(client, "名称：离线记账。用户：个人用户。目标：保存有效金额并显示当前余额。目标平台：Android；交付形式：APK。")
    state = start_discussion(client, path, state)
    url = app_plan(client, path, state, "将 Android 应用改为 Web 应用，交付形式：网页应用")
    assert apply(client, url, state, generate(client, url, state)).status_code == 200
    session, _ = service._load(state["id"])
    draft = session.current_draft
    for override in ({"user_approval_seq": 1}, {"review_focus": ["product_name"]}):
        altered = replace(draft, patch_metadata={**draft.patch_metadata, **override})
        with pytest.raises(ApiError, match="delivery-platform"):
            assemble(session, altered)
    conflicting = replace(draft, content={**draft.content, "delivery_requirements": [
        *draft.content["delivery_requirements"], "目标平台：Windows"]})
    with pytest.raises(ApiError, match="delivery-platform"):
        assemble(session, conflicting)


@pytest.mark.parametrize("text", [
    "不打算生成 APK。", "不排除生成 APK。", "客户确认后，生成 APK。",
    "以下仅为备选方案。生成 APK。", "并非不需要生成 APK。", "生成 APK 的要求已取消。",
])
def test_context_does_not_promote_artifact(text):
    assert not delivery_values(text).get("artifact")


def test_targeted_withdrawal_and_context_reset():
    from backend.initial_drafts.delivery import quoted_mandate
    assert not quoted_mandate("必须生成 APK", "以下仅为备选方案。必须生成 APK。")
    assert delivery_values("以下仅为备选方案。生成 APK。当前必须生成 EXE。") == {"artifact": "EXE"}
    assert delivery_values("首版不生成 APK，只交付 Web 应用。") == {"platform": "Web"}
    initial = SimpleNamespace(seq=1, text="目标平台：Android。必须生成 APK。")
    old = merge_delivery_constraints([initial], ())
    assert {c.text: c.source_seqs for c in old} == {"Android": (1,), "APK": (1,)}
    for text in ("不排除生成 APK。", "生成 EXE 的要求已取消。", "如果生成 APK 的要求已取消。"):
        assert merge_delivery_constraints([SimpleNamespace(seq=2, text=text)], old) == old
    result = merge_delivery_constraints([SimpleNamespace(seq=2, text="生成 APK 的要求已取消。")], old)
    assert [c.text for c in result] == ["Android"]
    assert not delivery_values("必须生成 APK。生成 APK 的要求已取消。")
    assert delivery_values("生成 APK 的要求已取消。当前必须生成 APK。") == {"artifact": "APK"}


@pytest.mark.parametrize(("edits", "conflict"), [
    (["以下为备选方案：\n交付形式：仅 APK。"], False),
    (["如果改用手机，交付形式：仅 APK。"], False),
    (["生成 EXE 的要求已取消。", "交付形式：仅 APK。"], False),
    (["交付形式：仅 APK。生成 APK 的要求已取消。"], False),
    (["生成 EXE 的要求已取消。当前必须生成 EXE。", "交付形式：仅 APK。"], True),
    (["如果生成 EXE 的要求已取消。", "交付形式：仅 APK。"], True),
    (["交付形式：仅 MSI。"], True),
    (["生成 EXE 的要求已取消。交付形式：仅 EXE。", "交付形式：仅 APK。"], True),
    (["交付形式：仅 AAB。", "打包 AAB 的要求已撤销。"], False),
])
def test_host_exclusive_delivery_uses_current_choices_only(edits, conflict):
    messages = [SimpleNamespace(seq=n, text=text, kind=SimpleNamespace(value="user_input"),
                                substantive=True, replaces_answer_seq=None, reply_to_seq=None,
                                clarification_questions=())
                for n, text in enumerate(["交付形式：仅 EXE。", *edits], 1)]
    assert conflicting_delivery_formats(messages) is conflict


def test_withdrawn_exclusive_artifact_is_not_carried_into_host_constraints():
    messages = [SimpleNamespace(seq=1, text="交付形式：仅 EXE。"), SimpleNamespace(seq=2, text="生成 EXE 的要求已取消。")]
    assert not merge_delivery_constraints(messages, ())
    assert "artifact" not in delivery_values("交付形式：仅 EXE。生成 EXE 的要求已取消。")


def test_repeated_platform_label_allows_sentence_terminator_only():
    from discussion_orchestration.delivery_constraints import effective_constraints

    session = SimpleNamespace(drafts=[], messages=[])
    draft = SimpleNamespace(patch_metadata=None, content={
        "delivery_requirements": ["目标平台：Web"], "technical_constraints": ["目标平台：Web。"]})
    rows = [{"id": "delivery-platform", "text": "Web", "origin": "user", "source_seqs": [1]}]
    assert effective_constraints(session, draft, rows)[0]["source_seqs"] == [1]
    for value in ("Android。", "Web。仅支持 Windows", "Web."):
        draft.content["technical_constraints"] = ["目标平台：" + value]
        with pytest.raises(ValueError, match="delivery-platform"):
            effective_constraints(session, draft, rows)


def test_compound_delivery_labels_retain_each_constraint_and_reject_conflicts():
    from discussion_orchestration.delivery_constraints import delivery_lines, effective_constraints

    content = {"delivery_requirements": ["目标平台：Web", "交付形式：可部署 Web 应用"],
               "technical_constraints": ["目标平台：Web；交付形式：可部署 Web 应用。"]}
    rows = [{"id": "delivery-" + key, "text": text, "origin": "user", "source_seqs": [1]}
            for key, text in (("platform", "Web"), ("artifact", "可部署 Web 应用"))]
    session = SimpleNamespace(drafts=[], messages=[])
    draft = SimpleNamespace(patch_metadata=None, content=content)
    assert [kind for kind, *_ in delivery_lines(content)] == ["platform", "artifact"] * 2
    assert len(effective_constraints(session, draft, rows)) == 2
    for suffix in ("交付形式：APK", "目标平台：Windows", "仅限 Linux"):
        content["technical_constraints"] = ["目标平台：Web；" + suffix]
        with pytest.raises(ValueError):
            effective_constraints(session, draft, rows)


def test_supplied_runtime_list_is_not_a_second_approved_stack():
    from backend.initial_drafts.delivery import candidate_delivery_fields
    from discussion_orchestration.delivery_constraints import validate_candidate_delivery

    base = "公司内网单机 Linux 服务器"
    terms = "Python 3.11 和 SQLite，桌面 Chrome 浏览器"
    entry = SimpleNamespace(target_id="delivery-environment", content={"text": base, "source_seqs": [1]})
    rows = [{"id": entry.target_id, "text": base}]
    source = SimpleNamespace(role="user", seq=1, text=f"运行环境：{base}，{terms}。仅实现上述功能。")
    content = {"technical_constraints": ["技术栈：Python 3.11 和 SQLite", "禁止外网。"]}
    original = candidate_delivery_fields(content, [entry], [source])
    with pytest.raises(ValueError, match="delivery-stack"):
        validate_candidate_delivery(original, rows)
    result = candidate_delivery_fields(content, [entry], [source], initial_contract=True)
    validate_candidate_delivery(result, rows)
    assert result["technical_constraints"] == [f"运行环境：{base}", "禁止外网。", f"运行环境补充：{terms}"]
    assert content["technical_constraints"][0].startswith("技术栈：")
    empty = candidate_delivery_fields({}, [entry], [source], initial_contract=True)
    assert empty["technical_constraints"][-1] == f"运行环境补充：{terms}"
    repeated = {"delivery_requirements": [f"运行环境：{base}，{terms}。", "仅内部员工使用。"],
                "technical_constraints": [base + "。", "Python 3.11 和 SQLite。", "桌面 Chrome 浏览器。",
                                          "桌面 Chrome 浏览器不得访问外网。"]}
    projected = candidate_delivery_fields(repeated, [entry], [source], initial_contract=True)
    assert projected["technical_constraints"] == [
        f"运行环境：{base}", "桌面 Chrome 浏览器不得访问外网。", f"运行环境补充：{terms}",
    ]
    assert projected["delivery_requirements"] == ["仅内部员工使用。"]
    assert candidate_delivery_fields(projected, [entry], [source], initial_contract=True) == projected
    for line in ("技术栈：Python 3.12 和 SQLite", "技术栈：Python 3.11", "技术栈：Python 3.11 和 SQLite；技术栈：Redis"):
        with pytest.raises(ValueError, match="delivery-stack"):
            validate_candidate_delivery(candidate_delivery_fields(
                {"technical_constraints": [line]}, [entry], [source], initial_contract=True), rows)
    for message in (SimpleNamespace(role="user", seq=2, text=source.text),
                    SimpleNamespace(role="architect", seq=1, text=source.text),
                    SimpleNamespace(role="user", seq=1, text=f"运行环境：{base}，如果可行，{terms}。"),
                    SimpleNamespace(role="user", seq=1, text=f"运行环境：{base}，{terms}。改用其他方案。")):
        with pytest.raises(ValueError, match="delivery-stack"):
            validate_candidate_delivery(candidate_delivery_fields(content, [entry], [message], initial_contract=True), rows)


def test_duplicate_environment_preserves_only_sourced_detail():
    from backend.initial_drafts.delivery import candidate_delivery_fields

    entry = SimpleNamespace(target_id="delivery-environment", content={"text": "桌面 Chrome", "source_seqs": [1]})
    message = SimpleNamespace(role="user", seq=1, text="运行环境：桌面 Chrome，固定 localhost 静态站点，无外网。")
    conflict = "运行环境：桌面 Chrome，改用联网。"
    content = {"delivery_requirements": [message.text, conflict]}
    result = candidate_delivery_fields(content, [entry], [message])
    assert result["technical_constraints"] == ["运行环境：桌面 Chrome"]
    assert result["delivery_requirements"] == ["运行环境为桌面 Chrome，固定 localhost 静态站点，无外网。", conflict]
    assert content["delivery_requirements"][0] == message.text
    message.seq = 2
    assert candidate_delivery_fields(content, [entry], [message])["delivery_requirements"] == content["delivery_requirements"]


def test_inherited_delivery_conflict_blocks_readiness_before_confirmation(delivery_room):
    from dataclasses import replace
    from discussion_orchestration.validation import draft_delivery_problem

    client, service = delivery_room
    path, state = open_room(client, "名称：预约。用户：员工。目标：预约会议室。目标平台：Web；交付形式：可部署 Web 应用。")
    state = start_discussion(client, path, state)
    session, meta = service._load(state["id"])
    draft = session.current_draft
    assert not draft_delivery_problem(session, draft)
    invalid = {**draft.content, "technical_constraints": [*draft.content["technical_constraints"], "目标平台：Android"]}
    session.drafts[-1] = replace(draft, content=invalid)
    gate = service._render(session, meta)["signoff_readiness"]
    assert not gate["can_sign"]
    assert any("delivery-platform" in item["summary"] for item in gate["blockers"])


def test_joined_environment_details_require_same_active_user_sentence():
    from backend.initial_drafts.delivery import candidate_delivery_fields
    from discussion_orchestration.delivery_constraints import validate_candidate_delivery

    row = {"id": "delivery-environment", "text": "桌面 Chrome", "source_seqs": [1]}
    entry = SimpleNamespace(target_id=row["id"], content=row)
    prefix = "运行环境：桌面 Chrome，固定 localhost 静态站点，无外网"
    message = SimpleNamespace(role="user", seq=1, text=prefix + "，交付单文件，不发起外部请求。")
    content = {"delivery_requirements": [prefix + "且页面不发起外部请求。"]}
    result = candidate_delivery_fields(content, [entry], [message])
    validate_candidate_delivery(result, [row])
    assert result["delivery_requirements"] == ["运行环境为桌面 Chrome，固定 localhost 静态站点，无外网且页面不发起外部请求。"]
    for tail in ("，发起外部请求。", "。不发起外部请求。", "，若用户要求离线，不发起外部请求。", "，建议不发起外部请求。"):
        message.text = prefix + tail
        with pytest.raises(ValueError, match="delivery-environment"):
            validate_candidate_delivery(candidate_delivery_fields(content, [entry], [message]), [row])


@pytest.mark.parametrize("lines", [
    ["技术栈：Python 3.11, SQLite, 桌面 Chrome 浏览器"],
    ["运行环境：Python 3.11", "运行环境：SQLite", "运行环境：桌面 Chrome 浏览器"],
])
def test_runtime_terms_can_be_regrouped_only_as_the_complete_supplied_list(lines):
    from backend.initial_drafts.delivery import candidate_delivery_fields
    from discussion_orchestration.delivery_constraints import validate_candidate_delivery

    base, terms = "内网 Linux 服务器", "Python 3.11 和 SQLite，桌面 Chrome 浏览器"
    entry = SimpleNamespace(target_id="delivery-environment", content={"text": base, "source_seqs": [1]})
    rows = [{"id": entry.target_id, "text": base}]
    source = SimpleNamespace(role="user", seq=1, text=f"运行环境：{base}，{terms}。")

    def check(values):
        raw = {"delivery_requirements": ["运行环境：" + base, *values, "无外部依赖。"]}
        result = candidate_delivery_fields(raw, [entry], [source], initial_contract=True)
        validate_candidate_delivery(result, rows)
        return result

    result = check(lines)
    assert result["technical_constraints"] == ["运行环境：" + base, "运行环境补充：" + terms]
    assert "无外部依赖。" in result["delivery_requirements"]
    for changed in (["技术栈：Python 3.11, SQLite"], ["运行环境：Python 3.11"],
                    [s.replace("3.11", "3.12") for s in lines], [*lines, "技术栈：Redis"]):
        with pytest.raises(ValueError):
            check(changed)
