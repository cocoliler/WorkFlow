import copy

from test_engineering_contract import contract_payload, frozen_contract

from backend.execution import contract_verify
from backend.planning.pm.staged_contracts import EngineeringContract

PACKAGES = {"core": {"inputs": []}, "api": {"inputs": [{"package_id": "core", "output_id": "logic"}]}}


def binding(projection):
    return {"ir": {"nodes": [
        {"node_id": "T1", "task_context": {"package_id": "core", "engineering_contract": projection},
         "output_ports": [{"id": "logic", "target_path": "core.py"}]},
        {"node_id": "T2", "task_context": {"package_id": "api"},
         "output_ports": [{"id": "handler", "target_path": "api.py"}]},
    ]}}


def write_sources(root, core=None, api=None, extra=None):
    (root / "core.py").write_text(core or (
        "def create_order(order_id, status):\n"
        "    return {'order_id': order_id, 'status': status}\n"), encoding="utf-8")
    (root / "api.py").write_text(api or (
        "def handle(request):\n"
        "    return {'ok': True}\n"), encoding="utf-8")
    if extra is not None:
        (root / "api_extra.py").write_text(extra, encoding="utf-8")


def test_generated_module_contract_tests_pass_for_compliant_modules(tmp_path):
    projection = frozen_contract()
    write_sources(tmp_path)
    checks, relative = contract_verify.verify(tmp_path, binding(projection))
    assert relative == contract_verify.TEST_FILE
    assert len(checks) == 1 and checks[0]["case_id"] == "contract:module" and checks[0]["status"] == "PASS"
    assert checks[0]["exit_code"] == 0
    generated = (tmp_path / relative).read_text(encoding="utf-8")
    assert "contract_hash:" in generated and "test_exported_symbols_are_globally_unique" in generated


def test_generated_contract_tests_fail_on_missing_or_misnamed_exports(tmp_path):
    projection = frozen_contract()
    write_sources(tmp_path, api="def other(request):\n    return {'ok': True}\n")
    checks, _ = contract_verify.verify(tmp_path, binding(projection))
    assert checks[0]["status"] == "FAIL"
    assert "handle" in checks[0]["stderr_tail"]
    assert checks[0]["node_ids"] == ["T2"]

    write_sources(tmp_path, api="def handle(payload):\n    return {'ok': True}\n")
    checks, _ = contract_verify.verify(tmp_path, binding(projection))
    assert checks[0]["status"] == "FAIL"
    assert "参数名" in checks[0]["stderr_tail"] or "payload" in checks[0]["stderr_tail"]
    assert checks[0]["node_ids"] == ["T2"]


def test_generated_contract_tests_fail_on_duplicate_definition_in_package(tmp_path):
    projection = frozen_contract()
    write_sources(tmp_path, extra="def handle(request):\n    return {'ok': False}\n")
    payload = binding(projection)
    payload["ir"]["nodes"][1]["output_ports"].append({"id": "extra", "target_path": "api_extra.py"})
    checks, _ = contract_verify.verify(tmp_path, payload)
    assert checks[0]["status"] == "FAIL"
    assert "定义" in checks[0]["stderr_tail"] or "2" in checks[0]["stderr_tail"]


def test_legacy_contract_without_signatures_still_checks_export_presence(tmp_path):
    payload = contract_payload()
    for item in payload["module_interfaces"]:
        item.pop("export_contracts", None)
    projection = {"schema_version": "1.0", "content_hash": "0" * 64,
                  "definition": EngineeringContract.model_validate(payload).model_dump(mode="json")}
    write_sources(tmp_path)
    checks, relative = contract_verify.verify(tmp_path, binding(projection))
    assert relative == contract_verify.TEST_FILE and checks[0]["status"] == "PASS"
    write_sources(tmp_path, core="def wrong(order_id, status):\n    return {}\n")
    checks, _ = contract_verify.verify(tmp_path, binding(projection))
    assert checks[0]["status"] == "FAIL" and "create_order" in checks[0]["stderr_tail"]


def test_verify_skips_when_binding_has_no_contract_or_package_files(tmp_path):
    assert contract_verify.verify(tmp_path, {"ir": {"nodes": []}}) == ([], None)
    projection = frozen_contract()
    write_sources(tmp_path)
    direct = {"ir": {"nodes": [
        {"node_id": "T1", "task_context": {}, "output_ports": [{"id": "script", "target_path": "core.py"}]}
    ]}}
    assert contract_verify.verify(tmp_path, direct) == ([], None)


def test_delivery_build_contract_gate_rejects_interface_violations(tmp_path):
    from backend.execution import delivery_build

    projection = frozen_contract()
    config = {"interface_contract": {"projection": projection,
                                     "package_files": {"core": ["core.py"], "api": ["api.py"]}}}
    good = {
        "core.py": b"def create_order(order_id, status):\n    return {'order_id': order_id, 'status': status}\n",
        "api.py": b"def handle(request):\n    return {'ok': True}\n",
    }
    assert delivery_build._contract_issues(tmp_path, good, config) == []
    bad = {**good, "api.py": b"def handle(payload):\n    return {'ok': True}\n"}
    issues = delivery_build._contract_issues(tmp_path, bad, config)
    assert issues and issues[0]["code"] == "CONTRACT_TESTS_FAILED"
    assert "参数名" in issues[0]["message"] or "handle" in issues[0]["message"]
    assert delivery_build._contract_issues(tmp_path, good, {}) == []


def test_delivery_profile_attaches_frozen_contract_and_package_files():
    from backend.execution.delivery_profile import DeliveryDefinition, configure

    projection = frozen_contract()
    ir = {"nodes": [
        {"node_id": "agent", "kind": "agent", "output_ports": [{"id": "logic"}],
         "task_context": {"package_id": "core", "engineering_contract": projection}},
        {"node_id": "check", "kind": "tool", "output_ports": [{"id": "report"}]},
        {"node_id": "build", "kind": "build", "output_ports": [{"id": "package"}]},
    ], "data_bindings": [
        {"to_node": "check", "to_port": "app", "from_node": "agent", "from_port": "logic", "type": "artifact_ref"},
        {"to_node": "build", "to_port": "app", "from_node": "agent", "from_port": "logic", "type": "artifact_ref"},
        {"to_node": "build", "to_port": "verification", "from_node": "check", "from_port": "report",
         "type": "artifact_ref"},
    ]}
    definition = DeliveryDefinition.model_validate({
        "profile": "python-web/v1", "check_node_id": "check", "build_node_id": "build",
        "sources": {"app": "logic.py"},
        "cases": [{"id": "C1", "requirement_ids": ["R1"], "steps": [{"request": {"action": "x"}, "expected": {}}]}],
    })
    spec = {"delivery_requirements": ["目标平台：Web", "交付形式：可部署 Web 应用", "运行环境：离线",
                                      "技术栈：Python 标准库"],
            "technical_constraints": [], "development_constraints": [],
            "requirements": [{"id": "R1", "priority": "must"}]}
    config = configure(ir, definition, spec, enabled=True, mode="DEEPSEEK", check={"kind": "python"})
    assert config["interface_contract"]["projection"] == projection
    assert config["interface_contract"]["package_files"] == {"core": ["logic.py"]}
