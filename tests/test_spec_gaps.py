"""Stage 05 API contracts and the existing patch integration."""
import pytest

from backend.roles.provider import ProviderError
from test_spec_patch import apply, generate, key, live


def analyze(client, path, state, *, kind="working_draft", depth="detailed", headers=None, **kwargs):
    response = client.post(path + "/spec-gaps", headers=headers or key(), json={
        "kind": kind, "depth": depth, "expected_state_version": state["state_version"], **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def action(client, path, state, report, what, ids=(), headers=None, **kwargs):
    return client.post(path + f"/spec-gaps/{report['report_id']}/actions", headers=headers or key(), json={
        "expected_state_version": state["state_version"], "action": what, "suggestion_ids": list(ids), **kwargs})


@pytest.mark.parametrize("depth", ["outline", "structured", "detailed", "handoff_ready"])
def test_depth_counters_history_and_reuse(live, depth):
    client, service, db, path, state, _ = live
    headers = key()
    report = analyze(client, path, state, depth=depth, headers=headers)
    assert report == analyze(client, path, state, depth=depth, headers=headers)
    repeated = analyze(client, path, state, depth=depth)
    assert repeated["reused"] and repeated["evaluated"] == 0
    assert {gap["gap_id"] for gap in report["gaps"]} == {gap["gap_id"] for gap in repeated["gaps"]}
    assert report["model_calls"] == 0 and len(report["questions"]) <= 3
    for count in report["quality"].values():
        assert count["applicable"] == count["passed"] + count["failed"] + count["pending"]
    assert report["quality"]["scenarios"]["not_applicable"]
    if depth == "handoff_ready":
        assert report["quality"]["handoff"]["pending"]
    assert report["readiness"] == "discussion"
    assert client.get(path).json()["initial_draft"] == state["initial_draft"]
    items = client.get(path + "/spec-gaps", params={"kind": "working_draft"}).json()["items"]
    assert items[1]["stale"] and not items[0]["stale"]
    stale = action(client, path, state, report, "pause")
    assert stale.status_code == 409
    from backend.discussions.routes import build_service
    assert build_service(db).repo.latest_gap_report(state["id"], "working_draft")["report"] == repeated


def _ambiguous_fixture(live):
    client, service, db, path, state, verdict = live
    session, meta = service._load(state["id"])
    draft = session.current_draft
    item = draft.content["requirements"][0]
    item["text"] = "预约操作须及时完成，响应期限待确认。"
    item["acceptance_criteria"] = ["操作及时且友好"]
    service.repo.save_after_decision(session, meta["state_version"])
    return client, service, path, client.get(path).json(), item["id"]


@pytest.mark.parametrize("criterion,expected", [
    ("点击后显示次数。", "fail"),
    ("刷新后重新显示 0。", "pass"),
    ("刷新页面后显示 0，不保留此前计数。", "pass"),
    ("刷新或重新加载页面后显示 0。", "pass"),
    ("无需存储，刷新归零。", "pass"),
])
def test_personal_persistence_considers_acceptance(live, criterion, expected):
    client, service, _, path, state, _ = live
    session, meta = service._load(state["id"])
    item = session.current_draft.content["requirements"][0]
    item.update(text="个人离线计数器，点击按钮增加次数。", acceptance_criteria=[criterion])
    service.repo.save_after_decision(session, meta["state_version"])
    report = analyze(client, path, client.get(path).json(), kind="candidate")
    check = next(o for o in report["observations"] if o["rule"]["rule_id"] == "personal.persistence")
    assert check["outcome"] == expected


def test_select_answer_impact_patch_and_recheck(live):
    client, service, path, state, target = _ambiguous_fixture(live)
    report = analyze(client, path, state, kind="candidate")
    suggestion = next(item for item in report["suggestions"] if item["target_object_refs"] == [target]
                      and "验收条件" in item["objective"])
    selected = [suggestion["suggestion_id"]]
    assert action(client, path, state, report, "select", selected).status_code == 422
    first = action(client, path, state, report, "answer", selected, answer="提交后显示状态。")
    assert first.status_code == 200, first.text
    answer = "Given 已登录，When 提交预约，Then 显示预约编号并保存记录。"
    saved = action(client, path, state, first.json(), "answer", selected, answer=answer)
    assert saved.status_code == 200, saved.text
    report = saved.json()
    history = client.get(path + "/spec-gaps", params={"kind": "candidate"}).json()
    gap_id = suggestion["related_gap_ids"][0]
    assert history["answers"][gap_id]["replaces"] == first.json()["report_id"]
    headers = key()
    chosen = action(client, path, state, report, "select", selected, headers=headers)
    assert chosen.status_code == 201, chosen.text
    assert chosen.json() == action(client, path, state, report, "select", selected, headers=headers).json()
    assert action(client, path, state, report, "select", selected).status_code == 409
    assert action(client, path, state, report, "answer", selected, answer="提交后显示替代目标。").status_code == 409
    assert client.get(path).json()["active_draft"] == state["active_draft"]
    change = chosen.json()
    assert change["enrichment"]["gap_ids"] == [gap_id]
    url = path + "/changes/" + change["change_id"]
    version = {"expected_state_version": state["state_version"]}
    impact = client.post(url + "/impact", headers=key(), json=version).json()
    assert impact["analysis_status"] == "ready"
    assert [item["object_id"] for item in impact["directly_affected"]] == [target]
    approved = client.post(url + f"/impact/{impact['report_id']}/actions", headers=key(), json={"action": "confirm", **version})
    assert approved.status_code == 200, approved.text
    patch = generate(client, url, state)
    assert patch["preview"]["can_merge"], patch
    applied = apply(client, url, state, patch)
    assert applied.status_code == 200 and applied.json()["decision"]["ok"], applied.text
    new_state = client.get(path).json()
    assert new_state["active_draft"]["draft_id"] != state["active_draft"]["draft_id"]
    unchanged = lambda data: [item for item in data["active_draft"]["content"]["requirements"] if item["id"] != target]
    assert unchanged(new_state) == unchanged(state)
    recheck = analyze(client, path, new_state, kind="candidate")
    assert next(item for item in recheck["gaps"] if item["gap_id"] == gap_id)["status"] == "closed"
    assert recheck["reused"] > 0
    assert not client.get(path + "/spec-gaps?kind=candidate").json()["answers"]
    assert not any(gap_id in item["related_gap_ids"] for item in recheck["suggestions"])


def test_pause_and_budget_exhaustion_preserve_checks(live, monkeypatch):
    client, service, db, path, state, _ = live
    service.agent_mode = "real"

    async def exhausted(*args, **kwargs):
        raise ProviderError("discussion_budget_exhausted")

    monkeypatch.setattr("backend.discussions.gap_service._model_call", exhausted)
    import asyncio
    from backend.discussions.gap_service import GapAnalysisRequest, analyze_gaps
    body = GapAnalysisRequest(expected_state_version=state["state_version"], kind="working_draft",
                              depth="detailed", semantic=True)
    _, report = asyncio.run(analyze_gaps(service, state["id"], body, ("test", key()["Idempotency-Key"], "request")))
    assert report["semantic_status"] == "budget_exhausted"
    assert any(item["outcome"] == "pending" for item in report["observations"])
    assert report["model_calls"] == 0
    assert any(item["rule"]["detection_method"] == "deterministic" for item in report["observations"])
    plain = analyze(client, path, state, depth="outline")
    paused = action(client, path, state, plain, "pause")
    assert paused.status_code == 200, paused.text
    assert paused.json()["progress"] == "paused"
    assert client.get(path).json()["input_version"] == state["input_version"]

@pytest.mark.parametrize("name,role,process,improvement,trait", [
    ("个人待办工具", "个人", "便捷完成待办", "完成后显示状态，重启后恢复；无效输入提示错误。", "personal"),
    ("校园二手交易", "买家和卖家", "及时完成支付", "仅本人可操作自己的订单，重复请求返回原订单，支付失败保持原状态。", "trade"),
    ("多人预约管理", "多用户和管理员", "快速预约", "仅本人可取消自己的预约，冲突时拒绝提交。", "multiuser"),
    ("内容分享社区", "社区会员", "友好发布内容", "会员仅可修改自己的内容，提交失败时保留输入并提示重试。", "multiuser"),
])
def test_project_rule_profiles(live, name, role, process, improvement, trait):
    from copy import deepcopy
    from dataclasses import replace
    from backend.discussions.spec_gaps import assess

    client, service, db, path, state, _ = live
    session, _ = service._load(state["id"])
    draft = session.initial_draft
    original = deepcopy(draft.content)
    raw = original["content"]
    raw["product_name"] = name
    raw["actors"][0]["text"] = role
    module_id = raw["modules"][0]["id"]
    raw["modules"][0]["text"] = process
    raw["business_flows"] = []
    raw["scope_out"] = [{"id": "excluded", "status": "confirmed", "text": "直播带货", "source_seqs": [1]}]
    raw["suggestions"] = [{"id": "proposed", "status": "proposed", "text": "直播带货", "source_seqs": [1]}]
    initial = replace(draft, content=original)
    parameters = {"kind": "working_draft", "depth": "detailed", "created_at": "2026-01-01T00:00:00Z"}
    before = assess(session, initial, report_id="before", previous=None, **parameters)
    assert trait in before.traits and before.progress == "blocked"
    assert any(item.rule_id == "template.business_flows" for item in before.gaps)
    assert next(item for item in before.suggestions if "超出首版" in item.objective).priority == "OUT_OF_SCOPE"
    if trait == "personal":
        outline = assess(session, draft, report_id="outline", previous=None, **{**parameters, "depth": "outline"})
        assert all(item.rule.target_depth == "outline" or item.outcome == "not_applicable" for item in outline.observations)
        assert outline.progress == "target_reached"
        for key in ("trade.retry", "multiuser.access", "realtime.recovery"):
            assert next(item for item in before.observations if item.rule.rule_id == key).outcome == "not_applicable"
    second = deepcopy(original)
    revised = second["content"]
    revised["modules"][0]["text"] = improvement
    revised["business_flows"] = [{
        "id": "flow-core", "text": improvement, "status": "proposed", "source_seqs": [1],
        "steps": [{"id": "step-core", "module_id": module_id, "actor_id": revised["actors"][0]["id"],
                   "outcome": improvement, "text": "提交操作", "status": "proposed", "source_seqs": [1]}],
    }]
    revised["suggestions"] = []
    after = assess(session, replace(draft, content=second), report_id="after", previous=before, **parameters)
    assert after.reused > 0 and before.model_calls == after.model_calls == 0
    assert next(item for item in after.gaps if item.rule_id == "template.business_flows").status == "closed"
    assert any(gap.rule_id == "ambiguity" and gap.status == "closed" for gap in after.gaps)
    assert not any(item.priority == "OUT_OF_SCOPE" for item in after.suggestions)
    observed = {"goals", "requirements", "flows", "scenarios", "acceptance", "constraints"}
    def counts(report):
        return {key: (entry.passed, entry.failed, entry.pending) for key, entry in report.quality.items()
                if key in observed}
    print(name, counts(before), "->", counts(after), "questions", len(before.questions), len(after.questions),
          "checks reused", after.reused, "readiness", before.readiness, after.readiness)
    broken = deepcopy(second)
    broken["content"]["modules"][0]["depends_on"] = ("outside-module",)
    invalid = assess(session, replace(draft, content=broken), report_id="invalid", previous=after, **parameters)
    assert invalid.progress == "blocked"
    assert any(gap.gap_type == "INVALID_REFERENCE" for gap in invalid.gaps)
    reopened = assess(session, initial, report_id="reopened", previous=invalid, **parameters)
    assert next(item for item in reopened.gaps if item.rule_id == "template.business_flows").status == "reopened"


def test_scope_conflict_and_defer_status_are_distinct(live):
    client, service, db, path, state, _ = live
    session, meta = service._load(state["id"])
    raw = session.initial_draft.content["content"]
    raw["scope_out"] = [{**raw["scope_in"][0], "id": "scope-excluded"}]
    service.repo.save_after_decision(session, meta["state_version"])
    state = client.get(path).json()
    report = analyze(client, path, state)
    conflict = next(item for item in report["gaps"] if item["rule_id"] == "scope.overlap")
    suggestion = next(item for item in report["suggestions"] if conflict["gap_id"] in item["related_gap_ids"])
    assert report["progress"] == "blocked"
    assert action(client, path, state, report, "defer", [suggestion["suggestion_id"]]).status_code == 422
    advisory = next(item for item in report["suggestions"] if item["priority"] == "RECOMMENDED")
    deferred = action(client, path, state, report, "defer", [advisory["suggestion_id"]])
    assert deferred.status_code == 200, deferred.text
    gap = next(item for item in deferred.json()["gaps"] if item["gap_id"] in advisory["related_gap_ids"])
    assert gap["status"] == "deferred" and deferred.json()["progress"] == "blocked"
    paused = action(client, path, state, deferred.json(), "pause").json()
    single = action(client, path, state, paused, "resume", [advisory["suggestion_id"]]).json()
    assert single["paused"] and client.get(path).json()["status"] == state["status"]
    resumed_all = action(client, path, state, single, "resume").json()
    assert not resumed_all["paused"]
    assert action(client, path, state, resumed_all, "defer", [advisory["suggestion_id"]]).status_code == 200
    repeated = analyze(client, path, state)
    assert next(item for item in repeated["gaps"] if item["gap_id"] == gap["gap_id"])["status"] == "deferred"
    resumed = action(client, path, state, repeated, "resume", [advisory["suggestion_id"]])
    assert resumed.status_code == 200, resumed.text
    assert next(item for item in resumed.json()["gaps"] if item["gap_id"] == gap["gap_id"])["status"] == "open"


def test_reject_foreign_report_and_stale_baseline(live):
    from uuid import uuid4

    client, service, path, state, target = _ambiguous_fixture(live)
    report = analyze(client, path, state, kind="candidate")
    second = client.post(f"/api/v1/projects/{uuid4()}/discussions", headers=key(),
                         json={"idea": "名称：方案乙。用户：个人。目标：记录待办。"}).json()
    other = f"/api/v1/discussions/{second['id']}"
    other_state = client.get(other).json()
    assert action(client, other, other_state, report, "pause").status_code == 404
    assert action(client, path, state, report, "select", [str(uuid4())]).status_code == 422
    session, meta = service._load(state["id"])
    session.current_draft.content["goals"].append("重新确定目标")
    service.repo.save_after_decision(session, meta["state_version"])
    state = client.get(path).json()
    assert action(client, path, state, report, "pause").status_code == 409


@pytest.mark.parametrize("project,criterion,valid", [
    ("计数器", "用户刷新页面后，数字回到 0。", True),
    ("计数器", "用户重新打开页面后，数字回到初始值 0。", True),
    ("计数器", "首次打开时，用户看到数字 0 和一个加一按钮。", True),
    ("计数器", "用户刷新页面后回到正常状态。", False),
    ("计数器", "用户看到正确结果。", False),
    ("温度转换", "传入 101 时抛出 ValueError", True),
    ("温度转换", "传入 101 时抛出异常", False),
    ("简单计数器", "快速连续点击两次后，页面显示数字 2", True),
    ("个人记账系统", "用户点击保存按钮", False),
    ("个人记账系统", "导出后仅生成一份月度汇总.csv。", True),
    ("报表工具", "存在且仅交付一个 report.pdf，包含本期数据。", True),
    ("预约系统", "重复提交只产生一条记录。", True),
    ("离线笔记", "保存时不调用远程接口。", True),
    ("控件清单", "页面加载后仅渲染一个 textarea 元素和一个 button 元素。", True),
    ("控件清单", "界面中有 1 个多行文本框和 2 个按钮。", True),
    ("控件清单", "页面只有一个 <textarea> 和一个 <button>。", True),
    ("控件清单", "不新增状态栏、图标或其他交互控件。", True),
    ("控件清单", "不新增多余功能。", False),
    ("控件清单", "是否不新增图标？", False),
    ("控件清单", "用户单击一个 button 元素。", False),
    ("控件清单", "页面渲染一些按钮。", False),
    ("控件清单", "页面渲染一个 button 元素吗？", False),
    ("离线交付", "文件不依赖任何外部网络资源，断网双击可直接运行。", True),
    ("离线交付", "离线时双击 index.html 后能够打开。", True),
    ("离线交付", "所有 HTML、CSS、JS 代码位于同一个 index.html 文件中。", True),
    ("离线交付", "断网后双击 index.html。", False),
    ("离线交付", "断网双击后体验良好。", False),
    ("离线交付", "把文件命名为 index.html。", False),
    ("报表工具", "点击导出按钮", False),
    ("计数器", "单次点击加一按钮后，当前值增加 1。", True),
    ("计数器", "单次点击减一按钮后，当前值减少 1。", True),
    ("待办", "用户可将待办标记为已完成。", True),
    ("待办", "同步失败时本地记录不丢失。", True),
    ("器材台账", "登记数量为布尔值时 INVALID，状态不变。", True),
    ("待办", "未完成。", False),
    ("待办", "用户点击标记按钮。", False),
    ("待办", "增加更多功能。", False),
    ("报表工具", "交付文件符合预期。", False),
    ("电子手册", "文档在无网络环境下可本地打开。", True),
    ("电子手册", "断网后用户点击打开文档。", False),
    ("桌面笔记", "离线仍可启动。", True),
    ("个人记账系统", "用户点击保存后，列表显示新增记录", True),
    ("校园课程管理系统", "用户无权访问时，系统拒绝请求", True),
    ("校园课程管理系统", "名额为 0 时，选课请求被拒绝", True),
    ("RAG 知识库", "数据保存在本地，禁止上传至外部服务器", True),
    ("RAG 知识库", "输入问题后返回原文出处", True),
    ("即时通信系统", "系统运行流畅，操作体验良好", False),
    ("即时通信系统", "断线重连后，未读消息显示在列表中", True),
    ("即时通信系统", "用户点击删除记录", False),
    ("即时通信系统", "响应延迟", False),
])
def test_acceptance_profiles(project, criterion, valid):
    from backend.discussions.spec_gaps import engineering_acceptance
    assert engineering_acceptance(criterion) is valid, project


def test_delivery_language_and_engineering_rules(live):
    from backend.initial_drafts.delivery import delivery_values
    from backend.discussions.spec_gaps import _engineering_checks

    assert delivery_values("开发Windows桌面软件，生成EXE文件。") == delivery_values("开发 Windows 桌面软件，生成 EXE 文件。") == {"platform": "Windows", "artifact": "EXE"}
    for line in ("不生成APK", "交付形式：不生成 APK", "考虑生成APK文件？", "建议使用Windows桌面端", "不支持Android应用"):
        assert not any(delivery_values(line).values())
    _, service, _, _, state, _ = live
    session, _ = service._load(state["id"])
    draft = session.current_draft
    for platform, artifact, expected in [
        ("Windows桌面端", "APK", {"engineering.compatibility"}),
        ("Windows 桌面端", "EXE", set()),
        ("Web", "不生成 APK", {"engineering.artifact"}),
        ("Web", "待定", {"engineering.artifact"}),
        ("Web", "网页应用，不生成 APK", set()),
        ("Android", "建议交付 EXE", {"engineering.artifact"}),
    ]:
        failed = set()
        def capture(rule, scope, value, *, active, **kwargs):
            if active and not value:
                failed.add(rule.rule_id)
        _engineering_checks(session, draft, {"delivery_requirements": [f"目标平台：{platform}", f"交付形式：{artifact}"]}, {}, capture)
        assert failed & {"engineering.compatibility", "engineering.artifact", "engineering.platform"} == expected


def test_semantic_survives_ordinary_check_and_deduplicates(live, monkeypatch):
    from backend.roles.provider import Completion
    import json
    client, service, _, path, state, _ = live
    service.agent_mode = "real"
    calls = []
    async def model(_, sid, messages, size, **kwargs):
        calls.append(size)
        target = json.loads(messages[1]["content"])["objects"][0]["id"]
        rows = [{"object_id": target, "kind": "AMBIGUOUS", "description": reason, "action": "请核对"}
                for reason in ("访问范围待确认", "访问范围待确认", "异常状态待确认")]
        return Completion(json.dumps({"findings": rows}))
    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    import asyncio
    from backend.discussions.gap_service import GapAnalysisRequest, analyze_gaps
    async def run():
        reports = []
        for flag in (True, True, False, True):
            request = GapAnalysisRequest(kind="candidate", depth="detailed", semantic=flag,
                                         expected_state_version=state["state_version"])
            _, report = await analyze_gaps(service, state["id"], request, ("test", key()["Idempotency-Key"], "hash"))
            reports.append(report)
        return reports
    reports = asyncio.run(run())
    print("semantic calls, prompt bytes", calls)
    assert len(calls) == 1
    assert len({r["report_id"] for r in reports}) == 4
    for report in reports:
        assert len([g for g in report["gaps"] if g["rule_id"].startswith("semantic.") and g["status"] == "open"]) == 2
    assert reports[2]["model_calls"] == 0 and reports[2]["semantic_reused"] == 3


def test_automatic_check_reuses_current_manual_keeps_history(live):
    client, service, _, path, state, _ = live
    keys = [key() for _ in range(5)]
    reports = [analyze(client, path, state, kind="candidate", depth="handoff_ready", automatic=True, headers=header)
               for header in keys]
    assert len({r["report_id"] for r in reports}) == 1
    explicit = analyze(client, path, state, kind="candidate", depth="handoff_ready")
    assert explicit["report_id"] != reports[0]["report_id"] and explicit["evaluated"] == 0
    assert len(service.repo.read_gap_reports(state["id"], "candidate")) == 2
    assert analyze(client, path, state, kind="candidate", depth="handoff_ready", automatic=True, headers=keys[-1]) == reports[0]
    lookup = client.get(path + "/spec-gaps?kind=candidate", headers={"X-Analysis-Key": keys[-1]["Idempotency-Key"]})
    assert lookup.json() == reports[0]
    assert action(client, path, state, reports[0], "pause").status_code == 409

def test_reentry_config_and_review_invalidation(live):
    from dataclasses import replace
    client, service, _, path, state, _ = live
    first = analyze(client, path, state, kind="candidate", automatic=True)
    url = path + "/spec-gaps?kind=candidate&latest_only=true"
    assert client.get(url).json()["items"][0]["report_id"] == first["report_id"]
    changed = analyze(client, path, state, kind="candidate", automatic=True, max_questions=1)
    assert changed["report_id"] != first["report_id"]
    session, meta = service._load(state["id"])
    review = session.review_of(session.current_draft.draft_id)
    session.reviews[session.reviews.index(review)] = replace(review, plain_summary="补充审核结果")
    service.repo.save_after_decision(session, meta["state_version"])
    assert client.get(url).json()["items"][0]["stale"]
    refreshed = analyze(client, path, client.get(path).json(), kind="candidate", automatic=True, max_questions=1)
    assert refreshed["report_id"] != changed["report_id"]
    assert len(client.get(url).json()["items"]) == 1
    assert len(client.get(path + "/spec-gaps?kind=candidate").json()["items"]) == 3


def test_semantic_parallel_replay_and_input_change(live, monkeypatch):
    import asyncio
    import json
    from backend.roles.provider import Completion
    from backend.discussions.gap_service import GapAnalysisRequest, analyze_gaps
    client, service, _, path, state, _ = live
    service.agent_mode = "real"
    calls = []
    async def model(_, sid, messages, size, **kwargs):
        calls.append(size)
        await asyncio.sleep(0.05)
        return Completion(json.dumps({"findings": []}))
    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    request = GapAnalysisRequest(kind="candidate", depth="detailed", semantic=True,
                                 expected_state_version=state["state_version"])
    scope = "POST " + path + "/spec-gaps"
    token = key()["Idempotency-Key"]
    async def run():
        def check(token):
            return analyze_gaps(service, state["id"], request, (scope, token, "hash"))
        first, replay, manual = await asyncio.gather(check(token), check(token), check(key()["Idempotency-Key"]))
        assert first == replay and first[1]["report_id"] != manual[1]["report_id"]
        assert len(calls) == 1
    asyncio.run(run())
    response = client.get(path + "/spec-gaps?kind=candidate", headers={"X-Analysis-Key": token})
    assert response.json()["model_calls"] == 1
    assert client.get(path + "/spec-gaps?kind=candidate", headers={"X-Analysis-Key": key()["Idempotency-Key"]}).status_code == 202
    session, meta = service._load(state["id"])
    session.current_draft.content["requirements"][0]["acceptance_criteria"] = ["提交后显示编号"]
    service.repo.save_after_decision(session, meta["state_version"])
    service.agent_mode = "real"
    request = request.model_copy(update={"expected_state_version": service._load(state["id"])[1]["state_version"]})
    asyncio.run(analyze_gaps(service, state["id"], request, (scope, key()["Idempotency-Key"], "changed")))
    assert len(calls) == 2


def test_semantic_depth_round_trip_preserves_history_and_charges(live, monkeypatch):
    import asyncio
    from dataclasses import replace
    from backend.discussions.gap_service import GapAnalysisRequest, analyze_gaps
    from backend.platform.config import ModelSettings
    from backend.roles.provider import Completion
    _, service, _, path, state, _ = live
    service.agent_mode = "real"
    service.model_settings = ModelSettings("real", "mock-a", "", "mock")
    calls = []

    async def complete(_, messages):
        calls.append(1)
        return Completion('{"findings":[]}', {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11})

    from types import SimpleNamespace
    monkeypatch.setattr(ModelSettings, "discussion_provider", lambda *a, **kw: SimpleNamespace(complete=complete))
    sid = state["id"]
    def run(depth, semantic):
        body = GapAnalysisRequest(kind="candidate", depth=depth, semantic=semantic,
                                  expected_state_version=state["state_version"])
        return asyncio.run(analyze_gaps(service, sid, body, (path, key()["Idempotency-Key"], "hash")))[1]

    before = service.repo.adaptive_session_reservations(sid)
    reports = []
    for depth, semantic in [("structured", True), ("handoff_ready", False), ("structured", True)]:
        reports.append(run(depth, semantic))
        assert len(calls) == 1
    assert len({r["report_id"] for r in reports}) == 3
    assert reports[-1]["semantic_reused"] and reports[-1]["model_calls"] == 0
    assert service.repo.adaptive_session_reservations(sid) - before == 11
    service.model_settings = replace(service.model_settings, model="mock-b")
    assert run("structured", False)["model_calls"] == 0
    assert run("structured", True)["model_calls"] == 1
    service.model_settings = replace(service.model_settings, model="mock-a")
    assert run("detailed", True)["semantic_reused"]
    assert len(calls) == 2


def test_old_engineering_check_cannot_hide_a_revised_acceptance_rule(live, monkeypatch):
    from backend.discussions import gap_service, spec_gaps
    from backend.initial_drafts.contracts import VersionRef
    client, _, _, path, state, _ = live
    with monkeypatch.context() as legacy:
        for module in (gap_service, spec_gaps):
            legacy.setattr(module, "RULESET", VersionRef(id="design-gaps", version=9))
        legacy.setattr(spec_gaps, "ENGINEERING_RULESET", VersionRef(id="engineering-readiness", version=4))
        old = analyze(client, path, state, kind="candidate", depth="handoff_ready", semantic=False)
    updated = analyze(client, path, state, kind="candidate", depth="handoff_ready", semantic=False)
    assert updated["report_id"] != old["report_id"]
    assert updated["engineering_ruleset"] != old["engineering_ruleset"]
    assert updated["evaluated"] > 0
