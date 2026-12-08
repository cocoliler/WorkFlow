"""Serve UI-4 browser acceptance fixtures using the real planning and handoff APIs."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

root = Path.cwd()
sys.path[:0] = [str(root), str(root / "tests")]
os.environ["DISCUSSION_AGENT_MODE"] = "off"
os.environ["DEEPSEEK_API_KEY"] = "offline-ui4-acceptance-provider"

from fastapi.testclient import TestClient
import uvicorn

from backend.main import create_app
from test_incremental_planning import IncrementalProvider, freeze_run, latest_spec
from test_planning_changes import open_draft
from test_planning_service import await_status, seed
from test_staged_planning import campus_spec, start


def original(client, app, title):
    content = {**campus_spec(), "product_name": title}
    base, spec = seed(client, app, content)
    run = await_status(client, base, start(client, base, spec))
    assert run["status"] == "SUCCEEDED", run
    return base, spec, run, content


def update(client, route, draft, proposal):
    response = client.post(route + "/tasks", json={"expected_revision": draft["revision"], "proposal": proposal})
    assert response.status_code == 200, response.text
    return response.json()


def page(base):
    return base.removeprefix("/api/v1") + "/planning"


with TemporaryDirectory(prefix="flowstudio-ui4-") as path:
    provider = IncrementalProvider()
    app = create_app(Path(path) / "fixture.sqlite3", planning_provider_factory=provider.factory)
    with TestClient(app) as client:
        base, spec, run, content = original(client, app, "UI-4 验收 · 审核与交付")
        parent = freeze_run(client, base, run)
        response = client.post(base + "/planning-drafts", json={"parent_plan_id": parent["id"]})
        assert response.status_code == 200, response.text
        draft = response.json()
        proposal = deepcopy(draft["proposal"])
        proposal["tasks"][0]["assumptions"] = [{"id": "A-UI4", "text": "验收环境已提供预约测试账号。", "impact": "low"}]
        proposal["tasks"][0]["acceptance_criteria"].append("通过")
        normal = update(client, base + "/planning-drafts/" + draft["id"], draft, proposal)

        blocked_base, _, blocked_run, _ = original(client, app, "UI-4 验收 · 阻断诊断")
        blocked_route, blocked = open_draft(client, blocked_base, blocked_run)
        proposal = deepcopy(blocked["proposal"])
        proposal["tasks"][0]["source_requirement_ids"] = proposal["tasks"][1]["source_requirement_ids"]
        proposal["blocking_questions"] = ["确认预约权限的审批负责人。"]
        blocked = update(client, blocked_route, blocked, proposal)

        incremental_base, _, incremental_run, content = original(client, app, "UI-4 验收 · 增量与影响")
        previous = freeze_run(client, incremental_base, incremental_run)
        content["requirements"][0]["acceptance_criteria"].append("系统返回已登记的预约记录。")
        latest = latest_spec(client, app, incremental_base, content)

    print("UI4_FIXTURES=" + json.dumps({"normal": page(base), "blocked": page(blocked_base), "incremental": page(incremental_base),
        "previous": previous["id"], "draft": normal["id"], "parent": parent["id"], "blocked_draft": blocked["id"], "spec": latest["id"]}),
        flush=True)
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("UI4_ACCEPTANCE_PORT", "8021")), log_level="warning")
