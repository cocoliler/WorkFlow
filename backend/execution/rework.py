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
MAX_TAIL_CHARS = 2500
MAX_CASE_SUMMARIES = 100
MAX_CASE_SUMMARY_CHARS = 240
_STABLE_PREFIXES = ("FAIL:", "ERROR:", "AssertionError", "Error:", "TimeoutExpired")
TERMINAL = frozenset({"PASSED", "STALLED", "EXHAUSTED"})
DECISION_STATUS = {"passed": "PASSED", "rework": "FAILED", "stalled": "STALLED", "exhausted": "EXHAUSTED"}
_UNITTEST_HEADER = re.compile(r"^(FAIL|ERROR):\s+(.+?)\s*$")
_UNITTEST_LABEL = re.compile(r"^(\S+)\s+\(([^()]+)\)\s*(.*)$")
_UNITTEST_FOOTER = re.compile(r"^(?:Ran\s+\d+\s+tests?\s+in\s+|(?:FAILED|OK)\b)")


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


def _test_label(label):
    """从 unittest 的 FAIL/ERROR 标题提取完整用例路径与子测试参数。"""
    match = _UNITTEST_LABEL.match(label)
    if match and "." in match.group(2):
        return match.group(2).strip()[:MAX_CASE_SUMMARY_CHARS], match.group(3).strip()[:MAX_CASE_SUMMARY_CHARS]
    return label[:MAX_CASE_SUMMARY_CHARS], ""


def _assertion_summary(lines):
    """取失败块末尾的断言/异常摘要；多行断言把错误行与下一行合并，避免只看到 stdout=None。"""
    tail = lines[-3:]
    if not tail:
        return ""
    summary_lines = [tail[-1]]
    if len(tail) >= 2:
        previous = tail[-2]
        if any(word in previous for word in ("Error", "Exception", "assert")) and not any(
                word in tail[-1] for word in ("Error", "Exception")):
            summary_lines.insert(0, previous)
    return " | ".join(summary_lines)[:MAX_CASE_SUMMARY_CHARS]


def _parse_unittest(text):
    """解析一段完整的 unittest 输出，返回全部失败用例摘要与 Ran/FAILED 汇总行。"""
    blocks, footer, current = [], [], None
    for raw in str(text or "").splitlines():
        stripped = raw.strip()
        header = _UNITTEST_HEADER.match(stripped)
        if header:
            if current is not None:
                blocks.append(current)
            current = {"kind": header.group(1), "label": header.group(2).strip(), "lines": []}
            continue
        if _UNITTEST_FOOTER.match(stripped):
            if current is not None:
                blocks.append(current)
                current = None
            if stripped:
                footer.append(stripped)
            continue
        if current is not None and stripped and not set(stripped) <= {"=", "-"}:
            current["lines"].append(stripped)
    if current is not None:
        blocks.append(current)
    cases = []
    for block in blocks:
        name, subtest = _test_label(block["label"])
        entry = {"kind": block["kind"], "name": name, "summary": _assertion_summary(block["lines"])}
        if subtest:
            entry["subtest"] = subtest
        cases.append(entry)
    return cases, " ".join(footer) or None


def unittest_output(*texts):
    """返回宿主在截断日志前解析出的全部失败用例摘要；找不到 unittest 现场时返回空字典。"""
    cases, summary = [], None
    for text in texts:
        parsed, footer = _parse_unittest(text)
        if parsed or footer:
            cases, summary = parsed, footer
            break
    if not cases and not summary:
        return {}
    result = {"failed_cases": cases[:MAX_CASE_SUMMARIES], "failed_case_count": len(cases)}
    if len(cases) > len(result["failed_cases"]):
        result["failed_cases_truncated"] = True
    if summary:
        result["test_summary"] = summary
    return result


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


def evidence(checks, issues, attempt):
    """交给下一轮节点的失败证据：退出口径、全部失败用例摘要与输出尾部，条数与长度都有上限。"""
    failures = []
    for item in checks:
        if item.get("status") == "PASS":
            continue
        entry = {"case_id": item["case_id"], "status": item["status"],
                 "exit_code": item.get("exit_code")}
        cases = item.get("failed_cases")
        count = item.get("failed_case_count")
        summary = item.get("test_summary")
        if not isinstance(cases, list):
            parsed = unittest_output(item.get("stderr_tail"), item.get("stdout_tail"))
            cases = parsed.get("failed_cases", [])
            count = parsed.get("failed_case_count", len(cases))
            summary = summary or parsed.get("test_summary")
        if cases:
            entry["failed_cases"] = cases[:MAX_CASE_SUMMARIES]
            actual = count if isinstance(count, int) and not isinstance(count, bool) and count >= len(cases) else len(cases)
            entry["failed_case_count"] = actual
            if actual > len(entry["failed_cases"]):
                entry["failed_cases_truncated"] = True
        if summary:
            entry["test_summary"] = summary
        entry["stderr_tail"] = _clip(item.get("stderr_tail"))
        entry["stdout_tail"] = _clip(item.get("stdout_tail"))
        failures.append(entry)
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
