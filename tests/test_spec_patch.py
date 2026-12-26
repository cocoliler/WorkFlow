"""Stage 03 merge, transaction and independent review acceptance."""

import asyncio
import json
import os
from time import perf_counter
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.design_objects import text_object_key
from backend.discussions.impact import AffectedObject, AnalysisUsage, DetectedIntent, ImpactReport
from backend.discussions.routes import build_service, create_app, install
from backend.discussions.spec_patch import PatchOperation, bind_operations, content_hash, merge_patch
from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider


def key():
    return {"Idempotency-Key": str(uuid4())}


def approval(*pairs, adds=False, approved=()):
    direct = [AffectedObject(object_id=identifier, kind=kind, title=identifier, reason="explicit",
                             permission="protected" if kind == "constraint" else "proposed_change")
              for identifier, kind, _ in pairs]
    if adds:
        direct.append(AffectedObject(kind="module", title="new module", reason="explicit", permission="proposed_change"))
    return ImpactReport(
        report_id="r1", change_id="c1", session_id="s1", base_draft_id="d1", base_revision=1, input_version=1,
        requested_scope="local", detected_intents=tuple(DetectedIntent(type=verb, summary=identifier,
                                                                       target_ids=(identifier,))
                                                        for identifier, _, verb in pairs),
        directly_affected=direct, protected_objects=tuple(item for item in direct if item.permission == "protected"),
        analysis_status="confirmed", approved_constraint_ids=approved,
        created_at="2026-01-01T00:00:00Z", usage=AnalysisUsage(mode="rules"),
    )


def operation(identifier, kind, action, target, *, field=None, expected=None, value=None, deps=(), seqs=(1,)):
    return PatchOperation(operation_id=identifier, object_type=kind, operation_type=action, target_id=target,
                          field_path=field, expected_hash=content_hash(expected) if action != "ADD_OBJECT" else None,
                          value=value, reason="test proposal", source_seqs=seqs, depends_on_operations=deps)


def test_stable_ids_independent_merge_and_repeat_are_deterministic():
    first = {"id": "FR-1", "kind": "functional", "text": "旧需求", "priority": "must",
             "source_seqs": [1], "acceptance_criteria": ["首次确认成功"]}
    second = {**first, "id": "FR-2", "text": "无关条目"}
    base = {"requirements": [first, second]}
    report = approval(("FR-1", "requirement", "REFINE"), adds=True)
    add = operation("add", "requirement", "ADD_OBJECT", "FR-3",
                    value={"text": "管理员审核", "priority": "must", "acceptance_criteria": ["能观察审核结果"]})
    duplicate = add.model_copy(update={"operation_id": "copy"})
    refine = operation("refine", "requirement", "REFINE_REQUIREMENT", "FR-1", expected="旧需求", value="明确需求")
    one, result = merge_patch(base, "candidate", report, (refine, add, duplicate))
    two, again = merge_patch(base, "candidate", report, (refine, add, duplicate))
    assert one.can_merge and (one, result) == (two, again)
    assert len(one.changes) == 2
    assert [item["id"] for item in result["requirements"]] == ["FR-1", "FR-2", "FR-3"]
    assert result["requirements"][0]["acceptance_criteria"] == first["acceptance_criteria"]
    assert result["requirements"][1] == second
    assert base["requirements"][0]["text"] == "旧需求"
    generated = bind_operations(report, (add.model_copy(update={"target_id": None}),
                                         duplicate.model_copy(update={"target_id": None})))
    assert generated[0].target_id == generated[1].target_id
    assert len(merge_patch(base, "candidate", report, generated)[0].changes) == 1


def test_working_steps_links_and_protection():
    base = {"modules": [{"id": "a", "depends_on": []}, {"id": "b", "depends_on": []}],
            "business_flows": [{"id": "f", "steps": [{"id": "step", "module_id": "a", "text": "旧步骤"}]}],
            "constraints": [{"id": "USER-policy", "text": "仅总部", "origin": "user", "source_seqs": [1]}]}
    report = approval(("step", "flow_step", "UPDATE"), ("a", "module", "UPDATE"),
                      ("USER-policy", "constraint", "CONSTRAINT_CHANGE"), approved=("USER-policy",))
    step = operation("link", "flow_step", "LINK_OBJECT", "step", field="module_id", expected="a", value="b")
    revise = operation("link-module", "module", "LINK_OBJECT", "a", field="depends_on", expected=[], value="b", deps=("link",))
    protected = operation("policy", "constraint", "REPLACE_OBJECT", "USER-policy",
                          expected=base["constraints"][0], value={"text": "仅校内"})
    attempted, _ = merge_patch(base, "working_draft", report, (step, revise, protected))
    assert not attempted.can_merge
    assert attempted.conflicts[-1].code == "protected_object"
    accepted, result = merge_patch(base, "working_draft", report, (step, revise, protected),
                                   replacement_evidence=(("USER-policy", 1),))
    assert accepted.can_merge
    assert result["business_flows"][0]["steps"][0]["module_id"] == "b"
    assert result["modules"][0]["depends_on"] == ["b"]
    assert result["constraints"][0]["text"] == "仅校内"


def test_replace_only_the_explicitly_authorized_acceptance_item():
    item = {"id": "FR-1", "kind": "functional", "priority": "must", "text": "拒绝非法输入",
            "acceptance_criteria": ["范围待确认", "缺少字段返回 INVALID"], "source_seqs": [1]}
    base = {"requirements": [item]}

    target = "@" + text_object_key("FR-1", "acceptance", "范围待确认") + ":1"
    targeted = approval(("FR-1", "requirement", "UPDATE"), (target, "acceptance", "UPDATE"))
    only_requirement = approval(("FR-1", "requirement", "UPDATE"))
    expected = item["acceptance_criteria"]
    updated = ["小数返回 INVALID，测试待执行", expected[1]]
    revise = operation("replace-acceptance", "requirement", "UPDATE_FIELD", "FR-1",
                       field="acceptance_criteria", expected=expected, value=updated)
    preview, result = merge_patch(base, "candidate", targeted, (revise,))
    assert preview.can_merge and result["requirements"][0]["acceptance_criteria"] == updated
    denied, _ = merge_patch(base, "candidate", only_requirement, (revise,))
    assert not denied.can_merge and denied.conflicts[0].code == "outside_authority"
    for extra in (updated[:1], [updated[0], "另一个未授权用例"]):
        denied, _ = merge_patch(base, "candidate", targeted, (revise.model_copy(update={"value": extra}),))
        assert not denied.can_merge and denied.conflicts[0].code == "outside_authority"


@pytest.mark.parametrize("case,expected", [
    ("competing", "competing_write"), ("delete_write", "competing_write"), ("unapproved", "outside_authority"),
    ("missing_link", "invalid_operation"), ("duplicate", "invalid_operation"), ("dependency", "operation_dependency"),
    ("old_value", "invalid_operation"),
])
def test_conflicts_do_not_produce_a_publishable_hash(case, expected):
    base = {"modules": [{"id": "mod-a", "name": "旧名", "depends_on": []}, {"id": "mod-b", "depends_on": []}]}
    report = approval(("mod-a", "module", "REMOVE"), ("mod-a", "module", "UPDATE"), adds=True)
    rename = operation("rename", "module", "UPDATE_FIELD", "mod-a", field="name", expected="旧名", value="新名")
    operations = {
        "competing": (rename, rename.model_copy(update={"operation_id": "other", "value": "竞争"})),
        "delete_write": (operation("delete", "module", "REMOVE_OBJECT", "mod-a", expected=base["modules"][0]), rename),
        "unapproved": (rename.model_copy(update={"target_id": "mod-b"}),),
        "missing_link": (operation("link", "module", "LINK_OBJECT", "mod-a", field="depends_on", expected=[], value="gone"),),
        "duplicate": (operation("add", "module", "ADD_OBJECT", "mod-a", value={"name": "重复"}),),
        "dependency": (rename.model_copy(update={"depends_on_operations": ("other",)}),),
        "old_value": (rename.model_copy(update={"expected_hash": content_hash("过期值")}),),
    }[case]
    report, _ = merge_patch(base, "working_draft", report, operations)
    assert not report.can_merge and report.content_hash is None
    assert report.conflicts[0].code == expected
    assert base["modules"][0]["name"] == "旧名"


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "1")
    monkeypatch.setenv("DISCUSSION_INITIAL_CONSTRAINTS", "[]")
    raw_complete = SimulationProvider.complete
    review_verdict = {"value": "PASS"}

    async def complete(self, request, messages):
        result = await raw_complete(self, request, messages)
        if request.kind != "review":
            return result
        response = json.loads(result.content)
        response.update(verdict=review_verdict["value"], findings=[], questions=[])
        if review_verdict["value"] == "REVISE":
            target = next(iter(request.draft.source_map))
            response["findings"] = [{"issue_id": "PATCH-REVIEW-1", "target_item": target, "severity": "advisory",
                                     "owner_role": "product", "status": "open", "description": "审核流程仍有疑问",
                                     "closure_condition": "验收行为有明确结果", "source_seqs": [1]}]
        if review_verdict["value"] == "OFFLINE":
            item = request.draft.content["requirements"][0]
            fixed = "在线校验" not in item["text"] and all(
                word in item["text"] for word in ("断网", "本地导出", "不重复写入"))
            response.update(verdict="PASS" if fixed else "REVISE", findings=[{
                "issue_id": "I-07", "target_item": item["id"], "severity": "blocking",
                "owner_role": "product", "status": "closed" if fixed else "open",
                "description": "提交预约依赖在线校验", "closure_condition": "断网可预约，不重复写入，支持本地导出",
                "source_seqs": list(request.draft.source_map[item["id"]])}])
        return Completion(json.dumps(response), result.usage)

    monkeypatch.setattr(SimulationProvider, "complete", complete)
    db = tmp_path / "patch.sqlite"
    service = build_service(db)
    app = FastAPI()
    install(app, service, with_agents=True, with_export=True)
    with TestClient(app) as client:
        response = client.post(f"/api/v1/projects/{uuid4()}/discussions", headers=key(),
                               json={"idea": "名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。"})
        assert response.status_code == 201, response.text
        path = f"/api/v1/discussions/{response.json()['id']}"
        state = client.get(path).json()
        assert state["status"] == "awaiting_confirmation", state
        yield client, service, db, path, state, review_verdict


def app_plan(client, path, state, text, *, kind="candidate", constraints=(), source_seqs=(1,)):
    base = state["active_draft"] if kind == "candidate" else state["initial_draft"]
    version = state["state_version"]
    request = {"source": "requirement_change", "description": text, "scope": "local",
               "target": {"kind": kind}, "analysis_required": True, "source_seqs": source_seqs,
               "base_draft_id": base["draft_id"], "base_revision": base.get("version", base.get("revision")),
               "input_version": state["input_version"], "expected_state_version": version}
    created = client.post(path + "/changes", json=request, headers=key())
    assert created.status_code == 201, created.text
    url = f"{path}/changes/{created.json()['change_id']}"
    report = client.post(url + "/impact", json={"expected_state_version": version}, headers=key())
    assert report.status_code == 200, report.text
    confirmed = client.post(url + f"/impact/{report.json()['report_id']}/actions", headers=key(),
                            json={"action": "confirm", "expected_state_version": version, "approve_constraint_ids": constraints})
    assert confirmed.status_code == 200, confirmed.text
    return url


def generate(client, url, state):
    generated = client.post(url + "/patches/generate", json={"expected_state_version": state["state_version"]}, headers=key())
    assert generated.status_code == 201, generated.text
    return generated.json()


def manual_preview(client, url, state, operations):
    response = client.post(url + "/patches", headers=key(), json={
        "expected_state_version": state["state_version"],
        "operations": [op.model_dump(mode="json") for op in operations],
    })
    assert response.status_code == 201, response.text
    return response.json()


def apply(client, url, state, patch, *, headers=None, **overrides):
    return client.post(url + f"/patches/{patch['patch_id']}/actions", headers=headers or key(), json={
        "action": "apply", "expected_state_version": state["state_version"],
        "patch_hash": patch["preview"]["patch_hash"], "preview_hash": patch["preview"]["preview_hash"], **overrides,
    })


def sign(client, path, state):
    response = client.post(path + "/confirm", headers=key(), json={"draft_id": state["active_draft"]["draft_id"],
                           "input_version": state["input_version"], "expected_state_version": state["state_version"]})
    assert response.status_code == 200, response.text
    return response.json()


def test_review_blocks_generation_and_apply_but_permits_cancellation(live):
    from discussion_orchestration.enums import SessionStatus, WaitingFor

    client, service, _, path, state, _ = live
    url = app_plan(client, path, state, "新增管理员审核功能")
    patch = generate(client, url, state)
    assert set(client.get(url + "/patches").json()["available_actions"]) == {"apply", "cancel", "generate"}
    session, meta = service.repo.load_state(state["id"])
    session.status, session.waiting_for = SessionStatus.REVIEWING, WaitingFor.REVIEW
    service.repo.save_after_decision(session, meta["state_version"])
    current = client.get(path).json()
    view = client.get(url + "/patches").json()
    assert view["available_actions"] == ["cancel"]
    assert "评审" in view["publication_block"] == client.get(path + "/impact-reports").json()["publication_block"]
    result = client.post(url + "/patches/generate", headers=key(),
                         json={"expected_state_version": current["state_version"]})
    assert result.status_code == 409 and result.json()["error"]["message"] == view["publication_block"]
    assert apply(client, url, current, patch).status_code == 409
    assert apply(client, url, current, patch, action="cancel").status_code == 200
    assert client.get(url + "/patches").json()["available_actions"] == []


def test_admin_review_e2e_preserves_signed_baseline_and_requires_new_review(live):
    client, service, db, path, _, _ = live
    old = client.get(path).json()
    assert sign(client, path, old)["decision"]["ok"]
    before = client.get(path).json()
    old_id = before["active_draft"]["draft_id"]
    url = app_plan(client, path, before, "新增管理员审核功能")
    preview = generate(client, url, before)
    assert preview["preview"]["can_merge"], preview["preview"]
    assert preview["author"] == "product"
    assert client.get(path).json() == before
    assert apply(client, url, before, preview, preview_hash="0" * 64).status_code == 409
    replay = key()
    applied = apply(client, url, before, preview, headers=replay)
    assert applied.status_code == 200, applied.text
    assert applied.json()["session"]["status"] == "reviewing"
    assert applied.json()["session"]["active_draft"]["review_verdict"] is None
    assert apply(client, url, before, preview, headers=replay).json() == applied.json()
    updated = client.get(path).json()
    draft = updated["active_draft"]
    assert draft["parent_id"] == old_id
    assert draft["patch_metadata"]["content_hash"] == preview["preview"]["content_hash"]
    unchanged = before["active_draft"]["content"]["requirements"]
    assert draft["content"]["requirements"][:len(unchanged)] == unchanged
    assert draft["review_verdict"] == "pass"
    assert sign(client, path, updated)["decision"]["ok"]
    with TestClient(create_app(build_service(db))) as restarted:
        recorded = restarted.get(url + "/patches").json()["items"][0]
        assert recorded["status"] == "applied"
        assert recorded["result_draft_id"] == draft["draft_id"]
        assert service.repo.get_signed_draft(before["id"], old_id)["content_json"]
    exported = client.get(path + "/export", params={"draft_id": old_id})
    assert exported.status_code == 200 and exported.json()["schema_version"] == "1.0"
    newest = client.get(path + "/export", params={"draft_id": draft["draft_id"]})
    assert newest.status_code == 200 and "patch_metadata" not in newest.json()


def test_stale_superseded_and_transaction_rollback(live, monkeypatch):
    client, service, _, path, state, _ = live
    url = app_plan(client, path, state, "将产品名称改为新预约")
    first = generate(client, url, state)
    second = generate(client, url, state)
    assert apply(client, url, state, first).status_code == 409
    sync_derived = service.repo._sync_derived
    with monkeypatch.context() as local:
        def fail(*args, **kwargs):
            sync_derived(*args, **kwargs)
            raise RuntimeError("simulated storage failure")
        local.setattr(service.repo, "_sync_derived", fail)
        with pytest.raises(RuntimeError, match="simulated storage failure"):
            apply(client, url, state, second)
    assert client.get(path).json() == state
    assert client.get(url + "/patches").json()["items"][0]["status"] == "previewed"
    assert apply(client, url, state, second).json()["decision"]["ok"]
    assert apply(client, url, client.get(path).json(), second).status_code == 409


def test_advisory_revise_verdict_can_sign_hash_bound_patched_candidate(live):
    client, _, _, path, state, reviewer = live
    url = app_plan(client, path, state, "将产品名称改为新预约")
    reviewer["value"] = "REVISE"
    assert apply(client, url, state, generate(client, url, state)).json()["decision"]["ok"]
    updated = client.get(path).json()
    assert updated["active_draft"]["review_verdict"] == "revise", updated
    assert sign(client, path, updated)["decision"]["ok"]


@pytest.mark.parametrize("note", ["按本版评审意见修订", "保留本地导出"])
def test_remediation_keeps_review_and_user_note(live, note):
    client, _, _, path, state, reviewer = live
    url = app_plan(client, path, state, "将产品名称改为新预约")
    reviewer["value"] = "REVISE"
    assert apply(client, url, state, generate(client, url, state)).json()["decision"]["ok"]
    state = client.get(path).json()
    draft = state["active_draft"]
    gate = state["signoff_readiness"]
    assert gate["can_sign"] and gate["advisory_count"] == 1
    version = state["state_version"]
    response = client.post(path + "/changes", headers=key(), json={
        "base_draft_id": draft["draft_id"], "base_revision": draft["version"],
        "input_version": state["input_version"], "expected_state_version": version,
        "review_id": gate["review_id"], "source": "review_remediation",
        "target": {"kind": "candidate"}, "description": note, "scope": "global",
        "analysis_required": True})
    assert response.status_code == 201, response.text
    change = response.json()
    assert change["description"] == note and change["source_ref"] == gate["review_id"]
    report = client.post(path + "/changes/" + change["change_id"] + "/impact", headers=key(),
                         json={"expected_state_version": version, "supplement": note})
    assert report.status_code == 200, report.text
    intent = report.json()["detected_intents"][0]
    assert intent["target_ids"]
    assert intent["summary"].count(note) == 1
    assert "审核流程仍有疑问" in intent["summary"] and "验收行为有明确结果" in intent["summary"]


def test_confirm_rollback_and_replay(live, monkeypatch):
    client, service, db, path, state, _ = live
    gate = state["signoff_readiness"]
    assert gate["can_sign"] and gate["next_action"] == "sign"
    args = dict(draft_id=gate["draft_id"], input_version=gate["input_version"],
                expected_state_version=gate["state_version"], idempotency_key=str(uuid4()),
                request_hash="same-request", scope="confirm")
    def fail(*a, **kw):
        raise RuntimeError("injected")
    for target, attr in (("backend.discussions.application", "assemble"), (service.repo, "_sync_derived")):
        with monkeypatch.context() as m:
            if isinstance(target, str):
                m.setattr(target + "." + attr, fail)
            else:
                m.setattr(target, attr, fail)
            with pytest.raises(RuntimeError, match="injected"):
                service.confirm(state["id"], **args)
        assert client.get(path).json()["signoff_readiness"] == gate
        assert not service.repo.signed_draft_ids(state["id"])
    first = service.confirm(state["id"], **args)
    assert first[1]["decision"]["ok"]
    assert service.confirm(state["id"], **args) == first
    assert sign_conflict(client, path, state).status_code == 409
    with TestClient(create_app(build_service(db))) as restarted:
        after = restarted.get(path).json()
        assert after["status"] == "completed" and after["signoff_readiness"]["next_action"] == "signed"
        assert service.repo.signed_draft_ids(state["id"]) == {gate["draft_id"]}


def sign_conflict(client, path, state):
    return client.post(path + "/confirm", headers=key(), json={"draft_id": state["active_draft"]["draft_id"],
                       "input_version": state["input_version"], "expected_state_version": state["state_version"]})


def test_working_module_preview_uses_existing_quality_gate(live):
    client, _, _, path, state, _ = live
    url = app_plan(client, path, state, "新增管理员审核功能", kind="working_draft")
    working = state["initial_draft"]["working_draft"]["content"]
    old = working["modules"][0]
    new = operation("new-module", "module", "ADD_OBJECT", "new-module", value={
        "name": "管理员审核", "text": "审核待处理申请并记录结果", "depends_on": [old["id"]],
    })
    preview = manual_preview(client, url, state, (new,))
    assert preview["preview"]["can_merge"], preview["preview"]
    assert client.get(path).json() == state
    invalid = new.model_copy(update={"value": {**new.value, "depends_on": ["new-module"]}})
    blocked = manual_preview(client, url, state, (invalid,))
    assert not blocked["preview"]["can_merge"]
    assert blocked["preview"]["validation_errors"]
    assert apply(client, url, state, blocked).status_code == 409


def test_working_module_still_referenced_by_a_flow_cannot_be_removed(live):
    from backend.discussions.patch_service import _preview
    from types import SimpleNamespace

    _, service, _, _, state, _ = live
    session, _ = service.repo.load_state(state["id"])
    draft = session.initial_draft
    body = draft.content["content"]
    selected = body["business_flows"][0]["steps"][0]["module_id"]
    item = next(module for module in body["modules"] if module["id"] == selected)
    report = approval((selected, "module", "REMOVE"))
    change = SimpleNamespace(change_id=report.change_id, source="requirement_change",
                             target=SimpleNamespace(kind="working_draft"), description=f"删除 {selected}")
    action = operation("remove", "module", "REMOVE_OBJECT", selected, expected=item)
    preview, _ = _preview(session, change, report, draft, (action,))
    assert not preview.can_merge
    assert preview.validation_errors
    assert session.initial_draft.content["content"]["modules"] == body["modules"]


def test_confirmed_user_constraint_replacement_passes_real_working_gate(live):
    _, _, db, path, _, _ = live
    service = build_service(db)
    with TestClient(create_app(service)) as client:
        state = client.get(path).json()
        before = state["initial_draft"]["working_draft"]["content"]
        constraint = next(item for item in before["constraints"] if item["origin"] == "user")
        constraint_id = constraint["id"]
        description = f"修改硬性约束 `{constraint_id}`，改为首版仅覆盖分部"
        url = app_plan(client, path, state, description, kind="working_draft", constraints=(constraint_id,))
        preview = generate(client, url, state)
        assert preview["preview"]["can_merge"], preview["preview"]
        assert apply(client, url, state, preview).json()["decision"]["ok"]
        updated = client.get(path).json()["initial_draft"]
        assert updated["revision"] == state["initial_draft"]["revision"] + 1
        after = updated["working_draft"]["content"]
        assert next(item for item in after["constraints"] if item["id"] == constraint_id)["text"] == "首版仅覆盖分部"
        assert {name: value for name, value in after.items() if name != "constraints"} == {
            name: value for name, value in before.items() if name != "constraints"
        }


@pytest.mark.skipif(os.getenv("RUN_REAL_PATCH_EVAL") != "1", reason="online comparison uses the configured model")
def test_real_patch_and_full_generation_comparison(live):
    from backend.discussions.impact_service import _model_call
    from backend.discussions.patch_generation import generate_patch
    from backend.discussions.patch_service import _preview
    from backend.discussions.spec_patch import SpecPatch
    from spec_handoff import DraftSpec
    from spec_handoff.validation import build_report

    client, service, _, path, state, _ = live
    description = "新增管理员审核功能：管理员可以通过或拒绝待审核申请，并查看结果。"
    url = app_plan(client, path, state, description)
    change_id = url.rsplit("/", 1)[-1]
    session_id = state["id"]
    session, _ = service.repo.load_state(session_id)
    original = dict(session.current_draft.content)
    service.agent_mode = "real"
    started = perf_counter()
    _, patch = asyncio.run(generate_patch(service, session_id, change_id, state["state_version"],
                                          ("stage03-eval", str(uuid4()), "benchmark")))
    patch_elapsed = perf_counter() - started
    patch_errors = [*patch["preview"]["validation_errors"], *(item["message"] for item in patch["preview"]["conflicts"])]
    approved = service.repo.read_impacts(session_id, change_id)[0]
    patch_record = SpecPatch.model_validate(patch)
    _, patched_content = _preview(session, service.changes(session_id, change_id), approved, session.current_draft,
                                  patch_record.operations, patch_record.challenger_issues)

    full_messages = [
        {"role": "system", "content": "Return the full candidate specification as the root JSON object, including every baseline field. "
         "Preserve all existing requirements, their IDs, and other fields. Only implement the user's change. "
         "Use source_seqs [1] for the new requirement and give observable acceptance conditions."},
        {"role": "user", "content": json.dumps({"baseline": original, "change": description}, ensure_ascii=False)},
    ]
    size = sum(len(message["content"].encode()) for message in full_messages)
    started = perf_counter()
    full = asyncio.run(_model_call(service, session_id, full_messages, size, output_tokens=8000))
    full_elapsed = perf_counter() - started
    decoded = json.loads(full.content)
    rebuilt = decoded.get("content", decoded)
    checked = build_report(DraftSpec.parse(rebuilt), session=session, parent=DraftSpec.parse(original))
    before = {item["id"]: item for item in original["requirements"]}
    after = {item["id"]: item for item in rebuilt.get("requirements", ()) if isinstance(item, dict) and "id" in item}
    patch_after = {item["id"]: item for item in patched_content["requirements"]}
    patch_changed = sum(patch_after.get(identifier) != item for identifier, item in before.items())
    changed = sum(after.get(identifier) != item for identifier, item in before.items())
    print(json.dumps({"patch": {**patch["generation_usage"], "seconds": round(patch_elapsed, 3),
                                 "unrelated_requirements_changed": patch_changed,
                                 "quality_passed": patch["preview"]["can_merge"], "problems": patch_errors},
                      "full": {"model_calls": 1, **(full.usage or {}), "seconds": round(full_elapsed, 3),
                               "unrelated_requirements_changed": changed, "quality_passed": checked.ok,
                               "prompt_bytes": size}}, ensure_ascii=False))
    assert patch["preview"]["can_merge"], patch_errors
    assert patch_changed == 0
    assert any(item["category"] == "added" for item in patch["preview"]["changes"])

def test_offline_remediation_requires_changed_text_and_independent_review(live):
    client, service, db, path, state, reviewer = live
    item = state["active_draft"]["content"]["requirements"][0]
    target = item["id"]
    url = app_plan(client, path, state, f"修改 `{target}`")
    online = "提交预约需在线校验"
    preview = manual_preview(client, url, state, [operation(
        "online", "requirement", "UPDATE_FIELD", target, field="text", expected=item["text"], value=online)])
    reviewer["value"] = "OFFLINE"
    assert apply(client, url, state, preview).json()["decision"]["ok"]
    blocked = client.get(path).json()
    gate = blocked["signoff_readiness"]
    assert gate["stop_reason"] == "patch_review" and not gate["can_sign"], [p for p in blocked["participants"] if p["status"] == "failed"]
    assert not sign(client, path, blocked)["decision"]["ok"]
    version = blocked["state_version"]
    created = client.post(path + "/changes", headers=key(), json={
        "base_draft_id": gate["draft_id"], "base_revision": blocked["active_draft"]["version"],
        "input_version": gate["input_version"], "expected_state_version": version,
        "review_id": gate["review_id"], "source": "review_remediation",
        "target": {"kind": "candidate"}, "description": "保留本地导出", "scope": "global",
        "analysis_required": True, "source_seqs": [1]})
    url = path + "/changes/" + created.json()["change_id"]
    report = client.post(url + "/impact", headers=key(), json={"expected_state_version": version}).json()
    assert "I-07" in report["related_issue_ids"]
    assert "保留本地导出" in report["detected_intents"][0]["summary"]
    confirmed = client.post(url + "/impact/" + report["report_id"] + "/actions", headers=key(),
                            json={"action": "confirm", "expected_state_version": version})
    assert confirmed.status_code == 200, confirmed.text
    from backend.discussions.execution_service import build_plan, _projection, _fingerprint
    session, _ = service.repo.load_state(state["id"])
    draft = session.current_draft
    change = service.changes(state["id"], created.json()["change_id"])
    approved = service.repo.read_impacts(state["id"], change.change_id)[0]
    plan = build_plan(session, change, approved, draft, "simulation")
    task = next(t for t in plan.tasks if target in t.output_object_refs)
    messages, evidence = _projection(session, change, approved, draft, task)
    context = json.loads(messages[-1]["content"])
    finding = context["remediation"]["findings"][0]
    assert finding["issue_id"] == "I-07" and "断网可预约" in finding["close_condition"]
    assert set(finding["source_seqs"]) <= {row[0] for row in evidence}
    fingerprint = _fingerprint(plan, task, session, change, approved, draft, messages, evidence)
    modified = change.model_copy(update={"description": "保留本地导出并提示冲突"})
    inputs = _projection(session, modified, approved, draft, task)
    assert fingerprint != _fingerprint(plan, task, session, modified, approved, draft, *inputs)
    fixed = "断网可在本机创建并查询预约，冲突时不重复写入，支持本地导出。"
    patch = manual_preview(client, url, blocked, [operation(
        "offline", "requirement", "UPDATE_FIELD", target, field="text", expected=online, value=fixed)])
    assert client.get(path).json()["signoff_readiness"] == gate
    applied = apply(client, url, blocked, patch).json()["session"]
    assert applied["status"] == "reviewing" and not applied["signoff_readiness"]["can_sign"]
    fresh = client.get(path).json()
    assert fresh["signoff_readiness"]["can_sign"], fresh["signoff_readiness"]
    assert fresh["reviews"][-1]["verified_findings"][0]["issue_id"] == "I-07"
    receipt = sign(client, path, fresh)
    assert receipt["decision"]["ok"] and receipt["handoff"]["review_id"] != gate["review_id"]
    with TestClient(create_app(build_service(db))) as restarted:
        assert restarted.get(path).json()["signoff_readiness"]["next_action"] == "signed"
        saved = service.repo.get_signed_draft(state["id"], receipt["handoff"]["draft_id"])
        assert json.loads(saved["content_json"])["requirements"][0]["text"] == fixed
        assert saved["content_hash"] == receipt["handoff"]["content_hash"]


def test_patch_cannot_use_the_approved_target_to_introduce_an_unrelated_service(live):
    client, _, _, path, state, _ = live
    item = state["active_draft"]["content"]["requirements"][0]
    url = app_plan(client, path, state, f"修改 `{item['id']}` 的预约说明")
    patch = manual_preview(client, url, state, [operation(
        "foreign", "requirement", "UPDATE_FIELD", item["id"], field="text",
        expected=item["text"], value="预约页面支持积分商城支付")])
    assert not patch["preview"]["can_merge"]
    assert apply(client, url, state, patch).status_code != 200
    assert client.get(path).json()["active_draft"] == state["active_draft"]
