import hashlib
import json
from uuid import uuid4

import pytest

from backend.execution import runtime
from backend.execution.runtime import ExecutionFailure, execute_node, prepare_workspace


SOURCE = {
    "project_id": "project-1",
    "spec_revision_id": "spec-1",
    "spec_hash": "a" * 64,
    "plan_revision_id": "plan-1",
    "plan_hash": "b" * 64,
}
REQUIREMENTS = {"R-1": {"id": "R-1", "text": "新增一条待办"}}


def node(node_id):
    return {
        "node_id": node_id,
        "source_task_id": node_id,
        "title": "离线验收",
        "objective": "记录已签收任务的证据",
        "requirement_refs": ["R-1"],
        "acceptance_criteria": ["条目出现在列表"],
        "input_ports": [{"id": "in-1", "type": "spec_ref", "required": True}],
        "output_ports": [{"id": "evidence", "type": "artifact_ref", "required": True}],
    }


def execute(workspace, node_id, *, input_artifacts=(), emit=lambda *_: None):
    return execute_node(
        workspace,
        node=node(node_id),
        source=SOURCE,
        requirements=REQUIREMENTS,
        input_artifacts=list(input_artifacts),
        emit=emit,
    )


def test_real_files_and_paired_activities(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    events = []
    artifacts = execute(workspace, "T-1", emit=lambda *event: events.append(event))
    [artifact] = artifacts
    payload = (workspace / artifact["path"]).read_bytes()
    document = json.loads(payload)
    assert document["task_id"] == "T-1"
    assert document["source"] == SOURCE
    assert document["requirement_ids"] == ["R-1"]
    assert document["acceptance_criteria"] == ["条目出现在列表"]
    assert artifact["sha256"] == hashlib.sha256(payload).hexdigest()
    assert artifact["size_bytes"] == len(payload)
    started = {activity for event, _, activity in events if event.endswith(".started")}
    completed = {activity for event, _, activity in events if event.endswith(".completed") and activity}
    assert None not in started and started == completed
    assert any(event == "tool.completed" and data["tool"] == "read_text" for event, data, _ in events)
    kind, payload, _ = events[-1]
    assert kind == "tool.completed" and payload["status"] == "SUCCEEDED" and payload["tool"] == "write_text"


def test_checked_producer_evidence(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    [producer] = execute(workspace, "T-1")
    producer["node_id"] = "T-1"
    [consumer] = execute(workspace, "T-2", input_artifacts=[producer])
    content = json.loads((workspace / consumer["path"]).read_bytes())
    assert content["input_artifacts"] == [{"id": producer["id"], "sha256": producer["sha256"]}]
    (workspace / producer["path"]).write_bytes(b"changed")
    with pytest.raises(ExecutionFailure, match="INPUT_ARTIFACT_INVALID"):
        execute(workspace, "T-3", input_artifacts=[producer])


def test_exclusive_workspace_and_forbidden_parent_paths(tmp_path):
    runs = tmp_path / "runs"
    run_id = str(uuid4())
    workspace = prepare_workspace(runs, run_id)
    assert workspace.parent == runs
    with pytest.raises(ExecutionFailure, match="WORKSPACE_UNAVAILABLE"):
        prepare_workspace(runs, run_id)
    with pytest.raises(ExecutionFailure, match="PATH_DENIED"):
        prepare_workspace(runs, "../outside")
    assert not (tmp_path / "outside").exists()


def test_input_link_is_rejected_without_mutating_source(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    [artifact] = execute(workspace, "T-1")
    artifact["node_id"] = "T-1"
    target = workspace / artifact["path"]
    original = target.read_bytes()
    outside = tmp_path / "outside.json"
    outside.write_bytes(original)
    target.unlink()
    target.hardlink_to(outside)
    with pytest.raises(ExecutionFailure, match="PATH_DENIED"):
        execute(workspace, "T-2", input_artifacts=[artifact])
    assert outside.read_bytes() == original


def test_verifier_rejects_tampered_output(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    events = []

    def damage_after_write(event, data, activity):
        events.append((event, data, activity))
        if event == "tool.completed" and data.get("tool") == "write_text":
            [written] = workspace.glob("artifact-*.json")
            content = json.loads(written.read_bytes())
            content["acceptance_criteria"] = ["不同验收条件"]
            written.write_text(json.dumps(content), encoding="utf-8")

    with pytest.raises(ExecutionFailure, match="VERIFICATION_FAILED"):
        execute(workspace, "T-1", emit=damage_after_write)
    assert events[-1][:2] == ("verification.completed", {"status": "FAILED", "code": "VERIFICATION_FAILED"})


def test_separate_nodes_cannot_replace_existing_output(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    [artifact] = execute(workspace, "T-1")
    target = workspace / artifact["path"]
    before = target.read_bytes()
    with pytest.raises(ExecutionFailure, match="PATH_DENIED"):
        execute(workspace, "T-1")
    assert target.read_bytes() == before


def test_model_cannot_open_arbitrary_path(tmp_path, monkeypatch):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    original = runtime._FixtureModel.respond

    def wrong_tool(request=None):
        if request is None:
            return original()
        return [runtime._ToolCall("write_text", {"deliverable_id": "../out.json", "document": {}})]

    monkeypatch.setattr(runtime._FixtureModel, "respond", staticmethod(wrong_tool))
    with pytest.raises(ExecutionFailure, match="TOOL_CALL_DENIED"):
        execute(workspace, "T-1")
    assert not (workspace.parent / "out.json").exists()
    assert not list(workspace.glob("artifact-*.json"))


def test_runtime_deadline_blocks_output(tmp_path, monkeypatch):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    original = runtime._FixtureModel.respond
    now = [0]
    monkeypatch.setattr(runtime, "monotonic", lambda: now[0])

    def slow_model(request=None):
        if request is not None:
            now[0] = runtime.NODE_DEADLINE_SECONDS + 1
        return original(request)

    monkeypatch.setattr(runtime._FixtureModel, "respond", staticmethod(slow_model))
    with pytest.raises(ExecutionFailure, match="NODE_DEADLINE_EXCEEDED"):
        execute(workspace, "T-1")
    assert not list(workspace.glob("artifact-*.json"))
