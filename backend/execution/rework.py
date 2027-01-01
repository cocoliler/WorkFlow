"""验证失败后的有界返工：尝试上限、失败证据、同签名熔断。

宿主只承认真实的退出码与输出尾部；返工轮次与“上一轮到底失败在哪”都由宿主记录，
模型自述不参与判定。同一失败签名连续出现两次即熔断，避免把轮次当成碰运气的额度。
返工不改变本次执行事实，只决定是否再用原有节点重跑一遍生产环节。
"""

from __future__ import annotations

import json
import os
import re
from hashlib import sha256

DEFAULT_ATTEMPTS = 3
MAX_ATTEMPTS = 3
MAX_FAILURES = 8
MAX_TAIL_CHARS = 700
_STABLE_PREFIXES = ("FAIL:", "ERROR:", "AssertionError", "Error:", "TimeoutExpired")
TERMINAL = frozenset({"PASSED", "STALLED", "EXHAUSTED"})
DECISION_STATUS = {"passed": "PASSED", "rework": "FAILED", "stalled": "STALLED", "exhausted": "EXHAUSTED"}


def attempt_limit(value=None):
    """总尝试次数：默认首轮加一次返工；环境变量放宽后仍夹在 1..3。"""
    raw = os.getenv("FLOWSTUDIO_DELIVERY_ATTEMPTS", "") if value is None else value
    try:
        parsed = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_ATTEMPTS
    return max(1, min(parsed, MAX_ATTEMPTS))


def _clip(text):
    """证据尾部按字符截断：节点提示只需要可行动的失败现场，不需要整段日志。"""
    value = str(text or "")
    return value if len(value) <= MAX_TAIL_CHARS else value[-MAX_TAIL_CHARS:]


def _stable_lines(text):
    """只保留跨进程可比较的行（用例名、错误类型），忽略耗时与临时路径。"""
    lines = set()
    for line in str(text or "").splitlines():
        normalized = " ".join(line.split())
        if normalized.startswith(_STABLE_PREFIXES):
            lines.add(normalized[:160])
    return sorted(lines)


def failure_signature(checks, issues=(), agent=None):
    """把一次验证结果压成签名：失败用例集合、退出码与稳定失败行。

    超时（exit_code 为 None）同样进入签名，因此“超时变断言失败”不会被当成进展。
    """
    failed = [item for item in checks if item.get("status") != "PASS"]
    payload = {
        "checks": sorted(({"case_id": item["case_id"], "status": item["status"],
                           "exit_code": item.get("exit_code")} for item in failed),
                         key=lambda row: (row["case_id"], row["status"])),
        "lines": _stable_lines("\n".join(
            f"{item.get('stderr_tail') or ''}\n{item.get('stdout_tail') or ''}" for item in failed)),
        "issues": sorted(str(item.get("code")) for item in issues),
        "agent": agent,
    }
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def failure_nodes(checks, entries):
    """根据失败输出定位到产出节点；无法可靠定位时返回空列表由调用方回退全量返工。"""
    failed = [item for item in checks if isinstance(item, dict) and item.get("status") == "FAIL"]
    if not failed:
        return []
    entries = [entry for entry in entries or ()
               if isinstance(entry, dict) and isinstance(entry.get("node_id"), str)
               and isinstance(entry.get("target_path"), str)]
    if not entries:
        return []
    by_path, node_paths = {}, {}
    for entry in entries:
        path = entry["target_path"].replace("\\", "/")
        node = entry["node_id"]
        node_paths.setdefault(node, []).append(path)
        for key in {path, path.rsplit("/", 1)[-1]}:
            if key:
                by_path[key] = node
    mapped = set()
    for item in failed:
        found = {value for value in item.get("node_ids") or () if isinstance(value, str)}
        text = "\n".join(str(item.get(key) or "") for key in ("stderr_tail", "stdout_tail")).replace("\\", "/")
        for key, node in by_path.items():
            if key and re.search(r"(?<![A-Za-z0-9_./-])" + re.escape(key) + r"(?![A-Za-z0-9_./-])", text):
                found.add(node)
        if not found:
            return []
        mapped |= found
    code_nodes = {node for node, paths in node_paths.items()
                  if any("test" not in path.rsplit("/", 1)[-1].casefold() for path in paths)}
    if mapped and code_nodes and not (mapped & code_nodes):
        return []
    return sorted(mapped)


def evidence(checks, issues, attempt):
    """交给下一轮节点的失败证据：退出口径与输出尾部，条数与长度都有上限。"""
    failures = []
    for item in checks:
        if item.get("status") == "PASS":
            continue
        failures.append({"case_id": item["case_id"], "status": item["status"],
                         "exit_code": item.get("exit_code"),
                         "stderr_tail": _clip(item.get("stderr_tail")),
                         "stdout_tail": _clip(item.get("stdout_tail"))})
        if len(failures) >= MAX_FAILURES:
            break
    return {"attempt": attempt,
            "failures": failures,
            "issues": [{"code": item.get("code"), "message": item.get("message")}
                       for item in issues][:MAX_FAILURES]}


def decide(*, passed, attempt, attempts, current, previous):
    """一个验证结果之后的走向：通过、返工、熔断或轮次用尽。"""
    if passed:
        return "passed"
    if attempt >= attempts:
        return "exhausted"
    if previous is not None and previous == current:
        return "stalled"
    return "rework"
