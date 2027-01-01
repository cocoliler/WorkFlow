"""跨 Run 产物缓存与运行用量/成本面板的端到端验证（真实执行服务 + 离线模型替身）。"""

from contextlib import asynccontextmanager
import json

from fastapi.testclient import TestClient

from backend.execution import artifact_cache
from backend.execution.model import ModelReply, ToolCall
from backend.main import create_app
from backend.planning.pm.providers.fixture import TestFixtureProvider as FixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from test_delivery_targets import key
from test_native_execution import freeze, wait_run
from test_planning_service import await_status, run_job
from test_workflow_review import CASES, fixture_file, handed


def test_second_identical_run_reuses_cached_artifact_and_reports_usage_cost(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "simulation")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-cache-test-key")
    monkeypatch.delenv("FLOWSTUDIO_DISABLE_ARTIFACT_CACHE", raising=False)
    replies = {}
    calls = {"count": 0}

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
            calls["count"] += 1
            return ModelReply(
                text="",
                calls=(ToolCall("write", "write_candidate", {
                    "deliverable_id": "patch", "expected_sha256": None,
                    "content": "def answer():\n    return 42\n"}),
                    ToolCall("submit", "submit", {})),
                input_tokens=42, output_tokens=32, total_tokens=74,
                finish_reason="tool_calls", cache_hit_tokens=18, cache_miss_tokens=24)

    db = tmp_path / "cache.sqlite3"
    with TestClient(create_app(db, planning_provider_factory=planning_provider,
                               execution_provider_factory=TestModel)) as client:
        base, _, spec = handed(client, monkeypatch, CASES[1])
        proposal = fixture_file(tmp_path, "s42", spec).read_text(encoding="utf-8")
        replies["s42"] = ProviderResponse(content=proposal, finish_reason="stop")
        plan = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
        binding = client.post(base + "/execution-bindings", json={
            "plan_revision_id": plan["id"], "mode": "DEEPSEEK",
            "check": {"kind": "python", "required_names": ["answer"]}})
        assert binding.status_code == 200, binding.text
        binding_id = binding.json()["id"]
        start = {"binding_id": binding_id}

        first = client.post(base + "/execution-runs", json=start, headers=key()).json()
        first_state = wait_run(client, base + "/execution-runs/" + first["id"])
        assert first_state["status"] == "SUCCEEDED", first_state
        assert calls["count"] == 1
        [artifact] = first_state["artifacts"]
        assert artifact["deliverable_id"] == "patch"
        # 运行快照带用量与估算成本面板
        usage = first_state["usage"]
        assert usage["model_calls"] == 1 and usage["input_tokens"] == 42 and usage["output_tokens"] == 32
        assert usage["total_tokens"] == 74 and usage["estimated_cost_usd"] > 0
        assert usage["models"] and any("deepseek" in name for name in usage["models"])

        # 第二次相同任务（同项目/冻结版本/输入/模型）：命中跨 Run 产物缓存，不再调用模型
        second = client.post(base + "/execution-runs", json=start, headers=key()).json()
        second_state = wait_run(client, base + "/execution-runs/" + second["id"])
        assert second_state["status"] == "SUCCEEDED", second_state
        assert calls["count"] == 1, "identical run must reuse cached artifact instead of calling the model again"
        [reused] = second_state["artifacts"]
        assert reused["sha256"] == artifact["sha256"] and reused["size_bytes"] == artifact["size_bytes"]
        assert second_state["usage"]["model_calls"] == 0

        events = []
        stream = client.get(base + "/execution-runs/" + second["id"] + "/events?follow=false")
        for line in stream.text.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
        kinds = [item["type"] for item in events]
        assert "artifact.cache.hit" in kinds
        hit = next(item for item in events if item["type"] == "artifact.cache.hit")
        assert hit["payload"]["deliverables"] == ["patch"] and len(hit["payload"]["fingerprint"]) == 16

        # 关闭缓存后（或输入变化时）会重新调用模型：这里通过环境变量禁用缓存再跑第三轮验证开关生效
        monkeypatch.setenv("FLOWSTUDIO_DISABLE_ARTIFACT_CACHE", "1")
        third = client.post(base + "/execution-runs", json=start, headers=key()).json()
        third_state = wait_run(client, base + "/execution-runs/" + third["id"])
        assert third_state["status"] == "SUCCEEDED", third_state
        assert calls["count"] == 2, "disabled cache must fall back to the model"

        # 缓存根目录存在内容寻址条目
        cache_root = db.with_name(db.name + ".execution") / "artifact-cache"
        assert cache_root.is_dir() and any(cache_root.glob("*/*/index.json"))
        cache_files = list(cache_root.glob("*/*/index.json"))
        assert len(cache_files) >= 1
        assert artifact_cache.ArtifactCache(db.with_name(db.name + ".execution")).count() >= 1
