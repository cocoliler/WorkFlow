import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider
from backend.discussions.gap_service import _recommended_answers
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
    assert engineering_acceptance("点击一次显示 1，随后快速再点击两次必须显示 3。")
    assert not engineering_acceptance("点击后快速显示结果。")
    assert engineering_acceptance("快速连续点击后界面展示最后一次被接受的结果，不排队回放旧结果。")
    assert engineering_acceptance("注入固定序列时，输出为预期整数且覆盖 1–6。")
    assert not engineering_acceptance("展示符合预期。")
    assert engineering_acceptance("页面仅提供完成一次点击换算所需的文本框与换算按钮。")
    assert not engineering_acceptance("页面提供换算功能。")
    assert engineering_acceptance("交付物只有一个 index.html，CSS 与 JavaScript 均位于该文件内。")
    assert engineering_acceptance("压缩包中仅包含 2 个文件。")
    assert not engineering_acceptance("交付物只有一个功能。")
    assert not engineering_acceptance("验证 FR-01")
    assert not engineering_acceptance("完成目标：输入后显示金额")
    assert engineering_acceptance("提交两个冲突预约时，系统拒绝第二个预约。")


@pytest.mark.parametrize("delivery,accepted", [("交付单页网页，打开即可使用。", True),
                                               ("交付单人使用的离线习惯打卡Web应用，包含习惯管理、今日打卡。", True),
                                               ("提供离线记账 Web 应用。", True),
                                               ("目标平台：Web", False),
                                               ("不交付离线记账 Web 应用。", False),
                                               ("交付习惯打卡Web应用的截图。", False),
                                               ("考虑交付离线记账 Web 应用。", False),
                                               ("交付一个可离线查阅的静态网页。", True),
                                               ("交付可在移动端使用的网页。", True),
                                               ("提交可直接访问的网页文件。", True),
                                               ("提供静态网页截图。", False),
                                               ("不提交静态网页文件。", False),
                                               ("交付单页网页的设计说明。", False),
                                               ("如果有时间，交付一个独立的网页。", False),
                                               ("考虑交付单页网页。", False), ("不交付单页网页。", False)])
def test_web_artifact_requires_explicit_delivery(delivery, accepted):
    from backend.discussions.spec_gaps import _engineering_checks

    session = SimpleNamespace(working_base_of=lambda draft: None, messages=[])
    draft = SimpleNamespace(based_on_working_draft_id=None, source_seqs=(1,), scorecard_id=None)
    results = {}
    def present(config, scope, value, **kwargs):
        results[config.rule_id] = value
    _engineering_checks(session, draft, {"delivery_requirements": ["目标平台：Web", delivery]}, {}, present)
    assert results["engineering.artifact"] is accepted


def test_delivery_answers_accept_compact_input_without_inventing_an_artifact():
    from backend.discussions.gap_service import _delivery_answer
    from backend.initial_drafts.delivery import delivery_values

    def parse(text):
        return delivery_values(_delivery_answer("engineering.artifact", text))

    assert parse("目标平台：Web交付形式：源代码") == {"platform": "Web", "artifact": "源代码"}
    assert parse("源代码") == {"artifact": "源代码"}
    assert parse("目标平台：Web") == {"platform": "Web"}
    assert not parse("是否交付源码？").get("artifact")


def test_acceptance_recommendations_preserve_existing_behavior_and_skip_missing_results():
    requirements = [
        "系统应提供单页网页，页面中包含一个数字显示和一个「+1」按钮。",
        "验收按一份统一清单一次判定：初始 0、单次点击为 1、连续点击两次为 2、可见界面仅数字与按钮、无脚本首屏为 0。",
        "快速连续点击「+1」按钮时逐次累加计数，不做节流或点击合并。",
        "用户点击按钮。",
    ]
    draft = SimpleNamespace(content={"requirements": [
        {"id": f"FR-{i}", "kind": "functional", "priority": "must", "text": text}
        for i, text in enumerate(requirements, 1)
    ]})
    report = SimpleNamespace(gaps=[
        SimpleNamespace(gap_id=str(i), rule_id="engineering.acceptance", target_object_refs=(f"FR-{i}",))
        for i in range(1, 5)
    ])
    options = _recommended_answers(draft, report)
    assert set(options) == {"1", "2", "3"}
    # Suggestions must preserve the original evidence, including how the action is performed.
    assert options == {str(i): text for i, text in enumerate(requirements[:3], 1)}
    assert all(engineering_acceptance(text) for text in options.values())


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


def room(client, monkeypatch, *, acceptance=True, idea=IDEA, advisory_review=False, review_target='requirement', project_id=None,
         criteria="输入有效金额 20 元并保存后，界面显示包含该笔金额的余额。"):
    raw = SimulationProvider.complete

    async def complete(self, request, messages):
        result = await raw(self, request, messages)
        if request.kind == "draft" and acceptance:
            data = json.loads(result.content)
            if review_target == "decision":
                data["design_decisions"] = [{"id": "ADR-01", "topic": "记账结果", "conclusion": "显示余额",
                    "rationale": "用户可核对金额", "module_ids": [], "requirement_ids": [data["content"]["requirements"][0]["id"]],
                    "source_seqs": [1], "status": "proposed"}]
            for item in data["content"]["requirements"]:
                item["acceptance_criteria"] = [criteria]
            return Completion(json.dumps(data, ensure_ascii=False), result.usage)
        if request.kind == "review":
            data = json.loads(result.content)
            data.update(verdict="PASS", findings=[], questions=[])
            if advisory_review:
                target = next(iter(request.draft.source_map))
                if review_target == "module":
                    target = request.draft.design_context["module_index"][0]["id"]
                if review_target == "decision":
                    target = "ADR-01"
                data.update(verdict="REVISE", findings=[{
                    "issue_id": "ENGINEERING-ADVISORY", "target_item": target,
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


@pytest.mark.parametrize("inline", [False, True])
def test_engineering_gate_is_separate_and_can_remediate_signed_spec(delivery_room, monkeypatch, inline):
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
    answer = "输入 20 元并保存后，显示包含该笔金额的余额。"
    action_url = path + f"/spec-gaps/{report['report_id']}/actions"
    if inline:
        history = client.get(path + "/spec-gaps", params={"kind": "candidate"}).json()
        assert engineering_acceptance(history["recommended_answers"][gap["gap_id"]])
        invalid = client.post(action_url, headers=key(), json={
            **body, "action": "select", "answers": {suggestion["suggestion_id"]: "点击"},
        })
        assert invalid.status_code == 422
        selected = client.post(action_url, headers=key(), json={
            **body, "action": "select", "answers": {suggestion["suggestion_id"]: answer},
        })
    else:
        answered = client.post(action_url, headers=key(), json={**body, "action": "answer", "answer": answer})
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


def test_signed_spec_rechecks_outdated_engineering_rules_once(delivery_room, monkeypatch):
    from backend.discussions import spec_gaps

    client, _ = delivery_room
    path, state = room(client, monkeypatch)
    url = endpoint(path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    frozen = client.get(path + "/export").content
    assert not client.get(url).json()["handoff_ready"]
    with monkeypatch.context() as legacy:
        rules = spec_gaps.ENGINEERING_RULESET
        legacy.setattr(spec_gaps, "ENGINEERING_RULESET", rules.model_copy(update={"version": rules.version - 1}))
        old = check(client, path, state)
    assert client.get(url).json()["report_id"] is None
    body = {"kind": "candidate", "depth": "handoff_ready", "automatic": True,
            "semantic": False, "expected_state_version": state["state_version"]}
    fresh = client.post(path + "/spec-gaps", headers=key(), json=body).json()
    assert fresh["report_id"] != old["report_id"] and fresh["evaluated"] > 0
    assert fresh["model_calls"] == 0
    assert client.get(url).json()["handoff_ready"]
    again = client.post(path + "/spec-gaps", headers=key(), json=body).json()
    assert again["report_id"] == fresh["report_id"]
    assert client.get(path + "/export").content == frozen


def historical_conflict(client, monkeypatch):
    # Load a pre-guard room so the legacy repair and export path stays covered.
    with monkeypatch.context() as legacy:
        legacy.setattr("backend.initial_drafts.delivery.delivery_conflict", lambda lines: False)
        return room(client, legacy, idea=IDEA.replace("EXE", "APK"))


def test_conflicting_platform_is_rejected_before_new_candidate_freezes(delivery_room):
    client, _ = delivery_room
    path, state = open_room(client, IDEA.replace("EXE", "APK"))
    state = start_discussion(client, path, state)
    assert not state.get("active_draft")
    failures = [p for p in state["participants"] if p.get("error_code")]
    assert any(p["role"] == "host" and p.get("error_code") == "invalid_output"
               and "交付平台" in p["diagnostic"]
               for p in failures), [p.get("diagnostic") for p in failures]


@pytest.mark.parametrize(("idea", "blocked"), [
    (IDEA, set()),
    (IDEA.replace("交付形式：EXE", "交付形式：APK"), {"engineering.compatibility"}),
    ("名称：计算器。用户：个人用户。目标：输入数字后显示和。", {"engineering.platform", "engineering.artifact"}),
])
def test_applicability_and_historical_bundle(delivery_room, monkeypatch, idea, blocked):
    client, _ = delivery_room
    path, state = (historical_conflict(client, monkeypatch) if "engineering.compatibility" in blocked
                   else room(client, monkeypatch, idea=idea))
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


@pytest.mark.parametrize("review_target", ["requirement", "module", "decision"])
def test_advisory_revise_preserves_signoff_and_formal_handoff(delivery_room, monkeypatch, review_target):
    client, _ = delivery_room
    path, state = room(client, monkeypatch, advisory_review=True, review_target=review_target)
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

def test_signed_delivery_targets_survive_rename_and_restart(delivery_room, monkeypatch):
    from backend.discussions.project_design import frozen, markdown, module_view
    from backend.discussions.routes import build_service
    from backend.planning.context import PlanningContext

    client, service = delivery_room
    path, state = room(client, monkeypatch, idea=IDEA.replace("Windows", "Android").replace("EXE", "APK"))
    assert sign(client, path, state)["decision"]["ok"]
    sid = state["id"]
    original = state["active_draft"]["draft_id"]
    signed = client.get(path + "/export", params={"draft_id": original}).content
    original_package = service.repo.read_design_package(sid, original)
    approval = None
    for description in ("将 Android 应用改为 Web 应用，交付形式：本机浏览器可打开的网页应用", "将产品名称改为新记账"):
        state = client.get(path).json()
        url = app_plan(client, path, state, description)
        patch = generate(client, url, state)
        assert patch["preview"]["can_merge"]
        assert apply(client, url, state, patch).status_code == 200
        state = client.get(path).json()
        draft = state["active_draft"]
        if approval is None:
            approval = draft["patch_metadata"]["user_approval_seq"]
        report = check(client, path, state)
        assert sign(client, path, state)["decision"]["ok"]
        state = client.get(path).json()
        handoff = endpoint(path, state)
        response = act(client, handoff, state, report)
        assert response.status_code == 200, response.text
        bundle = client.get(handoff + "/bundle").json()
        restarted = build_service(service.repo.db_path)
        package = frozen(restarted, sid, draft["draft_id"])
        pm = PlanningContext({**bundle, "revision": {"id": draft["draft_id"], "content": bundle["spec_content"],
                             "content_hash": bundle["manifest"]["content_hash"]}}, package, bundle["manifest"]["design_package_hash"])
        for constraints in (pm.global_context()["design"]["constraints"],
                            bundle["engineering_context"]["design_package"]["design"]["constraints"],
                            *(module_view(package, m["id"])["global_constraints"] for m in package["modules"])):
            rows = {r["id"]: (r["text"], r["source_seqs"]) for r in constraints}
            assert rows["delivery-platform"] == ("Web 应用", [approval])
            assert rows["delivery-artifact"] == ("本机浏览器可打开的网页应用", [approval])
        targets = {r["kind"]: r["source_seqs"] for r in bundle["engineering_context"]["delivery_targets"]}
        assert targets["platform"] == targets["artifact"] == [approval]
        assert "目标平台：Web 应用" in pm.global_context()["spec_summary"]["delivery_requirements"]
        assert "delivery-platform · Web 应用" in markdown(package)
        assert "delivery-artifact · 本机浏览器可打开的网页应用" in markdown(package)
        assert client.get(path + "/export", params={"draft_id": original}).content == signed
        assert restarted.repo.read_design_package(sid, original) == original_package


@pytest.mark.parametrize("case", ["missing", "other_session", "later_working", "blocking", "ambiguous"])
def test_engineering_rejects_invalid_review_of_frozen_candidate(delivery_room, monkeypatch, case):
    """Exercise the handoff gate on persisted bad review data from an older validator."""
    from copy import deepcopy
    from dataclasses import replace
    from discussion_orchestration.enums import Severity
    from discussion_orchestration.review_validation import review_problem

    client, service = delivery_room
    path, state = room(client, monkeypatch, advisory_review=True)
    assert sign(client, path, state)["decision"]["ok"]
    sid = state["id"]
    session, meta = service.repo.load_state(sid)
    draft = session.current_draft
    signed = service.repo.get_signed_draft(sid, draft.draft_id)["content_json"]
    package = service.repo.read_design_package(sid, draft.draft_id)
    review = session.review_of(draft.draft_id)
    finding = review.findings[0]
    target = "missing-module"

    if case == "other_session":
        _, foreign = open_room(client, IDEA)
        target = foreign["initial_draft"]["working_draft"]["content"]["modules"][0]["id"]
        assert target not in {m["id"] for m in session.initial_draft.content["content"]["modules"]}
    if case == "later_working":
        old = session.initial_draft
        session.previous_outlines.append(old)
        content = deepcopy(old.content)
        content["revision"] += 1
        from backend.initial_drafts.contracts import working_draft_id
        content["draft_id"] = working_draft_id(sid, draft.input_version, content["revision"])
        target = "only-in-later-working"
        content["content"]["modules"].append({**content["content"]["modules"][0], "id": target})
        session.initial_draft = replace(old, draft_id=content["draft_id"], content=content)
    if case == "ambiguous":
        target = finding.target_item
        linked = session.working_base_of(draft)
        modules = linked.content["content"]["modules"]
        modules.append({**modules[0], "id": target})
    if case == "blocking":
        changed = replace(finding, severity=Severity.BLOCKING)
    else:
        changed = replace(finding, target_item=target)
        probe = replace(review, review_id="new-probe", findings=(changed,))
        assert review_problem(session, draft, probe) is not None
    session.reviews[session.reviews.index(review)] = replace(review, findings=(changed,))
    service.repo.save_after_decision(session, meta["state_version"])
    state = client.get(path).json()
    report = check(client, path, state)
    url = endpoint(path, state)
    view = client.get(url).json()
    if case == "blocking":
        assert not view["review_accepted"]
    else:
        assert any(row["rule_id"] == "relations.invalid" for row in view["blockers"])
    response = act(client, url, state, report)
    assert response.status_code == 409 and "ENGINEERING_NOT_READY" in response.text
    assert service.repo.get_signed_draft(sid, draft.draft_id)["content_json"] == signed
    assert service.repo.read_design_package(sid, draft.draft_id) == package


@pytest.mark.parametrize("name,criterion,blocked", [
    ("简单计数器", "快速连续点击两次后，页面显示数字 2。", False),
    ("个人记账系统", "用户点击保存按钮。", True),
    ("校园课程管理系统", "名额为 0 时，系统拒绝选课请求。", False),
    ("RAG 知识库", "数据保存在本地，禁止上传至外部服务器。", False),
    ("即时通信系统", "断线重连后显示未读消息。", False),
])
def test_project_acceptance_through_engineering_gate(delivery_room, monkeypatch, name, criterion, blocked):
    client, _ = delivery_room
    idea = f"名称：{name}。用户：个人用户。目标：{criterion}开发Windows桌面软件，生成EXE文件。"
    path, state = room(client, monkeypatch, idea=idea, criteria=criterion)
    report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    state = client.get(path).json()
    url = endpoint(path, state)
    blockers = {gap["rule_id"] for gap in client.get(url).json()["blockers"]}
    assert blockers == ({"engineering.acceptance"} if blocked else set())
    assert act(client, url, state, report).status_code == (409 if blocked else 200)


def test_shallow_check_cannot_clear_engineering_conflict(delivery_room, monkeypatch):
    client, _ = delivery_room
    path, state = historical_conflict(client, monkeypatch)
    url = endpoint(path, state)
    for depth in ("structured", "handoff_ready", "structured"):
        response = client.post(path + "/spec-gaps", headers=key(), json={
            "kind": "candidate", "automatic": True, "semantic": False, "depth": depth,
            "expected_state_version": state["state_version"]})
        assert response.status_code == 200 and response.json()["model_calls"] == 0
        if depth == "handoff_ready":
            engineering = response.json()
    view = client.get(url).json()
    assert view["report_id"] == engineering["report_id"]
    assert [item["rule_id"] for item in view["blockers"]] == ["engineering.compatibility"]
    assert sign(client, path, state)["decision"]["ok"]
    signed = client.get(path + "/export").content
    view = client.get(url).json()
    assert view["signed"] and not view["handoff_ready"]
    assert act(client, url, client.get(path).json(), engineering).status_code == 409
    assert client.get(path + "/export").content == signed
    original = state["active_draft"]["draft_id"]
    state = client.get(path).json()
    current = check(client, path, state)
    suggestion = next(row["suggestion_id"] for row in current["suggestions"]
                      if view["blockers"][0]["gap_id"] in row["related_gap_ids"])
    version = {"expected_state_version": state["state_version"]}
    selected = client.post(path + f"/spec-gaps/{current['report_id']}/actions", headers=key(), json={
        **version, "action": "select", "suggestion_ids": [suggestion],
        "answers": {suggestion: "目标平台：Windows交付形式：EXE"}})
    assert selected.status_code == 201, selected.text
    change = path + "/changes/" + selected.json()["change_id"]
    impact = client.post(change + "/impact", headers=key(), json=version)
    assert impact.status_code == 200, impact.text
    assert not impact.json()["requires_confirmation"], impact.text
    broader = client.post(change + "/impact", headers=key(), json={**version, "requested_scope": "global"})
    assert broader.status_code == 200 and broader.json()["requires_confirmation"], broader.text
    impact = client.post(change + "/impact", headers=key(), json={**version, "requested_scope": "local"})
    assert impact.status_code == 200 and not impact.json()["requires_confirmation"], impact.text
    approved = client.post(change + f"/impact/{impact.json()['report_id']}/actions", headers=key(),
                           json={**version, "action": "confirm"})
    assert approved.status_code == 200, approved.text
    patch = generate(client, change, state)
    assert apply(client, change, state, patch).status_code == 200
    revised = client.get(path).json()
    new_url = endpoint(path, revised)
    assert client.get(new_url).json()["report_id"] is None
    renewed = check(client, path, revised)
    assert not client.get(new_url).json()["blockers"]
    assert not client.get(new_url).json()["handoff_ready"]
    assert sign(client, path, revised)["decision"]["ok"]
    assert client.get(new_url).json()["handoff_ready"]
    assert act(client, new_url, client.get(path).json(), renewed).status_code == 200
    assert client.get(path + "/export", params={"draft_id": original}).content == signed


def test_repair_omission_is_corrected_before_review_and_optional_work_keeps_handoff(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.main import create_app

    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    db = tmp_path / "repair.sqlite3"
    raw = SimulationProvider.complete
    criterion = "初始余额为零，输入有效金额 20 元并保存后，界面显示余额 20 元。"
    seen = []
    attempts = []
    key_id = "balance-check"

    async def complete(self, request, messages):
        result = await raw(self, request, messages)
        data = json.loads(result.content)
        if request.kind == "review":
            rid = next(iter(request.draft.source_map))
            seen.append(request.draft.revision)
            finding = dict(issue_id=key_id, severity="blocking", target_item=rid, owner_role="product",
                           description="缺少可核对的保存结果", closure_condition="明确保存后余额", source_seqs=[1],
                           status="open", delivery_impact="acceptance")
            if request.draft.revision == 1:
                data.update(verdict="REVISE", findings=[finding], questions=[])
            else:
                issue = next(i for i in request.issues if i.issue_id == key_id)
                assert criterion in request.draft.content["requirements"][0]["acceptance_criteria"]
                assert issue.closure_source_seqs
                finding.update(status="closed", description=criterion, source_seqs=issue.closure_source_seqs)
                optional = dict(finding, issue_id="color", status="open", description="余额可增加配色",
                                closure_condition="增强对比度", delivery_impact="optimization")
                data.update(verdict="REVISE", findings=[finding, optional], questions=[])
        elif request.kind == "response" and any(i.issue_id == key_id for i in request.issues):
            for response in data["responses"]:
                if response["issue_id"] == key_id:
                    response.update(treatment="保存成功立即显示新余额", verification="验收条文：" + criterion)
        elif request.kind == "draft" and request.draft:
            plan = json.loads(messages[1]["content"])["_task_constraints"]["repair_plan"]
            row = data["content"]["requirements"][0]
            edit = plan[row["id"]][key_id]
            assert edit["source_seqs"] and edit["acceptance_criterion"] == criterion
            attempts.append(edit)
            # The first response omits the test. The retry supplies it but omits its citation.
            row["acceptance_criteria"] = [edit["acceptance_criterion"]] if len(attempts) > 1 else ["按要求显示"]
            data["source_map"][row["id"]] = [1]
        else:
            return result
        return Completion(json.dumps(data, ensure_ascii=False), result.usage)

    monkeypatch.setattr(SimulationProvider, "complete", complete)
    with TestClient(create_app(db)) as client:
        pid = client.post("/api/v1/projects", json={"name": "离线记账"}, headers=key()).json()["id"]
        path, state = open_room(client, IDEA, pid)
        state = start_discussion(client, path, state)
        assert len(attempts) == 2 and seen == [1, 2], (attempts, seen, state["status"])
        assert state["signoff_readiness"]["can_sign"], state["signoff_readiness"]
        report = check(client, path, state)
        assert sign(client, path, state)["decision"]["ok"]
        state = client.get(path).json()
        url = endpoint(path, state)
        assert client.get(url).json()["handoff_ready"]
        receipt = act(client, url, state, report, "submit", expected_revision=0).json()["submission"]
        assert receipt["status"] == "SUCCEEDED"
        signed = client.get(path + "/export").json()

    with TestClient(create_app(db)) as client:
        session, _ = client.app.state.discussion.repo.load_state(state["id"])
        assert session.issues[key_id].status.value == "closed"
        revision = receipt["spec_revision_id"]
        data = client.get(f"/api/v1/projects/{pid}/spec-revisions/{revision}/planning-input").json()
        assert data["spec_content"] == signed
        assert data["signoff"]["content_hash"] == receipt["content_hash"] == content_hash(signed)
        assert criterion in data["spec_content"]["requirements"][0]["acceptance_criteria"]


def test_observable_listing_and_exact_concurrency_outcome_require_a_specific_result():
    for text in ("页面正确列出指定会议室的所有固定时段", "界面列出全部课程记录",
                 "两人同时抢同一时段只有一人成功", "两个用户同时提交订单，仅一人提交成功。"):
        assert engineering_acceptance(text), text
    for text in ("页面正确列出", "列出所有时段", "页面列出全部内容", "页面列出所有信息", "界面列出所有",
                 "两人同时抢同一时段", "两人同时抢同一时段成功", "只有一人成功",
                 "两人同时抢同一时段只有一人成功？", "多人同时提交订单，仅一人操作是否成功"):
        assert not engineering_acceptance(text), text


def test_restart_acceptance_requires_a_durable_object_and_an_outcome():
    for line in ("服务重启后已成功的预约仍在。", "重新打开后，原有记录仍然存在。", "系统重启后已提交的数据仍可查询"):
        assert engineering_acceptance(line)
    for line in ("重启服务", "服务重启后数据", "服务重启后仍在", "服务重启后记录是否仍在", "服务重启后记录可能仍在"):
        assert not engineering_acceptance(line)


def test_number_after_result_verb_is_not_just_a_button_label():
    assert engineering_acceptance("输入 100 点击显示 212.0 °F。")
    assert engineering_acceptance("输入 -40 点击返回 -40.0 °F。")
    assert not engineering_acceptance("点击显示按钮")
    assert not engineering_acceptance("点击显示 10 个选项按钮")


def test_empty_state_and_zero_network_requests_are_measurable_outcomes():
    for text in ("首次打开页面，多行文本框内容为空。", "初始结果为空", "列表保持为空",
                 "网络面板无外部请求记录", "浏览器网络面板中没有任何网络请求。",
                 "浏览器网络面板无任何外部资源请求记录。",
                 "请求日志显示 0 条外网请求", "断网直接双击该文件可正常显示操作界面。",
                 "离线双击 index.html 能进入主界面"):
        assert engineering_acceptance(text), text
    for text in ("为空", "点击空白按钮", "文本框可能为空", "文本框内容为空？", "列表是否为空",
                 "网络面板", "网络面板可能无任何外部资源请求记录。", "网络面板没有异常", "查看网络面板有无外部请求记录", "网络面板无外部请求记录？",
                 "断网直接双击该文件", "双击显示界面按钮", "断网双击该文件可正常显示按钮"):
        assert not engineering_acceptance(text), text


def test_measured_postcondition_may_follow_a_separate_scenario_or_actor():
    for text in ("服务重启后，已成功的预约记录依然存在。", "用户首次打开页面，文本框内容为空字符串。",
                 "用户首次打开应用时，多行文本框内无任何字符（包括空格和换行）。",
                 "新访客进入页面后文本框为空", "启动无历史记录的新项目，列表中没有任何条目",
                 "用户输入内容后点击保存，系统无报错且内容已存入本地存储。",
                 "完成导入，记录已保存至数据库", "使用离线模式进入页面，网络面板中无外部请求"):
        assert engineering_acceptance(text), text
    for text in ("用户首次打开页面，检查文本框是否为空", "如果输入失败，文本框为空？",
                 "若文本框为空", "点击输入框", "希望文本框为空", "用户检查，文本框为空",
                 "用户点击保存，系统无报错", "点击保存，内容已存入", "提交，数据或许已写至缓存"):
        assert not engineering_acceptance(text), text


def test_persistence_can_be_verified_by_a_second_observation():
    for line in ("服务重启后，数据库中已成功的预约记录依然存在且可被查询。",
                 "服务重启后，已成功的预约记录依然存在并可被查询。",
                 "系统重启后记录仍存在并且可读取。", "刷新后原有数据仍可查询。"):
        assert engineering_acceptance(line), line
    for line in ("服务重启后，记录依然存在并可被查询吗？", "重启后记录也许依然存在",
                 "重启后记录依然存在并", "刷新后记录仍存在或消失", "重启后如果记录仍存在"):
        assert not engineering_acceptance(line), line


def test_a_preexisting_set_survives_a_restart_only_with_a_definite_result():
    for criterion in ("服务重启后，数据库中已提交的预约记录依然存在且未被丢失。",
                      "重启后已保存的记录仍存在且未丢失。",
                      "服务重启后，SQLite 数据库中已有的预约记录完整保留。",
                      "应用重新启动后原有文档内容仍完整保留。", "刷新后已保存的项目数据全部完整保留。"):
        assert engineering_acceptance(criterion)
    for criterion in ("服务重启后，数据库中已提交的预约记录依然存在或丢失。",
                      "重启后已提交的预约记录依然存在且未被丢失吗？",
                      "重启后检查已提交的预约记录依然存在且未被丢失。",
                      "重启后已提交的预约记录可能依然存在且未被丢失。",
                      "重启后完整保留。", "服务重启后可能完整保留。", "重启后已有的预约记录能否完整保留",
                      "重启后已有的预约记录不完整保留", "重启后已有的预约记录完整保留吗？",
                      "重启后，已有的预约记录是否完整保留。", "重启后检查已有的预约记录完整保留"):
        assert not engineering_acceptance(criterion), criterion


def test_specific_validation_results_are_observable_without_inventing_a_message():
    for line in ("输入 '0' 通过校验", "输入 'abc' 判定为无效。", "输入 '-40'、'5'、'007' 通过校验。",
                 "输入 '' 视为无效", "输入 0 点击显示 '32.0 °F'。", "输入 “ 5 ” 判定为无效。"):
        assert engineering_acceptance(line), line
    for line in ("输入内容通过校验", "输入后进行校验", "输入 'abc' 校验", "输入 '1' 是否通过校验",
                 "输入 '55' 可能通过校验", "输入 1 通过校验或失败", "点击显示 '1' 按钮"):
        assert not engineering_acceptance(line), line


def test_failed_mutation_requires_an_explicit_unchanged_object():
    for line in ("其他员工取消失败且不改变预约。", "其他员工取消本人以外的预约请求失败且不改变预约记录。",
                 "访客删除失败，不修改该记录。", "页面加载后，多行文本框内无预设内容。"):
        assert engineering_acceptance(line), line
    for line in ("其他员工取消失败", "取消失败且不改变", "其他员工取消失败且不改变体验",
                 "检查其他员工取消失败且不改变预约", "如果取消失败且不改变预约",
                 "也许取消失败且不改变预约", "其他员工取消失败且不改变预约吗？",
                 "是否取消失败且不改变预约", "页面加载后，无预设内容。"):
        assert not engineering_acceptance(line), line
