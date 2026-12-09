"""Seed and serve two isolated, offline FlowStudio demos."""

import argparse
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pytest import MonkeyPatch
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from backend.main import create_app
from backend.execution.model import ModelReply, ToolCall
from backend.planning.provider import FIXTURES
from backend.planning.pm.providers.fixture import TestFixtureProvider
from backend.planning.pm.types import ProviderResponse
from backend.planning.se_contracts import PlanningMode
from test_native_execution import bind, freeze, wait_run
from test_execution_control import launch, wait_status
from test_native_delivery import SOURCE as TODO_SOURCE, workflow
from test_planning_service import await_status, run_job
from test_spec_patch import key
from test_workflow_review import CASES, fixture_file, handed

LEDGER_SOURCE = """def handle(state, request):
    if request["action"] == "add":
        amount = request["amount"]
        if isinstance(amount, int) and not isinstance(amount, bool) and amount > 0:
            state["balance"] = state.get("balance", 0) + amount
    return {"state": state, "result": state.get("balance", 0)}
"""


def verify_delivery(client, base, plan, spec, *, ledger):
    definition = workflow(spec)
    if ledger:
        definition["delivery"]["cases"][0].update(id="save-amount", steps=[
            {"request": {"action": "add", "amount": 20}, "expected": 20},
            {"request": {"action": "balance"}, "expected": 20},
            {"request": {"action": "add", "amount": -1}, "expected": 20},
        ])
    path = launch(client, base, plan, definition, mode="DEEPSEEK",
                  check={"kind": "python", "required_names": ["handle"]})
    approval, = wait_status(client, path, "WAITING_USER")["approvals"]
    response = client.post(path + "/approvals/" + approval["id"], json={
        "subject_hash": approval["subject_hash"], "decision": "approve",
    })
    assert response.status_code == 200, response.text
    run = wait_run(client, path)
    assert run["status"] == "SUCCEEDED", run
    delivery = client.get(path + "/delivery").json()
    assert delivery["status"] == "AWAITING_ACCEPTANCE", delivery
    package, = (item for item in delivery["manifest"]["artifacts"] if item["deliverable_id"] == "package")
    url = path + f"/artifacts/{package['id']}?download=true"
    downloaded = client.get(url)
    assert downloaded.status_code == 200 and sha256(downloaded.content).hexdigest() == package["sha256"]
    with ZipFile(BytesIO(downloaded.content)) as archive:
        assert "app.pyz" in archive.namelist() and archive.testzip() is None
    return run["id"], url


class OfflinePlanningFixture(TestFixtureProvider):
    # The execution-binding contract accepts only current REAL plans. This adapter
    # is used exclusively during demo seeding, following the integration test.
    mode = PlanningMode.REAL
    fixture_id = None


def seed_demos(database):
    replies = {}
    source = ""

    class LocalSourceFixture:
        def __init__(self, _key, model):
            self.model = model

        def complete(self, _messages, _tools, **_kwargs):
            return ModelReply("", (ToolCall("write", "write_and_submit", {
                "deliverable_id": "patch", "expected_sha256": None, "content": source,
            }),), 50, 20, 70, "tool_calls")

    @asynccontextmanager
    async def offline_provider(_settings, _mode, _fixture_id):
        yield OfflinePlanningFixture(fixture_id="offline-demo", fixtures=replies)

    entries = []
    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-fixture-setting",
                                 "FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK": "1",
                                 "FLOWSTUDIO_ENABLE_PYTHON_DELIVERY": "1"}):
        app = create_app(database, planning_provider_factory=offline_provider,
                         execution_provider_factory=LocalSourceFixture)
        with TestClient(app) as client:
            for index, case in enumerate(CASES):
                ledger = index == 0
                source = LEDGER_SOURCE if ledger else TODO_SOURCE
                with MonkeyPatch.context() as scoped:
                    base, discussion, spec = handed(client, scoped, case,
                                                    delivery="目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
                fixture = fixture_file(database.parent, case[0], spec)
                proposal = json.loads(fixture.read_text(encoding="utf-8"))
                proposal["tasks"][0]["name"] = "实现" + case[2]
                fixture.write_text(json.dumps(proposal, ensure_ascii=False, indent=2), encoding="utf-8")
                replies["offline-demo"] = ProviderResponse(content=fixture.read_text(encoding="utf-8"),
                                                           finish_reason="stop")
                plan = freeze(client, base, await_status(client, base, run_job(client, base, spec)))
                binding = bind(client, base, plan)
                assert binding.status_code == 200, binding.text
                started = client.post(base + "/execution-runs", headers=key(), json={"binding_id": binding.json()["id"]})
                assert started.status_code == 202, started.text
                run = wait_run(client, base + "/execution-runs/" + started.json()["id"])
                assert run["status"] == "SUCCEEDED" and len(run["artifacts"]) == len(proposal["tasks"]), run
                delivery_run, download = verify_delivery(client, base, plan, spec, ledger=ledger)
                entries.append({"name": case[0], "project_id": base.rsplit("/", 1)[-1],
                                "discussion_id": discussion.rsplit("/", 1)[-1], "plan_id": plan["id"],
                                "run_id": run["id"], "artifacts": len(run["artifacts"]),
                                "delivery_run_id": delivery_run, "download": download})
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8012)
    parser.add_argument("--directory", type=Path, default=ROOT / ".tmp" / "offline-web-demos")
    args = parser.parse_args()
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "demos.sqlite3"
    manifest = directory / "entries.json"

    os.environ.update(DISCUSSION_AGENT_MODE="simulation", DISCUSSION_INITIAL_DRAFT_MODE="draft_first",
                      DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT="0", DEEPSEEK_API_KEY="",
                      FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE="1", FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK="0")
    if manifest.is_file() and database.is_file():
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    elif database.exists() or manifest.exists():
        parser.error("演示数据库与入口清单不齐全，请用 --directory 指定一个新的演示目录。")
    else:
        entries = seed_demos(database)
        manifest.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")

    origin = f"http://127.0.0.1:{args.port}"
    FIXTURES.clear()
    for entry in entries:
        FIXTURES[entry["name"]] = directory / (entry["name"] + ".json")
        print(f"{entry['name']}：{origin}/projects/{entry['project_id']}/delivery", flush=True)
    uvicorn.run(create_app(database), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
