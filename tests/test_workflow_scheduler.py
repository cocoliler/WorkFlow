from threading import Barrier, Event

import pytest

from backend.execution.graph_runner import execute_graph
from backend.execution.runtime import ExecutionFailure


def definition(edges, *, artifact=None, gate=False):
    names = sorted({name for row in edges for name in row[:2]})
    groups = [{"stage_id": "work", "node_ids": names, "gate": None}]
    if gate:
        groups = [
            {"stage_id": "work", "node_ids": [node for node in names if node != "end"], "gate": None},
            {"stage_id": "finish", "node_ids": ["end"], "gate": "all_required_succeeded"},
        ]
    artifacts = [] if artifact is None else [{"type": "artifact_ref", "from_node": artifact[0], "from_port": "result",
                                             "to_node": artifact[1], "to_port": "in"}]
    return {"source": {"workflow_revision_id": "explicit"}, "nodes": [{"node_id": node, **({"join": "any"} if node == "end" else {})} for node in names],
            "control_edges": [{"from": a, "to": b, "on": outcome} for a,b,outcome in edges],
            "data_bindings": artifacts, "stages": groups}


def test_inactive_branch_and_join():
    ir = definition([("start","choice","success"),("choice","ok","pass"),("choice","rework","changes_required"),
                     ("ok","end","success"),("rework","end","success")], artifact=("ok","end"))
    seen, skipped = [], []
    def run(node, inputs):
        seen.append(node)
        if node == "choice":
            return [], "pass"
        if node == "ok":
            return [{"deliverable_id": "result", "node_id": node}], "success"
        if node == "end":
            assert inputs == [{"deliverable_id": "result", "node_id": "ok", "input_port": "in"}]
        return [], "success"
    execute_graph(ir, run, skipped.append, cancelled=lambda: False, abort=Event())
    assert seen == ["start", "choice", "ok", "end"]
    assert skipped == ["rework"]


def test_missing_inactive_dependency_blocks():
    ir = definition([("start","choice","success"),("choice","ok","pass"),("choice","rework","changes_required"),
                     ("ok","end","success"),("rework","end","success")], artifact=("rework","end"))
    def run(node, inputs):
        return [], "pass" if node == "choice" else "success"
    with pytest.raises(ExecutionFailure, match="EXECUTION_REQUIRED_INPUT_UNAVAILABLE"):
        execute_graph(ir, run, lambda *_: None, cancelled=lambda: False, abort=Event())


def test_parallel_ready_and_stage_barrier():
    ir = definition([("start","left","success"),("start","right","success"),
                     ("left","end","success")], gate=True)
    rendezvous = Barrier(2, timeout=4)
    right_done = Event()
    def run(node, inputs):
        if node in {"left", "right"}:
            rendezvous.wait()
        if node == "right":
            right_done.set()
        if node == "end":
            assert right_done.is_set()
        return [], "success"
    execute_graph(ir, run, lambda *_: None, cancelled=lambda: False, abort=Event())

def test_ordinary_join_does_not_bypass_a_skipped_required_check():
    ir = definition([("design", "route", "success"), ("route", "test", "pass"),
                     ("route", "end", "changes_required"), ("design", "build", "success"),
                     ("test", "build", "success"), ("build", "end", "success")])
    executed, skipped = [], []

    def run(node, _):
        executed.append(node)
        return [], "changes_required" if node == "route" else "success"

    execute_graph(ir, run, skipped.append, cancelled=lambda: False, abort=Event())
    assert executed == ["design", "route", "end"]
    assert skipped == ["test", "build"]


def test_rejected_review_blocks_any_join_even_with_another_success():
    ir = definition([("entry", "review", "success"), ("entry", "diagnostics", "success"),
                     ("review", "end", "success"), ("diagnostics", "end", "success")])
    next(row for row in ir["nodes"] if row["node_id"] == "review")["kind"] = "review"
    next(row for row in ir["nodes"] if row["node_id"] == "end")["kind"] = "end"
    executed, skipped = [], []

    def run(node, _):
        executed.append(node)
        return [], "changes_required" if node == "review" else "success"

    with pytest.raises(ExecutionFailure, match="REVIEW_CHANGES_REQUIRED"):
        execute_graph(ir, run, skipped.append, cancelled=lambda: False, abort=Event())
    assert "end" not in executed
    assert skipped == ["end"]


def test_review_stage_gate_blocks_a_separate_success_path():
    ir = definition([("start", "review", "success"), ("start", "stage-two", "success"),
                     ("review", "end", "success"), ("stage-two", "end", "success")])
    ir["stages"] = [
        {"stage_id": "one", "node_ids": ["start", "review"], "gate": None},
        {"stage_id": "two", "node_ids": ["stage-two", "end"], "gate": "all_required_succeeded"},
    ]
    next(node for node in ir["nodes"] if node["node_id"] == "review")["kind"] = "review"
    executed, skipped = [], []

    def run(node, _):
        executed.append(node)
        return [], "changes_required" if node == "review" else "success"

    with pytest.raises(ExecutionFailure, match="REVIEW_CHANGES_REQUIRED"):
        execute_graph(ir, run, skipped.append, cancelled=lambda: False, abort=Event())
    assert executed == ["start", "review"]
    assert skipped == ["stage-two", "end"]


@pytest.mark.parametrize("outcome", ["success", "changes_required"])
def test_review_verdict_is_required_from_a_resumed_run(outcome):
    ir = definition([("start", "review", "success"), ("review", "end", "success")])
    next(node for node in ir["nodes"] if node["node_id"] == "review")["kind"] = "review"
    expected = "CHECKPOINT_EVIDENCE_INVALID" if outcome == "success" else "REVIEW_CHANGES_REQUIRED"

    def unexpected(*_):
        pytest.fail("a rejected or legacy review checkpoint activated a successor")

    with pytest.raises(ExecutionFailure, match=expected):
        execute_graph(ir, unexpected, lambda *_: None, cancelled=lambda: False, abort=Event(),
                      checkpoint={"review": ([], outcome), "start": ([], "success")})


def test_build_stays_blocked_on_an_explicit_negative_edge():
    ir = definition([("start", "review", "success"), ("review", "build", "changes_required"),
                     ("build", "end", "success")])
    for row in ir["nodes"]:
        if row["node_id"] in {"review", "build", "end"}:
            row["kind"] = row["node_id"]
    skipped = []

    def run(node, _):
        assert node in {"start", "review"}
        return [], "changes_required" if node == "review" else "success"

    with pytest.raises(ExecutionFailure, match="REVIEW_CHANGES_REQUIRED"):
        execute_graph(ir, run, skipped.append, cancelled=lambda: False, abort=Event())
    assert skipped == ["build", "end"]
