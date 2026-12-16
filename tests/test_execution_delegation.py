"""覆盖父子预算、权限边界、真实并行和回收。"""
from hashlib import sha256
from threading import Event

import pytest

from backend.execution.delegation import Budget, DelegationManager, _child_tokens
from backend.execution.runtime import ExecutionFailure


# 父会话额度要能覆盖两个子会话按调用轮次派生的真实预算（当前每个约 45k、5 次调用）。
LIMITS = {"total_tokens": 300_000, "model_calls": 12, "tool_calls": 28, "output_tokens": 512,
          "max_repairs": 2, "duration_seconds": 30}


def artifact(deliverable_id):
    body = f"child result for {deliverable_id}".encode()
    return {"id": "artifact-" + deliverable_id, "deliverable_id": deliverable_id,
            "path": "local-private", "sha256": sha256(body).hexdigest(), "size_bytes": len(body)}


def spawn(manager, *, profile="implementation", target="api", tokens=4000, objective="Produce a bounded result"):
    return manager.spawn_agent(profile, objective, ["REQ-1"], ["input-a"],
                               [] if profile == "review" else [target], tokens)


def create_manager(worker, *, free=None, record=None, adopted=None, budget=None, cancelled=lambda: False):
    parents = {} if free is None else free
    events = [] if record is None else record

    def adopt(deliverable_id, expected_sha256, content):
        assert parents.get(deliverable_id) == expected_sha256
        if adopted is not None:
            adopted.append((deliverable_id, expected_sha256, content))
        return {"deliverable_id": deliverable_id}

    return DelegationManager(
        budget=budget or Budget(LIMITS),
        allowed_requirements={"REQ-1", "REQ-2"}, allowed_inputs={"input-a"}, output_ids={"api", "cli"},
        candidate_sha=lambda deliverable_id: parents.get(deliverable_id), run_child=worker,
        read_result=lambda job, ref: f"child result for {ref['deliverable_id']}", adopt=adopt,
        record=lambda job, kind, payload, activity: events.append((job.id, kind, payload)),
        cancelled=cancelled,
    )


def test_budget_reservation_is_independent_and_refunds_only_once():
    budget = Budget({**LIMITS, "total_tokens": 22_000, "model_calls": 10})
    assert budget.take_model() == 1
    child = budget.reserve(4000)
    assert (budget.tokens, budget.model_calls, budget.tool_calls) == (18000, 6, 16)
    assert child.deadline <= budget.deadline
    assert child.take_model() == 1
    child.take_tools(2)
    child.charge_tokens(1000)
    assert (child.tokens, child.model_calls, child.tool_calls) == (3000, 2, 10)
    assert (budget.tokens, budget.model_calls, budget.tool_calls) == (18000, 6, 16)
    budget.release(child)
    budget.release(child)
    assert (budget.tokens, budget.model_calls, budget.tool_calls) == (21000, 8, 26)
    assert budget.take_model() == 2


def test_budget_overflow_and_parent_completion_reserve():
    budget = Budget({**LIMITS, "total_tokens": 6200})
    with pytest.raises(ExecutionFailure, match="DELEGATION_BUDGET_EXCEEDED"):
        budget.reserve(4000)
    assert budget.tokens == 6200
    child = budget.reserve(3500)
    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        child.charge_tokens(3501)
    budget.release(child)
    assert budget.tokens == 2700


def test_real_child_workers_expose_only_granted_scope_and_verified_results():
    started_api, started_cli, proceed = Event(), Event(), Event()
    events, adopted = [], []
    budget = Budget(LIMITS)

    def worker(job):
        (started_api if job.deliverable_ids == ("api",) else started_cli).set()
        assert proceed.wait(3)
        assert job.requirement_ids == ("REQ-1",)
        assert job.input_ids == ("input-a",)
        assert job.budget.take_model() == 1
        job.budget.charge_tokens(600)
        return [artifact(job.deliverable_ids[0])]

    manager = create_manager(worker, record=events, adopted=adopted, budget=budget)
    try:
        one = spawn(manager)["child_id"]
        assert started_api.wait(2)
        with pytest.raises(ExecutionFailure, match="DELEGATION_OUTPUT_CONFLICT"):
            spawn(manager, objective="Conflicting work")
        two = spawn(manager, target="cli")["child_id"]
        assert started_cli.wait(2)
        grant = _child_tokens("implementation", {"api"}, 4000)
        assert budget.tokens == LIMITS["total_tokens"] - 2 * grant
        proceed.set()
        result = manager.wait_agent(one)
        assert result["status"] == "SUCCEEDED" and result["budget_consumed"]["total_tokens"] == 600
        assert set(result["artifacts"][0]) == {"id", "deliverable_id", "sha256", "size_bytes"}
        with pytest.raises(ExecutionFailure, match="DELEGATION_SCOPE_DENIED"):
            manager.adopt_agent_output(one, "cli", None)
        assert manager.adopt_agent_output(one, "api", None) == {"deliverable_id": "api"}
        assert manager.wait_agent(two)["status"] == "SUCCEEDED"
        assert budget.tokens == LIMITS["total_tokens"] - 2 * 600
        assert adopted == [("api", None, "child result for api")]
        assert [kind for uid, kind, payload in events if uid == one] == [
            "agent.spawned", "agent.started", "agent.completed", "agent.joined", "agent.output.adopted",
        ]
    finally:
        proceed.set()
        manager.close()


@pytest.mark.parametrize(("requirements", "inputs", "outputs"), [
    (["foreign"], [], ["api"]),
    ([], ["foreign"], ["api"]),
    ([], [], ["foreign"]),
    (["REQ-1", "REQ-1"], [], ["api"]),
    ([], [], []),
    ([], [], [False]),
])
def test_ungranted_scope_rejected_before_budget_or_events(requirements, inputs, outputs):
    events, budget = [], Budget(LIMITS)
    manager = create_manager(lambda job: pytest.fail("out-of-scope session"), record=events, budget=budget)
    try:
        with pytest.raises(ExecutionFailure, match="DELEGATION_SCOPE_DENIED"):
            manager.spawn_agent("implementation", "bounded objective", requirements, inputs, outputs, 4000)
        assert events == []
        assert budget.tokens == LIMITS["total_tokens"]
    finally:
        manager.close()


def test_review_is_private_and_adoption_checks_spawn_base():
    parents = {"api": "a" * 64}
    manager = create_manager(lambda job: [artifact(job.deliverable_ids[0])], free=parents)
    try:
        reviewer = spawn(manager, profile="review")["child_id"]
        result = manager.wait_agent(reviewer)
        assert result["review_report"] == "child result for review_report"
        with pytest.raises(ExecutionFailure, match="DELEGATION_SCOPE_DENIED"):
            manager.adopt_agent_output(reviewer, "review_report", None)
        implementer = spawn(manager)["child_id"]
        assert manager.wait_agent(implementer)["status"] == "SUCCEEDED"
        parents["api"] = "b" * 64
        with pytest.raises(ExecutionFailure, match="CANDIDATE_CONFLICT"):
            manager.adopt_agent_output(implementer, "api", "b" * 64)
    finally:
        manager.close()


def test_cancellation_event_order_and_independent_inbox():
    running, read = Event(), Event()
    saved, events = [], []
    budget = Budget(LIMITS)

    def worker(job):
        running.set()
        assert read.wait(3)
        saved.extend(job.take_messages())
        assert job.take_messages() == []
        assert job.cancel_event.wait(3)
        raise ExecutionFailure("EXECUTION_CANCELED")

    manager = create_manager(worker, budget=budget, record=events)
    try:
        child = spawn(manager)["child_id"]
        assert running.wait(2)
        assert manager.send_message(child, "Check the granted output")["accepted"] is True
        read.set()
        manager.cancel_agent(child)
        result = manager.wait_agent(child)
        assert result["status"] == "CANCELED", result
        assert saved == ["Check the granted output"]
        assert budget.tokens == LIMITS["total_tokens"]
        assert [kind for uid, kind, payload in events if uid == child] == [
            "agent.spawned", "agent.started", "agent.input.queued", "agent.cancel_requested", "agent.canceled",
            "agent.joined",
        ]
    finally:
        read.set()
        manager.close()


def test_parent_exit_joins_inflight_child():
    running, stopped = Event(), Event()

    def worker(job):
        running.set()
        assert job.cancel_event.wait(3)
        stopped.set()
        raise ExecutionFailure("EXECUTION_CANCELED")

    manager = create_manager(worker)
    child = spawn(manager)["child_id"]
    assert running.wait(2)
    manager.close()
    assert stopped.is_set()
    assert manager.list_agents()[0]["child_id"] == child
    assert manager.list_agents()[0]["status"] == "CANCELED"


def test_actual_child_token_overrun_stops_parent_requests_and_verified_adoption():
    budget = Budget(LIMITS)

    def worker(job):
        job.budget.charge_tokens(job.budget.tokens + 1)
        pytest.fail("overflow was accepted")

    manager = create_manager(worker, budget=budget)
    child = spawn(manager)["child_id"]
    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        manager.wait_agent(child)
    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        budget.take_model()
    with pytest.raises(ExecutionFailure, match="TOKEN_BUDGET_EXCEEDED"):
        manager.close()
    assert budget.tokens == LIMITS["total_tokens"] - _child_tokens("implementation", {"api"}, 4000)
