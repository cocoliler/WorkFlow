"""锻炼真实执行模式的应用入口，模型传输可以离线替换。"""
from contextlib import asynccontextmanager
import hashlib
import json
from threading import Event
from time import monotonic, sleep

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from test_delivery_targets import key
from test_native_execution import freeze, wait_run
from test_planning_service import await_status, run_job
from test_workflow_review import CASES, fixture_file, handed


def test_real_execution_is_explicit_and_cancellation_stops_before_write(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-check-setting")
    replies = {}
    provider_started = Event()
    hold = Event()

    class RealPlanningFixture(FixtureProvider):
        mode = PlanningMode.REAL
        fixture_id = None

    @asynccontextmanager
    async def planning_provider(settings, mode, fixture_id):
        yield RealPlanningFixture(fixture_id="s42", fixtures=replies)

    class TestModel:
        def __init__(self, api_key, model):
            self.model = model

        def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
            from backend.execution.model import ModelReply, ToolCall
            from backend.execution.runtime import ExecutionFailure

            if hold.is_set():
                provider_started.set()
                end = min(deadline, monotonic() + 7)
                while not cancelled() and monotonic() < end:
                    sleep(0.01)
                assert cancelled(), "cancellation did not reach the provider"
                raise ExecutionFailure("EXECUTION_CANCELED")
            calls = (
                ToolCall("write", "write_candidate", {"deliverable_id": "patch", "expected_sha256": None,
                                                      "content": "def answer():\n    return 42\n"}),
                ToolCall("submit", "submit", {}),
            )
            return ModelReply(text="", calls=calls, input_tokens=42, output_tokens=32, total_tokens=74,
                              finish_reason="tool_calls", cache_hit_tokens=18, cache_miss_tokens=24)

    db = tmp_path / "real.sqlite3"
    with TestClient(create_app(db, planning_provider_factory=planning_provider,
                               execution_provider_factory=TestModel)) as client:
        base, _, spec = handed(client, monkeypatch, CASES[1])
        proposal = fixture_file(tmp_path, "s42", spec).read_text(encoding="utf-8")
        replies["s42"] = ProviderResponse(content=proposal, finish_reason="stop")
        plan = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
        assert client.get(base + "/execution-runs").json()["real_enabled"] is True
        body = {"plan_revision_id": plan["id"], "mode": "DEEPSEEK",
                "check": {"kind": "python", "required_names": ["answer"]}}
        binding = client.post(base + "/execution-bindings", json=body)
        assert binding.status_code == 200, binding.text
        assert binding.json()["ir"]["resource_bindings"][0]["model_ref"] == "deepseek-flash"
        assert binding.json()["configuration"]["check"] == body["check"]
        [output] = binding.json()["ir"]["nodes"][0]["output_ports"]
        assert output["description"] == "s42 功能补丁"
        assert client.post(base + "/execution-bindings", json={**body, "check": {"kind": "python", "required_names": ["bad-name"]}}).status_code == 422
        start = {"binding_id": binding.json()["id"]}
        run = client.post(base + "/execution-runs", json=start, headers=key()).json()
        state = wait_run(client, base + "/execution-runs/" + run["id"])
        assert state["status"] == "SUCCEEDED", state
        [artifact] = state["artifacts"]
        path = tmp_path / "real.sqlite3.execution" / run["id"] / artifact["path"]
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == artifact["sha256"]
        assert data.decode("utf-8").startswith("def answer")
        report = client.get(base + "/runs/" + run["id"] + "/report").json()
        assert report["metrics"]["token_total"] == 74
        assert report["metrics"]["token_cache_hit"] == 18 and report["metrics"]["token_cache_miss"] == 24
        assert report["metrics"]["cache_usage_events"] == 1
        [task] = report["tasks"]
        assert task["execution_efficiency"]["prompt_bytes"] > 0
        assert any(json.loads(line[6:])["type"] == "model.completed" for line in client.get(
            base + "/execution-runs/" + run["id"] + "/events?follow=false").text.splitlines() if line.startswith("data: "))

        # 第二次相同运行默认会命中跨 Run 产物缓存；本段要验证“模型调用期间取消”，
        # 因此在这里显式关闭缓存，让运行真正进入模型传输。
        monkeypatch.setenv("FLOWSTUDIO_DISABLE_ARTIFACT_CACHE", "1")
        hold.set()
        queued = client.post(base + "/execution-runs", json=start, headers=key()).json()
        run_path = base + "/execution-runs/" + queued["id"]
        assert provider_started.wait(5)
        requested = client.post(run_path + "/cancel", json={})
        assert requested.status_code == 200, requested.text
        assert requested.json()["cancel_requested"] is True
        canceled = wait_run(client, run_path)
        assert canceled["status"] == "INTERRUPTED" and canceled["error_code"] == "EXECUTION_CANCELED", canceled
        assert canceled["artifacts"] == []
        assert client.post(run_path + "/cancel", json={}).json() == canceled

    monkeypatch.delenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK")
    with TestClient(create_app(db, planning_provider_factory=planning_provider,
                               execution_provider_factory=TestModel)) as client:
        assert client.get(base + "/execution-runs").json()["real_enabled"] is False
        disabled = client.post(base + "/execution-runs", json=start, headers=key())
        assert disabled.status_code == 409
        assert disabled.json()["error"]["code"] == "EXECUTION_DEEPSEEK_DISABLED"
