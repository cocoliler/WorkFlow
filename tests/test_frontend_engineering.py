"""Frontend engineering gates, contract client, E2E capability mapping and browser E2E."""

import json

import pytest

from test_engineering_contract import frozen_contract

from backend.execution import browser_verify, frontend_project
from backend.execution.frontend_e2e import inspect_e2e, is_spec_path
from backend.execution.frontend_lint import svg_source_issue
from backend.execution.frontend_project import bundle_project, is_companion_path
from backend.execution.frontend_source import inspect_html
from backend.planning.task_capabilities import (
    IMPLEMENTATION, VERIFICATION, capability_issues, is_test_source_task, task_capability,
)

GOOD_ENTRY = (
    '<html><head><meta name="viewport" content="width=device-width"><title>工作台</title>'
    '<style>body{color:#111;background:#fff}</style></head><body><main>'
    '<form id="app"><label for="a">名称</label><input id="a"><button type="submit">保存</button></form>'
    '<script>fetch("/api/action")</script></main></body></html>'
)


def test_static_quality_gates_reject_unsafe_dom_and_accessibility_defects():
    assert inspect_html(GOOD_ENTRY) is None
    unsafe = GOOD_ENTRY.replace('fetch("/api/action")', 'fetch("/api/action"); box.innerHTML = userText;')
    assert inspect_html(unsafe)["code"] == "HTML_UNSAFE_SCRIPT"
    image = GOOD_ENTRY.replace("</main>", '<img src="data:image/svg+xml;base64,PHN2Zy8+"></main>')
    assert inspect_html(image)["code"] == "HTML_IMAGE_ALT_MISSING"
    assert inspect_html(image.replace("<img ", '<img alt="标志" ')) is None
    unlabeled = GOOD_ENTRY.replace('<label for="a">名称</label>', "")
    assert inspect_html(unlabeled)["code"] == "HTML_ACCESSIBILITY_MISSING"
    # 仍然存在别的 label 时，缺少可访问名称的控件必须被单独拦截。
    other_label = unlabeled.replace("</form>", '<label for="b">备注</label><input id="b"></form>'
                                    '<select id="c"><option>1</option></select>')
    issue = inspect_html(other_label)
    assert issue["code"] == "HTML_LABEL_MISSING" and "input" in issue["message"]
    only_select = (GOOD_ENTRY.replace("</main>", '<select id="c"><option>1</option></select></main>'))
    assert inspect_html(only_select)["code"] == "HTML_LABEL_MISSING"
    assert "select" in inspect_html(only_select)["message"]
    duplicate = GOOD_ENTRY.replace("<main>", '<main><span id="a"></span>')
    assert inspect_html(duplicate)["code"] == "HTML_DUPLICATE_ID"


def test_companion_assets_are_validated_and_path_traversal_is_rejected():
    assert is_companion_path("frontend/styles.css")
    assert is_companion_path("frontend/components/seat-grid.js")
    assert is_companion_path("frontend/assets/logo.svg")
    for bad in ("frontend/../app.js", "frontend/app.ts", "frontend/App.js", "app.js", "/frontend/app.js",
                "frontend/a b.js", "frontend/.hidden.js"):
        assert not is_companion_path(bad), bad

    entry = GOOD_ENTRY.replace("</head>", '<link rel="stylesheet" href="frontend/styles.css"></head>')
    base = {"frontend/styles.css": ".a { color: #111; }\n"}
    assert bundle_project(entry, base)["issues"] == []
    external_css = bundle_project(entry, {"frontend/styles.css": '@import url("https://x.test/a.css");'})
    assert external_css["issues"][0]["code"] == "FRONTEND_EXTERNAL_REF"
    unsafe_js_entry = GOOD_ENTRY.replace(
        '<script>fetch("/api/action")</script>', '<script src="frontend/app.js"></script>')
    for script, code in (
        ('document.querySelector("#x").innerHTML = value;', "FRONTEND_UNSAFE_SCRIPT"),
        ('import { x } from "./other.js";', "FRONTEND_MODULE_UNSUPPORTED"),
        ('fetch("https://collector.test/data");', "FRONTEND_EXTERNAL_REF"),
    ):
        issue = bundle_project(unsafe_js_entry, {"frontend/app.js": script})["issues"][0]
        assert issue["code"] == code, (script, issue)
    assert svg_source_issue("frontend/assets/x.svg", '<svg onload="steal()"></svg>')["code"] == "FRONTEND_ASSET_UNSAFE"
    deferred = GOOD_ENTRY.replace(
        '<script>fetch("/api/action")</script>', '<script defer src="frontend/app.js"></script>')
    assert bundle_project(deferred, {"frontend/app.js": 'fetch("/api/action");'})["issues"][0]["code"] == \
        "FRONTEND_SCRIPT_ATTR"


def test_contract_client_flags_unknown_actions_and_requires_inclusion():
    contract = frozen_contract()
    entry = GOOD_ENTRY.replace(
        '<script>fetch("/api/action")</script>',
        '<script src="frontend/api-client.js"></script><script src="frontend/app.js"></script>')
    good = bundle_project(entry, {"frontend/app.js": "FS_API.call('create_order', {order_id: '1', status: 'x'});"},
                          contract=contract)
    assert good["issues"] == []
    assert 'data-source="frontend/api-client.js"' in good["html"]
    assert "create_order" in good["html"]

    unknown = bundle_project(entry, {"frontend/app.js": "FS_API.call('cancel_everything', {});"}, contract=contract)
    assert unknown["issues"] == []
    issue = frontend_project.contract_usage_issue(unknown["html"], contract)
    assert issue["code"] == "FRONTEND_CONTRACT_ACTION_UNKNOWN"
    assert "cancel_everything" in issue["message"] and "create_order" in issue["message"]

    missing_client = bundle_project(GOOD_ENTRY.replace(
        '<script>fetch("/api/action")</script>', '<script>FS_API.call("create_order", {});</script>'),
        contract=contract)
    assert frontend_project.contract_usage_issue(missing_client["html"], contract)["code"] == \
        "FRONTEND_API_CLIENT_MISSING"


def test_frontend_e2e_scenarios_map_to_verification_capability():
    e2e_task = {"task_id": "T9", "category": "testing", "stage": "testing",
                "deliverables": [{"target_path": "tests/frontend_e2e.e2e.json"}]}
    assert is_test_source_task(e2e_task) is True
    assert task_capability(e2e_task) == VERIFICATION
    assert capability_issues([{"task_id": "T9", "capability": VERIFICATION}], [e2e_task]) == []
    mixed = {"task_id": "T8", "category": "testing", "stage": "testing",
             "deliverables": [{"target_path": "tests/test_api.py"}, {"target_path": "tests/frontend_e2e.e2e.json"}]}
    assert is_test_source_task(mixed) is True
    ui_task = {"task_id": "T1", "category": "frontend", "stage": "implementation",
               "deliverables": [{"target_path": "frontend.html"}, {"target_path": "frontend/styles.css"}]}
    assert task_capability(ui_task) == IMPLEMENTATION
    assert inspect_e2e(json.dumps({
        "schema": "frontend-e2e/v1",
        "cases": [{"id": "case-1", "requirement_ids": ["R1"],
                   "steps": [{"action": "click", "selector": "#save"},
                             {"action": "expect_text", "selector": "#status", "text": "已保存"}]}]})) is None
    for broken in (
        {"schema": "frontend-e2e/v1", "cases": []},
        {"schema": "frontend-e2e/v1", "cases": [{"id": "case-1", "steps": [{"action": "press", "key": "Enter", "x": 1}]}]},
        {"schema": "frontend-e2e/v1", "cases": [{"id": "case-1", "viewport": "wide",
                                                 "steps": [{"action": "reload"}]}]},
        {"schema": "frontend-e2e/v1", "cases": [{"id": "case-1", "steps": [{"action": "expect_count",
                                                                            "selector": "li", "value": "many"}]}]},
    ):
        assert inspect_e2e(json.dumps(broken))["code"] == "FRONTEND_E2E_SCHEMA"
    assert is_spec_path("tests\\frontend.e2e.json") and not is_spec_path("tests/e2e.json")


def engineering_project():
    entry = '''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>订单工作台</title>
<link rel="stylesheet" href="frontend/design-tokens.css">
<link rel="stylesheet" href="frontend/design-components.css">
</head>
<body>
<main class="fs-shell fs-stack">
  <header><h1>订单工作台</h1></header>
  <form id="app" class="fs-card fs-stack">
    <div class="fs-field"><label class="fs-label" for="order">订单号</label>
      <input class="fs-input" id="order" name="order_id" value="A-1"></div>
    <button class="fs-btn fs-btn--primary" id="create" type="submit">创建订单</button>
  </form>
  <p id="result" class="fs-card" role="status" aria-live="polite">等待提交</p>
</main>
<script src="frontend/api-client.js"></script>
<script src="frontend/app.js"></script>
</body>
</html>'''
    return {
        "frontend.html": entry,
        "frontend/app.js": (
            'document.getElementById("app").addEventListener("submit", function (event) {\n'
            '  event.preventDefault();\n'
            '  var order = document.getElementById("order").value;\n'
            '  FS_API.call("create_order", { order_id: order, status: "pending" }).then(function (data) {\n'
            '    document.getElementById("result").textContent = "已创建 " + ((data && data.order_id) || "");\n'
            '  }).catch(function (error) {\n'
            '    document.getElementById("result").textContent = "失败：" + error.message;\n'
            '  });\n'
            '});\n'),
    }


def test_browser_acceptance_runs_multi_file_contract_page_and_e2e_scenario():
    if browser_verify.unavailable_reason():
        pytest.skip("headless browser is unavailable")
    files = engineering_project()
    scenario = {"schema": "frontend-e2e/v1", "cases": [{
        "id": "create-order", "requirement_ids": ["R1"],
        "mocks": {"create_order": {"order_id": "A-1", "status": "pending"}},
        "steps": [
            {"action": "click", "selector": "#create"},
            {"action": "expect_text", "selector": "#result", "text": "已创建 A-1"},
        ],
    }]}
    passed = browser_verify.verify_project(
        files, contract=frozen_contract(), capabilities=["booking_flow"],
        e2e_documents={"tests/frontend_e2e.e2e.json": json.dumps(scenario, ensure_ascii=False)})
    assert passed["status"] == "passed", passed["failures"]
    assert passed["report"]["e2e"][0]["status"] == "PASS"

    failing = json.loads(json.dumps(scenario))
    failing["cases"][0]["steps"][1]["text"] = "不存在的文案"
    failed = browser_verify.verify_project(
        files, contract=frozen_contract(), capabilities=["booking_flow"],
        e2e_documents={"tests/frontend_e2e.e2e.json": json.dumps(failing, ensure_ascii=False)})
    assert failed["status"] == "failed"
    assert any(item["category"] == "e2e" and item["code"] == "E2E_STEP_FAILED" for item in failed["failures"])
