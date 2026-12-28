"""Acceptance of the persisted incremental execution path and its safety gates."""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.discussions import execution_service as execution
from backend.discussions.change_execution import ExecutionCommand
from backend.discussions.errors import ApiError
from backend.discussions.routes import build_service, create_app
from backend.roles.provider import Completion, ProviderError

from test_spec_patch import app_plan, apply, generate, key, live


def stage_url(live, text="修改模块", *, working=True):
    client, _, _, path, state, _ = live
    module_id = state["initial_draft"]["working_draft"]["content"]["modules"][0]["id"]
    url = app_plan(client, path, state, f"{text} `{module_id}`" if working else text,
                   kind="working_draft" if working else "candidate")
    return url, module_id


def call(service, state, url):
    return asyncio.run(execution.generate(service, state["id"], url.rsplit("/", 1)[-1], state["state_version"],
                                          (url + "/patches/generate", str(uuid4()), "test")))


def find_role(messages):
    for item in messages:
        try:
            body = json.loads(item["content"])
            if isinstance(body, dict) and body.get("role") in execution.CAPABILITIES:
                return body["role"]
        except ValueError:
            pass
    return "challenger"


def proposal(role, target, *, conflict=False, empty=False):
    if empty:
        return Completion('{"operations":[],"task_status":"NO_NEW_FINDINGS"}',
                          {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150})
    field = "text" if conflict or role == "product" else "name"
    return Completion(json.dumps({"summary": "完成局部设计", "operations": [{
        "operation_type": "UPDATE_FIELD", "object_type": "module", "target_id": target, "field_path": field,
        "value": "修改后职责" if role == "product" else "技术审查更新", "reason": role,
    }]}, ensure_ascii=False), {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150})


def test_parallel_partial_failure_restart_and_task_only_retry(live, monkeypatch):
    client, service, db, _, state, _ = live
    url, module_id = stage_url(live)
    service.agent_mode = "real"
    active = set()
    roles = []
    peak = 0

    async def provider(_service, _sid, messages, _size, **_options):
        nonlocal peak
        role = find_role(messages)
        active.add(role)
        roles.append(role)
        peak = max(peak, len(active))
        await asyncio.sleep(0.03)
        active.remove(role)
        if role == "architect" and roles.count(role) == 1:
            raise ProviderError("rate_limit", usage={"prompt_tokens": 120, "completion_tokens": 0, "total_tokens": 120})
        return proposal(role, module_id)

    monkeypatch.setattr(execution, "_model_call", provider)
    with pytest.raises(ApiError, match="task_failed"):
        call(service, state, url)
    assert peak == 2
    change_id = url.rsplit("/", 1)[-1]
    restarted = build_service(db)
    restarted.agent_mode = "real"
    before = restarted.repo.read_execution(state["id"], change_id)
    assert before.status == "failed" and before.calls == 2
    failing = next(task for task in before.tasks if task.status == "failed")
    succeeding = next(task for task in before.tasks if task.status == "succeeded")
    assert before.charged_tokens == 270
    command = ExecutionCommand(action="retry", task_id=failing.task_id, expected_state_version=state["state_version"])
    replay = ("execution-test", str(uuid4()), "body")
    response = asyncio.run(execution.control(restarted, state["id"], change_id, command, replay=replay))
    assert asyncio.run(execution.control(restarted, state["id"], change_id, command, replay=replay)) == response
    fresh = restarted.repo.read_execution(state["id"], change_id)
    assert fresh.status == "ready"
    assert roles.count("product") == 1 and roles.count("architect") == 2
    assert fresh.calls == 3 and fresh.charged_tokens == 420
    assert next(task for task in fresh.tasks if task.task_id == succeeding.task_id) == succeeding
    assert [event.event for event in fresh.ledger].count("task_completed") == 2
    assert restarted.repo.read_patches(state["id"], change_id)[0].preview.can_merge


def test_direct_change_reuses_verified_result_until_role_contract_changes(live, monkeypatch):
    client, service, _, path, state, _ = live
    text = "将产品名称改为局部演进台"
    first = app_plan(client, path, state, text)
    initial = generate(client, first, state)
    assert initial["generation_usage"]["model_calls"] == 0
    second = app_plan(client, path, state, text)
    generate(client, second, state)
    data = client.get(second + "/execution").json()
    task = data["plan"]["tasks"][0]
    assert data["plan"]["strategy"] == "DIRECT" and task["status"] == "reused" and task["reused_from"]
    assert not data["convergence"]["converged"]
    monkeypatch.setattr(execution, "SCHEMA_VERSION", "changed-contract")
    third = app_plan(client, path, state, text)
    generate(client, third, state)
    current = client.get(third + "/execution").json()["plan"]
    assert current["tasks"][0]["status"] == "succeeded"
    assert current["tasks"][0]["input_fingerprint"] != task["input_fingerprint"]
    assert client.get(first + "/execution").json()["plan"]["status"] == "stale"


@pytest.mark.parametrize("retry", [False, True])
def test_rule_task_with_large_evidence_can_generate_preview(live, monkeypatch, retry):
    client, service, _, path, state, _ = live
    session, meta = service.repo.load_state(state["id"])
    source = session.messages[0]
    session.messages[0] = replace(source, text=source.text + "讨论背景。" * 1500)
    service.repo.save_after_decision(session, meta["state_version"])
    state = client.get(path).json()
    url = app_plan(client, path, state, "将产品名称改为会议预约工作台")
    change_id = url.rsplit("/", 1)[-1]
    service.agent_mode = "real"
    monkeypatch.setattr(service.repo, "pending_executions", lambda *_: [])

    async def unexpected_model_call(*args, **kwargs):
        pytest.fail("规则校验不应调用模型")

    monkeypatch.setattr(execution, "_model_call", unexpected_model_call)
    if retry:
        session, _, change, report, draft = execution.patch_context(
            service, state["id"], change_id, state["state_version"], None)
        plan = execution.build_plan(session, change, report, draft, service.agent_mode,
                                    model_settings=service.model_settings)
        task, = plan.tasks
        failed = task.model_copy(update={"status": "failed", "error": "context_budget"})
        service.repo.insert_execution(plan.model_copy(update={
            "status": "failed", "reason": "task_failed", "tasks": (failed,),
        }), state["state_version"])
        command = ExecutionCommand(action="retry", task_id=task.task_id, expected_state_version=state["state_version"])
        status, _ = asyncio.run(execution.control(service, state["id"], change_id, command))
        assert status == 200
    else:
        status, _ = call(service, state, url)
        assert status == 201

    plan = service.repo.read_execution(state["id"], change_id)
    assert plan.status == "ready", plan.reason
    task, = plan.tasks
    assert task.task_type == "rules" and task.status == "succeeded" and task.error is None
    assert task.prompt_bytes > 20000
    assert plan.calls == plan.charged_tokens == 0
    patch, = service.repo.read_patches(state["id"], change_id)
    assert patch.preview.can_merge and patch.operations[0].value == "会议预约工作台"


def test_budget_gate_stalls_and_no_extra_agent_turns(live, monkeypatch):
    client, service, _, _, state, _ = live
    url, module_id = stage_url(live)
    monkeypatch.setenv("DISCUSSION_CHANGE_MAX_MODEL_CALLS", "1")
    service.agent_mode = "real"
    called = []

    async def provider(_service, _sid, messages, _size, **_options):
        role = find_role(messages)
        called.append(role)
        return proposal(role, module_id, empty=True)

    monkeypatch.setattr(execution, "_model_call", provider)
    with pytest.raises(ApiError, match="budget_exhausted"):
        call(service, state, url)
    cid = url.rsplit("/", 1)[-1]
    plan = service.repo.read_execution(state["id"], cid)
    assert len(called) == 1 and plan.status == "budget" and plan.calls == 1
    asyncio.run(execution.control(service, state["id"], cid, ExecutionCommand(
        action="resume", max_model_calls=4, expected_state_version=state["state_version"])))
    plan = service.repo.read_execution(state["id"], cid)
    assert plan.status == "waiting_user" and plan.reason == "no_effective_changes"
    assert len(called) == 2
    selected = next(task.task_id for task in plan.tasks if task.role == "product")
    asyncio.run(execution.control(service, state["id"], cid, ExecutionCommand(
        action="replan", task_id=selected, reason="请核对现有业务规则", expected_state_version=state["state_version"])))
    plan = service.repo.read_execution(state["id"], cid)
    assert plan.status == "paused" and plan.stalls == 2 and len(called) == 3


def test_competing_patches_require_targeted_decision_and_keep_rejected_history(live, monkeypatch):
    _, service, _, _, state, _ = live
    url, module_id = stage_url(live)
    service.agent_mode = "real"
    calls = []

    async def provider(_service, _sid, messages, _size, **_options):
        role = find_role(messages)
        calls.append("challenge" if "You are Challenger" in messages[0]["content"] else role)
        if "You are Challenger" in messages[0]["content"]:
            return Completion('{"operations":[],"task_status":"NO_NEW_FINDINGS"}')
        return proposal(role, module_id, conflict=True)

    monkeypatch.setattr(execution, "_model_call", provider)
    _, patch = call(service, state, url)
    assert not patch["preview"]["can_merge"]
    cid = url.rsplit("/", 1)[-1]
    asyncio.run(execution.run_plan(service, state["id"], cid))
    view = execution.execution_view(service, state["id"], cid)
    assert view["plan"]["strategy"] == "DELIBERATION" and view["plan"]["status"] == "waiting_user"
    assert len(view["alternatives"]) == 2 and calls.count("challenge") == 1
    selected = view["alternatives"][0]["operation_id"]
    asyncio.run(execution.control(service, state["id"], cid, ExecutionCommand(
        action="decide", operation_id=selected, reason="按已确认职责落地", expected_state_version=state["state_version"])))
    plan = service.repo.read_execution(state["id"], cid)
    assert plan.status == "ready" and plan.resolution_notes[-1]["chosen"] == selected
    assert len(plan.resolution_notes[-1]["rejected"]) == 1
    assert len(calls) == 3


def test_no_convergence_until_current_hash_has_its_review(live):
    client, _, _, path, state, _ = live
    url = app_plan(client, path, state, "将产品名称改为精准调度")
    patch = generate(client, url, state)
    assert client.get(url + "/execution").json()["convergence"]["coverage"] == "pending_review"
    committed = apply(client, url, state, patch)
    assert committed.status_code == 200 and committed.json()["session"]["status"] == "reviewing"
    final = client.get(url + "/execution").json()["convergence"]
    assert final["converged"] and final["independent_review_passed"] and final["current_version_bound"]


def test_changed_dependency_and_lease_takeover_reject_old_writes(live, monkeypatch):
    _, service, _, path, state, _ = live
    # This test explicitly controls both claimants, so the recovery worker must not claim its plan.
    monkeypatch.setattr(service.repo, "pending_executions", lambda *_: [])
    url, module_id = stage_url(live)
    session, _, change, report, draft = execution.patch_context(service, state["id"], url.rsplit("/", 1)[-1],
                                                              state["state_version"], None)
    plan = execution.build_plan(session, change, report, draft, "simulation")
    service.repo.insert_execution(plan, state["state_version"])
    assert service.repo.claim_execution(state["id"], change.change_id, "expired", "simulation", -1)
    assert service.repo.claim_execution(state["id"], change.change_id, "live", "simulation", 90)
    from backend.discussions.repository import LeaseLost
    with pytest.raises(LeaseLost):
        service.repo.save_execution(plan, "expired")
    task = plan.tasks[0]
    messages, evidence = execution._projection(session, change, report, draft, task)
    digest = execution._fingerprint(plan, task, session, change, report, draft, messages, evidence)
    body = json.loads(json.dumps(draft.content))
    changed = next(module for module in body["content"]["modules"] if module["id"] == module_id)
    changed["text"] += "修改依赖输入"
    different = replace(draft, content=body)
    messages, evidence = execution._projection(session, change, report, different, task)
    changed_digest = execution._fingerprint(plan, task, session, change, report, different, messages, evidence)
    assert changed_digest != digest
    assert execution.classify_dependency(task.model_copy(update={"input_fingerprint": digest}), changed_digest) == "rerun"
    policies = json.loads(json.dumps(draft.content))
    policies["content"]["constraints"][0]["text"] += "，且仅适用于现有场地"
    updated = replace(draft, content=policies)
    messages, evidence = execution._projection(session, change, report, updated, task)
    assert execution._fingerprint(plan, task, session, change, report, updated, messages, evidence) != digest


def test_cross_version_reuse_preserves_scope_and_does_not_reuse_review(live):
    client, _, _, path, state, _ = live
    requested = "新增管理员审核功能"
    before = app_plan(client, path, state, requested)
    generate(client, before, state)
    old_plan = client.get(before + "/execution").json()["plan"]
    rename = app_plan(client, path, state, "将产品名称改为跨版本复用")
    applied = apply(client, rename, state, generate(client, rename, state))
    assert applied.status_code == 200
    next_state = client.get(path).json()
    after = app_plan(client, path, next_state, requested)
    generate(client, after, next_state)
    plan = client.get(after + "/execution").json()
    assert old_plan["base_draft_id"] != plan["plan"]["base_draft_id"]
    assert plan["plan"]["tasks"][0]["status"] == "reused"
    assert plan["plan"]["tasks"][0]["reused_from"] == old_plan["tasks"][0]["task_id"]
    assert not plan["convergence"]["independent_review_passed"]
    stale = client.get(before + "/execution").json()["plan"]
    assert stale["status"] == "stale" and stale["tasks"][0]["dependency_state"] == "stale"


def test_unchanged_structured_output_prunes_downstream_challenger(live, monkeypatch):
    _, service, _, _, state, _ = live
    url, module_id = stage_url(live)
    cid = url.rsplit("/", 1)[-1]
    audit = service.repo.read_impacts(state["id"], cid)[0]
    service.repo.save_impact(audit.model_copy(update={"required_roles": (*audit.required_roles, "challenger")}),
                             audit, state["state_version"], ("fixture", str(uuid4()), "x", 200, "{}"))
    service.agent_mode = "real"
    calls = []

    async def provider(_service, _sid, messages, _size, **_options):
        role = "challenger" if "You are Challenger" in messages[0]["content"] else find_role(messages)
        calls.append(role)
        return proposal(role, module_id, empty=True)

    monkeypatch.setattr(execution, "_model_call", provider)
    with pytest.raises(ApiError, match="no_effective_changes"):
        call(service, state, url)
    old = service.repo.read_execution(state["id"], cid)
    task = next(task for task in old.tasks if task.role == "product")
    asyncio.run(execution.control(service, state["id"], cid, ExecutionCommand(
        action="replan", task_id=task.task_id, reason="请复核同一事实", expected_state_version=state["state_version"])))
    after = service.repo.read_execution(state["id"], cid)
    downstream = next(task for task in after.tasks if task.role == "challenger")
    assert downstream.status == "reused" and downstream.reuse_reason == "unchanged_dependency_output"
    assert calls.count("product") == 2 and calls.count("challenger") == 1


def test_global_change_requires_explicit_handoff_to_existing_engine(live):
    client, _, _, path, state, _ = live
    url = app_plan(client, path, state, "将产品范围扩大到所有分部")
    response = client.post(url + "/patches/generate", headers=key(),
                           json={"expected_state_version": state["state_version"]})
    assert response.status_code == 409
    assert client.get(url + "/execution").json()["plan"]["strategy"] == "FULL_DISCUSSION"
    assert client.get(path).json()["input_version"] == state["input_version"]
    handoff = client.post(url + "/execution/actions", headers=key(),
                          json={"action": "start_full_discussion", "expected_state_version": state["state_version"],
                                "reason": "确认这是跨分部产品范围变化"})
    assert handoff.status_code == 200 and handoff.json()["decision"]["ok"]
    assert client.get(path).json()["input_version"] == state["input_version"] + 1


@pytest.mark.parametrize("malformed,output", [(1, '{"operations":'), (9, '{"operations":'),
                                            (1, '{"task_status":"NEEDS_USER","questions":[]}')])
def test_invalid_patch_json_retries_only_failed_task_with_budget(live, monkeypatch, malformed, output):
    _, service, _, _, state, _ = live
    url, target = stage_url(live)
    service.agent_mode = "real"
    roles = []

    async def provider(_service, _sid, messages, _size, **_options):
        role = find_role(messages)
        roles.append(role)
        if role == "product" and roles.count(role) <= malformed:
            return Completion(output, {"total_tokens": 15})
        return proposal(role, target)

    monkeypatch.setattr(execution, "_model_call", provider)
    if malformed == 1:
        call(service, state, url)
    else:
        with pytest.raises(ApiError, match="task_failed"):
            call(service, state, url)
    view = execution.execution_view(service, state["id"], url.rsplit("/", 1)[-1])
    assert view["plan"]["status"] == ("ready" if malformed == 1 else "failed")
    assert roles.count("architect") == 1 and roles.count("product") == min(malformed + 1, 3)
    assert view["plan"]["calls"] == len(roles)
    assert not view["available_actions"]


@pytest.mark.parametrize("legacy", [False, True])
def test_duplicate_business_questions_gate_preview_and_convergence(live, monkeypatch, legacy):
    _, service, _, _, state, _ = live
    url, target = stage_url(live)
    service.agent_mode = "real"

    async def provider(_service, _sid, messages, _size, **_options):
        punctuation = "？" if find_role(messages) == "product" else "?"
        return Completion(json.dumps({"task_status": "NEEDS_USER", "questions": ["是否允许异地审批" + punctuation]},
                                     ensure_ascii=False))

    monkeypatch.setattr(execution, "_model_call", provider)
    with pytest.raises(ApiError, match="needs_user"):
        call(service, state, url)
    cid = url.rsplit("/", 1)[-1]
    data = execution.execution_view(service, state["id"], cid)
    assert data["plan"]["status"] == "waiting_user"
    assert len(data["convergence"]["pending_questions"]) == 1
    assert not data["convergence"]["converged"]
    assert not service.repo.read_patches(state["id"], cid)
    assert data["available_actions"] == ["replan"]
    if legacy:
        previous = service.repo.read_execution(state["id"], cid)
        service.repo.control_execution(previous, previous.model_copy(update={"strategy": "HUMAN_DECISION"}))

    async def answered(_service, _sid, messages, _size, **_options):
        assert "允许异地审批" in str(messages)
        return proposal(find_role(messages), target)

    monkeypatch.setattr(execution, "_model_call", answered)
    asyncio.run(execution.control(service, state["id"], cid, ExecutionCommand(
        action="replan", reason="允许异地审批", expected_state_version=state["state_version"])))
    assert service.repo.read_execution(state["id"], cid).status == "ready"
    assert service.repo.read_patches(state["id"], cid)[0].preview.can_merge


def test_large_context_keeps_direct_sources_and_limits_citations(monkeypatch):
    from types import SimpleNamespace
    evidence = [(1, "user", "用户原话"), (2, "product", "直接依据"), (3, "host", "历史讨论" * 6000),
                (4, "reviewer", "待修问题")]
    def projection(*_):
        payload = json.dumps({"verified_evidence": evidence, "issues": []}, ensure_ascii=False)
        return [{"content": "system"}, {"content": payload}], evidence
    monkeypatch.setattr(execution, "_projection", projection)
    plan = SimpleNamespace(mode="real", resolution_notes=[])
    task = SimpleNamespace(task_type="specialist", error=None)
    report = SimpleNamespace(source_seqs=(1,), directly_affected=[SimpleNamespace(source_seqs=(2,))])
    messages, original, sent, size = execution._task_context(plan, task, None, None, report, None)
    assert size <= execution.TASK_PROMPT_BYTES and original == evidence and sent == {1, 2, 4}
    assert [row[0] for row in json.loads(messages[1]["content"])["verified_evidence"]] == [1, 2, 4]
    report.source_seqs = (1, 3)
    _, _, sent, size = execution._task_context(plan, task, None, None, report, None)
    assert size > execution.TASK_PROMPT_BYTES and 3 in sent

@pytest.mark.parametrize("case", ["rename", "feature", "cross_module", "competing"])
def test_simulation_benchmark(case, live, monkeypatch):
    import os
    from time import perf_counter

    if os.getenv("RUN_CHANGE_BENCHMARK") != "1":
        pytest.skip("opt-in simulation benchmark")

    client, service, _, path, state, reviewer = live
    objects = state["initial_draft"]["working_draft"]["content"]["modules"]
    if case == "cross_module" and len(objects) < 2:
        session, meta = service.repo.load_state(state["id"])
        old = session.initial_draft
        payload = json.loads(json.dumps(old.content))
        payload["content"]["modules"].append({"id": "module-benchmark-support", "name": "配套审批",
                                               "text": "为会议预约补充权限检查", "status": "proposed",
                                               "source_seqs": [1], "depends_on": [objects[0]["id"]]})
        session.initial_draft = replace(old, content=payload)
        service.repo.save_after_decision(session, meta["state_version"])
        state = client.get(path).json()
        objects = state["initial_draft"]["working_draft"]["content"]["modules"]

    texts = {
        "rename": "将产品名称改为基准预约台",
        "feature": "新增管理员审核功能",
        "cross_module": f"修改 `{objects[0]['id']}` 的职责；修改 `{objects[-1]['id']}` 的职责",
        "competing": f"修改 `{objects[0]['id']}` 的职责",
    }
    text = texts[case]
    activity_before = {attempt["id"] for attempt in service.repo.list_attempts(state["id"])}
    started = perf_counter()
    url = app_plan(client, path, state, text,
                   kind="working_draft" if case in {"cross_module", "competing"} else "candidate")
    cid = url.rsplit("/", 1)[-1]
    counted = []
    if case in {"cross_module", "competing"}:
        async def fixture_provider(_service, _sid, messages, size, **_options):
            scope = next((json.loads(msg["content"]) for msg in messages if "authorized_ids" in msg["content"]), {})
            role = find_role(messages)
            counted.append(size)
            if "You are Challenger" in messages[0]["content"]:
                return Completion('{"operations":[],"task_status":"NO_NEW_FINDINGS"}')
            operations = [json.loads(proposal(role, target, conflict=case == "competing").content)["operations"][0]
                          for target in scope["authorized_ids"]]
            return Completion(json.dumps({"operations": operations}, ensure_ascii=False))
        monkeypatch.setattr(execution, "_model_call", fixture_provider)
        service.agent_mode = "real"  # Routes into the injected provider. This benchmark is offline.
    status, patch = call(service, state, url)
    recovery_calls = 0
    if case == "competing":
        assert patch["preview"]["can_merge"] is False
        before = len(counted)
        asyncio.run(execution.run_plan(service, state["id"], cid))
        recovery_calls = len(counted) - before
        view = execution.execution_view(service, state["id"], cid)
        chosen = view["alternatives"][0]["operation_id"]
        asyncio.run(execution.control(service, state["id"], cid, ExecutionCommand(
            action="decide", operation_id=chosen, reason="保留业务规则，择定一种职责写法",
            expected_state_version=state["state_version"])))
        patch = service.repo.read_patches(state["id"], cid)[0].model_dump(mode="json")
        reviewer["value"] = "REVISE"
    applied = apply(client, url, state, patch)
    assert applied.status_code == 200 and applied.json()["decision"]["ok"], applied.text
    new_state = client.get(path).json()
    review_outcome = (new_state.get("active_draft") or {}).get("review_verdict")
    later_attempts = [attempt for attempt in service.repo.list_attempts(state["id"]) if attempt["id"] not in activity_before]
    elapsed = perf_counter() - started
    plan = service.repo.read_execution(state["id"], cid)
    assert status == 201 and patch["preview"]["can_merge"]
    authorized = {ref for task in plan.tasks for ref in task.output_object_refs}
    unrelated = {item["target_id"] for item in patch["preview"]["changes"]
                 if item["category"] != "added" and item["target_id"] not in authorized}

    old = client.post(f"/api/v1/projects/{uuid4()}/discussions", headers=key(),
                      json={"idea": "名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。"})
    sid = old.json()["id"]
    old_url = f"/api/v1/discussions/{sid}"
    old_state = client.get(old_url).json()
    old_reqs = {entry["id"]: entry for entry in (old_state.get("active_draft") or {}).get("content", {}).get("requirements", [])}
    old_attempts = {attempt["id"] for attempt in service.repo.list_attempts(sid)}
    legacy_text = text if case in {"rename", "feature"} else "修改会议室预约模块与配套审批，调整职责并明确异常处理。"
    then = perf_counter()
    changed = client.post(old_url + "/interactions", headers=key(), json={
        "interaction_type": "requirement_change", "content": legacy_text, "change_scope": "local",
        "expected_state_version": old_state["state_version"], "expected_input_version": old_state["input_version"],
    })
    legacy_elapsed = perf_counter() - then
    assert changed.status_code == 200, changed.text
    legacy_state = client.get(old_url).json()
    attempts = [row for row in service.repo.list_attempts(sid) if row["id"] not in old_attempts]
    active = legacy_state.get("active_draft") or {}
    legacy_reqs = {entry["id"]: entry for entry in active.get("content", {}).get("requirements", [])}
    print(json.dumps({
        "case": case,
        "legacy": {"simulated_attempts": len(attempts), "seconds": round(legacy_elapsed, 3),
                   "retried_attempts": len(attempts) - len({row["logical_task_id"] for row in attempts}),
                   "status": legacy_state["status"], "review": active.get("review_verdict"),
                   "unrelated_requirements_changed": sum(legacy_reqs.get(k) != entry for k, entry in old_reqs.items()) if active else None},
        "incremental": {"fixture_model_calls": plan.calls, "existing_role_attempts": len(later_attempts),
                        "seconds": round(elapsed, 3),
                        "coverage": "preview_pass" if not plan.uncovered_intents else "incomplete",
                        "reuse_count": sum(task.status == "reused" for task in plan.tasks),
                        "review": review_outcome, "recovery_calls": recovery_calls,
                        "prompt_bytes": sum(counted), "unrelated_changes": len(unrelated)},
        "provider_tokens": None,
    }, ensure_ascii=False))
