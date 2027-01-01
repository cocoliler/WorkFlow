"""把验收失败转换成可执行的修复任务，并定位责任节点/模块。

修复闭环的每个失败轮次都由宿主生成结构化修复任务（而不是只把整段日志丢回
模型）：任务记录失败层级、失败检查、责任节点与所属模块；重跑时只撤回并
重写受影响节点及其下游，随后执行覆盖 L1–L5 的全量回归。
"""

from __future__ import annotations

import re

from .acceptance import layer_of
from .rework import MAX_TAIL_CHARS

SCHEMA = "repair-plan/v1"
MAX_TASKS = 16
MODULE_PATTERN = re.compile(r"(?:模块|工作包)\s+([A-Za-z][A-Za-z0-9_-]*)")


def _clip(value, limit=MAX_TAIL_CHARS):
    text = str(value or "")
    return text if len(text) <= limit else text[-limit:]


def node_context(binding):
    """从冻结 IR 提取节点 -> 模块 (package_id) 的归属关系。"""
    mapping, by_package = {}, {}
    nodes = ((binding or {}).get("ir") or {}).get("nodes") or []
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("node_id"), str):
            continue
        context = node.get("task_context") if isinstance(node.get("task_context"), dict) else {}
        package = context.get("package_id") if isinstance(context.get("package_id"), str) else None
        mapping[node["node_id"]] = package
        if package:
            by_package.setdefault(package, set()).add(node["node_id"])
    return mapping, by_package


def _endpoint_owners(contract):
    definition = contract.get("definition") if isinstance(contract, dict) and isinstance(contract.get("definition"), dict) else contract
    owners = {}
    for item in (definition or {}).get("api_endpoints") or ():
        if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("owner_package"), str):
            owners[item["path"].casefold()] = item["owner_package"]
    return owners


def _targets(check, entries, node_package, package_nodes, contract):
    nodes = {node for node in check.get("node_ids") or () if isinstance(node, str)}
    modules = set()
    if isinstance(check.get("module"), str) and check["module"]:
        modules.add(check["module"])
    text = "\n".join(str(check.get(key) or "") for key in ("stderr_tail", "stdout_tail", "message")).replace("\\", "/")
    for key, node in entries.items():
        if key and re.search(r"(?<![A-Za-z0-9_./-])" + re.escape(key) + r"(?![A-Za-z0-9_./-])", text):
            nodes.add(node)
    for name in MODULE_PATTERN.findall(text):
        if name in package_nodes:
            modules.add(name)
    lowered = text.casefold()
    for path, owner in _endpoint_owners(contract).items():
        if path and path in lowered:
            modules.add(owner)
    for module in modules:
        nodes |= set(package_nodes.get(module, ()))
    node = sorted(nodes)[0] if len(nodes) == 1 else (sorted(nodes)[0] if nodes else None)
    module = next(iter(sorted(modules)), None) or (node_package.get(node) if node else None)
    return sorted(nodes), module


def _entry_index(entries):
    index = {}
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("target_path") or "").replace("\\", "/")
        node = entry.get("node_id")
        if not path or not isinstance(node, str):
            continue
        for key in {path, path.rsplit("/", 1)[-1]}:
            if key:
                index[key] = node
    return index


def build_tasks(attempt, checks, entries, *, binding=None, contract=None, fallback_nodes=None, acceptance_report=None):
    """把失败检查归并为分模块/分节点的修复任务列表。"""
    node_package, package_nodes = node_context(binding)
    entries_index = _entry_index(entries)
    failed = []
    for item in checks or ():
        if isinstance(item, dict) and item.get("status") == "FAIL":
            failed.append(item)
    if acceptance_report:
        from .acceptance import failure_checks
        existing = {(item.get("case_id"), str(item.get("code") or "")) for item in failed}
        for item in failure_checks(acceptance_report):
            key = (item.get("case_id"), str(item.get("code") or ""))
            if key not in existing:
                failed.append(item)
    if not failed:
        return []
    grouped = {}
    for item in failed:
        nodes, module = _targets(item, entries_index, node_package, package_nodes, contract)
        layer = item.get("layer") or layer_of(item.get("case_id")) or "L1"
        code = str(item.get("code") or f"{layer}_FAILED")
        reason = str(item.get("message") or item.get("stderr_tail") or item.get("stdout_tail") or code)
        failure = {
            "case_id": item.get("case_id"), "layer": layer, "code": code,
            "exit_code": item.get("exit_code"), "message": reason[-400:],
            "stderr_tail": _clip(item.get("stderr_tail") or ""),
            "stdout_tail": _clip(item.get("stdout_tail") or ""),
        }
        if nodes:
            for node in nodes:
                key = (layer, node, node_package.get(node) if len(nodes) == 1 else None)
                slot = grouped.setdefault(key, {"layer": layer, "node_id": node,
                                                "module": node_package.get(node), "codes": [], "failures": [],
                                                "reason": reason, "code": code})
                slot["failures"].append(failure)
                if code not in slot["codes"]:
                    slot["codes"].append(code)
        else:
            key = (layer, None, module)
            slot = grouped.setdefault(key, {"layer": layer, "node_id": None, "module": module,
                                            "codes": [], "failures": [], "reason": reason, "code": code})
            slot["failures"].append(failure)
            if code not in slot["codes"]:
                slot["codes"].append(code)
    # 存在无法精确归属的失败时，回退到调用方提供的代码节点（若调用方给出）。
    tasks = []
    for (layer, node, module), slot in sorted(grouped.items(), key=lambda item: (item[0][0], item[0][1] or "~", item[0][2] or "")):
        target_nodes = [node] if node else list(fallback_nodes or [])
        if len(target_nodes) > 1:
            for fallback in target_nodes:
                tasks.append({
                    "layer": layer, "node_id": fallback, "module": module or node_package.get(fallback),
                    "code": slot["codes"][0], "codes": sorted(slot["codes"]),
                    "reason": _clip(slot["reason"]), "failures": slot["failures"][:8], "fallback": True,
                })
        else:
            tasks.append({
                "layer": layer, "node_id": target_nodes[0] if target_nodes else None,
                "module": module or (node_package.get(target_nodes[0]) if target_nodes else None),
                "code": slot["codes"][0], "codes": sorted(slot["codes"]),
                "reason": _clip(slot["reason"]), "failures": slot["failures"][:8], "fallback": not bool(node),
            })
        if len(tasks) >= MAX_TASKS:
            break
    tasks = tasks[:MAX_TASKS]
    for index, task in enumerate(tasks, start=1):
        task["task_id"] = f"repair-{attempt}-{index}"
        task["attempt"] = attempt
    return tasks


def task_summary(task):
    return {
        "task_id": task.get("task_id"), "attempt": task.get("attempt"), "layer": task.get("layer"),
        "node_id": task.get("node_id"), "module": task.get("module"), "code": task.get("code"),
        "codes": task.get("codes", []), "reason": str(task.get("reason") or "")[:240],
        "cases": [item.get("case_id") for item in task.get("failures") or ()][:6],
    }
