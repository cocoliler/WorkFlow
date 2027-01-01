"""五层验收（L1–L5）与自动修复回归闭环的宿主回归测试。"""

import hashlib
import json
from pathlib import Path
import textwrap
import zipfile

import pytest

from backend.execution import acceptance, assembly_verify, delivery_build, delivery_manifest, interface_check, journal
from backend.execution import repair, service_probe
from backend.execution.delivery_profile import HTTP_CHECK_TOOL
from backend.execution.service import ExecutionService
from backend.platform.storage import SQLiteStore
from spec_handoff import content_hash
from test_engineering_contract import frozen_contract


def test_layer_mapping_and_five_layer_report_requires_every_applicable_layer():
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

    # 前端存在但浏览器不可用时明确记为 SKIPPED，而不是 PASS。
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
    assert any(event["type"] == "rework.started" and event["payload"]["nodes"] == 2 for event in events)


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
