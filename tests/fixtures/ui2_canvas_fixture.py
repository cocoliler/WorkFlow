"""Isolated UI-2 acceptance fixtures, served by the normal FlowStudio API."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

root = Path.cwd()
sys.path[:0] = [str(root), str(root / "tests")]
os.environ["DISCUSSION_AGENT_MODE"] = "off"
os.environ["DEEPSEEK_API_KEY"] = "offline-ui2-acceptance-provider"

from fastapi.testclient import TestClient
import uvicorn

from backend.main import create_app
from backend.planning.repository import plan_content_hash
from test_incremental_planning import IncrementalProvider, await_status, campus_spec, freeze_run, seed, start
from test_planning_changes import open_draft
from test_workflow_api import plan_task, seed_plan
from test_runtime_workflow import rag_fixture
from test_planning_service import load_fixture, run_job
from backend.planning import provider

scratch = TemporaryDirectory(prefix="flowstudio-ui2-")
scratch_dir = Path(scratch.name)
app = create_app(scratch_dir / "ui2.sqlite3", planning_provider_factory=IncrementalProvider().factory)
output = {}

def compile_plan(client, base, plan_id, **extra):
    response = client.post(base + "/workflow-drafts/from-plan", json={"plan_revision_id": plan_id, **extra})
    assert response.status_code == 200, response.text
    return response.json()

def fixtures(client, count):
    labels = ["Web 路由与界面", "文档接入", "索引与召回", "答案生成", "质量审核", "可观测与交付"]
    width = 10 if count == 100 else 5 if count > 10 else 10
    titles = labels if count == 30 else ["第 " + str(index + 1) + " 模块 · " + labels[index % len(labels)]
                                         for index in range(count // width)]
    name = f"UI-2 测试 · {count} 项任务" + (" · 分层 RAG" if count == 30 else " · 简单 Web" if count == 10 else "")
    project = client.post("/api/v1/projects", json={"name": name}, headers={"Idempotency-Key": str(uuid4())}).json()
    base = "/api/v1/projects/" + project["id"]
    rows, owners = [], {}
    for number in range(count):
        idx = number % width
        group = number // width
        previous = [f"T{number:03d}"] if idx in (1, 2, 4, 6, 7, 9) or (idx == 0 and group) else []
        if idx in (3, 8):
            previous = [f"T{number - 1:03d}", f"T{number:03d}"]
        if idx == 0 and group and count >= 60:
            prior = (group - 1, group - 2) if group % 3 == 0 else (group - group % 3,)
            previous = [f"T{(item + 1) * width:03d}" for item in prior if item >= 0]
        if idx == 2:
            previous = [f"T{number - 1:03d}"]
        task_id = f"T{number + 1:03d}"
        row = plan_task(task_id, stage="verification" if idx % 5 == 3 else "build", dependencies=previous)
        row["name"] = titles[group] + " · " + ["接口契约", "实现服务", "验证数据", "联合验收", "交付记录"][idx % 5]
        row["inputs"] = [{"kind": "task", "task_id": item, "deliverable_id": f"D-{item}"} for item in previous]
        row["inputs"] += [{"kind": "spec", "requirement_id": "R-01"}] if not previous else []
        owners[task_id] = f"M{group + 1:02d}"
        rows.append(row)
    staged = None if count == 10 else {"task_packages": owners, "blueprint": {
        "packages": [{"id": f"M{index + 1:02d}", "name": title, "objective": "验证工程任务及真实跨包产物关系。"}
                     for index, title in enumerate(titles)],
        "integration_strategy": "构建并验证上下游签名。", "delivery_strategy": "核对每个包的交付记录。"}}
    plan = seed_plan(app, project["id"], rows, staged_plan=staged)
    with app.state.planning.repo.store._write() as conn:
        value = json.loads(conn.execute("SELECT plan_json FROM planning_frozen_revisions WHERE id=?", (plan,)).fetchone()[0])
        value["derivation"]["validation_report"].update(errors=[], warnings=[],
            coverage={"covered_ids": ["R-01"], "uncovered_ids": []})
        value["plan_hash"] = plan_content_hash(value)
        conn.execute("UPDATE plan_revision_refs SET plan_hash=? WHERE id=?", (value["plan_hash"], plan))
        conn.execute("UPDATE planning_frozen_revisions SET plan_json=? WHERE id=?", (json.dumps(value), plan))
    workflow = compile_plan(client, base, plan)
    output[count] = {"url": base.removeprefix("/api/v1") + "/planning", "plan": plan,
                     "nodes": len(workflow["definition"]["nodes"]), "modules": len(workflow["definition"]["modules"])}

with TestClient(app) as client:
    base, spec = seed(client, app, campus_spec())
    run = await_status(client, base, start(client, base, spec))
    frozen = freeze_run(client, base, run)
    compile_plan(client, base, frozen["id"])
    output["comparison"] = {"url": base.removeprefix("/api/v1") + "/planning", "plan": frozen["id"]}
    origin = client.post(base + "/planning-drafts", json={"parent_plan_id": frozen["id"]})
    assert origin.status_code == 200, origin.text
    base, spec = seed(client, app, {**campus_spec(), "product_name": "UI-2 测试 · 草稿"})
    run = await_status(client, base, start(client, base, spec))
    route, draft = open_draft(client, base, run)
    output["draft"] = {"url": base.removeprefix("/api/v1") + "/planning", "plan": draft["id"]}
    for count in (10, 30, 60, 100):
        fixtures(client, count)
    spec_content, package = rag_fixture()
    spec_content["product_name"] = "UI-2 测试 · 签收 RAG 运行期"
    runtime_fixture = scratch_dir / "ui2-rag.json"
    runtime_fixture.write_text(json.dumps(load_fixture("course-selection"), ensure_ascii=False), encoding="utf-8")
    provider.FIXTURES["ui2-runtime"] = runtime_fixture
    base, signed = seed(client, app, spec_content, design_package=package)
    run = await_status(client, base, run_job(client, base, signed, fixture="ui2-runtime"))
    response = client.post(base + f"/planning-runs/{run['id']}/apply", json={"expected_revision": 0})
    assert response.status_code == 200, response.text
    runtime_plan = response.json()
    compile_plan(client, base, runtime_plan["id"])
    compile_plan(client, base, runtime_plan["id"], workflow_type="application_runtime", flow_id="qa")
    output["runtime"] = {"url": base.removeprefix("/api/v1") + "/planning", "plan": runtime_plan["id"]}
print("FIXTURES=" + json.dumps(output, ensure_ascii=False), flush=True)
uvicorn.run(app, host="127.0.0.1", port=8019, log_level="warning")
