import copy

import pytest

from backend.execution.contract_check import all_violations
from backend.planning.pm.staged_contracts import (
    EngineeringContract, StageIssue, contract_projection,
)
from backend.planning.validation import _contract_findings

PACKAGES = {"core": {"inputs": []}, "api": {"inputs": [{"package_id": "core", "output_id": "logic"}]}}


def contract_payload():
    return {
        "schema_version": "1.0",
        "architecture": "core 管理记录，api 通过 core 导出的接口提供 HTTP API。",
        "conventions": {"datetime_format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC", "notes": []},
        "data_models": [{
            "name": "orders", "owner_package": "core", "description": "订单表",
            "fields": [{"name": "id", "type": "string", "description": "主键"},
                       {"name": "status", "type": "string", "description": "状态"}],
        }],
        "api_endpoints": [{
            "method": "POST", "path": "/api/orders", "owner_package": "api", "description": "创建订单",
            "request_fields": ["id"], "response_fields": ["id", "status"],
        }],
        "status_enums": [{
            "name": "order_status", "owner_package": "core", "description": "订单状态",
            "values": ["pending", "paid", "used"],
        }],
        "module_interfaces": [
            {"package_id": "core", "responsibility": "订单与状态", "exports": ["create_order"], "depends_on": [],
             "export_contracts": [{
                 "name": "create_order", "kind": "function", "description": "创建订单",
                 "parameters": [{"name": "order_id", "type": "string", "required": True, "description": "订单主键"},
                                {"name": "status", "type": "string", "required": True, "description": "初始状态"}],
                 "returns": [{"name": "order_id", "type": "string", "required": True, "description": "订单主键"},
                             {"name": "status", "type": "string", "required": True, "description": "订单状态"}],
                 "errors": ["ORDER_CONFLICT"],
             }]},
            {"package_id": "api", "responsibility": "HTTP 接口", "exports": ["handle"], "depends_on": ["core"],
             "export_contracts": [{
                 "name": "handle", "kind": "function", "description": "HTTP 请求入口",
                 "parameters": [{"name": "request", "type": "object", "required": True, "description": "请求对象"}],
                 "returns": [{"name": "ok", "type": "boolean", "required": True, "description": "是否成功"}],
                 "errors": ["INVALID_REQUEST"],
             }]},
        ],
    }


def frozen_contract():
    contract = EngineeringContract.model_validate(contract_payload())
    contract.check(PACKAGES)
    return contract_projection(contract)


def test_contract_requires_module_dependency_and_unique_status_values():
    mismatched = contract_payload()
    mismatched["module_interfaces"][1]["depends_on"] = []
    with pytest.raises(StageIssue, match="依赖"):
        EngineeringContract.model_validate(mismatched).check(PACKAGES)

    duplicate = contract_payload()
    duplicate["status_enums"][0]["values"] = ["pending", "pending"]
    with pytest.raises(StageIssue, match="值重复"):
        EngineeringContract.model_validate(duplicate).check(PACKAGES)

    bad_time = contract_payload()
    bad_time["conventions"]["datetime_format"] = "YYYY-MM-DD"
    with pytest.raises(StageIssue, match="strftime"):
        EngineeringContract.model_validate(bad_time).check(PACKAGES)

    incomplete = contract_payload()
    incomplete["module_interfaces"][0]["export_contracts"] = []
    with pytest.raises(StageIssue, match="export_contracts"):
        EngineeringContract.model_validate(incomplete).check(PACKAGES)

    duplicate_param = contract_payload()
    duplicate_param["module_interfaces"][0]["export_contracts"][0]["parameters"][1]["name"] = "order_id"
    with pytest.raises(StageIssue, match="参数存在重复"):
        EngineeringContract.model_validate(duplicate_param).check(PACKAGES)

    duplicate_export = contract_payload()
    duplicate_export["module_interfaces"][1]["exports"] = ["handle", "create_order"]
    duplicate_export["module_interfaces"][1]["export_contracts"].append({
        "name": "create_order", "kind": "function", "description": "重复导出", "parameters": [], "returns": [], "errors": [],
    })
    with pytest.raises(StageIssue, match="重复声明"):
        EngineeringContract.model_validate(duplicate_export).check(PACKAGES)


def test_contract_projection_hash_and_missing_or_invalid_findings():
    projection = frozen_contract()
    valid = {"mode": "REAL", "staged_plan": {
        "blueprint": {"packages": [{"id": "core", "inputs": []}, {"id": "api", "inputs": [{"package_id": "core", "output_id": "logic"}]}]},
        "engineering_contract": projection,
    }}
    assert _contract_findings(valid) == []
    missing = copy.deepcopy(valid)
    missing["staged_plan"].pop("engineering_contract")
    assert _contract_findings(missing)[0]["code"] == "ENGINEERING_CONTRACT_MISSING"
    invalid = copy.deepcopy(valid)
    invalid["staged_plan"]["engineering_contract"]["content_hash"] = "0" * 64
    assert _contract_findings(invalid)[0]["code"] == "ENGINEERING_CONTRACT_INVALID"


def test_execution_rejects_duplicate_schema_interface_and_datetime_format():
    projection = frozen_contract()
    violating = (
        "import sqlite3\n"
        "def create_order():\n    return 'duplicate'\n"
        "def init():\n"
        "    conn = sqlite3.connect(':memory:')\n"
        "    conn.execute('CREATE TABLE orders (id TEXT)')\n"
        "    return conn\n"
        "def now():\n    return __import__('datetime').datetime.now().strftime('%Y-%m-%d')\n"
    )
    issues = all_violations(violating, {"kind": "python"}, projection, "api")
    codes = {item["code"] for item in issues}
    assert {"CONTRACT_TABLE_OWNERSHIP", "CONTRACT_INTERFACE_DUPLICATE", "CONTRACT_DATETIME_FORMAT"} <= codes
    compliant = (
        "import core\n"
        "def handle(request):\n    return core.create_order(request['id'], request['status'])\n"
        "def now():\n    return __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M:%S')\n"
    )
    assert all_violations(compliant, {"kind": "python"}, projection, "api") == []
    signature = "def handle():\n    return {'ok': True}\n"
    issues = all_violations(signature, {"kind": "python"}, projection, "api")
    assert [item["code"] for item in issues] == ["CONTRACT_INTERFACE_SIGNATURE"]
