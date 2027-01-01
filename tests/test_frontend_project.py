import json
from pathlib import Path
from uuid import uuid4

from test_engineering_contract import frozen_contract

from backend.execution import delivery_build, frontend_contract, frontend_project
from backend.execution.frontend_lint import check_html, js_source_issue
from backend.execution.frontend_source import inspect_html
from backend.execution.real_runtime import WorkspaceTools
from backend.execution.runtime import _Workspace, prepare_workspace
from backend.execution.frontend_design import FRONTEND_ARTIFACT_BYTES


def project_files(*, extra_entry="", styles=None, components=None):
    html = f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>订单工作台</title>
<link rel="stylesheet" href="frontend/design-tokens.css">
<link rel="stylesheet" href="frontend/styles.css">
</head>
<body>
<header><h1>订单工作台</h1></header>
<main>
  <form id="app">
    <label for="q">搜索订单</label>
    <input id="q" name="search" type="search" placeholder="搜索订单">
    <button type="submit">创建订单</button>
  </form>
  <section><h2>数据看板</h2><svg role="img" aria-label="订单趋势"><rect width="12" height="8"></rect></svg></section>
</main>
<script src="frontend/api-client.js"></script>
<script src="frontend/components.js"></script>
<script>FS_API.call('create_order', {{order_id: '1', status: 'pending'}}).then(function (data) {{
  document.getElementById('q').value = String((data && data.order_id) || '');
}});</script>
{extra_entry}
</body>
</html>'''
    return {
        "frontend.html": html,
        "frontend/styles.css": styles if styles is not None else
        ".top { color: var(--fs-ink); }\n@media (max-width: 760px) { .top { padding: var(--fs-space-2); } }\n",
        "frontend/components.js": components if components is not None else
        'document.addEventListener("DOMContentLoaded", function () {\n'
        '  var form = document.getElementById("app");\n'
        '  if (form) { form.dataset.ready = "1"; }\n'
        '});\n',
    }


def test_bundle_inlines_companions_virtual_assets_and_api_client():
    files = project_files()
    bundle = frontend_project.bundle_from_files(files, contract=frozen_contract(), capabilities=())
    assert bundle["issues"] == [] and bundle["warnings"] == []
    assert bundle["inlined"] == ["frontend/design-tokens.css", "frontend/styles.css",
                                 "frontend/api-client.js", "frontend/components.js"]
    assert 'data-source="frontend/styles.css"' in bundle["html"]
    assert "FS_API" in bundle["html"] and "create_order" in bundle["html"]
    assert inspect_html(bundle["html"]) is None
    assert check_html(bundle["html"]) is None


def test_bundle_reports_missing_external_reserved_and_unused_assets():
    files = project_files(extra_entry='<link rel="stylesheet" href="frontend/missing.css">')
    issue = frontend_project.bundle_from_files(files)["issues"][0]
    assert issue["code"] == "FRONTEND_ASSET_MISSING"

    files = project_files(extra_entry='<script src="https://cdn.example.com/lib.js"></script>')
    assert frontend_project.bundle_from_files(files)["issues"][0]["code"] == "FRONTEND_EXTERNAL_REF"

    files = project_files()
    files["frontend/design-tokens.css"] = ":root { --x: 1; }"
    assert frontend_project.bundle_from_files(files)["issues"][0]["code"] == "FRONTEND_RESERVED_ASSET"

    files = project_files()
    files["frontend/unused.css"] = ".unused { color: red; }"
    bundle = frontend_project.bundle_from_files(files)
    assert bundle["issues"] == [] and bundle["warnings"][0]["code"] == "FRONTEND_ASSET_UNUSED"


def test_contract_action_catalog_and_generated_client_are_valid_javascript():
    catalog = frontend_contract.action_catalog(frozen_contract())
    assert [item["name"] for item in catalog] == ["create_order", "handle"]
    create = next(item for item in catalog if item["name"] == "create_order")
    assert [field["name"] for field in create["fields"]] == ["order_id", "status"]
    script = frontend_contract.render_api_client(catalog)
    assert "FS_API" in script and "create_order" in script and "/api/action" in script
    assert js_source_issue("frontend/api-client.js", script) is None


def test_workspace_frontend_submit_bundles_and_reports_companion_failures(tmp_path):
    files = project_files()
    workspace = prepare_workspace(tmp_path / "run", str(uuid4()))
    paths = {"page": "frontend.html", "styles": "frontend/styles.css", "components": "frontend/components.js"}
    tools = WorkspaceTools(_Workspace(workspace), "T1", set(paths), {}, {
        "kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES}, "", contract=frozen_contract(),
        deliverable_paths=paths)
    for deliverable, path in paths.items():
        tools.write_candidate(deliverable, None, files[path])
    artifacts, issues = tools.submit()
    assert issues == [] and {item["deliverable_id"] for item in artifacts} == set(paths)

    broken = project_files(extra_entry='<link rel="stylesheet" href="frontend/missing.css">')
    workspace = prepare_workspace(tmp_path / "run2", str(uuid4()))
    only_page = WorkspaceTools(_Workspace(workspace), "T1", set(paths), {}, {
        "kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES}, "",
        deliverable_paths=paths)
    for deliverable, path in paths.items():
        only_page.write_candidate(deliverable, None, broken[path])
    artifacts, issues = only_page.submit()
    assert artifacts and issues and issues[0]["code"] == "FRONTEND_ASSET_MISSING"


def test_runtime_frontend_task_with_companions_is_accepted(tmp_path):
    from test_real_execution_runtime import Provider, call, reply, setup, SOURCE, REQUIREMENTS

    files = project_files()
    provider = Provider(
        reply(call("write_candidate", deliverable_id="page", expected_sha256=None, content=files["frontend.html"])),
        reply(call("write_candidate", deliverable_id="styles", expected_sha256=None,
                   content=files["frontend/styles.css"])),
        reply(call("write_candidate", deliverable_id="components", expected_sha256=None,
                   content=files["frontend/components.js"])),
        reply(call("submit")),
    )
    budget = {"model_calls": 8, "tool_calls": 12, "total_tokens": 240_000, "output_tokens": 1024,
              "duration_seconds": 30, "max_repairs": 2}
    capabilities = ["theme_styling", "landing_hero", "search_filter", "analytics_dashboard", "mobile_responsive"]
    node = {
        "node_id": "T1", "title": "实现订单前端", "objective": "交付多文件前端", "requirement_refs": ["R-1"],
        "acceptance_criteria": ["页面可操作"], "source_task_id": "T1",
        "output_ports": [
            {"id": "page", "required": True, "description": "入口页", "target_path": "frontend.html"},
            {"id": "styles", "required": True, "description": "样式", "target_path": "frontend/styles.css"},
            {"id": "components", "required": True, "description": "组件脚本", "target_path": "frontend/components.js"},
        ],
        "task_context": {"package_id": "ui", "engineering_contract": frozen_contract()},
    }
    from backend.execution.real_runtime import execute_real_node
    artifacts = execute_real_node(
        prepare_workspace(tmp_path / "runs", str(uuid4())), source=SOURCE, requirements=REQUIREMENTS,
        input_artifacts=[], emit=lambda *_: None, provider=provider, budget=budget,
        check={"kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES,
               "capabilities": capabilities}, cancelled=lambda: False, secret="", node=node)
    assert {item["deliverable_id"] for item in artifacts} == {"page", "styles", "components"}


def test_delivery_build_bundles_frontend_project_with_contract(tmp_path):
    files = project_files()
    sources = {name: content.encode("utf-8") for name, content in files.items()}
    sources["logic.py"] = (b"def handle(state, request):\n"
                           b"    return {'state': state, 'result': {'order_id': '1'}}\n")
    app = delivery_build._app(sources, contract=frozen_contract())
    from io import BytesIO
    from zipfile import ZipFile
    with ZipFile(BytesIO(app)) as archive:
        embedded = archive.read("ui_page.py").decode("utf-8")
        assert "frontend/styles.css" in embedded and "FS_API" in embedded
        assert "data:image/svg+xml" not in embedded
    cases = [{"id": "C1", "requirement_ids": ["R1"],
              "steps": [{"request": {"action": "list"}, "expected": {"order_id": "1"}}]}]
    workspace = prepare_workspace(tmp_path / "delivery", str(uuid4()))
    report, code = delivery_build._run(workspace, delivery_build.BUILD_TOOL, app, cases,
                                       lambda *_: None, lambda: False, "")
    assert code == 0 and report["smoke"] == "PASS"


def test_delivery_profile_allows_frontend_companions_from_same_node():
    from backend.execution.delivery_profile import DeliveryDefinition, configure

    projection = frozen_contract()
    ir = {"nodes": [
        {"node_id": "logic", "kind": "agent", "output_ports": [{"id": "logic"}],
         "task_context": {"package_id": "core", "engineering_contract": projection}},
        {"node_id": "ui", "kind": "agent",
         "output_ports": [{"id": "page"}, {"id": "styles"}, {"id": "components"}],
         "task_context": {"package_id": "ui", "engineering_contract": projection}},
        {"node_id": "check", "kind": "tool", "output_ports": [{"id": "report"}]},
        {"node_id": "build", "kind": "build", "output_ports": [{"id": "package"}]},
    ], "data_bindings": [
        {"to_node": target, "to_port": port, "from_node": "logic", "from_port": "logic", "type": "artifact_ref"}
        for target in ("check", "build") for port in ("app",)
    ] + [
        {"to_node": target, "to_port": port, "from_node": "ui", "from_port": port, "type": "artifact_ref"}
        for target in ("check", "build") for port in ("page", "styles", "components")
    ] + [{"to_node": "build", "to_port": "verification", "from_node": "check", "from_port": "report",
          "type": "artifact_ref"}]}
    definition = DeliveryDefinition.model_validate({
        "profile": "python-web/v1", "check_node_id": "check", "build_node_id": "build",
        "sources": {"app": "logic.py", "page": "frontend.html",
                    "styles": "frontend/styles.css", "components": "frontend/components.js"},
        "cases": [{"id": "C1", "requirement_ids": ["R1"], "steps": [{"request": {"action": "x"}, "expected": {}}]}],
    })
    spec = {"delivery_requirements": ["目标平台：Web", "交付形式：可部署 Web 应用", "运行环境：离线",
                                      "技术栈：Python 标准库"],
            "technical_constraints": [], "development_constraints": [],
            "requirements": [{"id": "R1", "priority": "must"}]}
    config = configure(ir, definition, spec, enabled=True, mode="DEEPSEEK", check={"kind": "python"})
    assert config["sources"]["styles"] == "frontend/styles.css"
    # 契约测试只解析 Python 工作包产物；前端伴随文件由前端打包校验覆盖。
    assert config["interface_contract"]["package_files"] == {"core": ["logic.py"]}


def test_frontend_task_issue_check_accepts_companions_but_rejects_python_mix():
    from test_frontend_design import Proposal, movie_content, task
    from backend.planning.ui_requirements import frontend_task_issues

    content = movie_content()
    logic = task("logic", "logic.py")
    ui = task("ui", "frontend.html")
    ui["deliverables"] = [
        {"id": "out", "text": "入口页", "target_path": "frontend.html"},
        {"id": "styles", "text": "样式", "target_path": "frontend/styles.css"},
        {"id": "script", "text": "脚本", "target_path": "frontend/components/chart.js"},
        {"id": "logo", "text": "图形", "target_path": "frontend/assets/logo.svg"},
    ]
    ui["inputs"] = [{"kind": "task", "task_id": "logic", "deliverable_id": "out"}]
    ui["dependencies"] = ["logic"]
    assert frontend_task_issues(Proposal([ui, logic]), content) == []

    mixed = {**ui, "deliverables": ui["deliverables"] + [
        {"id": "other", "text": "脚本模块", "target_path": "helper.py"}]}
    from backend.planning.se_contracts import Task
    issues = frontend_task_issues(Proposal([Task.model_validate(mixed), logic]), content)
    assert issues and issues[0]["code"] == "FRONTEND_TASK_MIXED"
