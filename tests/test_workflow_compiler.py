from copy import deepcopy
from threading import Event

import pytest
from pydantic import ValidationError

from backend.discussions.errors import ApiError
from backend.execution.compiler import RESOURCE, compile_ir
from backend.execution.graph_runner import execute_graph, stage_predecessors
from backend.execution.runtime import ExecutionFailure
from backend.execution.workflow import WORKFLOW_RESOURCES, WorkflowDefinition, compile_workflow


def _task(task_id, deliverable_id, *, dependencies=(), inputs=()):
    return {
        "task_id": task_id, "name": task_id, "description": f"Perform {task_id}", "stage": "legacy",
        "dependencies": list(dependencies), "deliverables": [{"id": deliverable_id, "text": "Verified evidence"}],
        "acceptance_criteria": ["Check output"], "source_requirement_ids": ["R1"], "inputs": list(inputs),
    }


def package():
    return {
        "project_id": "project", "spec_revision_id": "spec", "spec_hash": "a" * 64,
        "plan_revision_id": "plan", "plan_hash": "b" * 64, "origin_mode": "REAL",
        "requirement_sources": {"R1": {}},
        "tasks": [
            _task("T-design", "contract", inputs=[{"kind": "spec", "requirement_id": "R1"}]),
            _task("T-code", "script", dependencies=["T-design"],
                  inputs=[{"kind": "task", "task_id": "T-design", "deliverable_id": "contract"}]),
        ],
    }


def _edge(source, target, outcome="success"):
    return {"from": source, "to": target, "on": outcome}


def _bind(source, source_port, target, target_port):
    return {"from_node": source, "from_port": source_port, "to_node": target, "to_port": target_port}


def definition():
    return {
        "schema_version": "workflow-definition/v1",
        "nodes": [
            {"node_id": "enter", "kind": "start"},
            {"node_id": "design", "kind": "agent", "source_task_id": "T-design", "title": "Design"},
            {"node_id": "review", "kind": "review", "required_names": ["task_id"]},
            {"node_id": "decision", "kind": "condition"},
            {"node_id": "implement", "kind": "agent", "source_task_id": "T-code"},
            {"node_id": "report", "kind": "tool"},
            {"node_id": "archive", "kind": "build"},
            {"node_id": "finish", "kind": "end"},
        ],
        "stages": [
            {"stage_id": "analysis", "node_ids": ["enter", "design", "review", "decision"]},
            {"stage_id": "finish-work", "node_ids": ["implement", "report", "archive", "finish"],
             "gate": "all_required_succeeded"},
        ],
        "control_edges": [
            _edge("enter", "design"), _edge("design", "review"), _edge("review", "decision"),
            _edge("decision", "implement", "pass"), _edge("decision", "report", "changes_required"),
            _edge("implement", "archive"), _edge("archive", "finish"), _edge("report", "finish"),
        ],
        "data_bindings": [
            _bind("design", "contract", "review", "contract"),
            _bind("review", "report", "decision", "verdict"),
            _bind("review", "report", "report", "original"),
            _bind("implement", "script", "archive", "implementation"),
        ],
    }


def compile_definition(value):
    return compile_workflow(package(), WorkflowDefinition.model_validate(value), RESOURCE)


def test_compile_branched_workflow_preserves_signed_task_bindings():
    legacy = compile_ir(package())
    ir = compile_definition(definition())
    assert ir["schema_version"] == legacy["schema_version"] == "execution-ir/v1"
    assert ir["source"]["workflow_revision_id"].startswith("sha256:")
    assert {key: value for key, value in ir["source"].items() if key != "workflow_revision_id"} == {
        key: value for key, value in legacy["source"].items() if key != "workflow_revision_id"
    }
    nodes = {node["node_id"]: node for node in ir["nodes"]}
    assert nodes["design"]["source_task_id"] == "T-design"
    assert nodes["design"]["title"] == "Design"
    assert nodes["implement"]["required_predecessors"] == ["design"]
    assert nodes["review"]["required_names"] == ["task_id"]
    assert nodes["archive"]["output_ports"][0]["id"] == "package"
    assert {edge["on"] for edge in ir["control_edges"] if edge["from"] == "decision"} == {
        "pass", "changes_required",
    }
    assert {"type": "spec_ref", "requirement_id": "R1", "to_node": "design", "to_port": "in-1"} in ir["data_bindings"]
    assert {**_bind("design", "contract", "implement", "in-1"), "type": "artifact_ref"} in ir["data_bindings"]
    assert RESOURCE in ir["resource_bindings"]
    assert WORKFLOW_RESOURCES["build"] in ir["resource_bindings"]
    assert set(stage_predecessors(ir)["implement"]) == {"enter", "design", "review", "decision"}
    assert "review" not in stage_predecessors(ir)


def test_ir_and_identifier_are_canonical_for_unordered_collection_permutations():
    original = definition()
    permuted = deepcopy(original)
    for collection in ("nodes", "control_edges", "data_bindings"):
        permuted[collection].reverse()
    for stage in permuted["stages"]:
        stage["node_ids"].reverse()
    assert compile_definition(original) == compile_definition(permuted)


@pytest.mark.parametrize("kind", ["privileged", "include", "external-executor"])
def test_unsupported_nodes_report_specific_error(kind):
    value = definition()
    value["nodes"][2]["kind"] = kind
    with pytest.raises(ApiError) as error:
        compile_definition(value)
    assert error.value.code == "UNSUPPORTED_NODE_TYPE"


@pytest.mark.parametrize("corruption", [
    "control-cycle", "gate-cycle", "unknown-node", "duplicate-membership", "duplicate-edge", "missing-choice",
    "foreign-output", "duplicate-input", "wrong-condition-port", "build-as-input", "unreachable",
    "bypass-frozen-dependency", "task-used-twice", "nonagent-task", "nonreview-check",
])
def test_reject_semantically_invalid_graphs(corruption):
    value = definition()
    if corruption == "control-cycle":
        value["control_edges"].append(_edge("report", "review"))
    elif corruption == "gate-cycle":
        value["stages"][0]["node_ids"].append("archive")
        value["stages"][1]["node_ids"].remove("archive")
    elif corruption == "unknown-node":
        value["control_edges"].append(_edge("other", "finish"))
    elif corruption == "duplicate-membership":
        value["stages"][1]["node_ids"].append("review")
    elif corruption == "duplicate-edge":
        value["control_edges"].append(_edge("implement", "archive"))
    elif corruption == "missing-choice":
        value["control_edges"][4]["on"] = "pass"
    elif corruption == "foreign-output":
        value["data_bindings"][0]["from_port"] = "never-written"
    elif corruption == "duplicate-input":
        value["data_bindings"].append(_bind("design", "contract", "implement", "in-1"))
    elif corruption == "wrong-condition-port":
        value["data_bindings"][1] = _bind("design", "contract", "decision", "verdict")
    elif corruption == "build-as-input":
        value["control_edges"].append(_edge("archive", "report"))
        value["data_bindings"].append(_bind("archive", "package", "report", "zip"))
    elif corruption == "unreachable":
        value["control_edges"].remove(_edge("report", "finish"))
    elif corruption == "bypass-frozen-dependency":
        value["control_edges"][4] = _edge("decision", "report", "changes_required")
        value["control_edges"].remove(_edge("decision", "implement", "pass"))
        value["control_edges"].extend([_edge("decision", "finish", "pass"), _edge("enter", "implement")])
    elif corruption == "task-used-twice":
        value["nodes"][4]["source_task_id"] = "T-design"
    elif corruption == "nonagent-task":
        value["nodes"][2]["source_task_id"] = "T-design"
    elif corruption == "nonreview-check":
        value["nodes"][6]["required_names"] = ["must-not-use"]
    with pytest.raises(ApiError) as error:
        compile_definition(value)
    assert error.value.code == "INVALID_EXECUTION_GRAPH"


def repair_definition():
    value = definition()
    value["nodes"] = [node for node in value["nodes"] if node["node_id"] not in {"decision", "report"}]
    value["nodes"].extend([
        {"node_id": "repair", "kind": "llm"},
        {"node_id": "recheck", "kind": "review", "review_resolves": "review", "required_names": ["task_id"]},
    ])
    next(node for node in value["nodes"] if node["node_id"] == "implement")["join"] = "any"
    value["stages"][0]["node_ids"] = ["enter", "design", "review", "repair", "recheck"]
    value["stages"][1]["node_ids"] = ["implement", "archive", "finish"]
    value["control_edges"] = [
        _edge("enter", "design"), _edge("design", "review"), _edge("review", "implement", "pass"),
        _edge("review", "repair", "changes_required"), _edge("repair", "recheck"),
        _edge("recheck", "implement", "pass"), _edge("implement", "archive"), _edge("archive", "finish"),
    ]
    value["data_bindings"] = [
        _bind("design", "contract", "review", "contract"),
        _bind("repair", "result", "recheck", "contract"),
        _bind("implement", "script", "archive", "implementation"),
    ]
    return value


@pytest.mark.parametrize("case", ["initial-pass", "repaired", "still-blocked", "unchanged", "stale-input", "different-format"])
def test_compiled_revision_runs_only_when_its_review_passes(case):
    frozen = package()
    if case == "repaired":
        frozen["tasks"][1]["inputs"] = []
    ir = compile_workflow(frozen, WorkflowDefinition.model_validate(repair_definition()), RESOURCE)
    executed = []

    def run(node, inputs):
        executed.append(node)
        if node == "design":
            path = "original.py" if case == "different-format" else "original.json"
            return [{"deliverable_id": "contract", "sha256": "original", "path": path}], "success"
        if node == "review":
            assert inputs[0]["sha256"] == "original"
            return [], "pass" if case == "initial-pass" else "changes_required"
        if node == "repair":
            digest = "original" if case == "unchanged" else "updated"
            return [{"deliverable_id": "result", "sha256": digest, "path": "revised.json"}], "success"
        if node == "recheck":
            assert inputs[0]["sha256"] == "updated"
            return [], "changes_required" if case == "still-blocked" else "pass"
        if node == "implement":
            return [{"deliverable_id": "script"}], "success"
        return [], "success"

    callbacks = {"cancelled": lambda: False, "abort": Event()}
    failure = {"still-blocked": "REVIEW_CHANGES_REQUIRED", "unchanged": "REVIEW_REPAIR_EVIDENCE_INVALID",
               "stale-input": "REVIEW_REPAIRED_INPUT_STALE", "different-format": "REVIEW_REPAIR_EVIDENCE_INVALID"}.get(case)
    if failure:
        with pytest.raises(ExecutionFailure, match=failure):
            execute_graph(ir, run, lambda *_: None, **callbacks)
        assert "implement" not in executed
        assert "archive" not in executed
    else:
        execute_graph(ir, run, lambda *_: None, **callbacks)
        assert executed[-3:] == ["implement", "archive", "finish"]
    assert ("repair" in executed) == (case != "initial-pass")


@pytest.mark.parametrize("corruption", ["same-input", "other-criteria", "no-negative-edge"])
def test_compiler_rejects_rechecks_that_cannot_close_the_original_findings(corruption):
    value = repair_definition()
    if corruption == "same-input":
        value["data_bindings"][1] = _bind("design", "contract", "recheck", "contract")
    elif corruption == "other-criteria":
        value["nodes"][-1]["required_names"] = ["irrelevant"]
    elif corruption == "no-negative-edge":
        value["control_edges"][3]["on"] = "pass"
    with pytest.raises(ApiError) as error:
        compile_definition(value)
    assert error.value.code == "INVALID_EXECUTION_GRAPH"


def test_contract_rejects_open_ended_executor_configuration():
    value = definition()
    value["nodes"][6]["command"] = "python run.py"
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(value)
