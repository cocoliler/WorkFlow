"""End-to-end reuse proof across two executions of the same verified plan."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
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
SNAKE_CORE_PROFILE = (
    ROOT / "backend" / "execution" / "profiles" / "packs"
    / "cases" / "snake-core-v1" / "profile.json"
)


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


def test_v2_templates_inject_host_baseline_profile_and_render_release(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<link rel='stylesheet' href='styles/template-base.css'></head>"
        "<body><main><h1>Demo</h1><button id='go'>Start</button></main>"
        "<script src='src/app.js'></script></body></html>"
    )
    script = "document.querySelector('#go').addEventListener('click',()=>document.body.dataset.ready='1');\n"
    script_test = (
        "const test=require('node:test');const assert=require('node:assert/strict');"
        "const fs=require('node:fs');"
        "test('assembled page exists',()=>assert.equal(fs.existsSync('index.html'),true));\n"
    )
    report = "# 模型报告\n\nManifest: `{{manifest_hash}}`\n"

    class StaticWebProvider:
        model = "static-web-template-model"

        def __init__(self, _key, _model):
            self.inputs = []
            self.calls = 0
            self.calls_by_node = {}

        def complete(self, messages, _tools, **_kwargs):
            task = json.loads(messages[1]["content"])
            self.calls += 1
            self.calls_by_node[task["task_id"]] = (
                self.calls_by_node.get(task["task_id"], 0) + 1
            )
            self.inputs.append(task["workspace"]["inputs"])
            if task["task_id"] == "T1":
                calls = (
                    ToolCall("page", "write_candidate", {
                        "deliverable_id": "page", "expected_sha256": None,
                        "content": page,
                    }),
                    ToolCall("app", "write_candidate", {
                        "deliverable_id": "app", "expected_sha256": None,
                        "content": script,
                    }),
                    ToolCall("test", "write_candidate", {
                        "deliverable_id": "tests", "expected_sha256": None,
                        "content": script_test,
                    }),
                    ToolCall("submit", "submit", {}),
                )
            else:
                calls = (
                    ToolCall("begin", "begin_stream", {
                        "deliverable_id": "report", "reset": False,
                    }),
                    ToolCall("append", "append_stream", {
                        "deliverable_id": "report", "chunk": report,
                    }),
                    ToolCall("finish", "finish_stream", {
                        "deliverable_id": "report", "expected_sha256": None,
                    }),
                    ToolCall("submit", "submit", {}),
                )
            return ModelReply("", calls, 100, 60, 160, "tool_calls")

    def template_plan(record):
        task, = record["tasks"]
        task.update(
            category="implementation",
            deliverables=[
                {"id": "page", "text": "实现页面", "target_path": "index.html"},
                {"id": "app", "text": "实现页面逻辑", "target_path": "src/app.js"},
                {"id": "tests", "text": "验证组装页面", "target_path": "tests/app.test.js"},
            ],
            acceptance_criteria=["页面可通过本地静态 Web 基线"],
        )
        record["tasks"].append({
            **task,
            "task_id": "T2",
            "name": "生成项目报告",
            "category": "documentation",
            "dependencies": ["T1"],
            "inputs": [{
                "kind": "task", "task_id": "T1", "deliverable_id": "page",
            }],
            "deliverables": [{
                "id": "report", "text": "生成报告",
                "target_path": "docs/report.md",
            }],
            "acceptance_criteria": ["报告可由宿主绑定 Manifest"],
        })
        return record

    provider = StaticWebProvider(None, "static-web-template-model")
    with TestClient(app(execution_provider_factory=lambda _key, _model: provider)) as client:
        base, plan = frozen(client, transform=template_plan)
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"],
            "mode": "DEEPSEEK",
            "check": {"kind": "javascript", "required_names": []},
            "template_packs": [
                {
                    "template_id": "static-web/single-page",
                    "version": "2.0.0",
                    "variables": {"product_name": "Demo Site"},
                },
                {
                    "template_id": "docs/acceptance-report",
                    "version": "2.0.0",
                    "variables": {"product_name": "Demo Site"},
                },
                {
                    "template_id": "node-test/base",
                    "version": "2.0.0",
                    "variables": {},
                },
            ],
        })
        assert binding.status_code == 200, binding.text
        payload = binding.json()
        configuration = payload["configuration"]
        assert configuration["token_budget_mode"] == "soft"
        assert configuration["template_binding_version"] == 2
        assert len(configuration["template_bindings"]) == 3
        profiles = configuration["template_verification_profiles"]
        profile = next(
            row for row in profiles
            if row["profile_id"] == "verification/browser-baseline"
        )
        assert profile["profile_id"] == "verification/browser-baseline"
        assert profile["entry_path"] == "index.html"
        projection = payload["ir"]["template_projection"]
        assert projection["host_files"][0]["path"] == "styles/template-base.css"
        task_projection = projection["tasks"]["T1"]
        assert task_projection["baseline_files"][0]["target_path"] == "src/app.js"
        assert {row["target_path"] for row in task_projection["model_artifacts"]} == {
            "index.html", "src/app.js",
        }

        states, paths = [], []
        for _ in range(2):
            started = client.post(
                base + "/execution-runs",
                json={"binding_id": payload["id"]},
                headers=key(),
            )
            assert started.status_code == 202, started.text
            run_path = base + "/execution-runs/" + started.json()["id"]
            deadline = monotonic() + 60
            while monotonic() < deadline:
                current = client.get(run_path).json()
                if current["status"] not in {"QUEUED", "RUNNING"}:
                    break
                sleep(0.05)
            else:
                raise AssertionError("template v2 run did not finish")
            paths.append(run_path)
            states.append(current)
        state, path = states[1], paths[1]
        assert state["status"] == "SUCCEEDED", state
        assert states[1]["nodes"][0]["outcome"] == "reused"
        assert states[1]["nodes"][1]["outcome"] == "success"
        assert provider.calls == 3
        assert provider.calls_by_node == {"T1": 1, "T2": 2}
        assert any(
            item["deliverable_id"] == "template-app"
            and item["sha256"] == task_projection["baseline_files"][0]["sha256"]
            for item in provider.inputs[0]
        )
        delivery = client.get(path + "/delivery").json()
        assert delivery["assembly"]["status"] == "PASSED"
        files = {item["target_path"]: item for item in delivery["assembly"]["files"]}
        assert files["styles/template-base.css"]["asset_origin"] == "HOST_TEMPLATE"
        assert files["index.html"]["asset_origin"] == "MODEL_ARTIFACT"
        assert files["src/app.js"]["asset_origin"] == "MODEL_ARTIFACT"
        assert any(
            item["case_id"] == "browser:verification/browser-baseline@1.0.0"
            and item["status"] == "PASS"
            for item in delivery["verification"]
        )
        assert any(
            item["case_id"] == "command:verification/node-test@1.0.0"
            and item["status"] == "PASS"
            for item in delivery["verification"]
        )

        release = client.post(
            base + "/execution-releases",
            json={"name": "template-v2", "source_run_ids": [state["id"]]},
            headers=key(),
        )
        assert release.status_code == 201, release.text
        manifest = release.json()["manifest"]
        assert {row["template_id"] for row in manifest["template_refs"]} == {
            "static-web/single-page", "docs/acceptance-report", "node-test/base",
        }
        artifacts = {item["path"]: item for item in manifest["artifacts"]}
        assert artifacts["styles/template-base.css"]["asset_origin"] == "HOST_TEMPLATE"
        assert artifacts["ACCEPTANCE_REPORT.md"]["asset_origin"] == "HOST_GENERATED"
        rendered, = manifest["rendered_documents"]
        assert rendered["path"] == "ACCEPTANCE_REPORT.md"
        assert rendered["rendered_sha256"] != rendered["source_sha256"]
        assert manifest["rendered_artifacts"][0]["path"] == "docs/report.md"

        archive_response = client.get(
            base + "/execution-releases/" + release.json()["id"] + "/archive",
        )
        assert archive_response.status_code == 200
        with ZipFile(BytesIO(archive_response.content)) as archive:
            acceptance = archive.read("ACCEPTANCE_REPORT.md").decode("utf-8")
            assert acceptance.startswith("# Demo Site · 验收报告")
            assert manifest["manifest_hash"] in acceptance
            assert "{{" not in acceptance
            report_file = archive.read("docs/report.md").decode("utf-8")
            assert manifest["manifest_hash"] in report_file
            checksums = archive.read("SHA256SUMS").decode("utf-8")
            manifest_line = next(
                line for line in checksums.splitlines()
                if line.endswith("  ACCEPTANCE_REPORT.md")
            )
            assert manifest_line.split()[0] == hashlib.sha256(
                archive.read("ACCEPTANCE_REPORT.md"),
            ).hexdigest()
        quality = client.get(base + "/execution-quality").json()
        assert quality["templates"]["bindings"] == 1
        assert quality["templates"]["host_files"] >= 1
        assert quality["templates"]["baseline_files"] == 1
        assert quality["templates"]["model_artifacts"] >= 3
        assert quality["templates"]["rendered_documents"] == 1


def test_static_web_delivery_policy_auto_releases_and_previews(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<link rel='stylesheet' href='styles/template-base.css'></head>"
        "<body><main><h1>Auto Delivery</h1><button id='go'>Start</button></main>"
        "<script src='src/app.js'></script></body></html>"
    )
    duplicate_page = page.replace(
        "</main>", "<span id='go'>duplicate</span></main>",
    )
    script = "document.querySelector('#go').addEventListener('click',()=>document.body.dataset.ready='1');\n"
    script_test = (
        "const test=require('node:test');const assert=require('node:assert/strict');"
        "const fs=require('node:fs');"
        "test('assembled page exists',()=>assert.equal(fs.existsSync('index.html'),true));\n"
    )

    class Provider:
        model = "auto-delivery-static-web"

        def __init__(self, _key, _model):
            self.calls = 0

        def complete(self, messages, _tools, **_kwargs):
            task = json.loads(messages[1]["content"])
            assert task["task_id"] == "T1"
            self.calls += 1
            if self.calls == 1:
                calls = (
                    ToolCall("call-1-page", "write_candidate", {
                        "deliverable_id": "page", "expected_sha256": None,
                        "content": duplicate_page,
                    }),
                    ToolCall("call-1-app", "write_candidate", {
                        "deliverable_id": "app", "expected_sha256": None,
                        "content": script,
                    }),
                    ToolCall("call-1-test", "write_candidate", {
                        "deliverable_id": "tests", "expected_sha256": None,
                        "content": script_test,
                    }),
                    ToolCall("call-1-submit", "submit", {}),
                )
            else:
                page_candidate = next(
                    row for row in (
                        task.get("resume_checkpoint") or {}
                    ).get("candidates", ())
                    if row["deliverable_id"] == "page"
                )
                calls = (
                    ToolCall("call-2-page", "write_candidate", {
                        "deliverable_id": "page",
                        "expected_sha256": page_candidate["sha256"],
                        "content": page,
                    }),
                    ToolCall("call-2-submit", "submit", {}),
                )
            return ModelReply("", calls, 100, 60, 160, "tool_calls")

    def static_plan(record):
        task, = record["tasks"]
        task.update(
            category="implementation",
            deliverables=[
                {"id": "page", "text": "实现页面", "target_path": "index.html"},
                {"id": "app", "text": "实现页面逻辑", "target_path": "src/app.js"},
                {"id": "tests", "text": "验证页面", "target_path": "tests/app.test.js"},
            ],
            acceptance_criteria=["页面可通过静态 Web 交付策略"],
        )
        return record

    provider = Provider(None, "auto-delivery-static-web")
    with TestClient(
        app(execution_provider_factory=lambda _key, _model: provider),
    ) as client:
        base, plan = frozen(client, transform=static_plan)
        incomplete = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"],
            "mode": "DEEPSEEK",
            "check": {"kind": "javascript", "required_names": []},
            "delivery_profile": "static-web/v1",
        })
        assert incomplete.status_code == 422
        assert (
            incomplete.json()["error"]["code"]
            == "DELIVERY_VERIFICATION_REQUIRED"
        )
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"],
            "mode": "DEEPSEEK",
            "check": {"kind": "javascript", "required_names": []},
            "template_packs": [{
                "template_id": "static-web/single-page",
                "version": "2.1.0",
                "variables": {"product_name": "Auto Delivery"},
            }],
        })
        assert binding.status_code == 200, binding.text
        payload = binding.json()
        assert payload["configuration"]["delivery_profile"]["profile_id"] == "static-web/v1"
        assert payload["configuration"]["delivery_profile"]["auto_release"] is True
        assert payload["ir"]["delivery_profile"]["entry_path"] == "index.html"

        queued = client.post(
            base + "/execution-runs",
            json={"binding_id": payload["id"]},
            headers=key(),
        )
        assert queued.status_code == 202, queued.text
        run_path = base + "/execution-runs/" + queued.json()["id"]
        deadline = monotonic() + 60
        while monotonic() < deadline:
            state = client.get(run_path).json()
            if state["status"] not in {"QUEUED", "RUNNING"}:
                break
            sleep(0.05)
        else:
            raise AssertionError("static web delivery run did not finish")
        assert state["status"] == "SUCCEEDED", state
        assert state["delivery"]["status"] == "DELIVERED"
        assert provider.calls == 2
        assert state["delivery"]["rework_attempts"] == 2
        release = state["delivery"]["release"]
        assert release["status"] == "DELIVERED"

        releases = client.get(base + "/execution-releases")
        assert releases.status_code == 200
        assert any(
            item["id"] == release["id"]
            for item in releases.json()["items"]
        )

        delivery = client.get(run_path + "/delivery").json()
        assert delivery["delivery_status"] == "DELIVERED"
        assert delivery["release"]["id"] == release["id"]
        first_rework = delivery["rework"][0]
        assert first_rework["nodes"] == ["T1"]
        assert any(
            failure.get("evidence", {}).get("failure", {}).get("code")
            == "duplicate-id"
            for failure in first_rework["failures"]["failures"]
        )
        assert any(
            stage["stage"] == "DELIVERED" and stage["passed"]
            for stage in delivery["delivery_stages"]
        )

        detail = client.get(
            base + "/execution-releases/" + release["id"],
        )
        assert detail.status_code == 200, detail.text
        manifest = detail.json()["manifest"]
        assert manifest["delivery"]["profile_id"] == "static-web/v1"
        report, = manifest["generated_files"]
        assert report["path"] == "acceptance-report.json"

        archive_response = client.get(
            base + "/execution-releases/" + release["id"] + "/archive",
        )
        assert archive_response.status_code == 200
        with ZipFile(BytesIO(archive_response.content)) as archive:
            acceptance = json.loads(
                archive.read("acceptance-report.json").decode("utf-8"),
            )
            assert acceptance["status"] == "verified"
            assert acceptance["entrypoint"] == "index.html"
            assert acceptance["manifest_hash"] == manifest["manifest_hash"]
            assert "index.html" in archive.namelist()
            assert "src/app.js" in archive.namelist()

        preview = client.post(run_path + "/preview", json={})
        assert preview.status_code == 200, preview.text
        preview_url = preview.json()["url"]
        opener = build_opener(ProxyHandler({}))
        with opener.open(preview_url, timeout=5) as response:
            assert response.status == 200
            assert b"Auto Delivery" in response.read()
        stopped = client.delete(run_path + "/preview")
        assert stopped.status_code == 200
        with pytest.raises(URLError):
            opener.open(preview_url, timeout=2)


@pytest.mark.skipif(
    not SNAKE_CORE.is_file() or not SNAKE_CORE_PROFILE.is_file(),
    reason="snake case fixture or profile pack is unavailable",
)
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
