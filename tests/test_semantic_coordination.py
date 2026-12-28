import asyncio
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.discussions.gap_service import GapAnalysisRequest, analyze_gaps
from backend.initial_drafts.delivery import delivery_values, positive_delivery_clauses
from backend.initial_drafts.generation import explicit_user_constraints
from backend.platform.config import ModelSettings
from backend.roles.provider import Completion, ProviderError
from test_spec_patch import live
from test_change_impact import workspace, prepare_session, propose, analyze


@pytest.mark.parametrize("text, expected", [
    ("首版不生成 APK，只交付 Web 应用。", {"platform": "Web"}),
    ("原计划开发 Android，现在改为 Web 应用。", {"platform": "Web"}),
    ("查询功能允许离线，但同步功能必须联网。", {}),
    ("不要求完全离线，但断网时仍可查看历史数据。", {}),
    ("可以考虑使用 Redis，暂时没有确定技术栈。", {}),
    ("如果未来用户量增加，再考虑分布式部署。", {}),
    ("若客户确认，生成 APK。", {}),
    ("未来开发 Android 应用。届时生成 APK。", {}),
    ("并非不需要生成 APK。", {}),
    ("首版只采用 Python 标准库，禁止引入第三方依赖。", {"stack": "Python 标准库"}),
])
def test_delivery_scope(text, expected):
    assert delivery_values(text) == expected


@pytest.mark.parametrize("text", [
    "并非所有用户都需要登录", "除管理员外，其他用户不能删除记录", "只有审核通过后才能发布",
    "如果未来用户量增加，再考虑分布式部署", "可以考虑使用 Redis，暂时没有确定技术栈",
    "不要求完全离线，但断网时仍可查看历史数据", "它必须联网",
])
def test_no_unconditional_promotion(text):
    assert not explicit_user_constraints([SimpleNamespace(seq=1, text="约束：" + text)])


def test_alternative_and_clipped_delivery_evidence():
    from backend.initial_drafts.delivery import contextual_quote
    text = "以下仅为备选方案。约束：必须生成 APK。"
    assert not explicit_user_constraints([SimpleNamespace(seq=1, text=text)])
    for source in (text, "不打算生成 APK。", "客户确认后，生成 APK。", "生成 APK 的要求已取消。"):
        assert not contextual_quote("生成 APK", source)
    assert contextual_quote("生成 APK", "必须生成 APK。")


def test_quality_scope():
    assert list(positive_delivery_clauses(["未来交付 APK，届时支持 Android 应用", "当前交付 Web 应用"])) == ["当前交付 Web 应用"]


@pytest.mark.parametrize("count, failure", [(10, None), (50, None), (10, TimeoutError()), (10, ProviderError("offline"))])
def test_concurrent(live, monkeypatch, count, failure):
    _, service, _, path, state, _ = live
    sid = state["id"]
    service.agent_mode = "real"
    calls = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def complete(_, messages):
        from backend.roles.model_observation import may_send_model_call
        assert may_send_model_call()
        calls.append(messages)
        entered.set()
        await release.wait()
        if failure and len(calls) == 1:
            raise failure
        return Completion('{"findings":[]}', {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11})

    monkeypatch.setattr(ModelSettings, "discussion_provider", lambda *a, **kw: SimpleNamespace(complete=complete))
    body = GapAnalysisRequest(kind="candidate", semantic=True, automatic=True, expected_state_version=state["state_version"])
    before = service.repo.adaptive_session_reservations(sid)

    def check(token):
        return analyze_gaps(service, sid, body, (path, token, "hash"))

    async def wave():
        tokens = [str(uuid4()) for _ in range(count)] if failure else ["same"] * count
        tasks = [asyncio.create_task(check(token)) for token in tokens]
        await asyncio.wait_for(entered.wait(), 3)
        with service.repo._write():
            pass
        if not failure and count == 50:
            tasks[0].cancel()
            await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        if not failure and count == 50:
            assert isinstance(results.pop(0), asyncio.CancelledError)
        assert len(calls) == 1
        assert service.repo.charged_model_calls(sid) == 1
        assert len({result[1]["report_id"] for result in results}) == 1
        assert len(service.repo.read_gap_reports(sid, "candidate")) == 1
        if failure:
            assert results[0][1]["semantic_status"] == "failed"
            assert (await check("retry"))[1]["semantic_status"] == "complete"
            assert len(calls) == 2
        else:
            assert service.repo.adaptive_session_reservations(sid) - before == 11
            assert await check("same") == results[0]
            assert await check("another-key") == results[0]
            assert len(service.repo.read_gap_reports(sid, "candidate")) == 1
            assert len(calls) == 1

    asyncio.run(wave())


@pytest.mark.parametrize("crash", [False, True])
def test_process_lock_and_restart(tmp_path, monkeypatch, crash):
    from backend.main import create_app
    from backend.discussions import routes

    db = tmp_path / "local.sqlite"
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "0")
    monkeypatch.setattr(routes, "DEFAULT_DB", db)
    script = """
import sys
from uuid import uuid4
from fastapi.testclient import TestClient
from backend.main import create_app
app = create_app(sys.argv[1])
with TestClient(app):
    service = app.state.discussion
    project = app.state.services.projects.create("test", str(uuid4()), "test")
    _, state = service.create(project["id"], "test")
    service.repo.record_attempt(session_id=state["id"], logical_task_id="pending", attempt_no=1,
        role="product", task_kind="statement", snapshot_ref="s", input_version=1, status="RUNNING")
    print(state["id"], flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen([sys.executable, "-c", script, str(db)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            sid = child.stdout.readline().strip()
            assert sid
            for app in (create_app(db), routes.create_app()):
                with pytest.raises(RuntimeError, match="已有 FlowStudio"), TestClient(app):
                    pass
        finally:
            if crash:
                child.kill()
            child.communicate("\n" if not crash else None, timeout=20)
    restarted = create_app(db)
    with TestClient(restarted):
        attempt = restarted.state.discussion.repo.latest_attempt(sid, "pending")
        assert attempt["status"] == "FAILED"


def test_parallel_projects_and_stale_write(workspace, monkeypatch):
    from backend.discussions.repository import VersionConflict
    service, client, _ = workspace
    sessions = [prepare_session(service, client) for _ in range(2)]
    service.agent_mode = "real"
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def model(_, sid, messages, size, **kwargs):
        calls.append(sid)
        if len(calls) == 2:
            started.set()
        await release.wait()
        return Completion('{"findings":[]}')

    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)

    async def run():
        tasks = []
        for path, state in sessions:
            body = GapAnalysisRequest(kind="working_draft", semantic=True, expected_state_version=state["state_version"])
            tasks.extend(asyncio.create_task(analyze_gaps(service, state["id"], body, (path, "same", "hash")))
                         for _ in range(10))
        await asyncio.wait_for(started.wait(), 3)
        sid = sessions[0][1]["id"]
        session, meta = service._load(sid)
        session.input_version += 1
        service.repo.save_after_decision(session, meta["state_version"])
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert len(calls) == len(set(calls)) == 2
        assert all(isinstance(result, VersionConflict) for result in results[:10])
        assert not service.repo.read_gap_reports(sid, "working_draft")
        second = sessions[1][1]["id"]
        assert all(result[1]["session_id"] == second for result in results[10:])
        assert len(service.repo.read_gap_reports(second, "working_draft")) == 1

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["off", "simulation", "real"])
def test_tentative_change_cannot_grant_write(workspace, monkeypatch, mode):
    service, client, _ = workspace
    path, state = prepare_session(service, client)
    service.agent_mode = mode
    calls = []

    async def model(*args):
        calls.append(1)
        return Completion('{"intents":[{"type":"REMOVE","target_ids":["mod-orders"],"summary":"删除订单"}]}')

    monkeypatch.setattr("backend.discussions.impact_service._model_call", model)
    change = propose(client, path, state, "如果未来不再使用，删除 mod-orders").json()
    report = analyze(client, path, state, change).json()
    assert report["analysis_status"] == "needs_clarification"
    assert not report["directly_affected"]
    assert len(calls) == int(mode == "real")


def test_no_semantic_pass_without_provider(live):
    _, service, _, path, state, _ = live
    service.agent_mode = "simulation"
    body = GapAnalysisRequest(kind="candidate", semantic=True, expected_state_version=state["state_version"])
    _, report = asyncio.run(analyze_gaps(service, state["id"], body, (path, "simulation", "hash")))
    assert report["semantic_status"] == "unavailable" and report["model_calls"] == 0
    assert any(row["scope"] == "@semantic" and row["outcome"] == "pending" for row in report["observations"])


def test_quoted_fragment_preserves_context_and_confirmed_constraint():
    from test_working_draft_policy import WorkingDraftPolicyTest
    from backend.initial_drafts.generation import InitialDraftOutput, InitialDraftTask, prepare_working_draft
    from backend.initial_drafts.policy import DraftPolicy
    from backend.initial_drafts.template import DEFAULT_SOFTWARE_TEMPLATE

    data = WorkingDraftPolicyTest()
    data.setUp()
    text = "如果未来对外开放，必须联网。"
    request = SimpleNamespace(session_id="session", input_version=2,
        messages=[SimpleNamespace(role="user", seq=1, text=text)],
        initial_task=InitialDraftTask(snapshot_ref="snapshot", template=DEFAULT_SOFTWARE_TEMPLATE,
                                      policy=DraftPolicy(), evidence=data.context))
    content = data.raw["content"]
    content["constraints"] = [dict(id=name, text="必须联网", origin="user", source_seqs=[1])
                              for name in ("C-1", "invented")]
    output = InitialDraftOutput(action="CREATE_OUTLINE", text="初稿", source_seqs=(1, 2), content=content)
    draft, report = prepare_working_draft(request, output)
    assert report.can_publish
    assert draft.content.constraints == data.context.required_constraints
    assert any(text[:-1] in item.text and item.source_seqs == (1,) for item in draft.content.assumptions)


def test_explicit_restriction_preserves_prohibition():
    text = "首版只采用 Python 标准库，禁止引入第三方依赖。"
    rules = explicit_user_constraints([SimpleNamespace(seq=7, text=text)])
    assert any("禁止引入第三方依赖" in item.text and item.source_seqs == (7,) for item in rules)
    assert not explicit_user_constraints([SimpleNamespace(seq=7, text="若需要离线，禁止引入第三方依赖。")])


def test_conflicting_labels_are_not_silently_resolved():
    assert not delivery_values("目标平台：Android。目标平台：Web。").get("platform")
    assert delivery_values("目标平台：Android。现在改为 Web 应用。") == {"platform": "Web"}


def test_failure_and_reload_use_distinct_observations_with_cited_evidence():
    from backend.discussions.gap_service import _event_comparisons

    source = "成功后刷新显示已保存内容。写入被完全拒绝时提示保存失败，保留当前编辑，若原值未变，刷新恢复原文。"
    rows = [{"seq": 1, "text": source}, {"seq": 2, "text": "写入失败时清空输入；刷新后仍为空。"}]
    obj = {"id": "R", "evidence": [1], "acceptance_criteria": [
        "错误发生时，文本框内保留用户输入的未保存内容（乙）。",
        "用户刷新页面后，系统重新读取存储，若上一步保存失败且原值未变，显示原值（甲）。",
    ]}
    result = _event_comparisons([obj], rows)
    assert len(result) == 2
    for i, pair in enumerate(result):
        assert pair["source_seq"] == 1 and pair["source_clause"] in source
        assert pair["object_id"] == "R" and pair["criterion"] == obj["acceptance_criteria"][i]
    assert result[0]["when"] != result[1]["when"]
    assert "若原值未变" in result[1]["source_clause"]
    scenario = "验收：先保存旧内容，再输入新内容，模拟写入被拒绝，保留编辑，恢复读取后刷新显示旧内容"
    full = _event_comparisons([obj], [{"seq": 1, "text": source + scenario + "。"}])
    assert full[1]["source_scenario"] == scenario
    assert full[1]["shared_precondition"] == "原值未变"
    assert full[1]["before_failure"] == "先保存旧内容，再输入新内容"
    assert full[1]["failed_step"] == "模拟写入被拒绝"
    assert full[1]["after_failure"] == "保留编辑，恢复读取后刷新显示旧内容"
    ambiguous = scenario.replace("保留编辑", "再次保存失败")
    two_failures = _event_comparisons([obj], [{"seq": 1, "text": source + ambiguous + "。"}])
    assert "failed_step" not in two_failures[1]
    mismatch = {**obj, "acceptance_criteria": [obj["acceptance_criteria"][0], "刷新后无论原值是否改变均显示上次内容。"]}
    incompatible = _event_comparisons([mismatch], rows)
    assert "shared_precondition" not in incompatible[1]
    assert "source_scenario" not in result[1]
    assert not _event_comparisons([{**obj, "evidence": [7]}], rows)
    assert not _event_comparisons([{**obj, "acceptance_criteria": ["写入失败时，刷新后恢复旧值。"]}], rows)
    # A real conflict at a single point in time must remain visible, including negation.
    obj["acceptance_criteria"][0] = "写入失败时，不保留当前编辑，清空内容。"
    assert "不保留" in _event_comparisons([obj], rows)[0]["criterion"]


def test_candidate_conflict_blocks_handoff(live, monkeypatch):
    import json
    from backend.discussions.engineering_handoff import _blocking
    from backend.discussions.spec_gaps import GapReport

    _, service, _, path, state, _ = live
    service.agent_mode = "real"

    async def model(_, sid, messages, size, **kwargs):
        obj = json.loads(messages[1]["content"])["objects"][0]
        row = {"object_id": obj["id"], "kind": "CONFLICT", "description": "验收值与公式冲突",
               "action": "按公式重新计算", "quote": None}
        return Completion(json.dumps({"findings": [row]}))

    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    body = GapAnalysisRequest(kind="candidate", depth="handoff_ready", semantic=True,
                              expected_state_version=state["state_version"])
    _, report = asyncio.run(analyze_gaps(service, state["id"], body, (path, "conflict", "hash")))
    assert report["semantic_status"] == "complete"
    assert any(g.rule_id == "semantic.conflict" for g in _blocking(GapReport.model_validate(report)))
    unchecked = body.model_copy(update={"semantic": False})
    _, latest = asyncio.run(analyze_gaps(service, state["id"], unchecked, (path, "unchecked", "hash")))
    assert any(g.rule_id == "semantic.conflict" for g in _blocking(GapReport.model_validate(latest)))
    session, meta = service._load(state["id"])
    assert not service._render(session, meta)["signoff_readiness"]["can_sign"]
    result = service._sign_off(session, draft_id=session.current_draft.draft_id, input_version=session.input_version)
    assert not result.ok and result.handoff is None
    assert "验收值与公式冲突" in result.findings[0].message


def test_model_cannot_invent_evidence(live, monkeypatch):
    import json
    _, service, _, path, state, _ = live
    service.agent_mode = "real"

    async def model(_, sid, messages, size, **kwargs):
        data = json.loads(messages[1]["content"])
        assert "json" in messages[0]["content"].lower()
        assert "1–650 characters" in messages[0]["content"]
        assert "Chinese sources" in messages[0]["content"]
        assert any(item.get("acceptance_criteria") for item in data["objects"])
        obj = data["objects"][0]
        assert data["sources"] and data["sources"][0]["seq"] in obj["evidence"]
        row = {"object_id": obj["id"], "kind": "CONFLICT", "description": "请核对", "action": "确认",
               "quote": "未出现的证据"}
        return Completion(json.dumps({"findings": [row]}))

    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    body = GapAnalysisRequest(kind="candidate", semantic=True, expected_state_version=state["state_version"])
    _, report = asyncio.run(analyze_gaps(service, state["id"], body, (path, "bad-source", "hash")))
    assert report["semantic_status"] == "failed"
    assert report["semantic_error"] == "semantic_unverified_quote"
    session, meta = service._load(state["id"])
    draft = session.current_draft
    assert not service._render(session, meta)["signoff_readiness"]["can_sign"]
    unchecked = body.model_copy(update={"semantic": False, "depth": "handoff_ready"})
    _, again = asyncio.run(analyze_gaps(service, state["id"], unchecked, (path, "unchecked", "hash")))
    assert again["semantic_status"] == "failed"
    from backend.discussions.engineering_handoff import engineering_view
    assert engineering_view(service, state["id"], draft.draft_id)["report_id"] is None
    assert not service._sign_off(session, draft_id=draft.draft_id, input_version=session.input_version).ok

    async def valid(*args, **kwargs):
        return Completion('{"findings":[]}')
    monkeypatch.setattr("backend.discussions.gap_service._model_call", valid)
    _, fixed = asyncio.run(analyze_gaps(service, state["id"], body, (path, "retry-valid", "hash")))
    assert fixed["semantic_status"] == "complete"
    assert service._sign_off(session, draft_id=draft.draft_id, input_version=session.input_version).ok


def test_s1_unverified_conflict_survives_refresh_and_requires_fresh_evidence(live, monkeypatch):
    import json
    from backend.discussions.engineering_handoff import engineering_view

    _, service, _, path, state, _ = live
    sid = state["id"]
    service.agent_mode = "real"
    original = service._load

    def load(*args, **kwargs):
        session, meta = original(*args, **kwargs)
        session.scribe_contract = 1
        return session, meta

    monkeypatch.setattr(service, "_load", load)
    calls = []

    async def model(_, sid, messages, size, **kwargs):
        calls.append(messages)
        if len(calls) == 2:
            return Completion('{"findings":[]}')
        obj = json.loads(messages[1]["content"])["objects"][0]
        row = dict(object_id=obj["id"], kind="CONFLICT", description="可能冲突", action="核实")
        return Completion(json.dumps({"findings": [row]}))

    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    body = GapAnalysisRequest(kind="candidate", depth="handoff_ready", semantic=True,
                              expected_state_version=state["state_version"])
    _, bad = asyncio.run(analyze_gaps(service, sid, body, (path, "s1-bad", "hash")))
    assert bad["semantic_error"] == "semantic_unverified_conflict" and bad["semantic_status"] == "failed"
    assert not any(gap["rule_id"] == "semantic.conflict" for gap in bad["gaps"])
    refresh = body.model_copy(update={"semantic": False})
    _, again = asyncio.run(analyze_gaps(service, sid, refresh, (path, "s1-refresh", "hash")))
    assert again["semantic_status"] == "failed"
    session, meta = load(sid)
    draft = session.current_draft
    assert not service._render(session, meta)["signoff_readiness"]["can_sign"]
    assert engineering_view(service, sid, draft.draft_id)["report_id"] is None
    fail = service._sign_off(session, draft_id=draft.draft_id, input_version=session.input_version)
    assert not fail.ok and any("未能核实冲突" in f.message for f in fail.findings)
    _, fixed = asyncio.run(analyze_gaps(service, sid, body, (path, "s1-retry", "hash")))
    assert fixed["semantic_status"] == "complete"
    assert service._sign_off(session, draft_id=draft.draft_id, input_version=session.input_version).ok
    _, cached = asyncio.run(analyze_gaps(service, sid, body, (path, "s1-cache", "hash")))
    assert cached["semantic_reused"] and len(calls) == 2


def test_analysis_ignores_legacy_session_ceiling_and_settles_usage(workspace, monkeypatch):
    from backend.roles.model_observation import may_send_model_call
    service, client, _ = workspace
    path, state = prepare_session(service, client)
    service.agent_mode = "real"
    sid = state["id"]
    session, meta = service._load(sid)
    session.call_budget = 1
    service.repo.save_after_decision(session, meta["state_version"])
    assert service.repo.reserve_model_call(sid, None)
    before = service.repo.adaptive_session_reservations(sid)

    async def complete(_, messages):
        assert may_send_model_call()
        from backend.roles.provider import Completion
        return Completion('{"findings": []}', {"total_tokens": 25})

    monkeypatch.setattr(ModelSettings, "discussion_provider", lambda *a, **kw: SimpleNamespace(complete=complete))
    body = GapAnalysisRequest(kind="working_draft", semantic=True,
                              expected_state_version=service._load(sid)[1]["state_version"])
    _, report = asyncio.run(analyze_gaps(service, sid, body, (path, "budget", "hash")))
    assert report["semantic_status"] != "budget_exhausted" and report["model_calls"] == 1
    assert service.repo.adaptive_session_reservations(sid) == before + 25
    assert service.repo.charged_model_calls(sid) == 2


def test_bounded_risk_selection_with_late_conflict(live, monkeypatch):
    import json
    from backend.discussions.design_objects import DesignObjectIndex
    from backend.discussions.gap_service import _semantic
    _, service, _, _, state, _ = live
    session, _ = service._load(state["id"])
    draft = session.current_draft
    captured = []

    async def model(_, sid, messages, size, **kwargs):
        assert size <= 12500 and kwargs["output_tokens"] == 900
        captured.append(json.loads(messages[1]["content"]))
        return Completion('{"findings":[]}')

    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    def review(order, long=False, missing=False):
        index = DesignObjectIndex(draft, 1)
        for n in order:
            text = "不得跨区" if n == 28 else "操作"
            index.add(f"R{n:02}", "requirement", text * (5000 if long else 1), seqs=(99999 if missing else 1,))
        for n in range(10):
            index.add(f"C{n}", "constraint", f"保护条件{n}", protected=True, seqs=(1,))
        if index.objects.get("R29"):
            index.edge("R29", "C9", "constraint")
        index.finish()
        gap = SimpleNamespace(severity="blocking", gap_type="CONFLICT", status="open", target_object_refs=["R29"])
        previous = SimpleNamespace(draft_id=draft.draft_id, gaps=[gap], semantic_status="disabled")
        return asyncio.run(_semantic(service, session, draft, "candidate", "structured", previous,
                                     "real", index, True, {}))

    for order in (range(1, 31), range(30, 0, -1)):
        observations, usage = review(order)
        assert "R29" in observations[0].targets and "R28" in observations[0].targets
        assert len(observations[0].targets) == 10 and usage["semantic_total"] == 30
        assert len(captured[-1]["constraints"]) == 8 and "保护条件9" in str(captured[-1]["constraints"])
    assert captured[0] == captured[1]
    assert review([])[0][0].outcome == "not_applicable"
    assert review([29], long=True)[1]["semantic_status"] == "budget_exhausted"
    assert review([29], missing=True)[1]["semantic_status"] == "failed"
    assert len(captured) == 2


def test_partial_coverage_never_closes_unsampled_issue(live, monkeypatch):
    import json
    from backend.discussions import gap_service
    from backend.discussions.design_objects import build_index
    _, service, _, path, state, _ = live
    service.agent_mode = "real"
    session, _ = service._load(state["id"])
    draft = session.current_draft
    index = build_index(session, draft, draft.version)
    calls = []

    async def complete(_, sid, messages, size, **kwargs):
        first = json.loads(messages[1]["content"])["objects"][0]["id"]
        findings = [] if calls else [{"object_id": first, "kind": "AMBIGUOUS", "description": "范围不清", "action": "核对"}]
        calls.append(first)
        return Completion(json.dumps({"findings": findings}))

    monkeypatch.setattr(gap_service, "_model_call", complete)
    monkeypatch.setattr(gap_service, "build_index", lambda *a: index)
    body = GapAnalysisRequest(kind="candidate", semantic=True, expected_state_version=state["state_version"])
    def run(key):
        return asyncio.run(analyze_gaps(service, state["id"], body, (path, key, "hash")))[1]
    original = run("first")
    gap = next(g for g in original["gaps"] if g["rule_id"].startswith("semantic."))
    for n in range(12):
        index.add(f"A{n:02}", "requirement", "禁止重复提交", seqs=(1,))
    revised = run("next")
    targets = next(item["targets"] for item in revised["observations"] if item["scope"] == "@semantic")
    assert len(targets) == 10 and calls[0] not in targets
    assert next(g for g in revised["gaps"] if g["gap_id"] == gap["gap_id"])["status"] != "closed"


@pytest.mark.parametrize(("raw", "code"), [
    ('{"findings":[],"findings":[]}', "semantic_duplicate_key"),
    ('{"findings":[', "semantic_invalid_json"),
    ('{"findings":[],"private field":"not allowed"}', "semantic_invalid_structure"),
    ('{"findings":[{"object_id":"x","kind":"typo","description":"a","action":"b"}]}', "semantic_invalid_kind"),
    ('{"findings":[{"object_id":"x","kind":"CONFLICT","description":"' + '证' * 651 + '","action":"a"}]}',
     "semantic_invalid_description_too_long"),
    ('{"findings":[{"object_id":"x","kind":"CONFLICT","description":"证据","action":"' + 'a' * 686 + '"}]}',
     "semantic_invalid_action_too_long"),
    ('{"findings":[{"object_id":"x","kind":"CONFLICT","description":"证据","action":"a","quote":"' + '证' * 880 + '"}]}',
     "semantic_invalid_quote_too_long"),
])
def test_semantic_output_fails_closed_with_safe_field_codes(live, monkeypatch, raw, code):
    _, service, _, path, state, _ = live
    service.agent_mode = "real"

    async def model(*args, **kwargs):
        return Completion(raw)

    monkeypatch.setattr("backend.discussions.gap_service._model_call", model)
    request = GapAnalysisRequest(kind="candidate", semantic=True, expected_state_version=state["state_version"])
    _, report = asyncio.run(analyze_gaps(service, state["id"], request, (path, "bad-json", "hash")))
    assert report["semantic_status"] == "failed"
    assert report["semantic_error"] == code
    session, meta = service._load(state["id"])
    assert not service._render(session, meta)["signoff_readiness"]["can_sign"]
