"""真实解释器、受控代码、测试修复、构建及人工验收。"""
from copy import deepcopy
from hashlib import sha256
import json
from io import BytesIO
from threading import Event
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from backend.execution.model import ModelReply, ToolCall
from test_execution_control import command, events, launch, project, wait_status
from test_native_execution import wait_run


SOURCE = """def handle(state, request):
    if request["action"] == "add":
        state["items"] = state.get("items", []) + [request["item"]]
    return {"state": state, "result": state.get("items", [])}
"""
WRONG = SOURCE.replace('[request["item"]]', '["bad"]')


def test_real_binding_accepts_a_ten_task_plan(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")

    def expand(record):
        template, = record["tasks"]
        record["tasks"] = [
            {**template, "task_id": f"T{index}", "deliverables": [
                {**template["deliverables"][0], "target_path": f"task_{index}.py"},
            ]}
            for index in range(1, 11)
        ]
        return record

    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client, transform=expand)
        response = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "python", "required_names": []},
        })
        assert response.status_code == 200, response.text
        assert len(response.json()["ir"]["nodes"]) == 10


def test_web_retry_reports_handler_contract_policy_and_conflict(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY", "1")
    tuple_source = SOURCE.replace('{"state": state, "result": state.get("items", [])}', '(state, state.get("items", []))')
    prohibited = SOURCE.replace('    if request', '    try:\n        pass\n    except ValueError:\n        pass\n    if request')
    tuple_sha = sha256(tuple_source.encode()).hexdigest()
    prohibited_sha = sha256(prohibited.encode()).hexdigest()
    entered, guidance_sent = Event(), Event()
    requests = []
    guidance = "保留冻结验收用例，修复业务入口。"

    class Model:
        def __init__(self, key, model):
            self.model = model

        def complete(self, messages, tools, **kwargs):
            requests.append(messages.copy())
            turn = len(requests)
            if turn <= 2:
                return ModelReply("", (), 50, 20, 70, "stop")
            receipts = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
            if turn == 3:
                entered.set()
                assert guidance_sent.wait(8)
                assert 'return {"state": state, "result": result}' in messages[0]["content"]
                content, previous = tuple_source, None
            elif turn == 4:
                assert any(guidance in row["content"] for row in messages if row["role"] == "user")
                assert receipts[-1]["issues"][0]["code"] == "PYTHON_HANDLER_OUTPUT"
                assert receipts[-1]["candidate_revisions"][0]["sha256"] == tuple_sha
                content, previous = prohibited, tuple_sha
            elif turn == 5:
                issue = receipts[-1]["issues"][0]
                assert (issue["code"], issue["line"], issue["construct"]) == ("PYTHON_SOURCE_POLICY", 2, "Try")
                content, previous = SOURCE, tuple_sha
            else:
                assert turn == 6
                conflict = receipts[-1]
                assert conflict["code"] == "CANDIDATE_CONFLICT"
                assert conflict["deliverable_id"] == "patch" and conflict["current_sha256"] == prohibited_sha
                content, previous = SOURCE, prohibited_sha
            calls = (ToolCall(f"write-{turn}", "write_and_submit", {
                "deliverable_id": "patch", "expected_sha256": previous, "content": content,
            }),)
            return ModelReply("", calls, 50, 20, 70, "tool_calls")

    with TestClient(app(execution_provider_factory=Model)) as client:
        base, plan = frozen(client, delivery="目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
        spec = client.get(base + "/spec-revisions").json()[0]
        path = launch(client, base, plan, workflow(spec), mode="DEEPSEEK",
                      check={"kind": "python", "required_names": ["handle"]})
        failed = wait_run(client, path)
        assert failed["error_code"] == "MODEL_NO_TOOL_PROGRESS"
        assert command(client, path, failed, "retry").status_code == 200
        try:
            assert entered.wait(8)
            instruction = {"instruction_id": str(uuid4()), "scope": "node", "target_id": "dev",
                           "text": guidance, "kind": "guidance"}
            assert client.post(path + "/instructions", json=instruction).status_code == 202
        finally:
            guidance_sent.set()
        [approval] = wait_status(client, path, "WAITING_USER")["approvals"]
        stream = events(client, path)
        assert sum(row["type"] == "artifact.diff" for row in stream) == 3
        assert sum(row["type"] == "node.started" and row["node_id"] == "entry" for row in stream) == 1
        assert sum(row["type"] == "instruction.applied" for row in stream) == 1
        assert any(row["type"] == "tool.completed" and row["payload"].get("code") == "CANDIDATE_CONFLICT"
                   for row in stream)
        assert client.post(path + "/approvals/" + approval["id"], json={
            "subject_hash": approval["subject_hash"], "decision": "approve",
        }).status_code == 200
        assert wait_run(client, path)["status"] == "SUCCEEDED"


def workflow(spec):
    names = [("entry", "start"), ("dev", "agent"), ("check", "tool"), ("bundle", "build"), ("exit", "end")]
    return {
        "schema_version": "workflow-definition/v1",
        "nodes": [
            {"node_id": id_, "kind": kind, **({"source_task_id": "T1"} if kind == "agent" else {})}
            for id_, kind in names
        ],
        "stages": [{"stage_id": "dev", "node_ids": ["entry", "dev"]},
                   {"stage_id": "verification", "node_ids": ["check"]},
                   {"stage_id": "delivery", "node_ids": ["bundle", "exit"]}],
        "control_edges": [{"from": src[0], "to": dst[0]} for src, dst in zip(names, names[1:])],
        "data_bindings": [
            {"from_node": "dev", "from_port": "patch", "to_node": target, "to_port": "app"}
            for target in ("check", "bundle")
        ] + [{"from_node": "check", "from_port": "report", "to_node": "bundle", "to_port": "verification"}],
        "delivery": {
            "profile": "python-web/v1", "check_node_id": "check", "build_node_id": "bundle",
            "sources": {"app": "logic.py"},
            "cases": [{"id": "save-item",
                       "requirement_ids": [item["id"] for item in spec["content"]["requirements"]],
                       "steps": [{"request": {"action": "add", "item": "买牛奶"}, "expected": ["买牛奶"]},
                                 {"request": {"action": "list"}, "expected": ["买牛奶"]}]}],
        },
    }


def provider():
    class Model:
        def __init__(self, key, model):
            self.model = model

        def complete(self, messages, tools, **kwargs):
            previous = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
            version = None
            if previous:
                failed, = [result for result in previous if result.get("code") == "VERIFICATION_FAILED"]
                assert failed["issues"][0]["request_fields"] == ["action", "item"]
                revisions = failed["candidate_revisions"]
                version = revisions[0]["sha256"]
                assert version == sha256(WRONG.encode()).hexdigest()
            return ModelReply("", (
                ToolCall(f"write-{bool(previous)}", "write_and_submit", {
                    "deliverable_id": "patch", "expected_sha256": version,
                    "content": SOURCE if previous else WRONG,
                }),
            ), 50, 20, 70, "tool_calls")
    return Model


def test_web_project_repairs_failed_test_then_builds_and_accepts(project, monkeypatch, tmp_path):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY", "1")
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client, delivery="目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
        spec = client.get(base + "/spec-revisions").json()[0]
        definition = workflow(spec)
        path = launch(client, base, plan, definition, mode="DEEPSEEK",
                      check={"kind": "python", "required_names": ["handle"]})
        paused = wait_status(client, path, "WAITING_USER")
        [approval] = paused["approvals"]
        assert approval["node_id"] == "bundle"
        assert not any(e["type"] == "delivery.manifest.created" for e in events(client, path))
        response = client.post(path + "/approvals/" + approval["id"], json={
            "subject_hash": approval["subject_hash"], "decision": "approve",
        })
        assert response.status_code == 200, response.text
        done = wait_run(client, path)
        assert done["status"] == "SUCCEEDED", done
        stream = events(client, path)
        assert any(e["type"] == "agent.repair.requested" for e in stream)
        assert any(e["type"] == "tool.completed" and e["payload"].get("tool") == "python.web.build"
                   and e["payload"].get("exit_code") == 0 for e in stream)
        delivered = client.get(path + "/delivery").json()
        assert delivered["status"] == "AWAITING_ACCEPTANCE", delivered
        assert "acceptance_block" not in delivered
        contents = delivered["manifest"]
        assert contents["coverage"][0]["status"] == "PASS"
        assert contents["build_profile"] == "python-web/v1"
        artifact = next(item for item in contents["artifacts"] if item["deliverable_id"] == "package")
        download = client.get(path + f"/artifacts/{artifact['id']}?download=true")
        assert download.status_code == 200
        assert sha256(download.content).hexdigest() == artifact["sha256"]
        with ZipFile(BytesIO(download.content)) as package:
            assert set(package.namelist()) >= {"app.pyz", "README.md", "verification.json", "source/logic.py"}
            assert package.testzip() is None
        assert client.post(path + "/delivery/accept", json={"manifest_hash": "sha256:" + "a" * 64}).status_code == 409
        accept = {"manifest_hash": delivered["manifest_hash"]}
        assert client.patch(base, json={"archived": True}).status_code == 200
        archived = client.get(path + "/delivery").json()
        assert archived["status"] == "AWAITING_ACCEPTANCE"
        assert archived["acceptance_block"]["code"] == "EXECUTION_PROJECT_ARCHIVED"
        assert client.post(path + "/delivery/accept", json=accept).json()["error"]["code"] == "EXECUTION_PROJECT_ARCHIVED"
        assert client.get(path + f"/artifacts/{artifact['id']}?download=true").content == download.content
        assert client.patch(base, json={"archived": False}).status_code == 200
        assert "acceptance_block" not in client.get(path + "/delivery").json()
        assert client.post(path + "/delivery/accept", json=accept).json()["status"] == "ACCEPTED"
        assert client.post(path + "/delivery/accept", json=accept).json()["status"] == "ACCEPTED"
        assert sum(e["type"] == "delivery.accepted" for e in events(client, path)) == 1
        package_path = tmp_path / "control.sqlite3.execution" / done["id"] / artifact["path"]
        package_path.write_bytes(b"damaged package")
        unavailable = client.get(path + "/delivery").json()
        assert unavailable["status"] == "NOT_DELIVERED"
        assert unavailable["reason"] == "ARTIFACT_INTEGRITY_FAILED"
        assert unavailable["manifest"] is None
        assert client.get(path + f"/artifacts/{artifact['id']}?download=true").status_code == 409
        assert client.post(path + "/delivery/accept", json=accept).status_code == 409
        assert sum(e["type"] == "delivery.accepted" for e in events(client, path)) == 1
        package_path.unlink()
        assert client.get(path + "/delivery").json()["reason"] == "ARTIFACT_INTEGRITY_FAILED"
        assert client.get(path + f"/artifacts/{artifact['id']}?download=true").status_code == 409
        package_path.write_bytes(download.content)
        assert client.get(path + "/delivery").json()["status"] == "ACCEPTED"


def test_superseded_delivery_exposes_the_acceptance_gate_and_keeps_history(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY", "1")
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client, delivery="目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
        spec = client.get(base + "/spec-revisions").json()[0]
        path = launch(client, base, plan, workflow(spec), mode="DEEPSEEK",
                      check={"kind": "python", "required_names": ["handle"]})
        [approval] = wait_status(client, path, "WAITING_USER")["approvals"]
        response = client.post(path + "/approvals/" + approval["id"], json={
            "subject_hash": approval["subject_hash"], "decision": "approve",
        })
        assert response.status_code == 200, response.text
        assert wait_run(client, path)["status"] == "SUCCEEDED"
        delivered = client.get(path + "/delivery").json()
        assert delivered["status"] == "AWAITING_ACCEPTANCE"
        assert "acceptance_block" not in delivered
        draft = client.post(base + "/planning-drafts", json={"parent_plan_id": plan["id"]}).json()
        freeze = client.post(base + "/planning-drafts/" + draft["id"] + "/freeze",
                             json={"expected_revision": 1, "expected_draft_revision": 1})
        assert freeze.status_code == 200, freeze.text
        historical = client.get(path + "/delivery").json()
        assert historical["status"] == "AWAITING_ACCEPTANCE"
        assert historical["manifest_hash"] == delivered["manifest_hash"]
        assert historical["acceptance_block"]["code"] == "EXECUTION_SOURCE_NOT_CURRENT"
        refusal = client.post(path + "/delivery/accept", json={"manifest_hash": delivered["manifest_hash"]})
        assert refusal.status_code == 409
        error = refusal.json()["error"]
        assert {key: error[key] for key in ("code", "message")} == historical["acceptance_block"]
        artifact = next(item for item in historical["manifest"]["artifacts"] if item["deliverable_id"] == "package")
        download = client.get(path + f"/artifacts/{artifact['id']}?download=true")
        assert download.status_code == 200
        assert sha256(download.content).hexdigest() == artifact["sha256"]


def test_delivery_refuses_a_build_profile_for_the_wrong_target(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY", "1")
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client)
        spec = client.get(base + "/spec-revisions").json()[0]
        definition = workflow(spec)
        body = {"plan_revision_id": plan["id"], "mode": "DEEPSEEK", "workflow": definition,
                "check": {"kind": "python", "required_names": ["handle"]}}
        response = client.post(base + "/execution-bindings", json=body)
        assert response.status_code == 422 and response.json()["error"]["code"] == "DELIVERY_TARGET_UNSUPPORTED"


def test_parallel_agent_sources_integrate_only_the_entrypoint_requires_handle(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY", "1")

    class Model:
        def __init__(self, key, model):
            self.model = model

        def complete(self, messages, tools, **kwargs):
            node = json.loads(messages[1]["content"])
            helper = node["task_id"] == "helpers"
            code = 'def add_item(items, item): return items + [item]\n' if helper else (
                SOURCE.replace('state.get("items", []) + [request["item"]]', 'add_item(state.get("items", []), request["item"])')
            )
            return ModelReply("", (ToolCall("write", "write_candidate", {"deliverable_id": "patch",
                               "expected_sha256": None, "content": code}), ToolCall("submit", "submit", {})),
                               34, 16, 50, "tool_calls")

    def add_task(record):
        record["tasks"].append({**record["tasks"][0], "task_id": "T2", "name": "可复用待办逻辑", "dependencies": []})
        return record

    with TestClient(app(execution_provider_factory=Model)) as client:
        base, plan = frozen(client, transform=add_task, delivery="目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
        spec = client.get(base + "/spec-revisions").json()[0]
        definition = workflow(spec)
        definition["nodes"].append({"node_id": "helpers", "kind": "agent", "source_task_id": "T2"})
        definition["stages"][0]["node_ids"].append("helpers")
        definition["control_edges"] += [{"from": "entry", "to": "helpers"}, {"from": "helpers", "to": "check"}]
        definition["data_bindings"] += [{"from_node": "helpers", "from_port": "patch", "to_node": target,
                                         "to_port": "helpers"} for target in ("check", "bundle")]
        definition["delivery"]["sources"]["helpers"] = "helpers.py"
        path = launch(client, base, plan, definition, mode="DEEPSEEK",
                      check={"kind": "python", "required_names": ["handle"]})
        waiting = wait_status(client, path, "WAITING_USER")
        approval, = waiting["approvals"]
        answer = client.post(path + "/approvals/" + approval["id"], json={
            "subject_hash": approval["subject_hash"], "decision": "approve",
        })
        assert answer.status_code == 200, answer.text
        assert wait_run(client, path)["status"] == "SUCCEEDED"
        delivery = client.get(path + "/delivery").json()["manifest"]
        assert {entry["name"] for entry in delivery["source_snapshot"]} == {"logic.py", "helpers.py"}
        assert delivery["smoke"]["http_steps"] == 2 and delivery["smoke"]["state_persisted"]


def test_parallel_source_integration_rejects_disagreeing_patches(tmp_path):
    from backend.execution.delivery_build import _evidence_source
    from backend.execution.runtime import ExecutionFailure, _Workspace

    rows = []
    for port, data in [("part-a", SOURCE.encode()), ("part-b", WRONG.encode())]:
        name = port + ".py"
        _Workspace(tmp_path).write(name, data)
        rows.append({"path": name, "id": port, "input_port": port, "node_id": port, "deliverable_id": "patch",
                     "size_bytes": len(data), "sha256": sha256(data).hexdigest()})
    merged, refs = _evidence_source(_Workspace(tmp_path), {"part-a": "logic.py", "part-b": "helper.py"}, rows, "")
    assert set(merged) == {"logic.py", "helper.py"} and len(refs) == 2
    with pytest.raises(ExecutionFailure, match="INTEGRATION_SOURCE_CONFLICT"):
        _evidence_source(_Workspace(tmp_path), {"part-a": "logic.py", "part-b": "logic.py"}, rows, "")


@pytest.mark.parametrize("source", [
    "import os\ndef handle(state, request): return {}",
    "# coding: latin-1\ndef handle(state, request): return {}",
    "def handle(state, request): return open('private')",
    "def handle(state, request): return request.__class__.__mro__",
    "def handle(state, request): return getattr(request, '__class__')",
    "def handle(state, request):\n    [0 for open in []]\n    return sorted(state, key=open)",
    "def handle(state, request):\n    return state.get.__self__",
])
def test_generated_source_cannot_access_host_capabilities(source):
    from backend.execution.delivery_build import validate_sources
    from backend.execution.runtime import ExecutionFailure
    with pytest.raises(ExecutionFailure, match="PYTHON_SOURCE_POLICY"):
        validate_sources({"logic.py": source.encode()})
