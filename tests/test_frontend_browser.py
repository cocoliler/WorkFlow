import json

import pytest

from backend.execution import browser_verify, delivery_build, frontend_e2e
from backend.execution.real_runtime import WorkspaceTools
from backend.execution.runtime import _Workspace, prepare_workspace
from uuid import uuid4


def browser_page():
    return '''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>订单工作台</title>
<style>
* { box-sizing: border-box; }
body { margin: 0; padding: 16px; background: #ffffff; color: #111827; font-family: system-ui, sans-serif; font-size: 16px; }
main { max-width: 960px; margin: 0 auto; }
h1 { font-size: 28px; margin: 0 0 12px; }
label { display: block; margin: 12px 0 6px; font-weight: 600; }
input, select, button { min-height: 44px; font-size: 16px; padding: 10px 14px; border: 1px solid #9ca3af; border-radius: 8px; }
input, select, button { width: 100%; max-width: 420px; }
button { background: #1d4ed8; color: #ffffff; border-color: #1d4ed8; cursor: pointer; }
button:focus-visible, input:focus-visible, select:focus-visible { outline: 3px solid #1d4ed8; outline-offset: 2px; }
form { max-width: 720px; }
#result { margin-top: 16px; min-height: 44px; }
@media (max-width: 760px) { body { padding: 12px; } }
</style>
</head>
<body>
<main>
<h1>订单工作台</h1>
<form id="app">
<label for="q">搜索订单</label>
<input id="q" name="search" type="search" placeholder="搜索订单">
<label for="status">订单状态</label>
<select id="status" name="filter"><option>全部</option><option>待处理</option></select>
<button type="submit">提交订单</button>
</form>
<p id="result" role="status" aria-live="polite">当前显示全部订单</p>
</main>
<script>
var search = document.getElementById('q');
var result = document.getElementById('result');
search.addEventListener('input', function () {
  var value = search.value.trim();
  result.textContent = value ? ('搜索：' + value + '，没有匹配订单') : '当前显示全部订单';
});
document.getElementById('app').addEventListener('submit', function (event) {
  event.preventDefault();
  fetch('/api/action', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'create_order' }) }).catch(function () {});
});
</script>
</body>
</html>'''


def e2e_document(expect="没有匹配订单"):
    return {
        "schema": frontend_e2e.SCHEMA,
        "cases": [{
            "id": "search-empty", "requirement_ids": ["R1"],
            "steps": [
                {"action": "fill", "selector": "#q", "value": "xyz"},
                {"action": "expect_text", "selector": "#result", "text": expect},
            ],
        }],
    }


def test_e2e_schema_validation_accepts_valid_scenario_and_rejects_unknown_actions():
    assert frontend_e2e.inspect_e2e(e2e_document()) is None
    assert frontend_e2e.inspect_e2e(json.dumps(e2e_document())) is None
    broken = {"schema": frontend_e2e.SCHEMA, "cases": [{
        "id": "bad", "steps": [{"action": "execute_script", "selector": "#q"}]}]}
    issue = frontend_e2e.inspect_e2e(broken)
    assert issue and issue["code"] == "FRONTEND_E2E_SCHEMA"
    assert frontend_e2e.is_spec_path("tests/frontend_e2e.e2e.json")
    assert not frontend_e2e.is_spec_path("tests/frontend_e2e.json")


def test_browser_verification_passes_page_and_catches_layout_a11y_e2e_defects():
    if browser_verify.unavailable_reason():
        pytest.skip("headless browser is unavailable")
    good = browser_verify.verify_project(
        {"frontend.html": browser_page()}, capabilities=["search_filter", "landing_hero", "mobile_responsive"],
        e2e_documents={"tests/frontend.e2e.json": json.dumps(e2e_document(), ensure_ascii=False)})
    assert good["status"] == "passed", good.get("failures")

    bad_html = browser_page().replace('<label for="q">搜索订单</label>', '', 1).replace(
        "</main>", '<div style="width: 1200px; height: 40px;">宽表格</div></main>', 1)
    bad = browser_verify.verify_project(
        {"frontend.html": bad_html}, capabilities=["search_filter"],
        e2e_documents={"tests/frontend.e2e.json": json.dumps(e2e_document("不存在的文案"), ensure_ascii=False)})
    codes = {item["code"] for item in bad["failures"]}
    assert {"BROWSER_A11Y", "BROWSER_LAYOUT_OVERFLOW", "E2E_STEP_FAILED"} <= codes


def test_browser_e2e_schema_validation_is_enforced_before_probe():
    broken = {"schema": frontend_e2e.SCHEMA, "cases": [{"id": "bad", "steps": [{"action": "eval"}]}]}
    outcome = browser_verify.verify_project(
        {"frontend.html": browser_page()}, e2e_documents={"tests/broken.e2e.json": json.dumps(broken)})
    assert outcome["status"] == "failed" and outcome["failures"][0]["code"] == "FRONTEND_E2E_SCHEMA"
    assert outcome["failures"][0]["category"] == "e2e"


def test_assembly_browser_verification_maps_failures_to_frontend_and_e2e_nodes(tmp_path, monkeypatch):
    from backend.execution.service import ExecutionService
    from backend.execution.frontend_project import FRONTEND_ENTRY

    (tmp_path / FRONTEND_ENTRY).write_text(browser_page(), encoding="utf-8")
    e2e_path = "tests/frontend.e2e.json"
    (tmp_path / "tests").mkdir()
    (tmp_path / e2e_path).write_text(json.dumps(e2e_document(), ensure_ascii=False), encoding="utf-8")
    entries = [{"node_id": "ui", "target_path": FRONTEND_ENTRY}, {"node_id": "e2e", "target_path": e2e_path}]
    binding = {"ir": {"nodes": [
        {"node_id": "ui", "task_context": {"ui_design": {"capabilities": [{"id": "search_filter"}]}}},
        {"node_id": "e2e", "task_context": {}},
    ]}}
    monkeypatch.setattr(browser_verify, "verify_project", lambda *args, **kwargs: {
        "status": "failed", "failures": [{"code": "E2E_STEP_FAILED", "category": "e2e", "message": "断言失败"}]})
    checks, _ = ExecutionService._browser_verification(binding, tmp_path, entries)
    assert checks[0]["status"] == "FAIL" and set(checks[0]["node_ids"]) == {"ui", "e2e"}

    monkeypatch.setattr(browser_verify, "verify_project", lambda *args, **kwargs: {"status": "skipped"})
    assert ExecutionService._browser_verification(binding, tmp_path, entries) == ([], None)


def test_runtime_e2e_json_deliverable_validates_schema(tmp_path):
    workspace = prepare_workspace(tmp_path / "run", str(uuid4()))
    paths = {"e2e": "tests/frontend_e2e.e2e.json"}
    tools = WorkspaceTools(_Workspace(workspace), "T1", {"e2e"}, {}, {"kind": "json", "required_names": []}, "",
                           deliverable_paths=paths)
    tools.write_candidate("e2e", None, json.dumps(e2e_document(), ensure_ascii=False))
    artifacts, issues = tools.submit()
    assert issues == [] and len(artifacts) == 1

    workspace = prepare_workspace(tmp_path / "run2", str(uuid4()))
    tools = WorkspaceTools(_Workspace(workspace), "T1", {"e2e"}, {}, {"kind": "json", "required_names": []}, "",
                           deliverable_paths=paths)
    tools.write_candidate("e2e", None, json.dumps({"schema": "wrong", "cases": []}))
    artifacts, issues = tools.submit()
    assert issues and issues[0]["code"] == "FRONTEND_E2E_SCHEMA"


def test_delivery_browser_gate_reports_browser_failures(monkeypatch):
    sources = {"frontend.html": browser_page().encode("utf-8"),
               "logic.py": b"def handle(state, request):\n    return {'state': state, 'result': {}}\n"}
    config = {"ui_capabilities": ["search_filter"]}
    monkeypatch.setattr(browser_verify, "verify_project", lambda *args, **kwargs: {"status": "skipped"})
    assert delivery_build._browser_issues(sources, config) == []
    monkeypatch.setattr(browser_verify, "verify_project", lambda *args, **kwargs: {
        "status": "failed", "failures": [{"code": "BROWSER_A11Y", "message": "缺少标签"}]})
    issues = delivery_build._browser_issues(sources, config)
    assert issues and issues[0]["code"] == "BROWSER_A11Y"
    assert delivery_build._browser_issues({"logic.py": b"x"}, config) == []
