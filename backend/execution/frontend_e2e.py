"""Frontend E2E scenario artifacts (``*.e2e.json``) executed in a real browser.

A frontend verification task delivers declarative browser scenarios instead of
Python code.  Each scenario is data only (no JavaScript), so the host can run it
against the bundled page in headless Chrome/Edge: wrong assertions fail the
assembly verification, point at the frontend and scenario nodes, and enter the
existing rework loop.
"""

from __future__ import annotations

import json
import re

SCHEMA = "frontend-e2e/v1"
MAX_CASES = 24
MAX_STEPS = 24
MAX_SPEC_BYTES = 32 * 1024
ACTIONS = (
    "click", "fill", "select", "press", "reload", "wait",
    "expect_text", "expect_not_text", "expect_visible", "expect_hidden",
    "expect_attr", "expect_value", "expect_count",
)
_IDENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
_SELECTOR = re.compile(r"^[^{}<>]{1,200}\Z")

GUIDANCE = (
    "前端 E2E 测试产物是一个纯数据 JSON 文件（target_path 以 .e2e.json 结尾，例如 tests/frontend_e2e.e2e.json），"
    '不写 JavaScript：{"schema":"frontend-e2e/v1","cases":[{"id":"book-seat","requirement_ids":["R1"],'
    '"viewport":"375x812","mocks":{"list_movies":{"movies":[{"id":1,"title":"..."}]}},'
    '"steps":[{"action":"click","selector":"#next-slide"},'
    '{"action":"expect_attr","selector":"#slide-2","attr":"aria-hidden","value":"false"},'
    '{"action":"expect_text","selector":"#status","text":"已保存"}]}]}。'
    "可用 action：click/fill/select/press/reload/wait/expect_text/expect_not_text/expect_visible/"
    "expect_hidden/expect_attr/expect_value/expect_count；selector 用 CSS 选择器，优先使用 id 与 aria-label；"
    "mocks 按 action 名返回 /api/action 的 JSON 结果，使页面在不依赖真实后端状态时也能被驱动。"
    "任务 inputs 必须绑定 frontend.html（以及需要时绑定的业务逻辑产物），用例要覆盖前端任务验收条件中的关键交互。"
)


def _fail(message, **extra):
    return {"code": "FRONTEND_E2E_SCHEMA", "message": message, **extra}


def _text(value, limit=200):
    return isinstance(value, str) and 0 < len(value) <= limit


def _step_issue(step, index):
    where = f"steps[{index}]"
    if not isinstance(step, dict):
        return _fail(f"{where} 必须是对象")
    action = step.get("action")
    if action not in ACTIONS:
        return _fail(f"{where}.action={action!r} 不在支持列表 {', '.join(ACTIONS)} 中")
    selector = step.get("selector")
    if action not in {"reload", "press", "wait"}:
        if not (isinstance(selector, str) and _SELECTOR.match(selector)):
            return _fail(f"{where} ({action}) 需要合法的 CSS selector")
    if selector is not None and not (isinstance(selector, str) and _SELECTOR.match(selector)):
        return _fail(f"{where}.selector 不是合法的 CSS 选择器文本")
    if action == "fill":
        if not isinstance(step.get("value"), str) or len(step["value"]) > 500:
            return _fail(f"{where} (fill) 需要字符串 value")
    elif action == "select":
        if not isinstance(step.get("value"), str) or len(step["value"]) > 200:
            return _fail(f"{where} (select) 需要字符串 value")
    elif action == "press":
        if not _text(step.get("key"), 24):
            return _fail(f"{where} (press) 需要 key，例如 Enter 或 Escape")
    elif action in {"expect_text", "expect_not_text"}:
        if not isinstance(step.get("text"), str) or not step["text"] or len(step["text"]) > 200:
            return _fail(f"{where} ({action}) 需要非空 text")
    elif action == "expect_attr":
        if not _text(step.get("attr"), 60) or not isinstance(step.get("value"), str):
            return _fail(f"{where} (expect_attr) 需要 attr 与字符串 value")
    elif action == "expect_value":
        if not isinstance(step.get("value"), str):
            return _fail(f"{where} (expect_value) 需要字符串 value")
    elif action == "expect_count":
        value = step.get("value")
        if type(value) is not int or not 0 <= value <= 10_000:
            return _fail(f"{where} (expect_count) 需要 0..10000 的整数 value")
    elif action == "wait":
        if "ms" in step:
            value = step["ms"]
            if type(value) is not int or not 1 <= value <= 3000:
                return _fail(f"{where} (wait) ms 必须是 1..3000 的整数")
        elif not (isinstance(selector, str) and _SELECTOR.match(selector)):
            return _fail(f"{where} (wait) 需要 selector 或 ms")
    elif action in {"expect_visible", "expect_hidden", "click", "reload"}:
        pass
    allowed = {"action", "selector", "value", "text", "attr", "key", "ms"}
    unknown = set(step) - allowed
    if unknown:
        return _fail(f"{where} 含有未知字段 {sorted(unknown)[0]}；可用字段 {sorted(allowed)}")
    return None


def inspect_e2e(content):
    """校验前端 E2E 场景 JSON；结构与动作受白名单约束。"""
    if isinstance(content, str):
        if len(content.encode("utf-8")) > MAX_SPEC_BYTES:
            return _fail(f"E2E 场景文件超过 {MAX_SPEC_BYTES} 字节上限")
        try:
            document = json.loads(content)
        except (ValueError, RecursionError):
            return _fail("E2E 场景不是合法的 JSON")
    else:
        document = content
    if not isinstance(document, dict):
        return _fail("E2E 场景顶层必须是对象")
    if document.get("schema") != SCHEMA:
        return _fail(f"E2E 场景 schema 必须为 {SCHEMA}")
    cases = document.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        return _fail(f"cases 必须是 1..{MAX_CASES} 条场景")
    seen, identifiers = set(), set()
    for position, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            return _fail(f"cases[{position}] 必须是对象")
        unknown = set(case) - {"id", "requirement_ids", "viewport", "mocks", "steps", "description"}
        if unknown:
            return _fail(f"cases[{position}] 含有未知字段 {sorted(unknown)[0]}")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not _IDENT.fullmatch(case_id) or case_id in seen:
            return _fail(f"cases[{position}].id 必须是唯一的小写标识符")
        seen.add(case_id)
        requirements = case.get("requirement_ids", [])
        if (not isinstance(requirements, list) or len(requirements) > 32
                or any(not _text(item, 64) for item in requirements)):
            return _fail(f"cases[{position}].requirement_ids 必须是不超过 32 条的字符串列表")
        viewport = case.get("viewport")
        if viewport is not None and not (isinstance(viewport, str) and re.fullmatch(r"[1-9][0-9]{2,3}x[1-9][0-9]{2,3}", viewport)):
            return _fail(f"cases[{position}].viewport 必须形如 375x812")
        mocks = case.get("mocks", {})
        if not isinstance(mocks, dict) or len(mocks) > 16 or any(
                not _text(key, 64) for key in mocks):
            return _fail(f"cases[{position}].mocks 必须是 action 名到返回对象的映射")
        steps = case.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
            return _fail(f"cases[{position}].steps 必须是 1..{MAX_STEPS} 步")
        for index, step in enumerate(steps):
            issue = _step_issue(step, index)
            if issue:
                return {**issue, "case_id": case_id}
        identifiers.add(case_id)
    if len(cases) != len(identifiers):
        return _fail("cases 的 id 必须唯一")
    if len(json.dumps(document, ensure_ascii=False).encode("utf-8")) > MAX_SPEC_BYTES:
        return _fail(f"E2E 场景文件超过 {MAX_SPEC_BYTES} 字节上限")
    return None


def parse(content):
    if isinstance(content, str):
        document = json.loads(content)
    else:
        document = content
    issue = inspect_e2e(document)
    if issue:
        raise ValueError(issue["message"])
    return document


def is_spec_path(path) -> bool:
    return isinstance(path, str) and path.replace("\\", "/").casefold().endswith(".e2e.json")
