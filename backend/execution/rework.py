"""验证失败后的有界返工：尝试上限、失败证据、同签名熔断。

宿主只承认真实的退出码与输出尾部；返工轮次与“上一轮到底失败在哪”都由宿主记录，
模型自述不参与判定。同一失败签名连续出现两次即熔断，避免把轮次当成碰运气的额度。
返工不改变本次执行事实，只决定是否再用原有节点重跑一遍生产环节。
"""

from __future__ import annotations

import ast
import json
import os
import re
from hashlib import sha256
from pathlib import Path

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


def _entry_failed_text(checks):
    lines = []
    for item in checks or ():
        if isinstance(item, dict) and item.get("status") == "FAIL":
            for key in ("stderr_tail", "stdout_tail", "message"):
                value = item.get(key)
                if value:
                    lines.append(str(value))
    return "\n".join(lines).replace("\\", "/")


def _is_test_path(path):
    name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return "test" in name


def _mentions(text, key):
    """失败输出中是否出现了产物路径：带目录的相对路径允许出现在绝对路径尾部。"""
    if not key:
        return False
    escaped = re.escape(key)
    if "/" in key:
        prefix = r"(?<![A-Za-z0-9_.-])"
    else:
        prefix = r"(?<![A-Za-z0-9_./-])"
    return re.search(prefix + escaped + r"(?![A-Za-z0-9_./-])", text) is not None


def failure_nodes(checks, entries):
    """根据失败输出定位到产出节点；无法可靠定位时返回空列表由调用方回退。

    只命中测试文件时不再丢弃映射并强制全量返工：返回测试节点本身（必要时
    由 ``imported_nodes`` 再用静态导入补上被测实现节点），避免一个测试断言
    把整个项目所有任务都拖进返工范围。
    """
    failed = [item for item in checks if isinstance(item, dict) and item.get("status") == "FAIL"]
    if not failed:
        return []
    entries = [entry for entry in entries or ()
               if isinstance(entry, dict) and isinstance(entry.get("node_id"), str)
               and isinstance(entry.get("target_path"), str)]
    if not entries:
        return []
    by_path = {}
    for entry in entries:
        path = entry["target_path"].replace("\\", "/")
        node = entry["node_id"]
        for key in {path, path.rsplit("/", 1)[-1]}:
            if key:
                by_path[key] = node
    mapped = set()
    for item in failed:
        found = {value for value in item.get("node_ids") or () if isinstance(value, str)}
        text = "\n".join(str(item.get(key) or "") for key in ("stderr_tail", "stdout_tail")).replace("\\", "/")
        for key, node in by_path.items():
            if _mentions(text, key):
                found.add(node)
        mapped |= found
    return sorted(mapped)


def imported_nodes(root, entries, checks):
    """从失败测试文件的本地 import 静态推断被测实现节点（不执行任何模型代码）。

    例如 ``tests/test_film_csv.py`` 只导入 ``film_csv`` 时，返回产出
    ``film_csv.py`` 的节点；配合测试节点得到最小返工集合，不再拉入无关模块。
    """
    failed = [item for item in checks if isinstance(item, dict) and item.get("status") == "FAIL"]
    if not failed:
        return []
    root = Path(root)
    entries = [entry for entry in entries or ()
               if isinstance(entry, dict) and isinstance(entry.get("node_id"), str)
               and isinstance(entry.get("target_path"), str)]
    tests = [entry for entry in entries
             if entry["target_path"].casefold().endswith(".py") and _is_test_path(entry["target_path"])]
    if not tests:
        return []
    text = _entry_failed_text(failed)
    mentioned = [entry for entry in tests
                 if any(_mentions(text, key)
                        for key in {entry["target_path"].replace("\\", "/"),
                                    entry["target_path"].replace("\\", "/").rsplit("/", 1)[-1]})]
    # 输出明确提到某个测试文件时只看它；未提及时若失败属于单测/运行层才检查全部测试。
    layers = {str(item.get("layer") or "") for item in failed}
    case_ids = " ".join(str(item.get("case_id") or "") for item in failed).casefold()
    if mentioned:
        selected = mentioned
    elif "L3" in layers or "unittest" in case_ids or "test" in case_ids:
        selected = tests
    else:
        return []
    modules = {}
    for entry in entries:
        path = entry["target_path"].replace("\\", "/")
        if not path.casefold().endswith(".py") or _is_test_path(path):
            continue
        dotted = path[:-3].replace("/", ".")
        modules.setdefault(dotted, set()).add(entry["node_id"])
        leaf = dotted.rsplit(".", 1)[-1]
        if leaf and leaf != "__init__":
            modules.setdefault(leaf, set()).add(entry["node_id"])
        if dotted.endswith(".__init__"):
            parent = dotted.rsplit(".", 1)[0]
            modules.setdefault(parent, set()).add(entry["node_id"])
    matched = set()
    base = root.resolve()
    for entry in selected:
        candidate = (root / entry["target_path"].replace("\\", "/"))
        try:
            resolved = candidate.resolve()
            resolved.relative_to(base)
            source = resolved.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, ValueError, UnicodeError, SyntaxError):
            continue
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module)
                for alias in node.names:
                    names.add(node.module + "." + alias.name)
        for name in names:
            matched |= modules.get(name, set())
            if "." in name:
                matched |= modules.get(name.rsplit(".", 1)[-1], set())
    return sorted(matched)


def fallback_nodes(entries, checks=()):
    """失败证据无法直接定位时选择最小可行动集合，绝不默认把每个产物节点都返工。"""
    entries = [entry for entry in entries or ()
               if isinstance(entry, dict) and isinstance(entry.get("node_id"), str)
               and isinstance(entry.get("target_path"), str)]
    if not entries:
        return []
    frontend = [entry["node_id"] for entry in entries
                if entry["target_path"].replace("\\", "/").casefold() in {"frontend.html"}
                or entry["target_path"].replace("\\", "/").casefold().startswith("frontend/")]
    tests = [entry["node_id"] for entry in entries
             if entry["target_path"].casefold().endswith(".py") and _is_test_path(entry["target_path"])]
    code = [entry["node_id"] for entry in entries
            if not _is_test_path(entry["target_path"])
            and entry["target_path"].casefold().endswith((".py", ".html", ".js", ".css", ".svg"))]
    layers = {str(item.get("layer") or "") for item in checks or () if isinstance(item, dict)
              and item.get("status") == "FAIL"}
    codes = " ".join(str(item.get("code") or "") for item in checks or () if isinstance(item, dict)
                     and item.get("status") == "FAIL")
    if "L3_TESTS_MISSING" in codes:
        if tests:
            return sorted(set(tests))
        entries_by_node = {entry["node_id"]: entry["target_path"].replace("\\", "/") for entry in entries}
        entry_like = {"server.py", "app.py", "main.py", "api.py", "wsgi.py", "asgi.py"}
        owners = sorted({node for node, path in entries_by_node.items()
                         if path.rsplit("/", 1)[-1].casefold() in entry_like})
        if owners:
            return owners
    if layers == {"L5"} and frontend:
        return sorted(set(frontend))
    if layers == {"L3"} and tests:
        return sorted(set(tests))
    chosen = sorted(set(code or tests or frontend))
    return chosen or sorted({entry["node_id"] for entry in entries})


def evidence(checks, issues, attempt):
    """交给下一轮节点的失败证据：退出口径与输出尾部，条数与长度都有上限。"""
    failures = []
    for item in checks:
        if item.get("status") == "PASS":
            continue
        failures.append({"case_id": item["case_id"], "status": item["status"],
                         "exit_code": item.get("exit_code"),
                         "stderr_tail": _clip(item.get("stderr_tail")),
                         "stdout_tail": _clip(item.get("stdout_tail")),
                         "evidence": item.get("evidence") or {}})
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
