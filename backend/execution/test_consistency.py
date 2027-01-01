"""测试与业务实现一致性检查（P1-09）。

生成项目的单元测试由 Agent 独立编写，常见缺陷是测试夹具/断言使用了与真实实现
不同的字段键名（例如实现解析「片名」而测试用例写「影片名」），导致测试与业务
实现脱节：要么测试用错误数据“自说自话”地通过，要么在联调时才暴露口径冲突。

本模块在组装验收（L3）阶段对组装目录做确定性静态比对：收集实现源码中作为
键使用的字符串字面量（下标、字典键、get/pop/setdefault 参数）与测试源码中的
键名，若测试使用了实现中完全不存在的键、且实现里存在仅相差一两个字符的高度
相似键，则判定为测试与实现不一致并返回可行动证据，进入自动修复闭环。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

CODE = "TEST_IMPLEMENTATION_KEY_MISMATCH"
#: 通用协议/工具键名不参与相似度比较，避免把 HTTP、JSON 等常规字符串误报为口径不一致。
_GENERIC_KEYS = frozenset({
    "id", "ids", "name", "names", "status", "code", "codes", "message", "messages", "data", "error",
    "errors", "result", "results", "ok", "title", "type", "value", "values", "key", "keys", "items",
    "total", "count", "page", "size", "limit", "offset", "detail", "details", "list", "rows", "body",
    "content", "text", "user", "users", "token", "time", "date", "file", "files", "path", "paths",
    "method", "url", "headers", "request", "response", "json", "utf-8", "ascii", "none", "null",
    "true", "false", "utf8", "md5", "sha256", "post", "get", "put", "delete", "http", "https",
    "api", "action", "state", "record", "records", "item", "object", "array", "string", "number",
    "boolean", "integer", "success", "failed", "pass", "fail", "expected", "actual", "test", "tests",
})


def _python_tree(text):
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None


def _string_const(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def key_literals(tree):
    """收集源码中作为字典键/下标/映射读取参数的字符串字面量。"""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                value = _string_const(key) if key is not None else None
                if value is not None:
                    found.add(value)
        elif isinstance(node, ast.Subscript):
            value = _string_const(node.slice)
            if value is not None:
                found.add(value)
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if name in {"get", "pop", "setdefault"} and node.args:
                value = _string_const(node.args[0])
                if value is not None:
                    found.add(value)
    return found


def _editable(value):
    text = str(value or "").strip()
    return 2 <= len(text) <= 40 and not any(char.isspace() for char in text)


def _normalized(value):
    text = str(value).casefold().replace("_", "").replace("-", "")
    return text[:-1] if text.endswith("s") and len(text) > 4 else text


def _distance_at_most_one(left, right):
    if left == right:
        return True
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(1 for a, b in zip(left, right) if a != b) <= 1
    short, long = (left, right) if len(left) < len(right) else (right, left)
    i = j = skipped = 0
    while i < len(short) and j < len(long):
        if short[i] == long[j]:
            i += 1
            j += 1
            continue
        skipped += 1
        if skipped > 1:
            return False
        j += 1
    return True


def _near(test_key, impl_key):
    """测试键与实现键是否属于“高度相似但拼写/用词不同”的口径不一致。"""
    if test_key == impl_key or test_key in _GENERIC_KEYS or impl_key in _GENERIC_KEYS:
        return False
    if _normalized(test_key) == _normalized(impl_key):
        return False
    if not (_editable(test_key) and _editable(impl_key)):
        return False
    cjk = any("\u4e00" <= char <= "\u9fff" for char in test_key)
    if min(len(test_key), len(impl_key)) < 2:
        return False
    if _distance_at_most_one(test_key, impl_key):
        return True
    if cjk and (test_key in impl_key or impl_key in test_key) and abs(len(test_key) - len(impl_key)) <= 1:
        return True
    return False


def mismatches(impl_sources, test_sources):
    """比对实现与测试的字面量键名；返回不一致项列表（确定性排序）。"""
    impl_keys = {}
    for path, text in sorted((impl_sources or {}).items()):
        tree = _python_tree(text)
        if tree is None:
            continue
        for key in key_literals(tree):
            impl_keys.setdefault(key, set()).add(path)
    if not impl_keys:
        return []
    issues = []
    for path, text in sorted((test_sources or {}).items()):
        tree = _python_tree(text)
        if tree is None:
            continue
        for key in sorted(key_literals(tree)):
            if key in impl_keys or key in _GENERIC_KEYS or not _editable(key):
                continue
            similar = sorted(candidate for candidate in impl_keys if _near(key, candidate))[:3]
            if not similar:
                continue
            issues.append({
                "code": CODE, "file": path, "test_key": key, "implementation_keys": similar,
                "implementation_files": sorted({name for candidate in similar for name in impl_keys[candidate]})[:4],
                "message": (f"测试文件 {path} 使用了字段/键 {key!r}，但实现源码只识别 "
                            f"{'、'.join(repr(item) for item in similar)}；测试数据必须与业务实现的字段/键名一致，"
                            "不能使用近义或错别字标签"),
            })
    return issues


def _is_test(path):
    name = str(path).replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return "test" in name


def check_root(root, entries, package_files=None):
    """在组装后的目录上运行测试-实现一致性检查；没有测试或实现时返回空列表。"""
    root = Path(root)
    impl_sources, test_sources = {}, {}
    owners = {}
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("target_path") or "").replace("\\", "/")
        if not raw.casefold().endswith(".py"):
            continue
        path = root / raw
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        (test_sources if _is_test(raw) else impl_sources)[raw] = text
        if isinstance(entry.get("node_id"), str):
            owners[raw] = entry["node_id"]
    if not impl_sources or not test_sources:
        return []
    issues = mismatches(impl_sources, test_sources)
    if not issues:
        return [{"case_id": "tests:consistency", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                 "stdout_tail": "", "stderr_tail": "", "module": None, "codes": []}]
    node_ids = sorted({owners.get(name) for item in issues
                       for name in [item["file"], *item["implementation_files"]] if owners.get(name)})
    modules = []
    for item in issues:
        for name in [item["file"], *item["implementation_files"]]:
            for package_id, files in sorted((package_files or {}).items()):
                if any(str(entry).replace("\\", "/") == name for entry in files or ()):
                    if package_id not in modules:
                        modules.append(package_id)
    message = "\n".join(item["message"] for item in issues[:6])
    return [{
        "case_id": "tests:consistency", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
        "stdout_tail": json.dumps(issues[:12], ensure_ascii=False), "stderr_tail": message[:2000],
        "code": CODE, "node_ids": node_ids, "module": modules[0] if len(modules) == 1 else None,
        "codes": [CODE],
    }]
