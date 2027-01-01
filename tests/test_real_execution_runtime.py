from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.execution.real_runtime import execute_real_node
from backend.execution import real_runtime
from backend.execution.runtime import ExecutionFailure, prepare_workspace


SOURCE = {"spec_revision_id": "spec-v1", "plan_revision_id": "plan-v1"}
REQUIREMENTS = {"R-1": {"id": "R-1", "text": "实现返回任务名的小函数"}}
BUDGET = {
    "model_calls": 5, "tool_calls": 10, "total_tokens": 16000,
    "output_tokens": 512, "duration_seconds": 30, "max_repairs": 2,
}
CHECK = {"kind": "python", "required_names": ["title"]}
GOOD = "def title():\n    return 'Task'\n"


def call(name, **arguments):
    return SimpleNamespace(id=str(uuid4()), name=name, arguments=arguments)


def write(content, expected=None):
    return call("write_candidate", deliverable_id="script", expected_sha256=expected, content=content)


def reply(*calls, text="", total_tokens=170):
    return SimpleNamespace(text=text, calls=calls, input_tokens=total_tokens - 30, output_tokens=30, total_tokens=total_tokens,
                           finish_reason="tool_calls" if calls else "stop")


class Provider:
    model = "test-stream-provider"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        self.requests.append((messages.copy(), tools, max_tokens))
        result = self.replies.pop(0)
        return result(messages) if callable(result) else result


def setup(tmp_path):
    return prepare_workspace(tmp_path / "runs", str(uuid4()))


def run(workspace, provider, *, budget=BUDGET, check=CHECK, inputs=(), cancelled=lambda: False,
        node_id="T1", events=None, secret=""):
    events = [] if events is None else events
    return execute_real_node(
        workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=list(inputs), emit=lambda *e: events.append(e),
        provider=provider, budget=budget, check=check, cancelled=cancelled, secret=secret,
        node={"node_id": node_id, "title": "实现任务标题", "objective": "编写 title 函数", "requirement_refs": ["R-1"],
              "acceptance_criteria": ["声明 title 函数"], "output_ports": [{"id": "script", "required": True, "description": "任务标题模块"}]},
    )


def results(messages):
    return [json.loads(message["content"]) for message in messages if message["role"] == "tool"]


def test_repeated_candidate_read_references_only_an_intact_visible_revision(tmp_path):
    source = GOOD + "# enough source to make retaining a second copy wasteful\n" * 12
    first = call("read_content", source_kind="candidate", id="script")
    second = call("read_content", source_kind="candidate", id="script")
    third = call("read_content", source_kind="candidate", id="script")
    expected_sha = sha256(source.encode()).hexdigest()
    events = []

    def change(messages):
        original, reference = [row for row in results(messages) if "content" in row or "unchanged_from_tool_call_id" in row]
        assert original["content"] == source
        assert reference == {"sha256": expected_sha, "unchanged_from_tool_call_id": first.id}
        return reply(write(GOOD, expected_sha), third)

    def verify(messages):
        assert results(messages)[-1]["content"] == GOOD
        return reply(call("submit"))

    provider = Provider(reply(write(source), first, second), change, verify)
    [artifact] = run(setup(tmp_path), provider, events=events)
    assert artifact["sha256"] == sha256(GOOD.encode()).hexdigest()
    assert sum(kind == "agent.context.reused" for kind, _, _ in events) == 1


def test_unchanged_static_failure_is_rechecked_for_integrity_but_stops_repair(tmp_path, monkeypatch):
    inspected = []
    inspect_content = real_runtime._inspect_content

    def inspect(content, check):
        inspected.append(content)
        return inspect_content(content, check)

    monkeypatch.setattr(real_runtime, "_inspect_content", inspect)
    provider = Provider(reply(write("def wrong():\n    return 0\n"), call("submit")), reply(call("submit")))
    events = []
    with pytest.raises(ExecutionFailure, match="REPAIR_LIMIT_REACHED"):
        run(setup(tmp_path), provider, events=events)
    assert len(inspected) == 1
    assert sum(kind == "verification.completed" and data["status"] == "FAILED" for kind, data, _ in events) == 2
    assert len(provider.requests) == 2


def test_compaction_preserves_complete_validation_and_frozen_messages():
    frozen = [{"role": "system", "content": "permissions"}, {"role": "user", "content": "signed constraints"}]
    oversized_history = "stale" * (real_runtime.MAX_CONTEXT_BYTES // len("stale") + 1)
    messages = [*frozen, {"role": "assistant", "content": oversized_history}]
    issue = {"issues": [{"deliverable_id": "script", "code": "INVALID_SOURCE", "detail": "x" * 700}]}
    tools = SimpleNamespace(list_workspace=lambda: {"candidates": [{"sha256": "verified-hash"}]})
    budget = SimpleNamespace(tokens=10, output_tokens=512)
    assert real_runtime._compact_context(messages, [], budget, tools, None, [], [], issue, lambda *_: None)
    assert messages[:2] == frozen
    current = json.loads(messages[-1]["content"].removeprefix("Current work state: "))
    assert current["latest_verification_failure"] == issue


def test_unexpected_provider_failure_keeps_a_correlated_failed_model_receipt(tmp_path):
    events = []

    def transport_failed(_):
        raise OSError('private transport detail')

    workspace = setup(tmp_path)
    with pytest.raises(OSError, match='private transport detail'):
        run(workspace, Provider(transport_failed), events=events)
    started, stopped = events
    assert started[0] == 'model.started' and stopped[0] == 'model.completed'
    assert started[2] == stopped[2]
    assert stopped[1]['status'] == 'FAILED' and stopped[1]['code'] == 'EXECUTION_INTERNAL_ERROR'
    assert 'total_tokens' not in stopped[1] and 'private transport detail' not in str(events)


def test_actual_usage_above_local_estimate_is_accepted_within_the_node_budget(tmp_path):
    events = []
    workspace = setup(tmp_path)
    provider = Provider(reply(write(GOOD), call("submit"), total_tokens=9000))
    [artifact] = run(workspace, provider, events=events)
    started = next(event[1] for event in events if event[0] == "model.started")
    completed = next(event[1] for event in events if event[0] == "model.completed")
    assert started["reservation_tokens"] < completed["total_tokens"] < BUDGET["total_tokens"]
    assert artifact["deliverable_id"] == "script"


@pytest.mark.parametrize("bad", ["def title(:\n    pass\n", "def title():\n    continue\n"])
def test_real_bytes_repaired_after_independent_syntax_failure(tmp_path, bad):
    workspace = setup(tmp_path)
    events = []

    def repair_responder(messages):
        written, failed_check = results(messages)
        assert written["sha256"] == sha256(bad.encode()).hexdigest()
        assert failed_check["code"] == "VERIFICATION_FAILED"
        assert failed_check["issues"][0]["code"] == "PYTHON_SYNTAX"
        return reply(write(GOOD, written["sha256"]), call("submit"))

    provider = Provider(reply(write(bad), call("submit")), repair_responder)
    [artifact] = run(workspace, provider, events=events)
    task = json.loads(provider.requests[0][0][1]["content"])
    assert task["deliverables"] == [{"id": "script", "description": "任务标题模块"}]
    assert (workspace / artifact["path"]).read_bytes() == GOOD.encode()
    assert artifact["size_bytes"] == len(GOOD.encode())
    assert artifact["sha256"] == sha256(GOOD.encode()).hexdigest()
    assert artifact["path"].endswith(".v2.py")
    assert any(event[0] == "agent.repair.requested" for event in events)
    assert any(event[0] == "verification.completed" and event[1]["status"] == "FAILED" for event in events)
    assert any(event[0] == "artifact.diff" and "+def title():" in event[1]["diff"] for event in events)
    assert [data["total_tokens"] for kind, data, _ in events if kind == "model.completed"] == [170, 170]
    assert {activity for name, _, activity in events if name.endswith(".started")} == {
        activity for name, _, activity in events if name in {"model.completed", "tool.completed"}
    }


def test_reuse_verified_predecessor_and_reject_forged_or_tampered_input(tmp_path):
    workspace = setup(tmp_path)
    [parent] = run(workspace, Provider(reply(write(GOOD), call("submit"))))
    parent["node_id"] = "T1"

    def consume(messages):
        assert results(messages)[0]["content"] == GOOD
        return reply(write(GOOD), call("submit"))

    run(workspace, Provider(reply(call("read_content", source_kind="input", id=parent["id"])), consume),
        node_id="T2", inputs=[parent])
    (workspace / parent["path"]).write_text("malicious modification", encoding="utf-8")
    with pytest.raises(ExecutionFailure, match="INPUT_ARTIFACT_INVALID"):
        run(workspace, Provider(), node_id="T3", inputs=[parent])
    with pytest.raises(ExecutionFailure, match="PATH_DENIED"):
        run(workspace, Provider(), node_id="T3", inputs=[{**parent, "path": "../outside.py"}])


@pytest.mark.parametrize("bad_call", [
    call("run_command", command="unexpected executable"),
    call("write_candidate", deliverable_id="../outside.py", expected_sha256=None, content=GOOD),
    call("write_candidate", deliverable_id="script", expected_sha256={}, content=GOOD),
    call("write_candidate", deliverable_id="script", expected_sha256=None, content=GOOD, path="../outside.py"),
])
def test_tool_denial_at_local_boundary(tmp_path, bad_call):
    workspace = setup(tmp_path)
    provider = Provider(reply(bad_call), reply(write(GOOD), call("submit")))
    events = []
    [artifact] = run(workspace, provider, events=events)
    assert artifact["sha256"] == sha256(GOOD.encode()).hexdigest()
    assert (workspace / artifact["path"]).read_bytes() == GOOD.encode()
    assert not (workspace.parent/"outside.py").exists()
    assert not (workspace/"outside.py").exists()
    assert any(
        kind == "tool.completed" and data["status"] == "FAILED"
        for kind, data, _ in events
    )
    assert any(
        kind == "tool.completed" and data["status"] == "SUCCEEDED"
        for kind, data, _ in events
    )


def test_first_write_with_an_old_attempts_sha_can_refresh_to_a_new_candidate(tmp_path):
    workspace = setup(tmp_path)

    def repair(messages):
        [conflict] = results(messages)
        assert conflict["code"] == "CANDIDATE_CONFLICT" and conflict["current_sha256"] is None
        assert not list(workspace.iterdir())
        return reply(write(GOOD), call("submit"))

    [artifact] = run(workspace, Provider(reply(write(GOOD, "a" * 64)), repair))
    assert artifact["path"].endswith(".v1.py")


@pytest.mark.parametrize("expected", [{}, {"expected_sha256": None}, {"expected_sha256": "a" * 64}])
def test_failed_revision_cannot_submit_the_old_candidate_in_same_batch(tmp_path, expected):
    updated = GOOD.replace("Task", "Updated")
    original_sha = sha256(GOOD.encode()).hexdigest()
    stale = call("write_candidate", deliverable_id="script", content=updated, **expected)
    workspace = setup(tmp_path)

    def repair(messages):
        _, conflict, deferred = results(messages)
        assert conflict["code"] == "CANDIDATE_CONFLICT" and conflict["current_sha256"] == original_sha
        assert deferred["code"] == "SUBMISSION_DEFERRED"
        assert len(list(workspace.glob("*.py"))) == 1
        return reply(write(updated, original_sha), call("submit"))

    provider = Provider(reply(write(GOOD)), reply(stale, call("submit")), repair)
    [artifact] = run(workspace, provider)
    assert artifact["path"].endswith(".v2.py")
    assert (workspace / artifact["path"]).read_bytes() == updated.encode()


def test_repeated_revision_conflict_without_progress_remains_terminal(tmp_path):
    updated = GOOD.replace("Task", "Updated")
    workspace = setup(tmp_path)
    provider = Provider(reply(write(GOOD)), reply(write(updated)), reply(write(updated)))

    with pytest.raises(ExecutionFailure, match="CANDIDATE_CONFLICT"):
        run(workspace, provider)

    [untouched] = workspace.glob("*.py")
    assert untouched.read_bytes() == GOOD.encode()


def test_budget_reserves_input_and_never_spends_overflow_on_a_mutation(tmp_path):
    workspace = setup(tmp_path)
    empty = Provider()
    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        run(workspace, empty, budget={**BUDGET, "total_tokens": 2})
    assert empty.requests == []

    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        run(workspace, Provider(reply(write(GOOD), total_tokens=BUDGET["total_tokens"] + 1)))
    assert not list(workspace.iterdir())

    with pytest.raises(ExecutionFailure, match="TOOL_BUDGET_EXCEEDED"):
        run(workspace, Provider(reply(write(GOOD), call("submit"))), budget={**BUDGET, "tool_calls": 1})
    assert not list(workspace.iterdir())


@pytest.mark.parametrize("mode", ["soft", "off"])
def test_non_hard_node_token_target_keeps_other_hard_limits(tmp_path, mode):
    events = []
    [artifact] = run(
        setup(tmp_path),
        Provider(reply(write(GOOD), call("submit"), total_tokens=170)),
        budget={
            **BUDGET,
            "total_tokens": 2,
            "token_budget_mode": mode,
        },
        events=events,
    )
    assert artifact["deliverable_id"] == "script"
    notices = [
        event[1] for event in events
        if event[0] == "node.budget.soft_exceeded"
    ]
    assert len(notices) == (1 if mode == "soft" else 0)
    if notices:
        assert notices[0]["node_limit_tokens"] == 2
        assert notices[0]["reservation_tokens"] > 2

    with pytest.raises(ExecutionFailure, match="MODEL_CALL_BUDGET_EXCEEDED"):
        run(
            setup(tmp_path / "calls"),
            Provider(reply(write(GOOD), call("submit"))),
            budget={
                **BUDGET, "model_calls": 0,
                "token_budget_mode": mode,
            },
        )
    with pytest.raises(ExecutionFailure, match="TOOL_BUDGET_EXCEEDED"):
        run(
            setup(tmp_path / "tools"),
            Provider(reply(write(GOOD), call("submit"))),
            budget={**BUDGET, "tool_calls": 1, "token_budget_mode": mode},
        )


def test_hard_node_token_mode_remains_available(tmp_path):
    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        run(
            setup(tmp_path),
            Provider(reply(write(GOOD), call("submit"))),
            budget={
                **BUDGET,
                "total_tokens": 2,
                "token_budget_mode": "hard",
            },
        )


def test_truncated_model_turn_never_executes_partial_calls_and_retries_once(tmp_path):
    workspace = setup(tmp_path)
    stream = []
    truncated = reply(write("def wrong(): return 0"))
    truncated.finish_reason = "length"

    def compacted(messages):
        assert "truncated" in messages[-1]["content"]
        return reply(write(GOOD), call("submit"))

    artifact, = run(workspace, Provider(truncated, compacted), events=stream)
    assert artifact["sha256"] == sha256(GOOD.encode()).hexdigest()
    assert sum(item[0] == "agent.model.retrying" for item in stream) == 1
    assert sum(item[0] == "tool.started" and item[1]["tool"] == "write_candidate" for item in stream) == 1


def test_cancellation_discards_completed_model_response_before_writing(tmp_path):
    workspace = setup(tmp_path)
    state = {"cancelled": False}

    def cancel_while_streaming(messages):
        state["cancelled"] = True
        return reply(write(GOOD), call("submit"))

    with pytest.raises(ExecutionFailure, match="EXECUTION_CANCELED"):
        run(workspace, Provider(cancel_while_streaming), cancelled=lambda: state["cancelled"])
    assert not list(workspace.iterdir())


def test_required_symbol_feedback_and_repair_exhaustion(tmp_path):
    workspace = setup(tmp_path)
    events = []
    with pytest.raises(ExecutionFailure, match="REPAIR_LIMIT_REACHED"):
        run(workspace, Provider(reply(write("def other(): pass\n"), call("submit"))),
            budget={**BUDGET, "max_repairs": 0}, events=events)
    details = [data for event, data, _ in events if event == "verification.completed"]
    assert details[0]["issues"][0]["code"] == "REQUIRED_NAMES_MISSING"


def test_secrets_do_not_enter_artifact_or_public_activity(tmp_path):
    workspace = setup(tmp_path)
    private = "local-testing-only-personal-key"
    provider = Provider(reply(write(f"token = {private!r}\n"), text=f"private: {private}"))
    events = []
    with pytest.raises(ExecutionFailure, match="CREDENTIAL_MATERIAL_DETECTED"):
        run(workspace, provider, events=events, secret=private)
    assert private not in json.dumps(events)
    assert not list(workspace.iterdir())


@pytest.mark.parametrize(("invalid", "error_code"), [
    ('{"title": "one", "title": "two"}', "JSON_SYNTAX"),
    ('{"title": 1e10000}', "JSON_SYNTAX"),
    ('["title"]', "JSON_OBJECT_REQUIRED"),
    ('{"description": "task"}', "REQUIRED_NAMES_MISSING"),
])
def test_json_format_and_required_keys(tmp_path, invalid, error_code):
    workspace = setup(tmp_path)
    good = '{"title": "write tests"}'

    def finish(messages):
        written, failed = results(messages)
        assert failed["issues"][0]["code"] == error_code
        return reply(write(good, written["sha256"]), call("submit"))

    [artifact] = run(workspace, Provider(reply(write(invalid), call("submit")), finish),
                     check={"kind": "json", "required_names": ["title"]})
    assert artifact["path"].endswith(".v2.json")
    assert (workspace / artifact["path"]).read_text(encoding="utf-8") == good


def test_cancellation_after_tool_intent_leaves_no_file(tmp_path):
    workspace = setup(tmp_path)
    should_stop = False

    def record(event, _payload, _activity):
        nonlocal should_stop
        if event == "tool.started":
            should_stop = True

    with pytest.raises(ExecutionFailure, match="EXECUTION_CANCELED"):
        execute_real_node(
            workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[], emit=record,
            provider=Provider(reply(write(GOOD), call("submit"))), budget=BUDGET, check=CHECK,
            cancelled=lambda: should_stop, node={"node_id": "T1", "objective": "编写 title 函数",
                                                "requirement_refs": ["R-1"], "acceptance_criteria": ["声明 title 函数"],
                                                "output_ports": [{"id": "script", "required": True}]},
        )
    assert not list(workspace.iterdir())

def test_child_context_does_not_compact_for_a_soft_token_target(tmp_path):
    events = []
    provider = Provider(reply(call("list_workspace"), text="x" * 1500, total_tokens=1250), reply(write(GOOD), call("submit")))
    [artifact] = execute_real_node(
        setup(tmp_path), source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[],
        emit=lambda *event: events.append(event), provider=provider,
        budget={**BUDGET, "total_tokens": 500, "token_budget_mode": "soft"},
        check=CHECK, cancelled=lambda: False, skill_profile="implementation",
        node={"node_id": "T1", "objective": "Implement title", "requirement_refs": ["R-1"],
              "acceptance_criteria": ["Declare title"], "output_ports": [{"id": "script"}]},
    )
    assert artifact["sha256"] == sha256(GOOD.encode()).hexdigest()
    assert [event[0] for event in events].count("agent.context.compacted") == 0
    assert [event[0] for event in events].count("node.budget.soft_exceeded") == 1
    assert len(provider.requests) == 2


def test_native_repair_reserves_inside_remaining_budget_with_full_provenance(tmp_path):
    events = []
    workspace = setup(tmp_path)
    bad = "def wrong(): return 0"
    bad_sha = sha256(bad.encode()).hexdigest()
    source = {**SOURCE, "project_id": str(uuid4()), "package_hash": "sha256:" + "0" * 64,
              **{name: "sha256:" + "a" * 64 for name in (
                  "spec_hash", "plan_hash", "engineering_workflow_hash", "workflow_revision_hash", "workflow_hash",
              )}}
    total_budget = 5350
    first_usage = 2400

    def repair(messages):
        assert messages[:2] == provider.requests[0][0][:2]
        assert "REQUIRED_NAMES_MISSING" in messages[-1]["content"]
        return reply(write(GOOD, bad_sha), call("submit"))

    provider = Provider(reply(write(bad), call("submit"), text="diagnosis " * 80, total_tokens=first_usage), repair)
    [artifact] = execute_real_node(
        workspace, source=source, requirements=REQUIREMENTS, input_artifacts=[],
        emit=lambda *event: events.append(event), provider=provider, budget={**BUDGET, "total_tokens": total_budget},
        check=CHECK, cancelled=lambda: False,
        node={"node_id": "T1", "objective": "Implement title", "requirement_refs": ["R-1"],
              "acceptance_criteria": ["Declare title"], "output_ports": [{"id": "script"}]},
    )
    assert artifact["sha256"] == sha256(GOOD.encode()).hexdigest()
    _, resumed = [payload for event, payload, _ in events if event == "model.started"]
    assert resumed["reservation_tokens"] <= total_budget - first_usage


def test_child_can_write_and_explicitly_submit_in_one_call(tmp_path):
    workspace = setup(tmp_path)
    provider = Provider(reply(call("write_and_submit", deliverable_id="script", expected_sha256=None, content=GOOD)))
    [artifact] = execute_real_node(
        workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[], emit=lambda *_: None,
        provider=provider, budget={**BUDGET, "model_calls": 1}, check=CHECK, cancelled=lambda: False,
        skill_profile="implementation",
        node={"node_id": "T1", "objective": "Implement title", "requirement_refs": ["R-1"],
              "acceptance_criteria": ["Declare title"], "output_ports": [{"id": "script"}]},
    )
    assert (workspace / artifact["path"]).read_bytes() == GOOD.encode()
    assert len(provider.requests) == 1


def test_frozen_contract_guidance_is_injected_and_duplicate_interface_is_rejected(tmp_path):
    from test_engineering_contract import frozen_contract

    contract = frozen_contract()
    bad = "def title():\n    return 'Task'\n\ndef create_order():\n    return 'duplicated'\n"
    provider = Provider(reply(write(bad), call("submit")), reply(call("submit")))
    events = []
    workspace = setup(tmp_path)
    node = {
        "node_id": "T1", "title": "实现任务标题", "objective": "编写 title 函数", "requirement_refs": ["R-1"],
        "acceptance_criteria": ["声明 title 函数"], "source_task_id": "T1",
        "output_ports": [{"id": "script", "required": True, "description": "任务标题模块"}],
        "task_context": {"package_id": "api", "engineering_contract": contract, "input_contract": [],
                         "upstream_contracts": [], "package_artifacts": [],
                         "modules": [{"id": "api", "name": "api", "kind": "WORK_PACKAGE"}]},
    }
    with pytest.raises(ExecutionFailure, match="REPAIR_LIMIT_REACHED"):
        execute_real_node(
            workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[],
            emit=lambda *event: events.append(event), provider=provider, budget=BUDGET, check=CHECK,
            cancelled=lambda: False, secret="", node=node)
    system, user = provider.requests[0][0]
    assert "frozen single source of truth" in system["content"]
    payload = json.loads(user["content"])
    assert payload["engineering_contract"] == contract
    assert payload["engineering_context"]["package_id"] == "api"
    assert "engineering_contract" not in payload["engineering_context"]
    assert any(kind == "verification.completed" and data.get("issues") and
               data["issues"][0].get("code") == "CONTRACT_INTERFACE_DUPLICATE"
               for kind, data, _ in events)


def test_frontend_html_task_receives_product_design_guidance(tmp_path):
    from backend.execution.frontend_design import FRONTEND_DESIGN_GUIDANCE
    from backend.execution.web_entry import PAGE

    provider = Provider(reply(write(PAGE), call("submit")), reply(call("submit")))
    workspace = setup(tmp_path)
    node = {
        "node_id": "T1", "title": "实现预约页面", "objective": "交付可用的预约界面", "requirement_refs": ["R-1"],
        "acceptance_criteria": ["界面可操作"], "source_task_id": "T1",
        "output_ports": [{"id": "script", "required": True, "description": "预约页面", "target_path": "frontend.html"}],
    }
    [artifact] = execute_real_node(
        workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[],
        emit=lambda *_: None, provider=provider, budget=BUDGET, check={"kind": "html", "required_names": []},
        cancelled=lambda: False, secret="", node=node)
    assert artifact["deliverable_id"] == "script"
    assert FRONTEND_DESIGN_GUIDANCE in provider.requests[0][0][0]["content"]


def test_rich_frontend_is_composed_in_chunks_beyond_generic_artifact_limit(tmp_path):
    from hashlib import sha256
    from test_frontend_design import ALL_CAPABILITIES, rich_page
    from backend.execution.frontend_design import FRONTEND_ARTIFACT_BYTES

    page = rich_page()
    raw = page.encode("utf-8")
    assert 16_384 < len(raw) < FRONTEND_ARTIFACT_BYTES
    chunks = [page[:len(page) // 3], page[len(page) // 3:2 * len(page) // 3], page[2 * len(page) // 3:]]
    sha1 = sha256(chunks[0].encode("utf-8")).hexdigest()
    sha2 = sha256((chunks[0] + chunks[1]).encode("utf-8")).hexdigest()
    provider = Provider(
        reply(call("write_candidate", deliverable_id="page", expected_sha256=None, content=chunks[0])),
        reply(call("append_candidate", deliverable_id="page", expected_sha256=sha1, content=chunks[1])),
        reply(call("append_candidate", deliverable_id="page", expected_sha256=sha2, content=chunks[2])),
        reply(call("submit")),
    )
    workspace = setup(tmp_path)
    budget = {**BUDGET, "model_calls": 8, "tool_calls": 12, "total_tokens": 240_000, "output_tokens": 1024}
    ui_design = {"required": True, "deliverable": "frontend.html",
                 "capabilities": [{"id": key, "label": key} for key in ALL_CAPABILITIES]}
    node = {
        "node_id": "T1", "title": "实现影院票务前端", "objective": "交付完整交互页面", "requirement_refs": ["R-1"],
        "acceptance_criteria": ["页面可操作"], "source_task_id": "T1",
        "output_ports": [{"id": "page", "required": True, "description": "影院前端页面", "target_path": "frontend.html"}],
        "task_context": {"ui_design": ui_design},
    }
    check = {"kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES,
             "capabilities": ALL_CAPABILITIES}
    events = []
    [artifact] = execute_real_node(
        workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[],
        emit=lambda *event: events.append(event), provider=provider, budget=budget, check=check,
        cancelled=lambda: False, secret="", node=node)
    assert (workspace / artifact["path"]).read_bytes() == raw
    assert artifact["sha256"] == sha256(raw).hexdigest()
    assert artifact["path"].endswith(".v3.html")
    first_tools = [entry["function"]["name"] for entry in provider.requests[0][1]]
    assert "append_candidate" in first_tools
    assert "seat map" in provider.requests[0][0][0]["content"].casefold()
    assert any(kind == "artifact.diff" and data["deliverable_id"] == "page" and data["diff"]
               for kind, data, _ in events)


def test_append_candidate_enforces_frontend_budget_and_current_sha(tmp_path):
    from backend.execution.frontend_design import FRONTEND_ARTIFACT_BYTES
    from backend.execution.real_runtime import WorkspaceTools
    from backend.execution.runtime import _Workspace

    workspace = setup(tmp_path)
    tools = WorkspaceTools(_Workspace(workspace), "T1", {"page"}, {}, {
        "kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES}, "")
    with pytest.raises(ExecutionFailure, match="CANDIDATE_CONFLICT"):
        tools.append_candidate("page", "a" * 64, "<html>")
    tools.write_candidate("page", None, "<html>")
    current = tools.candidates["page"].artifact["sha256"]
    with pytest.raises(ExecutionFailure, match="CANDIDATE_SIZE_INVALID"):
        tools.append_candidate("page", current, "x" * FRONTEND_ARTIFACT_BYTES)
    evidence, _ = tools.append_candidate("page", current, "</html>")
    assert evidence["size_bytes"] == len("<html></html>")
