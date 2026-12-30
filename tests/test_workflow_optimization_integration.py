"""End-to-end reuse proof across two executions of the same verified plan."""

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from backend.execution.model import ModelReply, ToolCall
from backend.execution.runtime import ExecutionFailure
from test_delivery_targets import key
from test_execution_control import command, project
from test_native_execution import wait_run


ROOT = Path(__file__).resolve().parents[1]
SNAKE_CORE = ROOT / "snake-game" / "game-core.js"


SOURCES = {
    "app": "def title():\n    return 'Task'\n",
    "tests": (
        "import unittest\nfrom app import title\n\n"
        "class TitleTest(unittest.TestCase):\n"
        "    def test_title(self):\n"
        "        self.assertEqual(title(), 'Task')\n"
    ),
    "demo": "from app import title\nassert title() == 'Task'\nprint('ok')\n",
}


class CountingProvider:
    def __init__(self, _key, model):
        self.model = model
        self.calls = 0
        self.calls_by_node = {}
        self.document_summaries = []

    def complete(self, messages, _tools, **_kwargs):
        self.calls += 1
        task = json.loads(messages[1]["content"])
        node = task["task_id"]
        self.calls_by_node[node] = self.calls_by_node.get(node, 0) + 1
        if any(item.get("format") == "artifact/stream" for item in task["deliverables"]):
            summary = task["engineering_context"]["verification_manifest"]
            self.document_summaries.append(summary)
            document = (
                "# 验收报告\n\n"
                "Manifest: `{{manifest_hash}}`\n\n"
                "宿主验证：{{tests.passed}} 项通过，{{tests.not_run}} 项未执行。\n"
                "浏览器：{{browser.status}}（{{browser.passed}} 项）。\n"
            )
            calls = (
                ToolCall("begin-stream", "begin_stream", {
                    "deliverable_id": "report", "reset": False,
                }),
                ToolCall("append-1", "append_stream", {
                    "deliverable_id": "report", "chunk": document[:24],
                }),
                ToolCall("append-2", "append_stream", {
                    "deliverable_id": "report", "chunk": document[24:],
                }),
                ToolCall("finish-stream", "finish_stream", {
                    "deliverable_id": "report", "expected_sha256": None,
                }),
                ToolCall("submit", "submit", {}),
            )
        else:
            calls = tuple(
                ToolCall(
                    f"write-{item['id']}", "write_candidate",
                    {"deliverable_id": item["id"], "expected_sha256": None,
                     "content": SOURCES[item["id"]]},
                )
                for item in task["deliverables"]
            ) + (ToolCall("submit", "submit", {}),)
        return ModelReply("", calls, 100, 60, 160, "tool_calls")


def test_second_run_reuses_verified_node_without_model_call(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    provider = CountingProvider(None, "counting-model")

    def multi_file(record):
        task, = record["tasks"]
        task["category"] = "implementation"
        task["deliverables"] = [
            {"id": "app", "text": "实现 title", "target_path": "app.py"},
            {"id": "tests", "text": "验证 title", "target_path": "test_app.py"},
            {"id": "demo", "text": "独立入口自检", "target_path": "demo.py"},
        ]
        record["tasks"].append({
            **task,
            "task_id": "T2",
            "name": "生成完整验收文档",
            "description": "读取宿主验证摘要，生成流式长文档和验收报告",
            "category": "documentation",
            "dependencies": ["T1"],
            "inputs": [{"kind": "task", "task_id": "T1", "deliverable_id": "app"}],
            "deliverables": [{
                "id": "report",
                "text": "长文档：生成完整验收报告，准确引用宿主验证摘要",
                "target_path": "docs/acceptance-report.md",
            }],
            "acceptance_criteria": ["报告中的通过数必须与宿主验证摘要一致"],
            "assumptions": [],
        })
        return record

    with TestClient(app(execution_provider_factory=lambda _key, _model: provider)) as client:
        base, plan = frozen(client, transform=multi_file)
        gate = client.get(
            base + "/spec-revisions/" + plan["spec_revision_id"] + "/verifiability",
        )
        assert gate.status_code == 200, gate.text
        contracts = client.get(
            base + "/planning-plans/" + plan["id"] + "/task-contracts",
        )
        assert contracts.status_code == 200, contracts.text
        assert contracts.json()["contracts"][0]["task_id"] == "T1"
        invalid_profile = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "python", "required_names": []},
            "verification_profile": {"steps": [{"action": "run_shell"}]},
        })
        assert invalid_profile.status_code == 422
        assert invalid_profile.json()["error"]["code"] == "VERIFICATION_PROFILE_INVALID"
        incompatible_template = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "python", "required_names": []},
            "template_packs": [{
                "template_id": "verification/static-web-baseline",
                "version": "1.0.0",
            }],
        })
        assert incompatible_template.status_code == 422
        assert incompatible_template.json()["error"]["code"] == "TEMPLATE_INCOMPATIBLE"
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "python", "required_names": []},
            "template_packs": [{
                "template_id": "docs/acceptance-report",
                "version": "1.0.0",
            }],
        })
        assert binding.status_code == 200, binding.text
        binding_payload = binding.json()
        template_ref, = binding_payload["configuration"]["template_refs"]
        assert template_ref["template_id"] == "docs/acceptance-report"
        assert template_ref["version"] == "1.0.0"
        assert template_ref["manifest_hash"].startswith("sha256:")
        assert binding_payload["ir"]["template"]["packs"] == [template_ref]
        for node in binding_payload["ir"]["nodes"]:
            contract = node["task_context"]["contract"]
            assert contract["template_packs"] == [template_ref]
        binding_id = binding.json()["id"]

        paths, states = [], []
        for _ in range(2):
            started = client.post(
                base + "/execution-runs", json={"binding_id": binding_id}, headers=key(),
            )
            assert started.status_code == 202, started.text
            path = base + "/execution-runs/" + started.json()["id"]
            state = wait_run(client, path)
            paths.append(path)
            states.append(state)

        assert [state["status"] for state in states] == ["SUCCEEDED", "SUCCEEDED"], [
            {"status": state["status"], "error": state["error_code"], "nodes": state["nodes"]}
            for state in states
        ]
        assert provider.calls == 3
        assert provider.calls_by_node == {"T1": 1, "T2": 2}
        assert len(provider.document_summaries) == 2
        assert {summary["totals"]["passed"] for summary in provider.document_summaries} == {3}
        assert states[0]["nodes"][0]["outcome"] == "success"
        assert states[1]["nodes"][0]["outcome"] == "reused"
        assert states[1]["nodes"][1]["outcome"] == "success"
        first = client.get(paths[0] + "/events?follow=false").text
        second = client.get(paths[1] + "/events?follow=false").text
        assert '"type":"task.reused"' not in first
        assert '"type":"task.reused"' in second
        assert '"type":"verification.manifest.created"' in first
        assert '"type":"verification.manifest.created"' in second
        assert '"type":"verification.cache.miss"' in first
        assert '"type":"verification.cache.hit"' in first
        assert '"type":"verification.cache.hit"' in second
        delivery = client.get(paths[1] + "/delivery").json()
        assert delivery["assembly"]["status"] == "PASSED"
        assert {file["target_path"] for file in delivery["assembly"]["files"]} == {
            "app.py", "demo.py", "docs/acceptance-report.md", "test_app.py",
        }
        report_artifact = next(
            item for item in states[1]["artifacts"] if item["deliverable_id"] == "report"
        )
        report_response = client.get(
            paths[1] + "/artifacts/" + report_artifact["id"] + "?download=true",
        )
        assert report_response.status_code == 200
        assert "{{manifest_hash}}" in report_response.content.decode("utf-8")
        artifact = next(
            item for item in states[1]["artifacts"] if item["deliverable_id"] == "app"
        )
        assert artifact["sha256"]
        assert delivery["assembly"]["archive"]
        release = client.post(
            base + "/execution-releases",
            json={"name": "reuse-demo", "source_run_ids": [states[1]["id"]]},
            headers=key(),
        )
        assert release.status_code == 201, release.text
        manifest = release.json()["manifest"]
        assert manifest["status"] == "DELIVERED"
        assert manifest["template_refs"] == [template_ref]
        assert all(
            item["asset_origin"] == "MODEL_ARTIFACT"
            and item["template_refs"] == [template_ref]
            for item in manifest["artifacts"]
        )
        rendered = manifest["rendered_artifacts"][0]
        assert rendered["path"] == "docs/acceptance-report.md"
        assert rendered["source_kind"] == "WORKFLOW_RENDERED"
        assert rendered["manifest_hash"] == manifest["manifest_hash"]
        assert {row["path"] for row in manifest["artifacts"]} == {
            "app.py", "demo.py", "docs/acceptance-report.md", "test_app.py",
        }
        downloaded = client.get(
            base + "/execution-releases/" + release.json()["id"] + "/archive",
        )
        assert downloaded.status_code == 200
        with ZipFile(BytesIO(downloaded.content)) as archive:
            assert {
                "app.py", "demo.py", "test_app.py", "docs/acceptance-report.md",
                "RELEASE_MANIFEST.json", "ACCEPTANCE_REPORT.md",
            } <= set(archive.namelist())
            acceptance = archive.read("ACCEPTANCE_REPORT.md").decode("utf-8")
            assert "Tests passed: 3" in acceptance
            rendered_report = archive.read("docs/acceptance-report.md").decode("utf-8")
            assert manifest["manifest_hash"] in rendered_report
            assert "宿主验证：3 项通过，0 项未执行" in rendered_report
            assert "{{" not in rendered_report
        quality = client.get(base + "/execution-quality").json()
        assert quality["reuse"]["reused_nodes"] >= 1
        assert quality["delivery"]["delivered"] == 1
        assert quality["verification"]["first_pass_rate"] == 1
        assert quality["verification"]["cache"]["hits"] >= 3
        assert quality["verification"]["cache"]["misses"] >= 1
        assert quality["templates"]["bindings"] == 1
        assert quality["templates"]["references"][0]["template_id"] == "docs/acceptance-report"
        assert quality["tags"]["verified"] and quality["tags"]["delivered"]


@pytest.mark.skipif(not SNAKE_CORE.is_file(), reason="snake case fixture is unavailable")
def test_canonical_vectors_are_host_enforced_for_javascript(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    core_source = SNAKE_CORE.read_text(encoding="utf-8")
    test_source = (
        "const test = require('node:test');\n"
        "const assert = require('node:assert/strict');\n"
        "const core = require('../game-core.js');\n"
        "test('host smoke', () => assert.equal(core.BOARD_SIZE, 12));\n"
    )

    class JavaScriptProvider:
        model = "javascript-model"

        def __init__(self, _key, _model):
            pass

        def complete(self, messages, _tools, **_kwargs):
            task = json.loads(messages[1]["content"])
            assert task["engineering_context"]["contract"]["canonical_vectors"][0]["profile_id"] == "snake-core-v1"
            return ModelReply("", (
                ToolCall("write-core", "write_candidate", {
                    "deliverable_id": "core", "expected_sha256": None, "content": core_source,
                }),
                ToolCall("write-test", "write_candidate", {
                    "deliverable_id": "tests", "expected_sha256": None, "content": test_source,
                }),
                ToolCall("submit", "submit", {}),
            ), 100, 60, 160, "tool_calls")

    def javascript_plan(record):
        task, = record["tasks"]
        task["category"] = "implementation"
        task["deliverables"] = [
            {"id": "core", "text": "实现贪吃蛇核心", "target_path": "game-core.js"},
            {"id": "tests", "text": "验证核心行为", "target_path": "tests/game-core.test.js"},
        ]
        return record

    with TestClient(app(execution_provider_factory=JavaScriptProvider)) as client:
        base, plan = frozen(client, transform=javascript_plan)
        wrong_target = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "javascript", "required_names": []},
            "canonical_vectors": [{
                "profile_id": "snake-core-v1", "target_path": "missing.js",
            }],
        })
        assert wrong_target.status_code == 422
        assert wrong_target.json()["error"]["code"] == "CANONICAL_VECTOR_TARGET_MISSING"
        wrong_browser = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "javascript", "required_names": []},
            "browser_profiles": [{
                "profile_id": "snake-web-v1", "entry_path": "index.html",
            }],
        })
        assert wrong_browser.status_code == 422
        assert wrong_browser.json()["error"]["code"] == "BROWSER_PROFILE_TARGET_MISSING"
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "javascript", "required_names": []},
            "canonical_vectors": [{
                "profile_id": "snake-core-v1", "target_path": "game-core.js",
            }],
        })
        assert binding.status_code == 200, binding.text
        payload = binding.json()
        assert payload["configuration"]["canonical_vector_metadata"][0]["case_count"] == 7
        started = client.post(
            base + "/execution-runs", json={"binding_id": payload["id"]}, headers=key(),
        )
        assert started.status_code == 202, started.text
        path = base + "/execution-runs/" + started.json()["id"]
        state = wait_run(client, path)
        assert state["status"] == "SUCCEEDED", state
        delivery = client.get(path + "/delivery").json()
        assert delivery["assembly"]["status"] == "PASSED"
        checks = {row["case_id"]: row["status"] for row in delivery["verification"]}
        assert checks["node-syntax"] == "PASS"
        assert checks["node-test"] == "PASS"
        assert checks["canonical:snake-core-v1"] == "PASS"


def test_node_deadline_retry_resumes_persisted_candidate(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    resume_payloads = []

    class DeadlineProvider:
        model = "deadline-model"

        def __init__(self, _key, _model):
            self.calls = 0

        def complete(self, messages, _tools, **_kwargs):
            self.calls += 1
            task = json.loads(messages[1]["content"])
            if task.get("resume_checkpoint"):
                resume_payloads.append(task["resume_checkpoint"])
                return ModelReply("", (ToolCall("resume-submit", "submit", {}),), 30, 10, 40, "tool_calls")
            if self.calls == 1:
                return ModelReply("", (
                    ToolCall("write-before-deadline", "write_candidate", {
                        "deliverable_id": "app", "expected_sha256": None,
                        "content": SOURCES["app"],
                    }),
                ), 30, 10, 40, "tool_calls")
            raise ExecutionFailure("NODE_DEADLINE_EXCEEDED")

    provider = DeadlineProvider(None, "deadline-model")

    def single_file(record):
        task, = record["tasks"]
        task["category"] = "implementation"
        task["deliverables"] = [{
            "id": "app", "text": "实现 title", "target_path": "app.py",
        }]
        return record

    with TestClient(app(execution_provider_factory=lambda _key, _model: provider)) as client:
        base, plan = frozen(client, transform=single_file)
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "python", "required_names": []},
        })
        assert binding.status_code == 200, binding.text
        started = client.post(
            base + "/execution-runs", json={"binding_id": binding.json()["id"]}, headers=key(),
        )
        assert started.status_code == 202, started.text
        path = base + "/execution-runs/" + started.json()["id"]
        failed = wait_run(client, path)
        assert failed["status"] == "FAILED"
        assert failed["error_code"] == "NODE_DEADLINE_EXCEEDED"
        retry = command(client, path, failed, "retry")
        assert retry.status_code == 200, retry.text
        resumed = wait_run(client, path)
        assert resumed["status"] == "SUCCEEDED", resumed
        assert provider.calls == 3
        assert resume_payloads and resume_payloads[0]["candidates"][0]["deliverable_id"] == "app"
        event_text = client.get(path + "/events?follow=false").text
        assert '"type":"node.checkpoint.restored"' in event_text
        assert any(item["deliverable_id"] == "app" for item in resumed["artifacts"])
