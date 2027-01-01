"""五层验收（L1–L5）与自动修复回归闭环的宿主回归测试。"""

import hashlib
import json
from pathlib import Path
import textwrap
import zipfile

import pytest

from backend.execution import (acceptance, assembly_verify, delivery_build, delivery_manifest, interface_check,
                               journal, repair, security_check, service_probe, verification_agent)
from backend.execution.delivery_profile import HTTP_CHECK_TOOL
from backend.execution.service import ExecutionService
from backend.platform.storage import SQLiteStore
from spec_handoff import content_hash
from test_engineering_contract import frozen_contract


def test_layer_mapping_and_five_layer_report_requires_every_applicable_layer(monkeypatch):
    entries = [{"node_id": "core", "target_path": "core.py"},
               {"node_id": "api", "target_path": "api.py"},
               {"node_id": "tests", "target_path": "tests/test_core.py"}]
    assert acceptance.layer_of("compile") == "L1"
    assert acceptance.layer_of("cold:unittest") == "L3"
    assert acceptance.layer_of("contract:module") == "L2"
    assert acceptance.layer_of("service:startup") == "L4"
    assert acceptance.layer_of("api:POST:/api/orders") == "L4"
    assert acceptance.layer_of("browser:frontend", "BROWSER") == "L5"
    assert acceptance.applicability(entries, contract=frozen_contract(), service_entry=True) == {
        "L1": True, "L2": True, "L3": True, "L4": True, "L5": False}

    passed = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"},
         {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"},
         {"case_id": "service:startup", "status": "PASS"}],
        entries, contract=frozen_contract(), service_entry=True)
    assert passed["status"] == "PASSED" and passed["highest_passed_layer"] == "L4"
    assert [layer["id"] for layer in passed["layers"] if layer["status"] == "N/A"] == ["L5"]

    # L4 接口失败：失败层级与失败模块都被宿主记录。
    failed = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"},
         {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"},
         {"case_id": "api:POST:/api/orders", "status": "FAIL", "module": "api",
          "stderr_tail": "POST /api/orders 返回 500"}],
        entries, contract=frozen_contract(), service_entry=True)
    assert failed["status"] == "FAILED" and failed["failed_layer"] == "L4"
    assert failed["failed_layers"] == ["L4"] and failed["failed_modules"] == ["api"]

    # 有软件交付面却没有单元测试时 L3 不能算通过。
    no_tests = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"},
         {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "NOT_RUN", "stderr_tail": "NO_TEST_FILES"}],
        entries, contract=frozen_contract(), service_entry=True)
    assert no_tests["status"] == "FAILED" and no_tests["failed_layers"][0] == "L3"
    assert acceptance.failure_checks(no_tests)[0]["code"] == "L3_TESTS_MISSING"

    # 纯数据产物只要求 L1，不会被误伤。
    data_only = acceptance.assess([{"case_id": "compile", "status": "PASS"}],
                                  [{"node_id": "n1", "target_path": "evidence.json"}])
    assert data_only["status"] == "PASSED"
    assert data_only["highest_passed_layer"] == "L1"

    # 前端存在但浏览器不可用时默认阻断 L5；显式允许后才记为 SKIPPED，不伪装 PASS。
    monkeypatch.delenv(acceptance.BROWSER_SKIP_ENV, raising=False)
    strict = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"}],
        [{"node_id": "ui", "target_path": "frontend.html"}],
        browser_state="skipped", browser_reason="node_unavailable")
    assert strict["status"] == "FAILED" and strict["failed_layer"] == "L5"
    assert acceptance.failure_checks(strict)[0]["code"] == "L5_BROWSER_UNAVAILABLE"
    monkeypatch.setenv(acceptance.BROWSER_SKIP_ENV, "1")
    skipped = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"}],
        [{"node_id": "ui", "target_path": "frontend.html"}],
        browser_state="skipped", browser_reason="node_unavailable")
    assert skipped["status"] == "PASSED"
    assert skipped["skipped_layers"] == ["L5"]
    assert skipped["layers"][-1]["status"] == "SKIPPED"


def test_import_and_interface_check_detects_broken_import_and_signature_mismatch(tmp_path):
    (tmp_path / "core.py").write_text(
        "def create_order(order_id, status):\n    return {'order_id': order_id, 'status': status}\n", encoding="utf-8")
    (tmp_path / "api.py").write_text(
        "import core\ndef handle(request):\n    return {'ok': True}\n", encoding="utf-8")
    entries = [{"node_id": "core", "target_path": "core.py"}, {"node_id": "api", "target_path": "api.py"}]
    files = {"core": ["core.py"], "api": ["api.py"]}
    passed = interface_check.check_imports(tmp_path, entries, contract=frozen_contract(), package_files=files)
    assert passed and passed[0]["status"] == "PASS"

    (tmp_path / "api.py").write_text(
        "import core\ndef handle(payload):\n    return core.create_order(payload, 'pending')\n", encoding="utf-8")
    failed = interface_check.check_imports(tmp_path, entries, contract=frozen_contract(), package_files=files)
    assert failed[0]["status"] == "FAIL" and failed[0]["code"] == "INTERFACE_SIGNATURE_MISMATCH"
    assert "api" in failed[0]["stderr_tail"]

    (tmp_path / "api.py").write_text("import missing_dependency\n", encoding="utf-8")
    broken = interface_check.check_imports(tmp_path, entries, contract=frozen_contract(), package_files=files)
    assert broken[0]["status"] == "FAIL" and "api.py" in broken[0]["stderr_tail"]



def test_assembled_contract_rule_scan_blocks_duplicate_table_and_reused_symbol(tmp_path):
    contract = frozen_contract()
    (tmp_path / "core.py").write_text(
        "def create_order(order_id, status):\n    return {'order_id': order_id, 'status': status}\n", encoding="utf-8")
    (tmp_path / "api.py").write_text(
        "import core\ndef handle(request):\n"
        "    conn = None\n    conn.execute('CREATE TABLE orders (id TEXT)')\n"
        "    return core.create_order('a', 'pending')\n", encoding="utf-8")
    checks = interface_check.check_contract_rules(
        tmp_path, contract=contract, package_files={"core": ["core.py"], "api": ["api.py"]})
    assert checks[0]["status"] == "FAIL"
    assert checks[0]["code"] == "CONTRACT_TABLE_OWNERSHIP" and checks[0]["module"] == "api"
    assert "api.py" in checks[0]["stderr_tail"]

    (tmp_path / "api.py").write_text(
        "import core\ndef create_order(order_id, status):\n    return {}\n"
        "def handle(request):\n    return core.create_order('a', 'pending')\n", encoding="utf-8")
    duplicate = interface_check.check_contract_rules(
        tmp_path, contract=contract, package_files={"core": ["core.py"], "api": ["api.py"]})
    assert duplicate[0]["status"] == "FAIL" and duplicate[0]["code"] == "CONTRACT_INTERFACE_DUPLICATE"


def test_cold_verification_runs_nested_test_directories(tmp_path):
    project = tmp_path / "project"
    (project / "tests").mkdir(parents=True)
    (project / "core.py").write_text("def ok():\n    return True\n", encoding="utf-8")
    (project / "tests" / "test_core.py").write_text(
        "import unittest\nimport core\nclass T(unittest.TestCase):\n"
        "    def test_ok(self):\n        self.assertTrue(core.ok())\n", encoding="utf-8")
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in ("core.py", "tests/test_core.py"):
            bundle.write(project / name, name)
    results = assembly_verify.cold_run(archive, tmp_path / "cold")
    nested = [item for item in results if item["case_id"] == "cold:unittest:tests"]
    assert nested and nested[0]["status"] == "PASS"

def test_service_probe_starts_http_service_and_locates_failing_api_module(tmp_path):
    served = tmp_path / "server.py"
    served.write_text(textwrap.dedent('''
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path == "/health":
                    self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}'); return
                if self.path == "/":
                    self.send_response(200); self.end_headers(); self.wfile.write(b'<form id="app"></form>'); return
                self.send_response(404); self.end_headers()
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0")); self.rfile.read(length)
                if self.path == "/api/orders":
                    code = 500 if FAIL_ORDERS else 200
                    self.send_response(code); self.end_headers(); self.wfile.write(b'{"ok":true}'); return
                self.send_response(404); self.end_headers()

        FAIL_ORDERS = True
        if __name__ == "__main__":
            HTTPServer(("127.0.0.1", 18091), Handler).serve_forever()
    ''').lstrip(), encoding="utf-8")
    entries = [{"node_id": "api", "target_path": "server.py"}]
    checks = service_probe.probe_service(tmp_path, entries, contract=frozen_contract())
    by_id = {item["case_id"]: item for item in checks}
    assert by_id["service:startup"]["status"] == "PASS"
    assert by_id["api:health"]["status"] == "PASS"
    failure = by_id["api:POST:/api/orders"]
    assert failure["status"] == "FAIL" and failure["code"] == "API_ENDPOINT_ERROR"
    assert failure["module"] == "api"

    served.write_text(served.read_text(encoding="utf-8").replace("FAIL_ORDERS = True", "FAIL_ORDERS = False"),
                      encoding="utf-8")
    passed = service_probe.probe_service(tmp_path, entries, contract=frozen_contract())
    assert all(item["status"] == "PASS" for item in passed)


def test_delivery_http_check_uses_real_http_transport(tmp_path):
    source = b"def handle(state, request):\n    return {'state': state, 'result': {'ok': True}}\n"
    cases = [{"id": "C1", "requirement_ids": ["R1"],
              "steps": [{"request": {"action": "x"}, "expected": {"ok": True}}]}]
    app = delivery_build._app({"logic.py": source})
    events = []
    report, code = delivery_build._run(tmp_path, HTTP_CHECK_TOOL, app, cases,
                                       lambda *event: events.append(event), lambda: False, "")
    assert code == 0 and report["transport"] == "http"
    assert report["checks"] == [{"case_id": "C1", "steps": 1, "status": "PASS"}]

    wrong = [{"id": "C2", "requirement_ids": ["R1"],
              "steps": [{"request": {"action": "x"}, "expected": {"ok": False}}]}]
    failed, exit_code = delivery_build._run(tmp_path, HTTP_CHECK_TOOL, app, wrong,
                                            lambda *event: events.append(event), lambda: False, "")
    assert exit_code != 0 and failed["checks"][0]["failure"]["code"] == "VALUE_MISMATCH"
    assert failed["checks"][0]["failure"]["request_fields"] == ["action"]

    acceptance_report = delivery_build._delivery_acceptance(
        {}, {"logic.py": source}, browser_state="not_applicable", browser_reason=None,
        http_cases=report["checks"])
    assert acceptance_report["status"] == "PASSED"
    assert acceptance.layer_statuses(acceptance_report)["L4"] == "PASS"


def _write_project(root, *, fail_orders=False, include_tests=True):
    files = {
        "core.py": "def create_order(order_id, status):\n"
                   "    return {'order_id': order_id, 'status': status}\n",
        "api.py": "import core\ndef handle(request):\n    return core.create_order('a', 'pending')\n",
        "server.py": textwrap.dedent(f'''
            from http.server import BaseHTTPRequestHandler, HTTPServer

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass
                def do_GET(self):
                    if self.path == "/health":
                        self.send_response(200); self.end_headers(); self.wfile.write(b'{{"ok":true}}'); return
                    if self.path == "/":
                        self.send_response(200); self.end_headers()
                        self.wfile.write(b'<form id="app"></form>'); return
                    self.send_response(404); self.end_headers()
                def do_POST(self):
                    length = int(self.headers.get("Content-Length", "0")); self.rfile.read(length)
                    if self.path == "/api/orders":
                        code = 500 if {fail_orders} else 200
                        self.send_response(code); self.end_headers(); self.wfile.write(b'{{"ok":true}}'); return
                    self.send_response(404); self.end_headers()

            if __name__ == "__main__":
                HTTPServer(("127.0.0.1", 18092), Handler).serve_forever()
        ''').lstrip(),
    }
    if include_tests:
        files["tests/test_core.py"] = textwrap.dedent('''
            import unittest
            import core

            class CoreTest(unittest.TestCase):
                def test_create_order(self):
                    self.assertEqual(core.create_order("a", "pending")["order_id"], "a")
        ''').lstrip()
    return files


def _harness(tmp_path, files, *, binding_nodes=None, spec_content=None):
    root = tmp_path / "storage"
    store = SQLiteStore(root / "db.sqlite")
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(Path(__file__).resolve().parents[1].joinpath(
            "backend", "execution", "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
    workspace = root / "run-1"
    workspace.mkdir(parents=True)
    contract = frozen_contract()
    node_of = {"core.py": "core", "api.py": "api", "server.py": "srv",
               "tests/test_core.py": "tests"}
    with store.connect() as conn:
        for node_id in sorted(set(node_of.values())):
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES (?,?,?,?,?,?)", ("run-1", node_id, "s", node_id, "agent", "SUCCEEDED"))
        for index, (target, text) in enumerate(files.items()):
            data = text.encode("utf-8")
            flat = target.rsplit("/", 1)[-1]
            (workspace / flat).write_bytes(data)
            conn.execute("INSERT INTO execution_evidence VALUES (?,?,?,?,?,?,?)",
                         (f"e{index}", "run-1", node_of[target], "out", flat,
                          hashlib.sha256(data).hexdigest(), len(data)))
    nodes = binding_nodes or [
        {"node_id": "core", "task_context": {"package_id": "core", "engineering_contract": contract},
         "output_ports": [{"id": "out", "target_path": "core.py"}]},
        {"node_id": "api", "task_context": {"package_id": "api"},
         "output_ports": [{"id": "out", "target_path": "api.py"}]},
        {"node_id": "srv", "task_context": {}, "output_ports": [{"id": "out", "target_path": "server.py"}]},
        {"node_id": "tests", "task_context": {}, "output_ports": [{"id": "out", "target_path": "tests/test_core.py"}]},
    ]
    binding = {"ir": {"nodes": nodes, "control_edges": [], "data_bindings": []}}
    service = ExecutionService(store, None, None, enabled=True)
    service.root = root
    with store.connect() as conn:
        run = journal.require_run(conn, "p1", "run-1")
    return service, store, root, workspace, binding, run, contract


def test_assembly_verification_runs_all_four_non_browser_layers_and_locates_failed_module(tmp_path):
    files = _write_project(tmp_path / "proj", fail_orders=True)
    service, store, root, workspace, binding, run, contract = _harness(tmp_path, files)
    outcome = service._assemble_and_verify_strict(run, binding, workspace, False, attempt=1)
    report = outcome["acceptance"]
    assert outcome["status"] == "FAILED"
    assert acceptance.layer_statuses(report)["L1"] == "PASS"
    assert acceptance.layer_statuses(report)["L2"] == "PASS"
    assert acceptance.layer_statuses(report)["L3"] == "PASS"
    assert acceptance.layer_statuses(report)["L4"] == "FAIL"
    assert report["failed_layer"] == "L4" and report["failed_modules"] == ["api"]
    assert "api" in outcome["node_ids"]

    tasks = repair.build_tasks(2, outcome["checks"], outcome["entries"], binding=binding,
                               contract=contract, acceptance_report=report)
    assert tasks and tasks[0]["layer"] == "L4" and tasks[0]["node_id"] == "api"
    assert tasks[0]["module"] == "api" and tasks[0]["code"] == "API_ENDPOINT_ERROR"

    # 修复 server.py 后同一组装目录下所有已交付层通过。
    fixed = _write_project(tmp_path / "fixed", fail_orders=False)
    (root / "run-1" / "server.py").write_bytes(fixed["server.py"].encode("utf-8"))
    data = fixed["server.py"].encode("utf-8")
    with store.connect() as conn:
        conn.execute("UPDATE execution_evidence SET sha256=?,size_bytes=? WHERE run_id='run-1' AND deliverable_id='out' "
                     "AND node_id='srv'", (hashlib.sha256(data).hexdigest(), len(data)))
    passed = service._assemble_and_verify_strict(run, binding, workspace, False, attempt=2)
    assert passed["status"] == "PASSED", acceptance.summarize_layers(passed["acceptance"])
    assert acceptance.layer_statuses(passed["acceptance"])["L4"] == "PASS"


def test_missing_tests_blocks_success_and_generates_repair_task(tmp_path):
    files = _write_project(tmp_path / "proj", include_tests=False)
    service, store, root, workspace, binding, run, contract = _harness(tmp_path, files)
    outcome = service._assemble_and_verify_strict(run, binding, workspace, False, attempt=1)
    report = outcome["acceptance"]
    assert outcome["status"] == "FAILED"
    assert report["failed_layers"] == ["L3"]
    assert any(item["code"] == "L3_TESTS_MISSING" for item in acceptance.failure_checks(report))
    assert any(item.get("status") == "FAIL" and item.get("code") == "L3_TESTS_MISSING"
               for item in outcome["checks"])
    assert outcome["node_ids"]


class _Specs:
    def get(self, project_id, spec_id):
        content = {"requirements": []}
        return {"content": content, "content_hash": content_hash(content)}


class _Services:
    def __init__(self):
        self.specs = _Specs()


def _loop_service(tmp_path):
    store = SQLiteStore(tmp_path / "loop.sqlite")
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(Path(__file__).resolve().parents[1].joinpath(
            "backend", "execution", "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
    service = ExecutionService(store, _Services(), None, enabled=True)
    service.root = tmp_path / "runs"
    service._require_current = lambda *args, **kwargs: None
    buttons = {"nodes": [
        {"node_id": "n1", "kind": "agent", "stage_id": "s", "title": "n1", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": [], "task_context": {"package_id": "api"}},
        {"node_id": "n2", "kind": "agent", "stage_id": "s", "title": "n2", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": [], "task_context": {"package_id": "ui"}},
    ], "control_edges": [{"from": "n1", "to": "n2"}], "data_bindings": [],
        "stages": [{"gate": None, "node_ids": ["n1", "n2"], "stage_id": "s"}],
        "resource_bindings": [{"binding_id": "r", "profile_revision": "p", "budget": {}}],
        "source": {"project_id": "p1", "spec_revision_id": "s1", "spec_hash": content_hash({"requirements": []}),
                   "origin_mode": "REAL", "plan_revision_id": "pl1", "plan_hash": "h", "package_hash": "x"}}
    binding = {"ir": buttons, "configuration": {"profile_revision": "p", "base_snapshot": {"kind": "empty_directory"}}}
    with store.connect() as conn:
        run = journal.require_run(conn, "p1", "run-1")
        conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                     "VALUES ('run-1','n1','s','n1','agent','SUCCEEDED')")
        conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                     "VALUES ('run-1','n2','s','n2','agent','SUCCEEDED')")
    return service, store, binding, run


def test_execute_loop_diagnoses_repairs_targeted_nodes_and_runs_full_regression(tmp_path, monkeypatch):
    service, store, binding, run = _loop_service(tmp_path)
    from threading import Event
    import backend.execution.service as service_module

    reports = []
    failed_report = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"},
         {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"},
         {"case_id": "api:POST:/api/orders", "status": "FAIL", "module": "api",
          "stderr_tail": "POST /api/orders 返回 500"},
         {"case_id": "browser:frontend", "status": "PASS"}],
        [{"node_id": "n1", "target_path": "api.py"}, {"node_id": "n2", "target_path": "frontend.html"}],
        contract=frozen_contract(), service_entry=True)
    passed_report = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"}, {"case_id": "api:POST:/api/orders", "status": "PASS"},
         {"case_id": "browser:frontend", "status": "PASS"}],
        [{"node_id": "n1", "target_path": "api.py"}, {"node_id": "n2", "target_path": "frontend.html"}],
        contract=frozen_contract(), service_entry=True)
    outcomes = [
        {"status": "FAILED", "signature": "sig-1", "checks": [
            {"case_id": "api:POST:/api/orders", "status": "FAIL", "layer": "L4",
             "stderr_tail": "POST /api/orders 返回 500", "module": "api"}],
         "issues": [], "node_ids": ["n1"],
         "entries": [{"node_id": "n1", "target_path": "api.py"}, {"node_id": "n2", "target_path": "frontend.html"}],
         "acceptance": failed_report, "agent": None},
        {"status": "PASSED", "signature": "sig-2", "checks": [], "issues": [], "node_ids": [],
         "entries": [{"node_id": "n1", "target_path": "api.py"}, {"node_id": "n2", "target_path": "frontend.html"}],
         "acceptance": passed_report, "agent": None},
    ]

    def fake_verify(run_, binding_, workspace_, isolated_, attempt=1):
        reports.append(attempt)
        if attempt > 1:
            # 返工轮会撤回目标节点旧证据，真实执行会把它们重新跑到 SUCCEEDED。
            with store._write() as conn:
                conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' "
                             "WHERE run_id='run-1' AND node_id IN ('n1','n2')")
        return outcomes[attempt - 1]

    monkeypatch.setattr(service, "_assemble_and_verify", fake_verify)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    monkeypatch.setattr(service_module, "execute_graph", lambda *args, **kwargs: [])
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    assert reports == [1, 2]

    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
        tasks = service._repair_tasks(conn, "run-1")
        saved = journal.acceptance_record(conn, "run-1")
    assert state["status"] == "SUCCEEDED" and state["error_code"] is None
    assert "L4" not in acceptance.progress_payload(saved)["failed_layers"]
    kinds = [event["type"] for event in events]
    assert "repair.diagnosed" in kinds and "repair.task.created" in kinds and "repair.started" in kinds
    assert "regression.started" in kinds and "regression.completed" in kinds and "acceptance.completed" in kinds
    assert any(event["type"] == "repair.task.created" and event["payload"]["module"] == "api" for event in events)
    assert [task["attempt"] for task in tasks] == [2]
    assert tasks[0]["node_id"] == "n1" and tasks[0]["status"] == "RESOLVED"
    # 只有 api 节点被返工；仅经控制边相连且已成功的 frontend 节点不再被拖入返工。
    assert any(event["type"] == "rework.started" and event["payload"]["nodes"] == 1
               and event["payload"]["scope"] == ["n1"] for event in events)


def test_failed_acceptance_marks_run_failed_instead_of_success(tmp_path, monkeypatch):
    service, store, binding, run = _loop_service(tmp_path)
    from threading import Event
    import backend.execution.service as service_module

    failed_report = acceptance.failure_report("SERVICE_START_FAILED", "服务无法启动", layer="L4")
    outcome = {"status": "FAILED", "signature": "sig-x", "checks": [
        {"case_id": "service:startup", "status": "FAIL", "layer": "L4",
         "stderr_tail": "服务无法启动", "node_ids": ["n1"]}],
        "issues": [], "node_ids": ["n1"], "entries": [{"node_id": "n1", "target_path": "api.py"}],
        "acceptance": failed_report, "agent": None}
    monkeypatch.setenv("FLOWSTUDIO_DELIVERY_ATTEMPTS", "1")
    monkeypatch.setattr(service, "_assemble_and_verify", lambda *args, **kwargs: outcome)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    monkeypatch.setattr(service_module, "execute_graph", lambda *args, **kwargs: [])
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        tasks = service._repair_tasks(conn, "run-1")
        saved = journal.acceptance_record(conn, "run-1")
    assert state["status"] == "FAILED" and state["error_code"] == "ACCEPTANCE_FAILED"
    assert saved["status"] == "FAILED" and saved["failed_layer"] == "L4"
    assert tasks and tasks[0]["status"] == "FAILED" and tasks[0]["layer"] == "L4"


def test_security_scan_blocks_plaintext_password_and_accepts_hashing():
    plain = {
        "users.py": "def register(store, name, password):\n"
                    "    store[name] = {'password': password}\n    return store\n",
        "api.py": "def login(request, store):\n"
                  "    return store.get(request['name'], {}).get('password') == request['password']\n",
    }
    issues = security_check.check_sources(plain, package_files={"users": ["users.py"], "api": ["api.py"]})
    assert issues and issues[0]["code"] == "SECURITY_PASSWORD_PLAINTEXT"
    assert {item["module"] for item in issues} == {"users", "api"}
    check = security_check.check_dict(plain)
    assert check["status"] == "FAIL" and acceptance.layer_of(check["case_id"]) == "L2"
    hashed = {
        "users.py": "import hashlib\nimport hmac\n\n"
                    "def register(store, name, password):\n"
                    "    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), b'salt', 1000).hex()\n"
                    "    store[name] = {'password_hash': digest}\n    return store\n",
    }
    assert security_check.check_sources(hashed) == []


def test_high_risk_criteria_auto_enable_independent_verification_agent():
    provider = object()
    high = {"ir": {"nodes": [{"node_id": "T1", "objective": "用户注册与登录",
                              "acceptance_criteria": ["密码必须哈希存储，权限按角色划分"]}]}}
    simple = {"ir": {"nodes": [{"node_id": "T1", "objective": "保存待办",
                                "acceptance_criteria": ["点击新增后显示待办"]}]}}
    assert verification_agent.high_risk(high) and not verification_agent.high_risk(simple)
    assert verification_agent.enabled("", provider, high) is True
    assert verification_agent.enabled("", provider, simple) is False
    assert verification_agent.enabled("0", provider, high) is False
    assert verification_agent.enabled("1", provider, simple) is True


def test_workflow_check_failure_auto_repairs_source_nodes_and_regresses(tmp_path, monkeypatch):
    service, store, binding, run = _workflow_loop_service(tmp_path)
    from threading import Event
    import backend.execution.service as service_module

    passed_report = acceptance.assess(
        [{"case_id": "L1:source", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "L3:functional", "status": "PASS"}, {"case_id": "L4:http", "status": "PASS"}],
        [{"target_path": "logic.py"}], delivery=True)
    manifest = {"manifest_hash": "sha256:" + "a" * 64, "acceptance": passed_report}
    check_calls = {"count": 0}

    def artifact(node_id, deliverable_id):
        return {"id": f"{node_id}-{deliverable_id}", "node_id": node_id,
                "deliverable_id": deliverable_id, "path": f"{node_id}-{deliverable_id}.py",
                "sha256": "0" * 64, "size_bytes": 1}

    def mark_success(node_id, artifacts):
        with store._write() as conn:
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' "
                         "WHERE run_id='run-1' AND node_id=?", (node_id,))
            for item in artifacts:
                conn.execute("INSERT OR REPLACE INTO execution_evidence "
                             "(id,run_id,node_id,deliverable_id,path,sha256,size_bytes) VALUES (?,?,?,?,?,?,?)",
                             (item["id"], "run-1", node_id, item["deliverable_id"], item["path"],
                              item["sha256"], item["size_bytes"]))

    def fake_execute_node(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        node_id = ir_node["node_id"]
        if node_id == "check":
            check_calls["count"] += 1
            if check_calls["count"] == 1:
                with store._write() as conn:
                    conn.execute("UPDATE execution_nodes SET status='RUNNING' "
                                 "WHERE run_id='run-1' AND node_id='check'")
                raise service_module.ExecutionFailure("PYTHON_HTTP_TEST_FAILED", {
                    "checks": [{"case_id": "C1", "code": "VALUE_MISMATCH", "step": 1,
                                "expected": {"ok": True}, "actual": {"ok": False}}]})
            mark_success(node_id, [artifact("check", "report")])
            return [artifact("check", "report")], "success"
        if node_id == "dev":
            mark_success(node_id, [artifact("dev", "patch")])
            return [artifact("dev", "patch")], "success"
        mark_success(node_id, [])
        return [], "success"

    monkeypatch.setattr(service, "_execute_node", fake_execute_node)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    monkeypatch.setattr(service_module.delivery_manifest, "create", lambda *args, **kwargs: manifest)
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
        tasks = service._repair_tasks(conn, "run-1")
        saved = journal.acceptance_record(conn, "run-1")
    assert check_calls["count"] == 2
    assert state["status"] == "SUCCEEDED" and saved["status"] == "PASSED"
    kinds = [event["type"] for event in events]
    assert "repair.diagnosed" in kinds and "repair.task.created" in kinds and "repair.started" in kinds
    assert "regression.started" in kinds and "regression.completed" in kinds
    assert [task["attempt"] for task in tasks] == [2]
    assert tasks[0]["node_id"] == "dev" and tasks[0]["module"] == "api" and tasks[0]["status"] == "RESOLVED"
    # 失败检查节点在自动返工前已收尾为可重新调度的 PENDING，而不是卡在 RUNNING。
    with store.connect() as conn:
        rows = {row["node_id"]: row["status"] for row in conn.execute(
            "SELECT node_id,status FROM execution_nodes WHERE run_id='run-1'")}
        attempts = [row["status"] for row in conn.execute(
            "SELECT status FROM execution_attempts WHERE run_id='run-1' AND node_id='check' ORDER BY rowid")]
    assert rows["check"] in {"SUCCEEDED", "PENDING"}
    assert "RUNNING" not in attempts


def _workflow_loop_service(tmp_path):
    store = SQLiteStore(tmp_path / "wf.sqlite")
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(Path(__file__).resolve().parents[1].joinpath(
            "backend", "execution", "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
    service = ExecutionService(store, _Services(), None, enabled=True)
    service.root = tmp_path / "runs"
    service._require_current = lambda *args, **kwargs: None
    nodes = [
        {"node_id": "entry", "kind": "start", "stage_id": "dev", "title": "entry", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
        {"node_id": "dev", "kind": "agent", "stage_id": "dev", "title": "dev", "output_ports": [{"id": "patch"}],
         "resource_binding_id": "r", "requirement_refs": [], "task_context": {"package_id": "api"}},
        {"node_id": "check", "kind": "tool", "stage_id": "verify", "title": "check", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
        {"node_id": "bundle", "kind": "build", "stage_id": "delivery", "title": "bundle", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
        {"node_id": "exit", "kind": "end", "stage_id": "delivery", "title": "exit", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
    ]
    ir = {
        "nodes": nodes,
        "control_edges": [{"from": "entry", "to": "dev", "on": "success"},
                          {"from": "dev", "to": "check", "on": "success"},
                          {"from": "check", "to": "bundle", "on": "success"},
                          {"from": "bundle", "to": "exit", "on": "success"}],
        "data_bindings": [
            {"from_node": "dev", "from_port": "patch", "to_node": "check", "to_port": "app",
             "type": "artifact_ref"},
            {"from_node": "check", "from_port": "report", "to_node": "bundle", "to_port": "verification",
             "type": "artifact_ref"},
        ],
        "stages": [{"stage_id": "dev", "node_ids": ["entry", "dev"], "gate": None},
                   {"stage_id": "verify", "node_ids": ["check"], "gate": None},
                   {"stage_id": "delivery", "node_ids": ["bundle", "exit"], "gate": None}],
        "resource_bindings": [{"binding_id": "r", "profile_revision": "p", "budget": {}}],
        "delivery": {"profile": "python-web/v1", "check_node_id": "check", "build_node_id": "bundle",
                     "sources": {"app": "logic.py"}, "cases": []},
        "source": {"project_id": "p1", "spec_revision_id": "s1",
                   "spec_hash": content_hash({"requirements": []}), "origin_mode": "REAL",
                   "plan_revision_id": "pl1", "plan_hash": "h", "package_hash": "x"},
    }
    binding = {"ir": ir, "configuration": {"profile_revision": "p", "base_snapshot": {"kind": "empty_directory"}}}
    with store.connect() as conn:
        run = journal.require_run(conn, "p1", "run-1")
        for node_id in ("entry", "dev", "check", "bundle", "exit"):
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES (?,?,?,?,?,?)", ("run-1", node_id, "dev", node_id,
                                                  next(n["kind"] for n in nodes if n["node_id"] == node_id),
                                                  "PENDING"))
    return service, store, binding, run


def _hard_failure_loop_service(tmp_path):
    store = SQLiteStore(tmp_path / "hard.sqlite")
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(Path(__file__).resolve().parents[1].joinpath(
            "backend", "execution", "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
    service = ExecutionService(store, _Services(), None, enabled=True)
    service.root = tmp_path / "runs"
    service._require_current = lambda *args, **kwargs: None
    nodes = [
        {"node_id": "entry", "kind": "start", "stage_id": "dev", "title": "entry", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
        {"node_id": "work", "kind": "agent", "stage_id": "dev", "title": "work", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
        {"node_id": "test", "kind": "agent", "stage_id": "verify", "title": "test", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
        {"node_id": "exit", "kind": "end", "stage_id": "delivery", "title": "exit", "output_ports": [],
         "resource_binding_id": "r", "requirement_refs": []},
    ]
    ir = {
        "nodes": nodes,
        "control_edges": [{"from": "entry", "to": "work", "on": "success"},
                          {"from": "work", "to": "test", "on": "success"},
                          {"from": "test", "to": "exit", "on": "success"}],
        "data_bindings": [],
        "stages": [{"stage_id": "dev", "node_ids": ["entry", "work"], "gate": None},
                   {"stage_id": "verify", "node_ids": ["test"], "gate": None},
                   {"stage_id": "delivery", "node_ids": ["exit"], "gate": None}],
        "resource_bindings": [{"binding_id": "r", "profile_revision": "p", "budget": {}}],
        "source": {"project_id": "p1", "spec_revision_id": "s1",
                   "spec_hash": content_hash({"requirements": []}), "origin_mode": "REAL",
                   "plan_revision_id": "pl1", "plan_hash": "h", "package_hash": "x",
                   "workflow_revision_id": "wf1"},
    }
    binding = {"ir": ir, "configuration": {"profile_revision": "p", "base_snapshot": {"kind": "empty_directory"}}}
    with store.connect() as conn:
        run = journal.require_run(conn, "p1", "run-1")
        for node in nodes:
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES (?,?,?,?,?,?)", ("run-1", node["node_id"], "dev", node["node_id"],
                                                  node["kind"], "PENDING"))
    return service, store, binding, run


def _fake_hard_node(store, fail_state):
    calls = []

    def fake(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        node_id = ir_node["node_id"]
        calls.append({"node_id": node_id, "previous_failures": kwargs.get("previous_failures")})
        if node_id == "work" and fail_state["budget_error"]:
            with store._write() as conn:
                row = conn.execute("SELECT status FROM execution_nodes WHERE run_id='run-1' AND node_id='work'").fetchone()
                if row["status"] == "PENDING":
                    conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id='run-1' AND node_id='work'")
                    conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) "
                                 "VALUES (?,?,?,?,?)", (f"work-attempt-{len(calls)}", "run-1", "work", "g", "RUNNING"))
            raise service_module.ExecutionFailure("MODEL_CALL_BUDGET_EXCEEDED")
        return [], "success"

    return calls, fake


def test_budget_failure_retry_reexecutes_failed_node_and_keeps_scope(tmp_path, monkeypatch):
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    calls, fake = _fake_hard_node(store, {"budget_error": False})
    fail_state = {"budget_error": True}
    calls2 = []
    def fake_node(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        node_id = ir_node["node_id"]
        calls2.append({"node_id": node_id, "previous_failures": kwargs.get("previous_failures")})
        if node_id == "work" and fail_state["budget_error"]:
            with store._write() as conn:
                row = conn.execute("SELECT status FROM execution_nodes WHERE run_id='run-1' AND node_id='work'").fetchone()
                if row["status"] == "PENDING":
                    conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id='run-1' AND node_id='work'")
                    conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) "
                                 "VALUES (?,?,?,?,?)", (f"work-attempt-{len(calls2)}", "run-1", "work", "g", "RUNNING"))
            raise service_module.ExecutionFailure("MODEL_CALL_BUDGET_EXCEEDED")
        with store._write() as conn:
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' "
                         "WHERE run_id='run-1' AND node_id=?", (node_id,))
            conn.execute("UPDATE execution_attempts SET status='SUCCEEDED' "
                         "WHERE run_id='run-1' AND node_id=? AND status='RUNNING'", (node_id,))
        return [], "success"

    accepted = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"}, {"case_id": "entry", "status": "PASS"}],
        [{"node_id": "work", "target_path": "work.py"}])
    monkeypatch.setattr(service, "_assemble_and_verify", lambda *a, **k: {
        "status": "PASSED", "signature": "ok", "checks": [], "issues": [], "node_ids": [],
        "entries": [], "acceptance": accepted, "agent": None})
    monkeypatch.setattr(service, "_execute_node", fake_node)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._verify_binding = lambda conn, run_row: binding
    try:
        service._execute(run, binding, Event())
        raise AssertionError("expected budget failure")
    except service_module.ExecutionFailure as error:
        service._fail(run, error.code)
    with store.connect() as conn:
        failed = journal.require_run(conn, "p1", "run-1")
        row = conn.execute("SELECT * FROM execution_rework WHERE run_id='run-1' AND attempt=1").fetchone()
    assert failed["status"] == "FAILED" and failed["error_code"] == "MODEL_CALL_BUDGET_EXCEEDED"
    assert json.loads(row["nodes_json"]) == ["work"]
    assert json.loads(row["failures_json"])["failures"][0]["stderr_tail"].startswith("MODEL_CALL_BUDGET_EXCEEDED")

    # 模拟界面重试：失败节点与下游阻塞节点重新进入执行，返工范围必须非空且失败节点真实重跑。
    fail_state["budget_error"] = False
    with store._write() as conn:
        service._retry(conn, failed, False)
        queued = journal.require_run(conn, "p1", "run-1")
        journal.update_run(conn, queued, "RUNNING")
        running = journal.require_run(conn, "p1", "run-1")
    service._execute(running, binding, Event())
    with store.connect() as conn:
        done = journal.require_run(conn, "p1", "run-1")
        events = [json.loads(item["body_json"]) for item in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
        tasks = service._repair_tasks(conn, "run-1")
    assert done["status"] == "SUCCEEDED"
    work_calls = [item for item in calls2 if item["node_id"] == "work"]
    assert len(work_calls) == 2
    assert work_calls[1]["previous_failures"]["rework_target"] is True
    assert work_calls[1]["previous_failures"]["failures"][0]["stderr_tail"].startswith("MODEL_CALL_BUDGET_EXCEEDED")
    started = [event for event in events if event["type"] == "rework.started" and event["payload"]["attempt"] == 2]
    assert started and started[0]["payload"]["nodes"] >= 2


def test_budget_failure_retry_still_failing_stays_failed(tmp_path, monkeypatch):
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    calls = []
    def fake_node(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        calls.append(ir_node["node_id"])
        if ir_node["node_id"] == "work":
            with store._write() as conn:
                row = conn.execute("SELECT status FROM execution_nodes WHERE run_id='run-1' AND node_id='work'").fetchone()
                if row["status"] == "PENDING":
                    conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id='run-1' AND node_id='work'")
                    conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) "
                                 "VALUES (?,?,?,?,?)", (f"work-attempt-{len(calls)}", "run-1", "work", "g", "RUNNING"))
            raise service_module.ExecutionFailure("MODEL_CALL_BUDGET_EXCEEDED")
        return [], "success"

    monkeypatch.setattr(service, "_execute_node", fake_node)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._verify_binding = lambda conn, run_row: binding
    try:
        service._execute(run, binding, Event())
    except service_module.ExecutionFailure as error:
        service._fail(run, error.code)
    with store.connect() as conn:
        failed = journal.require_run(conn, "p1", "run-1")
        service._retry(conn, failed, False)
        queued = journal.require_run(conn, "p1", "run-1")
        journal.update_run(conn, queued, "RUNNING")
        running = journal.require_run(conn, "p1", "run-1")
    try:
        service._execute(running, binding, Event())
    except service_module.ExecutionFailure as error:
        service._fail(running, error.code)
    with store.connect() as conn:
        done = journal.require_run(conn, "p1", "run-1")
        row2 = conn.execute("SELECT * FROM execution_rework WHERE run_id='run-1' AND attempt=2").fetchone()
    assert done["status"] == "FAILED" and done["error_code"] == "MODEL_CALL_BUDGET_EXCEEDED"
    assert calls.count("work") == 2
    assert json.loads(row2["nodes_json"]) == ["work"]
    assert "MODEL_CALL_BUDGET_EXCEEDED" in json.loads(row2["failures_json"])["failures"][0]["stderr_tail"]


def test_retry_when_no_rework_attempt_remains_fails_instead_of_succeeding(tmp_path, monkeypatch):
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    with store._write() as conn:
        conn.execute("INSERT INTO execution_rework (run_id,attempt,status,signature,failures_json,nodes_json,"
                     "created_at,updated_at) VALUES ('run-1',1,'EXHAUSTED','sig','[]','[\"work\"]','now','now')")
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    with store.connect() as conn:
        done = journal.require_run(conn, "p1", "run-1")
    assert done["status"] == "FAILED" and done["error_code"] == "REWORK_EXHAUSTED"


def test_legacy_empty_rework_scope_falls_back_to_runnable_nodes(tmp_path, monkeypatch):
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    with store._write() as conn:
        conn.execute("INSERT INTO execution_rework (run_id,attempt,status,signature,failures_json,nodes_json,"
                     "created_at,updated_at) VALUES ('run-1',1,'FAILED','sig','[]','[]','now','now')")
        conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' WHERE run_id='run-1' AND node_id='entry'")
        conn.execute("UPDATE execution_nodes SET status='PENDING' WHERE run_id='run-1' AND node_id='work'")
    monkeypatch.setattr(service, "_execute_node", lambda *args, **kwargs: ([], "success"))
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    with store.connect() as conn:
        events = [json.loads(item["body_json"]) for item in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    started = [event for event in events if event["type"] == "rework.started" and event["payload"]["attempt"] == 2]
    assert started and started[0]["payload"]["nodes"] > 0


def test_completeness_gate_blocks_success_when_nodes_and_end_are_incomplete(tmp_path, monkeypatch):
    """P0-03：DAG 节点/结束节点未完成时即使验证结论为 PASSED 也不得标记运行成功。"""
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    report = acceptance.assess(
        [{"case_id": "compile", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"}, {"case_id": "entry", "status": "PASS"}],
        [{"node_id": "work", "target_path": "work.py"}])
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    monkeypatch.setattr(service_module, "execute_graph", lambda *args, **kwargs: [])
    monkeypatch.setattr(service, "_assemble_and_verify", lambda *args, **kwargs: {
        "status": "PASSED", "signature": "ok", "checks": [], "issues": [], "node_ids": [],
        "entries": [{"node_id": "work", "target_path": "work.py"}], "acceptance": report, "agent": None})
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    service._execute(run, binding, Event())
    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert state["status"] == "FAILED" and state["error_code"] == "EXECUTION_INCOMPLETE"
    assert "run.succeeded" not in [event["type"] for event in events]
    gate = [event for event in events if event["type"] == "run.completeness_failed"]
    assert gate and {"NODE_NOT_COMPLETED", "END_NODE_INCOMPLETE"} <= {
        item["code"] for item in gate[0]["payload"]["issues"]}


def test_delivery_acceptance_failure_cannot_succeed_and_retry_replaces_report(tmp_path, monkeypatch):
    """P0-04：交付验收 FAILED 不能把运行标为成功；重试真实验收通过后报告必须同步为 PASSED。"""
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _workflow_loop_service(tmp_path)
    binding["ir"]["source"]["workflow_revision_id"] = "wf1"
    service._verify_binding = lambda conn, run_row: binding
    failed_report = acceptance.failure_report("PYTHON_ACCEPTANCE_FAILED", "自动化测试失败", layer="L4")
    passed_report = acceptance.assess(
        [{"case_id": "L1:source", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "L3:functional", "status": "PASS"}, {"case_id": "L4:http", "status": "PASS"}],
        [{"target_path": "logic.py"}], delivery=True)
    state = {"report": failed_report}
    manifests = []

    def fake_manifest(*args, **kwargs):
        manifests.append(state["report"])
        return {"manifest_hash": "sha256:" + "a" * 64, "acceptance": state["report"]}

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
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' "
                         "WHERE run_id='run-1' AND node_id=?", (node_id,))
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
        first = journal.require_run(conn, "p1", "run-1")
        saved = journal.acceptance_record(conn, "run-1")
        rework_row = conn.execute("SELECT status FROM execution_rework WHERE run_id='run-1' AND attempt=1").fetchone()
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert first["status"] == "FAILED" and first["error_code"] == "ACCEPTANCE_FAILED"
    assert saved["status"] == "FAILED"
    assert rework_row["status"] == "FAILED"
    assert "run.succeeded" not in [event["type"] for event in events]

    # 界面重试：本轮真实验收通过后，运行成功且验收记录同步更新，不能保留旧 FAILED 记录。
    state["report"] = passed_report
    with store._write() as conn:
        failed = journal.require_run(conn, "p1", "run-1")
        service._retry(conn, failed, False)
        queued = journal.require_run(conn, "p1", "run-1")
        journal.update_run(conn, queued, "RUNNING")
        running = journal.require_run(conn, "p1", "run-1")
    service._execute(running, binding, Event())
    with store.connect() as conn:
        second = journal.require_run(conn, "p1", "run-1")
        final_saved = journal.acceptance_record(conn, "run-1")
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert second["status"] == "SUCCEEDED" and second["error_code"] is None
    assert final_saved["status"] == "PASSED" and final_saved["attempt"] == 2
    assert len(manifests) == 2 and manifests[0]["status"] == "FAILED" and manifests[1]["status"] == "PASSED"


def _seed_exhausted_cycle(store, service, run, report=None):
    report = report or acceptance.failure_report("L3_TESTS_MISSING", "缺少自动化测试", layer="L3")
    with store._write() as conn:
        service._record_acceptance(conn, run, 1, report)
        service._record_rework(conn, run, 1, "EXHAUSTED", "sig-1", {"failures": []}, ["work", "test", "exit"])
        service._record_repair_tasks(conn, run, [{
            "task_id": "rt-1", "attempt": 1, "layer": "L3", "node_id": "work", "module": None,
            "code": "L3_TESTS_MISSING", "reason": "缺少自动化测试", "failures": []}], status="FAILED")
        journal.update_run(conn, run, "FAILED", "ACCEPTANCE_FAILED")


def _retry_to_running(store, service, binding):
    service._verify_binding = lambda conn, run_row: binding
    with store._write() as conn:
        failed = journal.require_run(conn, "p1", "run-1")
        service._retry(conn, failed, False)
        queued = journal.require_run(conn, "p1", "run-1")
        journal.update_run(conn, queued, "RUNNING")
        return journal.require_run(conn, "p1", "run-1")


def _passing_acceptance():
    return acceptance.assess(
        [{"case_id": "compile", "status": "PASS"}, {"case_id": "imports", "status": "PASS"},
         {"case_id": "unittest", "status": "PASS"}, {"case_id": "entry", "status": "PASS"}],
        [{"node_id": "work", "target_path": "work.py"}])


def test_explicit_retry_after_exhausted_rework_starts_new_cycle_and_executes(tmp_path, monkeypatch):
    """P0-02：返工耗尽后的显式重试必须开启新周期真实执行，而不是被终态记录短路跳过循环。"""
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    _seed_exhausted_cycle(store, service, run)
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    calls = []

    def fake_execute_node(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        calls.append(ir_node["node_id"])
        with store._write() as conn:
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' "
                         "WHERE run_id='run-1' AND node_id=?", (ir_node["node_id"],))
        return [], "success"

    monkeypatch.setattr(service, "_execute_node", fake_execute_node)
    passed = _passing_acceptance()
    monkeypatch.setattr(service, "_assemble_and_verify", lambda *args, **kwargs: {
        "status": "PASSED", "signature": "ok", "checks": [], "issues": [], "node_ids": [],
        "entries": [], "acceptance": passed, "agent": None})
    running = _retry_to_running(store, service, binding)
    service._execute(running, binding, Event())
    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        saved = journal.acceptance_record(conn, "run-1")
        rows = [dict(row) for row in conn.execute(
            "SELECT attempt,status,cycle FROM execution_rework WHERE run_id='run-1' ORDER BY attempt")]
        tasks = service._repair_tasks(conn, "run-1")
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert state["status"] == "SUCCEEDED" and state["error_code"] is None
    # 重试真正执行了节点，而不是因为上一周期已 EXHAUSTED 而跳过循环。
    assert "work" in calls and "test" in calls
    assert rows == [{"attempt": 1, "status": "EXHAUSTED", "cycle": 1},
                    {"attempt": 2, "status": "PASSED", "cycle": 2}]
    assert saved["status"] == "PASSED" and saved["attempt"] == 2
    assert tasks and all(task["status"] == "RESOLVED" for task in tasks)
    started = [event for event in events if event["type"] == "rework.started" and event["payload"]["attempt"] == 2]
    assert started and started[0]["payload"]["nodes"] > 0
    assert sum(event["type"] == "run.succeeded" for event in events) == 1


def test_retry_after_exhausted_acceptance_rechecks_and_stays_failed(tmp_path, monkeypatch):
    """P0-02/P0-04：重试后重新执行仍验收失败时保持 FAILED，旧失败验收不会被伪装成成功。"""
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    _seed_exhausted_cycle(store, service, run)
    monkeypatch.setenv("FLOWSTUDIO_DELIVERY_ATTEMPTS", "1")
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    calls = []

    def fake_execute_node(run_, ir_node, ir_, resources, configuration, requirements, workspace, inputs, **kwargs):
        calls.append(ir_node["node_id"])
        with store._write() as conn:
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' "
                         "WHERE run_id='run-1' AND node_id=?", (ir_node["node_id"],))
        return [], "success"

    failed_report = acceptance.failure_report("L3_TESTS_MISSING", "缺少自动化测试", layer="L3")
    monkeypatch.setattr(service, "_execute_node", fake_execute_node)
    monkeypatch.setattr(service, "_assemble_and_verify", lambda *args, **kwargs: {
        "status": "FAILED", "signature": "still-failed",
        "checks": [{"case_id": "unittest", "status": "FAIL", "code": "L3_TESTS_MISSING",
                    "stderr_tail": "缺少自动化测试"}],
        "issues": [], "node_ids": ["work"], "entries": [], "acceptance": failed_report, "agent": None})
    running = _retry_to_running(store, service, binding)
    service._execute(running, binding, Event())
    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        saved = journal.acceptance_record(conn, "run-1")
        rows = [dict(row) for row in conn.execute(
            "SELECT attempt,status,cycle FROM execution_rework WHERE run_id='run-1' ORDER BY attempt")]
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert state["status"] == "FAILED" and state["error_code"] == "ACCEPTANCE_FAILED"
    assert "work" in calls
    assert rows[-1]["attempt"] == 2 and rows[-1]["cycle"] == 2 and rows[-1]["status"] == "EXHAUSTED"
    assert saved["status"] == "FAILED" and saved["attempt"] == 2
    assert "run.succeeded" not in [event["type"] for event in events]


def test_rework_round_exceeding_limit_fails_without_success_branch(tmp_path, monkeypatch):
    """P0-02：硬失败导致轮次继续递增超过上限时提前退出必须明确失败，不能进入成功分支。"""
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run = _hard_failure_loop_service(tmp_path)
    monkeypatch.setenv("FLOWSTUDIO_DELIVERY_ATTEMPTS", "3")
    with store._write() as conn:
        for attempt in (1, 2, 3):
            service._record_rework(conn, run, attempt, "FAILED", f"sig-{attempt}",
                                   {"failures": []}, ["work"])
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (tmp_path / "runs" / "run-1", {}))
    (tmp_path / "runs" / "run-1").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(service, "_execute_node", lambda *args, **kwargs: calls.append("executed"))
    service._execute(run, binding, Event())
    with store.connect() as conn:
        state = journal.require_run(conn, "p1", "run-1")
        row4 = conn.execute("SELECT status,cycle FROM execution_rework "
                            "WHERE run_id='run-1' AND attempt=4").fetchone()
        events = [json.loads(row["body_json"]) for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    assert calls == []
    assert state["status"] == "FAILED" and state["error_code"] == "REWORK_EXHAUSTED"
    assert row4 is not None and row4["status"] == "EXHAUSTED" and row4["cycle"] == 1
    assert "run.succeeded" not in [event["type"] for event in events]
