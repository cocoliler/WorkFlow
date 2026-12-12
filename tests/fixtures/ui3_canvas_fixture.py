"""Serve isolated, clearly labelled UI-3 acceptance data through the real API."""
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

root = Path.cwd()
sys.path[:0] = [str(root), str(root / "tests")]
os.environ["DISCUSSION_AGENT_MODE"] = "off"
os.environ["DEEPSEEK_API_KEY"] = "offline-ui3-acceptance-provider"

from fastapi.testclient import TestClient
import uvicorn

from backend.main import create_app
from backend.planning.pm.types import ProviderResponse
from test_incremental_planning import freeze_run
from test_planning_changes import ChangeProvider, open_draft
from test_planning_service import await_status, seed
from test_staged_planning import campus_spec, start


class UI3Provider(ChangeProvider):
    slow = False

    async def complete_json(self, *, messages, max_tokens, **kwargs):
        material = json.loads(messages[1]["content"])
        if material.get("intent") == "explain":
            return ProviderResponse(content=json.dumps({"explanation": "下游任务消费上游发布产物，具体字段在依赖检查器中。"}), finish_reason="stop")
        if self.slow:
            await asyncio.sleep(1 if "scope" in material else 4)
        return await super().complete_json(messages=messages, max_tokens=max_tokens, **kwargs)


provider = UI3Provider()
with TemporaryDirectory(prefix="flowstudio-ui3-") as path:
    app = create_app(Path(path) / "test.sqlite3", planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec = seed(client, app, {**campus_spec(), "product_name": "UI-3 验收 · 工程工作包"})
        run = await_status(client, base, start(client, base, spec))
        frozen = freeze_run(client, base, run)
        response = client.post(base + "/workflow-drafts/from-plan", json={"plan_revision_id": frozen["id"]})
        assert response.status_code == 200, response.text
        response = client.post(base + "/planning-drafts", json={"parent_plan_id": frozen["id"]})
        assert response.status_code == 200, response.text
        draft = response.json()
        base_activity, signed_activity = seed(client, app, {**campus_spec(), "product_name": "UI-3 验收 · 实时规划与失败"})
        provider.fail_audit = True
        failure = await_status(client, base_activity, start(client, base_activity, signed_activity))
        assert failure["status"] == "FAILED", failure
        provider.block_blueprint = True
        needs = await_status(client, base_activity, start(client, base_activity, signed_activity))
        provider.block_blueprint = False
        assert needs["status"] == "NEEDS_INPUT", needs
    provider.slow = True
    print("UI3_FIXTURES=" + json.dumps({"workspace": base.removeprefix("/api/v1") + "/planning",
        "activity": base_activity.removeprefix("/api/v1") + "/planning", "draft": draft["id"], "frozen": frozen["id"],
        "failure": failure["id"], "needs_input": needs["id"]}), flush=True)
    uvicorn.run(app, host="127.0.0.1", port=8020, log_level="warning")
