"""Stage 02 evaluation fixtures exercise the HTTP path without mutating artifacts."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.discussions.impact import analyze_intents
from backend.discussions.design_objects import build_index
from backend.discussions.impact_service import _model_call
from backend.discussions.routes import build_service, create_app
from backend.initial_drafts.contracts import WorkingDraft, working_draft_id
from backend.roles.provider import Completion, ProviderError
from discussion_orchestration.models import DraftRevision


def key():
    return {"Idempotency-Key": str(uuid4())}


def item(id, text, **fields):
    return dict(id=id, text=text, source_seqs=[1], status="proposed", **fields)


@pytest.fixture
def workspace(tmp_path):
    db = tmp_path / "stage02.sqlite"
    service = build_service(db)
    client = TestClient(create_app(service))
    yield service, client, db
    client.close()


def prepare_session(service, client):
    seed = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={"idea": "校园交易平台"}, headers=key())
    assert seed.status_code == 201, seed.text
    sid = seed.json()["id"]
    session, meta = service.repo.load_state(sid)
    version = {"id": "policy", "version": 1}
    content = {
        "product_name": "校园集市",
        "positioning": item("positioning", "校园交易服务"),
        "modules": [
            item("mod-orders", "跟踪订单", name="订单"),
            item("mod-payment", "结算及退款依赖", name="支付", depends_on=["mod-orders"]),
            item("mod-search", "检索商品", name="商品搜索"),
            item("mod-messages", "发送站内私信", name="私信功能"),
        ],
        "actors": [item("merchant", "商家")],
        "scenarios": [item("buying", "买家下单", actor_ids=["merchant"], trigger="提交订单", outcome="订单创建")],
        "business_flows": [item("order-flow", "订单流程", steps=[
            item("review-order", "审核订单", module_id="mod-orders", actor_id="merchant", outcome="订单待付款"),
        ])],
        "constraints": [{"id": "USER-campus", "text": "仅限校园内部", "origin": "user", "source_seqs": [1]}],
    }
    working = WorkingDraft(
        session_id=sid, draft_id=working_draft_id(sid, 1, 1), revision=1, input_version=1,
        content=content, source_seqs=(1,), template_ref=version, policy_ref=version,
        created_at="2026-01-01T00:00:00Z",
    )
    session.initial_draft = working.as_working_revision()
    service.repo.save_after_decision(session, meta["state_version"])
    path = f"/api/v1/discussions/{sid}"
    return path, client.get(path).json()


def propose(client, path, state, description, *, source="requirement_change", scope="local", item_id=None, **extra):
    draft = state["initial_draft"] if source == "requirement_change" else state["active_draft"]
    body = {
        "source": source, "description": description, "scope": scope, "analysis_required": True,
        "target": {"kind": "working_draft" if source == "requirement_change" else "candidate", "item_id": item_id},
        "base_draft_id": draft["draft_id"], "base_revision": draft.get("revision", draft.get("version")),
        "input_version": state["input_version"], "expected_state_version": state["state_version"], "source_seqs": [1],
        **extra,
    }
    return client.post(path + "/changes", json=body, headers=key())


def analyze(client, path, state, change, *, headers=None, **fields):
    url = f"{path}/changes/{change['change_id']}/impact"
    return client.post(url, json={"expected_state_version": state["state_version"], **fields}, headers=headers or key())


def command(client, path, state, report, action, headers=None):
    url = f"{path}/changes/{report['change_id']}/impact/{report['report_id']}/actions"
    return client.post(url, headers=headers or key(), json={"action": action, "expected_state_version": state["state_version"]})


def test_rename_and_noop_use_zero_tokens_and_guard_legacy_submission(workspace):
    service, client, _ = workspace
    path, state = prepare_session(service, client)
    for name, expected, roles in [("新校园集市", "DIRECT", ["host"]), ("校园集市", "NO_OP", [])]:
        proposal = propose(client, path, state, f"将产品名称改为{name}").json()
        request_key = key()
        response = analyze(client, path, state, proposal, headers=request_key)
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["effective_scope"] == expected
        assert report["required_roles"] == roles
        assert report["usage"]["model_calls"] == report["usage"]["prompt_tokens"] == 0
        assert analyze(client, path, state, proposal, headers=request_key).json() == report
        if expected == "DIRECT":
            confirmed = command(client, path, state, report, "confirm")
            assert confirmed.status_code == 200, confirmed.text
            assert confirmed.json()["analysis_status"] == "confirmed"
            legacy = client.post(f"{path}/changes/{proposal['change_id']}/actions", headers=key(),
                                 json={"action": "submit", "expected_state_version": state["state_version"]})
            assert legacy.status_code == 409
        else:
            assert command(client, path, state, report, "confirm").status_code == 409
    assert client.get(path).json() == state


@pytest.mark.parametrize("description,expected,types", [
    ("新增退款功能，修改订单流程", "CROSS_MODULE", ["ADD", "UPDATE"]),
    ("删除订单", "NEEDS_CLARIFICATION", ["REMOVE"]),
    ("修改硬性约束仅限校园内部", "NEEDS_CLARIFICATION", ["CONSTRAINT_CHANGE"]),
    ("删除私信功能，增加举报机制，同时将应用限制在校园内部使用", "GLOBAL", ["REMOVE", "ADD", "SCOPE_CHANGE"]),
    ("丰富订单", "CROSS_MODULE", ["EXPAND"]),
    ("新增私信功能", "NO_OP", ["NO_CHANGE"]),
])
def test_intent_and_scope_evaluation(workspace, description, expected, types):
    service, client, _ = workspace
    service.agent_mode = "simulation"
    path, state = prepare_session(service, client)
    proposal = propose(client, path, state, description)
    assert proposal.status_code == 201, proposal.text
    response = analyze(client, path, state, proposal.json())
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["effective_scope"] == expected, report
    assert [intent["type"] for intent in report["detected_intents"]] == types
    if expected == "CROSS_MODULE":
        assert report["requested_scope"] == "local"
        assert report["requires_confirmation"]
        indirect = {item["object_id"]: item for item in report["indirectly_affected"]}
        assert indirect["mod-payment"]["permission"] == "check_only"
        assert any(link["relation"] == "depends_on" for link in indirect["mod-payment"]["path"])
        direct = report["directly_affected"]
        assert sum(item["object_id"] is None for item in direct) == ("ADD" in types)
    if types == ["REMOVE"]:
        assert report["risk_level"] == "high"
        assert "支付" in report["clarification_questions"][0]
    if types == ["CONSTRAINT_CHANGE"]:
        assert report["affected_constraints"] == ["USER-campus"]
        assert report["directly_affected"][0]["permission"] == "protected"
    assert client.get(path).json() == state


def test_unknown_cross_session_cancel_stale_and_restart(workspace):
    service, client, db = workspace
    path, state = prepare_session(service, client)
    other, other_state = prepare_session(service, client)
    bad = propose(client, path, state, "修改订单", base_draft_id=other_state["initial_draft"]["draft_id"])
    assert bad.status_code == 422
    invalid = propose(client, path, state, "修改 `mod-does-not-exist`").json()
    assert analyze(client, path, state, invalid).status_code == 422
    proposal = propose(client, path, state, "新增退款功能，修改订单流程").json()
    response = analyze(client, path, state, proposal)
    assert response.status_code == 200, response.text
    report = response.json()
    assert analyze(client, other, other_state, proposal).status_code == 404
    with TestClient(create_app(build_service(db))) as restarted:
        assert restarted.get(path + "/impact-reports").json()["items"] == [report]
        canceled = command(restarted, path, state, report, "cancel")
        assert canceled.status_code == 200, canceled.text
        assert canceled.json()["analysis_status"] == "canceled"
        assert restarted.get(path).json() == state
    next_proposal = propose(client, path, state, "修改订单").json()
    report = analyze(client, path, state, next_proposal).json()
    sid = state["id"]
    session, meta = service.repo.load_state(sid)
    changed = WorkingDraft.model_validate(session.initial_draft.content).model_copy(update={
        "draft_id": working_draft_id(sid, 1, 2), "revision": 2,
    })
    session.previous_outlines.append(session.initial_draft)
    session.initial_draft = changed.as_working_revision()
    service.repo.save_after_decision(session, meta["state_version"])
    fresh = client.get(path).json()
    assert client.get(path + "/impact-reports").json()["items"][-1]["analysis_status"] == "stale"
    assert command(client, path, fresh, report, "confirm").status_code == 409


def test_failed_real_adapter_retries_and_keeps_report_history(workspace, monkeypatch):
    import backend.discussions.impact_service as adapter

    service, client, _ = workspace
    service.agent_mode = "real"
    path, state = prepare_session(service, client)
    proposal = propose(client, path, state, "修改订单").json()
    calls = []

    async def model(_service, _sid, messages, size):
        calls.append((messages, size))
        if len(calls) == 1:
            raise ProviderError("rate_limit")
        return Completion('{"intents":[{"type":"UPDATE","target_ids":["mod-orders"],"summary":"修改订单"}]}',
                          {"prompt_tokens": 330, "completion_tokens": 36})

    monkeypatch.setattr(adapter, "_model_call", model)
    result = analyze(client, path, state, proposal)
    assert result.json()["analysis_status"] == "failed", result.text
    recovered = analyze(client, path, state, proposal, requested_scope="global", supplement="只调整处理规则")
    report = recovered.json()
    assert report["analysis_status"] == "ready", recovered.text
    assert report["usage"] == {"mode": "real", "model_calls": 1, "prompt_bytes": calls[-1][1],
                               "prompt_tokens": 330, "completion_tokens": 36}
    assert "仅限校园内部" in calls[-1][0][1]["content"]
    assert calls[-1][1] <= 12000
    history = client.get(f"{path}/changes/{proposal['change_id']}/impact").json()["items"]
    assert [entry["analysis_status"] for entry in history] == ["ready", "superseded"]
    assert client.get(path).json() == state


def test_single_candidate_edit_keeps_scope_across_supplements(workspace):
    service, client, _ = workspace
    path, state = prepare_session(service, client)
    session, meta = service.repo.load_state(state["id"])
    session.drafts.append(DraftRevision(
        draft_id=f"{state['id']}-v1", version=1, input_version=1, source_seqs=(1,),
        based_on_working_draft_id=session.initial_draft.draft_id,
        content={"product_name": "图书", "requirements": [
            {"id": key, "kind": "functional", "priority": "must", "text": text,
             "acceptance_criteria": [text + "可见"], "source_seqs": [1]}
            for key, text in (("FR-06", "总体进度"), ("FR-08", "导入结果"))]},
    ))
    service.repo.save_after_decision(session, meta["state_version"])
    state = client.get(path).json()
    change = propose(client, path, state, "只修订 FR-06 的总体进度：当前页数之和除以总页数之和。空库显示空状态。",
                     source="candidate_revision").json()
    service.agent_mode = "real"
    for answer in ("", "空库时显示横线。例如 1/3 显示 33%。不同步改FR-08。"):
        report = analyze(client, path, state, change, supplement=answer).json()
        assert report["analysis_status"] == "ready", report
        assert [item["object_id"] for item in report["directly_affected"]] == ["FR-06"]
        assert not report["requires_confirmation"] and not report["clarification_questions"]
        assert report["usage"]["model_calls"] == 0 and report["supplement"] == answer
    for answer in ("不修改FR-06，保持原样。", "上一条作废，改为下期实现。", "撤回本次修改"):
        report = analyze(client, path, state, change, supplement=answer).json()
        assert report["effective_scope"] == "NO_OP" and not report["directly_affected"]
        assert command(client, path, state, report, "confirm").status_code == 409
    for answer in ("是否改为整数还是保留小数？", "同时修改 FR-08 的导入规则", "同时删除登录模块。"):
        report = analyze(client, path, state, change, supplement=answer).json()
        assert report["analysis_status"] == "needs_clarification" and report["requires_confirmation"]
        assert not report["directly_affected"] and report["usage"]["model_calls"] == 0
        assert command(client, path, state, report, "confirm").status_code == 409
    service.agent_mode = state["agent_mode"]
    assert client.get(path).json() == state


def test_candidate_requirements_trace_acceptance_conditions(workspace):
    service, client, _ = workspace
    path, state = prepare_session(service, client)
    session, meta = service.repo.load_state(state["id"])
    session.drafts.append(DraftRevision(
        draft_id=f"{state['id']}-v1", version=1, input_version=1, source_seqs=(1,),
        based_on_working_draft_id=session.initial_draft.draft_id,
        content={"product_name": "校园集市", "design_decisions": [
            {"id": "ADR-order", "topic": "预约结果", "conclusion": "显示结果", "rationale": "复核预约",
             "module_ids": ["mod-orders"], "requirement_ids": ["FR-01"], "source_seqs": [1]}], "requirements": [
            {"id": "FR-01", "kind": "functional", "priority": "must", "text": "预约",
             "module_ids": ["mod-orders"], "constraint_ids": ["USER-campus"],
             "acceptance_criteria": ["预约结果可见"], "source_seqs": [1]},
        ]},
    ))
    service.repo.save_after_decision(session, meta["state_version"])
    state = client.get(path).json()
    proposal = propose(client, path, state, "细化 FR-01 的验收", source="candidate_revision", item_id="FR-01")
    assert proposal.status_code == 201, proposal.text
    result = analyze(client, path, state, proposal.json()).json()
    assert result["directly_affected"][0]["object_id"] == "FR-01"
    direct = {r["object_id"]: r["permission"] for r in result["directly_affected"]}
    indirect = {r["object_id"]: r["permission"] for r in result["indirectly_affected"]}
    assert direct == {"FR-01": "proposed_change"}
    assert indirect.pop("mod-orders") == indirect.pop("ADR-order") == "check_only"
    assert indirect.pop("USER-campus") == "protected"
    assert len(indirect) == 1 and next(iter(indirect)).startswith("@FR-01:acceptance:")
    assert result["analysis_status"] == "ready"
    # A confirmed requirement change must never authorize writes to linked objects.
    from backend.discussions.impact import ImpactReport
    from backend.discussions.spec_patch import merge_patch
    from test_spec_patch import operation
    confirmed = command(client, path, state, result, "confirm")
    assert confirmed.status_code == 200, confirmed.text
    report = ImpactReport.model_validate(confirmed.json())
    original = session.drafts[-1].content
    for target, kind in (("mod-orders", "module"), ("USER-campus", "constraint"), ("ADR-order", "requirement")):
        op = operation("unauthorized", kind, "UPDATE_FIELD", target, field="text", expected="old", value="new")
        preview, _ = merge_patch(original, "candidate", report, (op,))
        assert not preview.can_merge and not preview.changes
    for target, permission in (("mod-orders", "check_only"), ("ADR-order", "check_only"), ("USER-campus", "protected")):
        proposal = propose(client, path, state, f"修改 `{target}`", source="candidate_revision", item_id=target)
        assert proposal.status_code == 201, proposal.text
        report = analyze(client, path, state, proposal.json()).json()
        assert {r["object_id"]: r["permission"] for r in report["directly_affected"]}[target] == permission


def test_withdrawing_during_model_call_discards_result(workspace, monkeypatch):
    import backend.discussions.impact_service as adapter

    service, client, _ = workspace
    service.agent_mode = "real"
    path, state = prepare_session(service, client)
    proposal = propose(client, path, state, "修改订单").json()
    started, resume = Event(), Event()

    async def model(*_args):
        started.set()
        assert await asyncio.to_thread(resume.wait, 5)
        return Completion('{"intents":[{"type":"UPDATE","target_ids":["mod-orders"],"summary":"修改订单"}]}')

    monkeypatch.setattr(adapter, "_model_call", model)
    with ThreadPoolExecutor(max_workers=1) as thread:
        analysis = thread.submit(analyze, client, path, state, proposal)
        try:
            assert started.wait(5)
            withdrawn = client.post(f"{path}/changes/{proposal['change_id']}/actions", headers=key(),
                                    json={"action": "withdraw", "expected_state_version": state["state_version"]})
            assert withdrawn.status_code == 200, withdrawn.text
        finally:
            resume.set()
        assert analysis.result().status_code == 409
    assert client.get(path + "/impact-reports").json()["items"] == []
    assert client.get(path).json() == state


@pytest.mark.skipif(os.getenv("RUN_REAL_IMPACT_EVAL") != "1", reason="显式启用在线质量评估")
def test_real_model_impact_quality(workspace):
    service, client, _ = workspace
    path, state = prepare_session(service, client)
    session, _ = service.repo.load_state(state["id"])
    proposal = propose(client, path, state, "删除私信功能，增加举报机制。同时将平台范围限制在校园内部。").json()
    change = service.changes(state["id"], proposal["change_id"])
    index = build_index(session, session.initial_draft, 1)

    async def provider(messages, size):
        return await _model_call(service, state["id"], messages, size)

    output, usage = asyncio.run(analyze_intents(change, index, session, change.description, "real", provider))
    print(f"Impact evaluation usage: {usage.model_dump_json()}")
    assert usage.model_calls == 1
    assert {"REMOVE", "ADD", "SCOPE_CHANGE"} <= {intent.type for intent in output.intents}
    assert any("mod-messages" in intent.target_ids for intent in output.intents if intent.type == "REMOVE")

def test_candidate_issue_refs_distinguish_working_only_targets_from_broken_links(workspace):
    from discussion_orchestration import Issue, Role, Severity

    service, client, _ = workspace
    _, state = prepare_session(service, client)
    session, _ = service.repo.load_state(state["id"])
    draft = DraftRevision(draft_id="candidate", version=1, input_version=1, source_seqs=(1,),
                          based_on_working_draft_id=session.initial_draft.draft_id, content={"requirements": []})
    session.issues["I"] = Issue("I", "T", Role.CHALLENGER, "检查范围", Severity.MAJOR,
                                source_seqs=(1,), draft_refs=("buying", "mod-orders", "missing"))
    index = build_index(session, draft, 1)
    assert index.invalid_relations == ["@issue:I → missing（review）"]
    assert [key for key, _ in index.adjacency["@issue:I"]] == ["mod-orders"]


def test_candidate_index_uses_bound_modules_and_typed_nonfunctional_links(workspace):
    from dataclasses import replace

    service, client, _ = workspace
    _, state = prepare_session(service, client)
    session, _ = service.repo.load_state(state["id"])
    original = session.initial_draft
    session.previous_outlines.append(original)
    session.initial_draft = replace(original, draft_id="later", content={"content": {"modules": []}})
    row = {"id": "NFR-01", "kind": "nonfunctional", "text": "仅限校内访问", "source_seqs": [1],
           "module_ids": ["mod-orders"], "constraint_ids": ["USER-campus"], "acceptance_criteria": ["外部访问被拒绝"]}
    draft = DraftRevision(draft_id="candidate", version=1, input_version=1, source_seqs=(1,),
                          based_on_working_draft_id=original.draft_id, content={"requirements": [row]})
    index = build_index(session, draft, 1)
    assert index.objects["NFR-01"].kind == "nonfunctional_requirement"
    assert {index.objects[key].kind for key, _ in index.adjacency["NFR-01"]} == {"module", "constraint", "acceptance"}
    assert not [error for error in index.unknown if not error.startswith("基线未记录")]
    for invalid in ({"module_ids": ["USER-campus"]}, {"constraint_ids": ["mod-orders"]},
                    {"module_ids": ["mod-orders", "mod-orders"]}):
        bad = replace(draft, content={"requirements": [{**row, **invalid}]})
        assert any("NFR-01" in error for error in build_index(session, bad, 1).unknown)

def test_impact_model_allows_rich_completion(workspace):
    import asyncio; from types import SimpleNamespace; from unittest.mock import AsyncMock, Mock; from backend.discussions.impact_service import _model_call
    service, client, _ = workspace; _, state = prepare_session(service, client)
    provider = SimpleNamespace(complete=AsyncMock(return_value=SimpleNamespace(content="x" * 6000, usage={"total_tokens": 1500}))); settings = SimpleNamespace(discussion_provider=Mock(return_value=provider)); service.model_settings = settings
    result = asyncio.run(_model_call(service, state["id"], [], 1)); assert settings.discussion_provider.call_args.kwargs["max_tokens"] >= 4096; assert len(result.content) == 6000
