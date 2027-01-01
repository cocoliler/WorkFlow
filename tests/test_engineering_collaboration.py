"""P1-06~P1-11 工程协同质量门禁回归。"""
from __future__ import annotations

import json

from backend.execution import (acceptance, contract_check, frontend_contract, frontend_design,
                               frontend_project, git_base, test_consistency,
                               real_runtime)
from backend.planning import ui_requirements
from test_engineering_contract import frozen_contract


class _TmpProject:
    """构造最小自包含页面；只包含宿主检查需要的 HTML 壳与脚本。"""

    def __init__(self, script="", extra=""):
        self.html = (
            '<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<title>海报工作台</title>\n<style>.top{color:var(--fs-ink)}</style>\n</head>\n'
            '<body>\n<header><h1>海报工作台</h1></header>\n<main>\n<form id="app">\n'
            '<label for="q">名称</label><input id="q" type="search">\n'
            '<button type="submit">保存</button>\n</form>\n'
            '<section><h2>数据看板</h2><svg role="img" aria-label="趋势"><rect width="12" height="8"></rect></svg></section>\n'
            f'{extra}\n</main>\n<script src="frontend/api-client.js"></script>\n'
            f'<script>{script}</script>\n</body>\n</html>\n')


def _contract_with_poster(images_type):
    contract = frozen_contract()
    definition = contract["definition"]
    interface = definition["module_interfaces"][0]
    interface["export_contracts"].append({
        "name": "create_poster", "kind": "function", "description": "保存海报",
        "parameters": [
            {"name": "title", "type": "string", "required": True, "description": "标题"},
            {"name": "images", "type": images_type, "required": True, "description": "图片数据"},
        ],
        "returns": [{"name": "id", "type": "string", "required": True, "description": "海报编号"}],
        "errors": ["INVALID_POSTER"],
    })
    return contract


def test_frontend_payload_literal_type_must_match_contract_field_type():
    """P1-06：前端提交数组、契约/后端要求对象映射时静态拦截。"""
    object_contract = _contract_with_poster("object")
    array_contract = _contract_with_poster("array")
    bad_script = "FS_API.call('create_poster', { title: '首映', images: ['a.png', 'b.png'] });"
    good_script = "FS_API.call('create_poster', { title: '首映', images: { 'a.png': 'data:image/png;base64,AA' } });"

    html = _TmpProject(bad_script).html
    bundled = frontend_project.bundle_from_files(
        {"frontend.html": html}, contract=object_contract, capabilities=())
    assert bundled["issues"] == []
    issue = frontend_project.contract_usage_issue(bundled["html"], object_contract)
    assert issue and issue["code"] == "FRONTEND_CONTRACT_FIELD_TYPE"
    assert issue["field"] == "images" and issue["declared"] == "object" and issue["actual"] == "array"

    ok_html = _TmpProject(good_script).html
    ok_bundle = frontend_project.bundle_from_files(
        {"frontend.html": ok_html}, contract=object_contract, capabilities=())
    assert frontend_project.contract_usage_issue(ok_bundle["html"], object_contract) is None

    # 契约声明为数组时，提交对象映射同样属于不一致。
    reverse_html = _TmpProject(good_script).html
    reverse_bundle = frontend_project.bundle_from_files(
        {"frontend.html": reverse_html}, contract=array_contract, capabilities=())
    reverse = frontend_project.contract_usage_issue(reverse_bundle["html"], array_contract)
    assert reverse and reverse["code"] == "FRONTEND_CONTRACT_FIELD_TYPE"
    assert reverse["declared"] == "array" and reverse["actual"] == "object"


def test_generated_api_client_enforces_contract_field_types_at_runtime():
    """P1-06：FS_API.call 客户端按契约类型拒绝数组/对象映射混用。"""
    catalog = frontend_contract.action_catalog(_contract_with_poster("object"))
    script = frontend_contract.render_api_client(catalog)
    assert "typeErrors" in script and "Array.isArray" in script
    assert "字段类型不符" in script
    from backend.execution.frontend_lint import js_source_issue
    assert js_source_issue("frontend/api-client.js", script) is None


def test_executescript_is_rejected_inside_transaction_bound_module():
    """P1-08：共享事务中调用 executescript 提前提交外层事务，必须在提交时拦截。"""
    violating = (
        "def save_poster(conn, payload):\n"
        "    conn.executescript(\"DELETE FROM posters; INSERT INTO posters VALUES ('1');\")\n"
    )
    issues = contract_check.all_violations(violating, {"kind": "python"}, frozen_contract(), "core")
    assert [item["code"] for item in issues] == ["CONTRACT_TRANSACTION_SCRIPT"]
    assert "事务" in issues[0]["message"]

    allowed = (
        "def save_poster(conn, payload):\n"
        "    conn.execute(\"INSERT INTO posters (id) VALUES (?)\", (payload['id'],))\n"
    )
    assert contract_check.all_violations(allowed, {"kind": "python"}, frozen_contract(), "core") == []


def test_test_fixture_key_mismatch_with_implementation_is_detected():
    """P1-09：测试写「影片名」而实现解析「片名」时判定为测试与实现不一致。"""
    impl = {"film_csv.py": "def parse(row):\n    return row.get('片名')\n\ndef normalize(record):\n"
                          "    return {'片名': record['片名']}\n"}
    bad_test = {"test_film_csv.py": "def test_parse():\n    data = {'影片名': '流浪地球'}\n"
                                   "    assert data['影片名'] == '流浪地球'\n"}
    issues = test_consistency.mismatches(impl, bad_test)
    assert len(issues) == 1
    assert issues[0]["test_key"] == "影片名"
    assert issues[0]["implementation_keys"] == ["片名"]

    aligned = {"test_film_csv.py": "def test_parse():\n    data = {'片名': '流浪地球'}\n"
                                  "    assert data['片名'] == '流浪地球'\n"}
    assert test_consistency.mismatches(impl, aligned) == []
    # 普通复数/下划线写法差异不算不一致。
    assert test_consistency.mismatches({"store.py": "def read(row):\n    return row.get('order_id')\n"},
                                       {"test_store.py": "def test_read():\n    return {'orderId': '1'}\n"}) == []


def test_assembly_test_consistency_check_maps_nodes_and_layer(tmp_path):
    (tmp_path / "film_csv.py").write_text("def parse(row):\n    return row.get('片名')\n", encoding="utf-8")
    (tmp_path / "test_film_csv.py").write_text(
        "def test_parse():\n    data = {'影片名': '流浪地球'}\n    assert data['影片名']\n", encoding="utf-8")
    entries = [{"node_id": "logic", "target_path": "film_csv.py"},
               {"node_id": "tests", "target_path": "test_film_csv.py"}]
    checks = test_consistency.check_root(tmp_path, entries, package_files={"core": ["film_csv.py"]})
    assert checks and checks[0]["status"] == "FAIL"
    assert checks[0]["case_id"] == "tests:consistency" and checks[0]["code"] == "TEST_IMPLEMENTATION_KEY_MISMATCH"
    assert checks[0]["node_ids"] == ["logic", "tests"]
    assert acceptance.layer_of(checks[0]["case_id"]) == "L3"


def test_host_integration_requirement_adds_embeddable_component_gate():
    """P1-10：要求嵌入宿主页面时必须暴露 FS_COMPONENT.mount，不能只给独立弹窗。"""
    content = {"product_name": "影院海报管理", "background": "在现有影院管理系统中嵌入海报编辑表单片段",
               "requirements": [{"id": "R1", "text": "海报编辑界面作为表单片段集成到宿主现有页面，支持上传多张图片"}],
               "delivery_requirements": ["交付 Web 界面"]}
    ui = ui_requirements.ui_design_context(content)
    assert ui["required"] is True
    assert ui["host_integration"]["required"] is True
    assert "FS_COMPONENT" in frontend_design.frontend_design_guidance(ui)

    standalone = _TmpProject("document.addEventListener('click', function () {});").html
    missing = frontend_project.embed_contract_issue(standalone, ui_design=ui)
    assert missing and missing["code"] == "FRONTEND_EMBED_API_MISSING"

    component_script = (
        "window.FS_COMPONENT = { mount: function (container, options) { container.textContent = 'ok'; "
        "return { unmount: function () { container.textContent = ''; } }; }, unmount: function () {} };"
    )
    embedded = _TmpProject(component_script).html
    assert frontend_project.embed_contract_issue(embedded, ui_design=ui) is None
    # 未要求宿主集成时不施加该约束。
    plain = ui_requirements.ui_design_context({"product_name": "订单系统", "background": "独立网页应用",
                                               "delivery_requirements": ["交付 Web 界面"]})
    assert plain["host_integration"]["required"] is False
    assert frontend_project.embed_contract_issue(standalone, ui_design=plain) is None

    issue = real_runtime._inspect_content(standalone, {"kind": "html", "required_names": [],
                                                       "capabilities": [], "host_integration": True})
    assert issue and issue["code"] == "FRONTEND_EMBED_API_MISSING"


def test_host_repository_context_excerpt_is_captured_in_git_baseline(tmp_path, monkeypatch):
    """P1-07：Git 基线快照携带宿主角色/权限等只读上下文片段。"""
    from test_git_base_execution import git, ORIGINAL

    root = tmp_path / "host"
    root.mkdir()
    git(root, "init", "--quiet")
    git(root, "config", "core.autocrlf", "false")
    git(root, "config", "user.email", "fixture@example.test")
    git(root, "config", "user.name", "Fixture")
    (root / "src").mkdir()
    (root / "src" / "logic.py").write_bytes(ORIGINAL)
    (root / "src" / "roles.py").write_text(
        "ROLE_ADMIN = 'cinema_admin'\nROLE_STAFF = 'cinema_staff'\n\ndef can_refund(role):\n"
        "    return role == ROLE_ADMIN\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "--quiet", "-m", "init")

    baseline = git_base._capture({"sample": root}, "sample", [
        {"node_id": "work", "output_port": "patch", "path": "src/logic.py"}], "")
    context = baseline.context()
    assert context and context[0]["path"] == "src/roles.py"
    assert "cinema_admin" in context[0]["excerpt"]
    assert context[0]["sha256"]
    # 同一 HEAD 重新校验得到一致快照（上下文确定性）。
    verified = git_base.verify({"sample": root}, baseline.snapshot, "")
    assert verified.context() == context
    # 上下文只读片段不会混入节点可写输入。
    assert "roles.py" not in [items["path"] for items in verified.snapshot["files"]]


def test_host_project_context_reaches_model_prompt_and_task():
    """P1-07：task_context.host_project 注入任务数据与系统提示。"""
    from types import SimpleNamespace
    from backend.execution.real_runtime import HOST_CONTEXT_GUIDANCE, execute_real_node
    from backend.execution.runtime import prepare_workspace
    from pathlib import Path
    import tempfile

    captured = {}

    class Provider:
        model = "deepseek-chat"

        def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
            captured["messages"] = messages
            captured["tools"] = tools
            return SimpleNamespace(text="", calls=(), input_tokens=40, output_tokens=10, total_tokens=50,
                                   finish_reason="stop")

    node = {
        "node_id": "work", "kind": "agent", "title": "work", "objective": "实现权限校验",
        "acceptance_criteria": ["通过"], "requirement_refs": ["R-1"], "source_task_id": "T1",
        "output_ports": [{"id": "patch", "required": True, "description": "权限补丁"}],
        "task_context": {"package_id": "core",
                         "host_project": {"repository_id": "sample", "context": [
                             {"path": "src/roles.py", "excerpt": "ROLE_ADMIN = 'cinema_admin'"}]}},
    }
    budget = {"model_calls": 3, "tool_calls": 5, "total_tokens": 8000, "output_tokens": 256,
              "duration_seconds": 30, "max_repairs": 1}
    with tempfile.TemporaryDirectory() as directory:
        from uuid import uuid4
        workspace = prepare_workspace(Path(directory) / "runs", str(uuid4()))
        try:
            real_runtime.execute_real_node(
                workspace, node=node, source={"project_id": "p1"},
                requirements={"R-1": {"id": "R-1", "text": "权限校验"}}, input_artifacts=[],
                emit=lambda *args, **kwargs: None, provider=Provider(), budget=budget,
                check={"kind": "python", "required_names": []}, cancelled=lambda: False)
        except Exception:
            pass  # 只验证提示词与任务数据注入；未提交产物导致的宿主失败无关。
    system = captured["messages"][0]["content"]
    task = json.loads(captured["messages"][1]["content"])
    assert HOST_CONTEXT_GUIDANCE in system
    assert task["engineering_context"]["host_project"]["context"][0]["excerpt"].startswith("ROLE_ADMIN")


def test_delivery_acceptance_failure_records_failed_repair_tasks_and_rework_targets(tmp_path, monkeypatch):
    """P1-11：交付验收失败后返工台账/修复任务/验收结论保持自洽，不留悬空失败。"""
    from threading import Event
    import backend.execution.service as service_module
    from backend.execution import journal
    from test_layered_acceptance_loop import _workflow_loop_service

    service, store, binding, run = _workflow_loop_service(tmp_path)
    binding["ir"]["source"]["workflow_revision_id"] = "wf1"
    service._verify_binding = lambda conn, run_row: binding
    report = acceptance.assess(
        [{"case_id": "L1:source", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "L3:functional", "status": "FAIL", "code": "L3_FUNCTIONAL_FAILED",
          "stderr_tail": "assert 影片名 == 片名", "module": "api", "node_ids": ["dev"]},
         {"case_id": "L4:http", "status": "PASS"}],
        [{"target_path": "logic.py"}], delivery=True)
    assert report["status"] == "FAILED" and report["failed_layers"] == ["L3"]

    def fake_manifest(*args, **kwargs):
        return {"manifest_hash": "sha256:" + "a" * 64, "acceptance": report}

    def artifact(node_id, deliverable_id):
        return {"id": f"{node_id}-{deliverable_id}", "node_id": node_id,
                "deliverable_id": deliverable_id, "path": f"{node_id}-{deliverable_id}.py",
                "sha256": "0" * 64, "size_bytes": 1}

    def fake_execute_node(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        node_id = ir_node["node_id"]
        produced = []
        if node_id == "dev":
            produced = [artifact("dev", "patch")]
        elif node_id == "check":
            produced = [artifact("check", "report")]
        with store._write() as conn:
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' WHERE run_id='run-1' AND node_id=?", (node_id,))
            for item in produced:
                conn.execute("INSERT OR REPLACE INTO execution_evidence "
                             "(id,run_id,node_id,deliverable_id,path,sha256,size_bytes) VALUES (?,?,?,?,?,?,?)",
                             (item["id"], "run-1", node_id, item["deliverable_id"], item["path"],
                              item["sha256"], item["size_bytes"]))
        return produced, "success"

    monkeypatch.setattr(service, "_execute_node", fake_execute_node)
    monkeypatch.setattr(service_module.delivery_manifest, "create", fake_manifest)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    with store.connect() as conn:
        done = journal.require_run(conn, "p1", "run-1")
        row = conn.execute("SELECT * FROM execution_rework WHERE run_id='run-1' AND attempt=1").fetchone()
        tasks = service._repair_tasks(conn, "run-1")
        saved = journal.acceptance_record(conn, "run-1")
        events = [json.loads(item["body_json"]) for item in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert done["status"] == "FAILED" and done["error_code"] == "ACCEPTANCE_FAILED"
    assert saved["status"] == "FAILED" and saved["attempt"] == 1
    # 返工台账必须记录定向返工节点（dev），修复任务必须以 FAILED 收口而不是遗留 OPEN/RESOLVED。
    assert json.loads(row["nodes_json"]) == ["dev"]
    assert tasks and all(task["status"] == "FAILED" for task in tasks)
    assert any(task["layer"] == "L3" and task["node_id"] == "dev" for task in tasks)
    assert any(event["type"] == "repair.diagnosed" for event in events)
    assert "run.succeeded" not in [event["type"] for event in events]
