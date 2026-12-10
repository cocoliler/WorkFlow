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
from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider
from test_native_execution import bind, freeze, wait_run
from test_execution_control import launch, wait_status
from test_engineering_handoff import act, check, endpoint, room
from test_native_delivery import workflow
from test_planning_service import await_status, run_job
from test_spec_patch import key, sign
from test_workflow_review import fixture_file
from offline_demo_cases import CASES


def sign_demo_spec(client, scoped, case):
    name = case["name"]
    project = client.post("/api/v1/projects", headers=key(), json={"name": name})
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    features = case["features"]
    idea = (f"名称：{name}。用户：{case['users']}。目标：{features[0][0]}。"
            + "。".join(requirement for requirement, _ in features[1:])
            + "。目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
    complete = SimulationProvider.complete

    async def detailed_draft(self, request, messages):
        reply = await complete(self, request, messages)
        if request.kind != "draft":
            return reply
        data = json.loads(reply.content)
        requirements = [
            {"id": f"FR-{index:02}", "kind": "functional", "priority": "must", "text": requirement,
             "acceptance_criteria": [criterion]}
            for index, (requirement, criterion) in enumerate(features, 1)
        ]
        data["content"]["requirements"] = requirements
        data["content"]["acceptance_criteria"] = [criterion for _, criterion in features]
        data["source_map"] = {item["id"]: [1] for item in requirements}
        data["text"] = f"已整理「{name}」的 {len(requirements)} 条需求及对应验收条件。"
        return Completion(json.dumps(data, ensure_ascii=False), reply.usage)

    scoped.setattr(SimulationProvider, "complete", detailed_draft)
    path, state = room(client, scoped, idea=idea, project_id=project_id, acceptance=False)
    gap_report = check(client, path, state)
    assert sign(client, path, state)["decision"]["ok"]
    signed = client.get(path).json()
    submitted = act(client, endpoint(path, signed), signed, gap_report, "submit", expected_revision=0)
    assert submitted.status_code == 200 and submitted.json()["submission"]["status"] == "SUCCEEDED", submitted.text
    base = f"/api/v1/projects/{project_id}"
    return base, path, client.get(base + "/spec-revisions").json()[0]


def verify_delivery(client, base, plan, spec, case):
    definition = workflow(spec)
    definition["nodes"][1]["source_task_id"] = "T3"
    for node, task_id in (("data", "T1"), ("rules", "T2")):
        definition["nodes"].append({"node_id": node, "kind": "agent", "source_task_id": task_id})
        definition["stages"][0]["node_ids"].append(node)
        definition["control_edges"].extend([{"from": "entry", "to": node}, {"from": node, "to": "dev"}])
        for target in ("check", "bundle"):
            definition["data_bindings"].append({"from_node": node, "from_port": "patch",
                                                "to_node": target, "to_port": node})
        definition["delivery"]["sources"][node] = node + ".py"
    definition["delivery"]["cases"] = [
        {"id": case_id, "requirement_ids": [requirement["id"]],
         "steps": [{"request": request, "expected": expected} for request, expected in steps]}
        for requirement, (case_id, steps) in zip(spec["content"]["requirements"], case["tests"], strict=True)
    ]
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
    assert all(item["status"] == "PASS" for item in delivery["manifest"]["coverage"]), delivery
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
    sources = {}

    class LocalSourceFixture:
        def __init__(self, _key, model):
            self.model = model

        def complete(self, messages, _tools, **_kwargs):
            node = json.loads(messages[1]["content"])["task_id"]
            return ModelReply("", (ToolCall("write", "write_and_submit", {
                "deliverable_id": "patch", "expected_sha256": None, "content": sources["app" if node == "dev" else node],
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
            for case in CASES:
                sources = case["sources"]
                with MonkeyPatch.context() as scoped:
                    base, discussion, spec = sign_demo_spec(client, scoped, case)
                fixture = fixture_file(database.parent, case["name"], spec)
                proposal = json.loads(fixture.read_text(encoding="utf-8"))
                data, rules, app_task = proposal["tasks"]
                data["name"], rules["name"], app_task["name"] = "准备业务数据", "实现业务规则", "集成应用与状态更新"
                rules["dependencies"] = []
                app_task["dependencies"] = ["T1", "T2"]
                app_task["inputs"].extend({"kind": "task", "task_id": task, "deliverable_id": "patch"}
                                          for task in app_task["dependencies"])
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
                delivery_run, download = verify_delivery(client, base, plan, spec, case)
                entries.append({"name": case["name"], "project_id": base.rsplit("/", 1)[-1],
                                "discussion_id": discussion.rsplit("/", 1)[-1], "plan_id": plan["id"],
                                "run_id": run["id"], "artifacts": len(run["artifacts"]),
                                "delivery_run_id": delivery_run, "download": download})
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8013)
    parser.add_argument("--directory", type=Path, default=ROOT / ".tmp" / "offline-scenario-demos")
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
