"""模型节点没有工程工具，语义评审按验证过的证据路由。"""
from fastapi.testclient import TestClient
import pytest

from backend.execution.model import ModelReply, ToolCall
from test_execution_control import project, launch, events
from test_native_execution import wait_run


def workflow():
    rows = [("entry", "start"), ("design", "llm"), ("review", "review"), ("route", "condition"),
            ("dev", "agent"), ("end", "end")]
    return {"schema_version": "workflow-definition/v1",
            "nodes": [{"node_id": name, "kind": kind} for name, kind in rows],
            "stages": [{"stage_id": "run", "node_ids": [name for name, _ in rows]}],
            "control_edges": [{"from": a, "to": b, "on": result} for a, b, result in [
                ("entry", "design", "success"), ("design", "review", "success"), ("review", "route", "success"),
                ("route", "end", "changes_required"), ("route", "dev", "pass"), ("dev", "end", "success")]],
            "data_bindings": [
                {"from_node": "design", "from_port": "result", "to_node": "review", "to_port": "document"},
                {"from_node": "review", "from_port": "report", "to_node": "route", "to_port": "decision"},
                {"from_node": "design", "from_port": "result", "to_node": "dev", "to_port": "plan"},
            ]}


@pytest.mark.parametrize("decision", ["pass", "changes_required", "invalid"])
def test_llm_and_semantic_review_use_read_only_structured_outputs(project, monkeypatch, decision):
    import json

    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")

    class Model:
        def __init__(self, key, model):
            self.model = model

        def complete(self, messages, tools, **kwargs):
            if tools:
                calls = (ToolCall("write", "write_candidate", {"deliverable_id": "patch", "expected_sha256": None,
                           "content": '{"title":"implemented"}'}), ToolCall("submit", "submit", {}))
                return ModelReply("", calls, 30, 12, 42, "tool_calls")
            work = json.loads(messages[1]["content"])
            if work["kind"] == "llm":
                value = {"title": "Design"}
            else:
                assert "Design" in work["inputs"][0]["content"]
                source_id = work["inputs"][0]["artifact_id"]
                if decision == "invalid":
                    source_id = "unowned-artifact"
                value = {"findings": [{"severity": "advisory" if decision == "pass" else "blocking",
                          "message": "Design review finding", "artifact_id": source_id, "line": 1}]}
            return ModelReply(json.dumps(value), (), 30, 12, 42, "stop")

    definition = workflow()
    definition["nodes"][1].update(required_names=["title"], prompt="Give one short name.")
    definition["nodes"][2].update(review_mode="semantic")
    definition["nodes"][4].update(source_task_id="T1")
    definition["nodes"][5].update(join="any")

    with TestClient(app(execution_provider_factory=Model)) as client:
        base, plan = frozen(client)
        path = launch(client, base, plan, definition, mode="DEEPSEEK",
                      check={"kind": "json", "required_names": ["title"]})
        result = wait_run(client, path)
        if decision == "invalid":
            assert result["error_code"] == "STRUCTURED_MODEL_OUTPUT_INVALID"
            return
        assert result["status"] == ("SUCCEEDED" if decision == "pass" else "FAILED")
        if decision == "changes_required":
            assert result["error_code"] == "REVIEW_CHANGES_REQUIRED"
        by_id = {node["node_id"]: node for node in result["nodes"]}
        assert by_id["route"]["outcome"] == decision
        assert by_id["dev"]["status"] == ("SUCCEEDED" if decision == "pass" else "SKIPPED")
        assert sum(e["type"] == "model.completed" and e["node_id"] in {"design", "review"}
                   for e in events(client, path)) == 2
