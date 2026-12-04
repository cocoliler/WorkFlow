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
