"""五层验收模型：把"执行成功"从静态检查提升为可运行、可交互的真实验收。

层次定义（由低到高，后一层以前一层通过为前提）：

* L1 文件存在、语法正确
* L2 模块可以导入、接口匹配
* L3 单元测试通过
* L4 系统启动、API 集成测试通过
* L5 浏览器真实用户流程通过

宿主只认确定的检查结果：缺测试、缺服务验证或存在失败项时该层不会被当成
通过；浏览器等外部环境确实不可用时记 SKIPPED（带原因），既不伪装通过，也
不会在没有该层的项目上误伤。
"""

from __future__ import annotations

from typing import Iterable, Mapping

SCHEMA = "acceptance-report/v1"

LAYERS = (
    {"id": "L1", "key": "files_syntax", "title": "文件存在、语法正确"},
    {"id": "L2", "key": "modules_interfaces", "title": "模块可以导入、接口匹配"},
    {"id": "L3", "key": "unit_tests", "title": "单元测试通过"},
    {"id": "L4", "key": "service_api", "title": "系统启动、API 集成测试通过"},
    {"id": "L5", "key": "browser_e2e", "title": "浏览器真实用户流程通过"},
)
LAYER_IDS = tuple(item["id"] for item in LAYERS)
LAYER_BY_ID = {item["id"]: item for item in LAYERS}

# 失败项在没有显式 node_ids 时用于定位责任节点的来源。
_LAYER_FAILURE_CODES = {
    "L1": "L1_FILES_SYNTAX_FAILED",
    "L2": "L2_IMPORTS_INTERFACES_FAILED",
    "L3": "L3_UNIT_TESTS_FAILED",
    "L4": "L4_SERVICE_API_FAILED",
    "L5": "L5_BROWSER_E2E_FAILED",
}
_MISSING_CODES = {
    "L1": "L1_FILES_MISSING",
    "L2": "L2_IMPORTS_NOT_RUN",
    "L3": "L3_TESTS_MISSING",
    "L4": "L4_SERVICE_NOT_VERIFIED",
    "L5": "L5_BROWSER_NOT_VERIFIED",
}
_LAYER_ORDER = {layer: index for index, layer in enumerate(LAYER_IDS)}
BROWSER_SKIP_ENV = "FLOWSTUDIO_ALLOW_BROWSER_SKIP"


def browser_skip_allowed():
    """无浏览器环境是否显式允许前端 L5 记为 SKIPPED；默认严格阻断前端验收。"""
    import os
    return os.getenv(BROWSER_SKIP_ENV, "").strip().casefold() in {"1", "true", "yes", "on"}


def normalize_path(path):
    return str(path or "").replace("\\", "/")


def is_test_path(path):
    name = normalize_path(path).rsplit("/", 1)[-1].casefold()
    return "test" in name


def layer_of(case_id, origin=None):
    """把既有检查项映射到五层验收中的一层；无法归类的返回 None。"""
    raw = str(case_id or "").strip().casefold()
    for prefix in ("cold:", "agent:"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
    if origin == "BROWSER" or raw.startswith(("browser", "e2e", "l5")):
        return "L5"
    if origin == "CONTRACT" or raw.startswith(("contract", "imports", "import:", "interface", "module:", "security", "l2")):
        return "L2"
    if raw.startswith(("service", "api", "http", "entry", "l4")):
        return "L4"
    if raw.startswith(("unittest", "tests", "test:", "verification", "l3")):
        return "L3"
    if raw.startswith(("compile", "syntax", "files", "lint", "frontmatter", "l1", "archive")):
        return "L1"
    if origin == "HOST":
        return None
    if origin == "AGENT":
        return "L3"
    return None


def contract_definition(contract):
    if isinstance(contract, Mapping) and isinstance(contract.get("definition"), Mapping):
        return contract["definition"]
    return contract if isinstance(contract, Mapping) else {}


def contract_has_api(contract):
    definition = contract_definition(contract)
    endpoints = definition.get("api_endpoints")
    return isinstance(endpoints, list) and bool(endpoints)


def contract_api_owners(contract):
    """冻结契约中声明的 HTTP 端点 -> 归属模块名，用于把接口失败定位到责任模块。"""
    owners = {}
    for item in contract_definition(contract).get("api_endpoints") or ():
        if isinstance(item, Mapping) and isinstance(item.get("path"), str):
            owners[item["path"].casefold()] = item.get("owner_package")
    return owners


def applicability(entries, *, delivery=False, contract=None, service_entry=False):
    """判断五层中哪些层在该项目上适用；不适用的层不参与最终成败判定。"""
    paths = [normalize_path(entry.get("target_path")) for entry in entries or ()
             if isinstance(entry, Mapping)]
    if delivery:
        paths = list(paths)
    python_files = [path for path in paths if path.casefold().endswith(".py")]
    has_python = bool(python_files)
    has_tests = any(is_test_path(path) and path.casefold().endswith(".py") for path in python_files)
    has_frontend = any(path.casefold() == "frontend.html" or path.casefold().startswith("frontend/")
                       for path in paths)
    api_tests = any(
        path.casefold().startswith("verification/")
        or ("api" in path.rsplit("/", 1)[-1].casefold() and is_test_path(path))
        for path in python_files
    )
    application = bool(delivery or contract or service_entry)
    return {
        "L1": bool(paths) or bool(delivery),
        "L2": has_python or bool(delivery) or bool(contract),
        # L3 只在存在软件交付面时强制要求；纯文档/数据产物不强制单元测试。
        "L3": bool(delivery) or (has_python and (has_tests or application)),
        "L4": bool(delivery or service_entry or contract_has_api(contract) or api_tests),
        "L5": bool(has_frontend),
    }


def _failure_code(item, layer):
    explicit = item.get("code")
    if isinstance(explicit, str) and explicit:
        return explicit
    text = f"{item.get('stderr_tail') or ''}\n{item.get('stdout_tail') or ''}".strip()
    if text:
        first = text.splitlines()[-1].strip()
        if first and len(first) <= 80:
            return first
    return _LAYER_FAILURE_CODES.get(layer, "ACCEPTANCE_FAILED")


def _reason(item):
    text = str(item.get("stderr_tail") or "").strip() or str(item.get("stdout_tail") or "").strip()
    if not text:
        text = str(item.get("message") or "").strip()
    return text[-700:]


def _layer_entry(layer_id, status, checks, *, applicable, reason=None):
    meta = LAYER_BY_ID[layer_id]
    failures = []
    for item in checks:
        if item.get("status") != "FAIL":
            continue
        failures.append({
            "case_id": item.get("case_id"),
            "code": item.get("code") or _failure_code(item, layer_id),
            "message": item.get("message") or _reason(item) or "检查未通过",
            "node_ids": sorted({node for node in item.get("node_ids") or () if isinstance(node, str)}),
            "module": item.get("module") if isinstance(item.get("module"), str) else None,
        })
    if status == "NOT_RUN":
        failures.append({
            "case_id": layer_id,
            "code": _MISSING_CODES.get(layer_id, "ACCEPTANCE_NOT_RUN"),
            "message": reason or f"{meta['title']}：该层没有可用的验收证据",
            "node_ids": [], "module": None,
        })
    return {
        "id": layer_id,
        "key": meta["key"],
        "title": meta["title"],
        "status": status,
        "applicable": applicable,
        "checks": [
            {"case_id": item.get("case_id"), "status": item.get("status"),
             "exit_code": item.get("exit_code"), "duration_ms": item.get("duration_ms")}
            for item in checks
        ],
        "failures": failures,
        "reason": reason,
    }


def assess(checks, entries, *, delivery=False, contract=None, service_entry=False,
           browser_state=None, browser_reason=None, extra_skips=None):
    """汇总五层验收报告。

    ``checks`` 沿用既有检查项结构（case_id/status/stderr_tail/...），可带
    ``layer``/``node_ids``/``module``。返回值可直接落库并用于决定执行成败。
    """
    applicable = applicability(entries, delivery=delivery, contract=contract, service_entry=service_entry)
    normalized = []
    for raw in checks or ():
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        layer = item.get("layer") if item.get("layer") in LAYER_BY_ID else layer_of(item.get("case_id"))
        if layer is None:
            continue
        item["layer"] = layer
        normalized.append(item)

    # L1：没有 Python 编译检查时，产物存在且校验和正确（组装阶段已保证）即视为语法/存在性通过。
    if applicable["L1"] and not any(item["layer"] == "L1" for item in normalized):
        normalized.append({
            "case_id": "L1:files", "status": "PASS", "exit_code": 0, "duration_ms": 0,
            "stdout_tail": "", "stderr_tail": "", "layer": "L1",
        })

    # 前端存在但浏览器不可用：默认阻断 L5；仅显式允许时才记为 SKIPPED。
    if browser_state == "skipped" and not any(item["layer"] == "L5" for item in normalized):
        browser_reason = browser_reason or "browser_unavailable"
        if not browser_skip_allowed():
            normalized.append({
                "case_id": "L5:browser", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                "stdout_tail": "", "layer": "L5", "code": "L5_BROWSER_UNAVAILABLE",
                "stderr_tail": (f"无头浏览器不可用（{browser_reason}），无法完成 L5 浏览器真实用户流程验收；"
                                f"如确需在无浏览器环境放行，设置 {BROWSER_SKIP_ENV}=1"),
            })

    layers = []
    for layer_id in LAYER_IDS:
        layer_checks = [item for item in normalized if item["layer"] == layer_id]
        if not applicable.get(layer_id):
            layers.append(_layer_entry(layer_id, "N/A", layer_checks, applicable=False))
            continue
        if any(item.get("status") == "FAIL" for item in layer_checks):
            status = "FAIL"
        elif layer_id == "L5" and browser_state == "skipped" and not layer_checks and browser_skip_allowed():
            status = "SKIPPED"
        elif any(item.get("status") == "PASS" for item in layer_checks):
            status = "PASS"
        else:
            status = "NOT_RUN"
        reason = browser_reason if status == "SKIPPED" else None
        layers.append(_layer_entry(layer_id, status, layer_checks, applicable=True, reason=reason))

    failed_layers = [layer["id"] for layer in layers if layer["status"] in {"FAIL", "NOT_RUN"}]
    skipped_layers = [layer["id"] for layer in layers if layer["status"] == "SKIPPED"]
    applicable_ids = [layer["id"] for layer in layers if layer["status"] != "N/A"]
    passed_layers = [layer["id"] for layer in layers if layer["status"] == "PASS"]
    failed_nodes = sorted({
        node for layer in layers for failure in layer["failures"] for node in failure.get("node_ids") or ()
    })
    failed_modules = sorted({
        failure["module"] for layer in layers for failure in layer["failures"] if failure.get("module")
    })
    highest_required = max(applicable_ids, key=lambda value: _LAYER_ORDER[value]) if applicable_ids else None
    highest_passed = max(passed_layers, key=lambda value: _LAYER_ORDER[value]) if passed_layers else None
    return {
        "schema_version": SCHEMA,
        "status": "FAILED" if failed_layers else "PASSED",
        "layers": layers,
        "highest_required_layer": highest_required,
        "highest_passed_layer": highest_passed,
        "failed_layer": failed_layers[0] if failed_layers else None,
        "failed_layers": failed_layers,
        "skipped_layers": skipped_layers,
        "failed_nodes": failed_nodes,
        "failed_modules": failed_modules,
    }


def passed(report):
    return isinstance(report, Mapping) and report.get("status") == "PASSED"


def layer_statuses(report):
    if not isinstance(report, Mapping):
        return {}
    return {layer.get("id"): layer.get("status") for layer in report.get("layers") or () if isinstance(layer, Mapping)}


def progress_payload(report):
    """压缩成事件载荷：界面与观测只需要层级结论和失败归因。"""
    if not isinstance(report, Mapping):
        return {"status": "FAILED", "layers": []}
    return {
        "status": report.get("status"),
        "highest_required_layer": report.get("highest_required_layer"),
        "highest_passed_layer": report.get("highest_passed_layer"),
        "failed_layer": report.get("failed_layer"),
        "failed_layers": report.get("failed_layers", []),
        "skipped_layers": report.get("skipped_layers", []),
        "failed_nodes": report.get("failed_nodes", []),
        "failed_modules": report.get("failed_modules", []),
        "layers": [
            {"id": layer.get("id"), "key": layer.get("key"), "title": layer.get("title"),
             "status": layer.get("status"),
             "failures": [{"case_id": item.get("case_id"), "code": item.get("code"),
                           "node_ids": item.get("node_ids", []), "module": item.get("module"),
                           "message": str(item.get("message") or "")[:200]}
                          for item in (layer.get("failures") or [])[:4]]}
            for layer in report.get("layers") or () if isinstance(layer, Mapping)
        ],
    }


def failure_checks(report):
    """从报告提取失败检查项，供修复诊断和下一轮返工证据使用。"""
    if not isinstance(report, Mapping):
        return []
    result = []
    for layer in report.get("layers") or ():
        if not isinstance(layer, Mapping):
            continue
        entries = {item.get("case_id"): item for item in layer.get("checks") or () if isinstance(item, Mapping)}
        for failure in layer.get("failures") or ():
            if not isinstance(failure, Mapping):
                continue
            base = entries.get(failure.get("case_id"), {})
            result.append({
                "case_id": failure.get("case_id") or layer.get("id"),
                "status": "FAIL",
                "layer": layer.get("id"),
                "code": failure.get("code"),
                "message": failure.get("message"),
                "stderr_tail": failure.get("message") or base.get("stderr_tail") or "",
                "stdout_tail": base.get("stdout_tail") or "",
                "exit_code": base.get("exit_code"),
                "node_ids": failure.get("node_ids") or [],
                "module": failure.get("module"),
            })
    return result


def failure_report(code, message="", *, layer="L1"):
    """组装或校验流程自身异常时的失败报告：不能被当成通过。"""
    layers = []
    for layer_id in LAYER_IDS:
        meta = LAYER_BY_ID[layer_id]
        if layer_id == layer:
            layers.append({
                "id": layer_id, "key": meta["key"], "title": meta["title"], "status": "FAIL",
                "applicable": True, "checks": [], "reason": None,
                "failures": [{"case_id": layer_id, "code": code or f"{layer_id}_FAILED",
                              "message": message or code or "验收失败", "node_ids": [], "module": None}],
            })
        else:
            layers.append({
                "id": layer_id, "key": meta["key"], "title": meta["title"], "status": "N/A",
                "applicable": False, "checks": [], "failures": [], "reason": None,
            })
    return {
        "schema_version": SCHEMA,
        "status": "FAILED",
        "layers": layers,
        "highest_required_layer": layer,
        "highest_passed_layer": None,
        "failed_layer": layer,
        "failed_layers": [layer],
        "skipped_layers": [],
        "failed_nodes": [],
        "failed_modules": [],
    }


def summarize_layers(report):
    """按层输出一行摘要，用于报告与日志。"""
    lines = []
    for layer in (report or {}).get("layers") or []:
        if not isinstance(layer, Mapping):
            continue
        status = layer.get("status")
        line = f"{layer.get('id')} {layer.get('title')}：{status}"
        if layer.get("reason"):
            line += f"（{layer.get('reason')}）"
        if layer.get("failures"):
            codes = ", ".join(str(item.get("code")) for item in layer["failures"][:3])
            line += f" [{codes}]"
        lines.append(line)
    return lines


def ensure_iterable(values):
    if values is None:
        return []
    return list(values) if isinstance(values, Iterable) and not isinstance(values, (str, bytes, Mapping)) else [values]
