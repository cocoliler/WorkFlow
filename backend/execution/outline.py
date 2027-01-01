"""确定性的源码结构大纲，用于按需读取与历史工具结果裁剪。

大纲完全由宿主解析生成，不调用模型：Python 走 AST 提取导入、常量、类/函数
签名与文档首行；JSON 提取键结构；HTML 提取标题、元素 id、脚本函数与本地
接口路径。输出按字节封顶，作为「跨节点工程知识」与工具结果老化后的占位摘要。
"""

from __future__ import annotations

import ast
import json
import re

MAX_OUTLINE_BYTES = 2400
_MAX_DOC_BYTES = 180
_MAX_LINE_BYTES = 160
_MAX_LIST_ITEMS = 60

_HTML_ID = re.compile(r"""\bid\s*=\s*["']([^"']+)["']""")
_HTML_SCRIPT_FUNC = re.compile(
    r"""\bfunction\s+([A-Za-z_$][\w$]*)\s*\(|\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\s*)?\("""
)
_HTML_ENDPOINT = re.compile(r"""["'](/(?:api|action)[A-Za-z0-9_./{}:?-]*)["']""")
_HTML_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def compact_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _clip(value, limit):
    if not isinstance(value, str):
        return ""
    data = value.encode("utf-8")
    if len(data) <= limit:
        return value
    return data[:limit].decode("utf-8", errors="ignore").rstrip() + "…"


def _line_of(content, index):
    return content.count("\n", 0, index) + 1


def _fit(outline, limit=MAX_OUTLINE_BYTES):
    """Drop trailing list items until the serialized outline fits the byte cap."""
    if len(compact_bytes(outline)) <= limit:
        return outline
    result = dict(outline)
    lists = sorted((key for key, value in result.items() if isinstance(value, list)),
                   key=lambda key: len(compact_bytes(result[key])), reverse=True)
    for key in lists:
        while result[key] and len(compact_bytes(result)) > limit:
            result[key] = result[key][:-1]
            result["truncated"] = True
        if len(compact_bytes(result)) <= limit:
            return result
    for key in ("doc", "title", "architecture", "head", "shape"):
        if key in result and len(compact_bytes(result)) > limit:
            if isinstance(result[key], str):
                result[key] = _clip(result[key], 80)
            else:
                result[key] = _clip(json.dumps(result[key], ensure_ascii=False), max(120, limit // 3))
    return result


def _python_outline(content, tree):
    lines = content.count("\n") + (0 if content.endswith("\n") else 1)
    outline = {"kind": "python", "lines": lines}
    module_doc = ast.get_docstring(tree, clean=True)
    if module_doc:
        outline["doc"] = _clip(module_doc.strip().splitlines()[0].strip(), _MAX_DOC_BYTES)

    imports, constants, symbols = [], [], []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            try:
                text = ast.unparse(node)
            except Exception:
                text = ""
            if text and text not in imports and len(imports) < 20:
                imports.append(_clip(text, 120))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and len(constants) < 15:
                    entry = f"L{node.lineno} {target.id}"
                    try:
                        raw = ast.unparse(node.value)
                    except Exception:
                        raw = ""
                    if raw and len(raw.encode("utf-8")) <= 48:
                        entry += f" = {raw}"
                    constants.append(entry)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(_python_function(node, ""))
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(base) for base in node.bases if base is not None)
            header = f"L{node.lineno} class {node.name}" + (f"({_clip(bases, 80)})" if bases else "")
            doc = _doc_line(node)
            symbols.append(header + (f"  # {doc}" if doc else ""))
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(_python_function(child, "  "))
    if imports:
        outline["imports"] = imports
    if constants:
        outline["constants"] = constants
    if symbols:
        outline["symbols"] = symbols[:_MAX_LIST_ITEMS]
        if len(symbols) > _MAX_LIST_ITEMS:
            outline["truncated"] = True
    return _fit(outline)


def _doc_line(node):
    doc = ast.get_docstring(node, clean=True)
    if not doc:
        return ""
    return _clip(doc.strip().splitlines()[0].strip(), 100)


def _python_function(node, indent):
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = ""
    returns = ""
    if node.returns is not None:
        try:
            returns = " -> " + ast.unparse(node.returns)
        except Exception:
            returns = ""
    keyword = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    text = f"{indent}L{node.lineno} {keyword} {node.name}({args}){returns}"
    doc = _doc_line(node)
    if doc:
        text += f"  # {doc}"
    return _clip(text, _MAX_LINE_BYTES)


def _json_shape(value, depth=0):
    if isinstance(value, dict):
        items = list(value.items())
        if depth >= 1:
            keys = ",".join(str(key) for key, _ in items[:8])
            return "{" + keys + ("…" if len(items) > 8 else "") + "}"
        return {str(key): _json_shape(item, depth + 1) for key, item in items[:20]}
    if isinstance(value, list):
        if not value:
            return "list[0]"
        item = value[0]
        if isinstance(item, (dict, list)):
            return {"list": len(value), "item": _json_shape(item, depth + 1)}
        return f"list[{len(value)}] of {type(item).__name__}"
    return type(value).__name__


def _json_outline(content):
    lines = content.count("\n") + (0 if content.endswith("\n") else 1)
    try:
        value = json.loads(content)
    except (ValueError, RecursionError):
        return _text_outline(content, "json")
    return _fit({"kind": "json", "lines": lines, "shape": _json_shape(value)})


def _html_outline(content):
    lines = content.count("\n") + (0 if content.endswith("\n") else 1)
    outline = {"kind": "html", "lines": lines}
    title = _HTML_TITLE.search(content)
    if title:
        outline["title"] = _clip(" ".join(title.group(1).split()), 120)
    ids = []
    for match in _HTML_ID.finditer(content):
        entry = f"L{_line_of(content, match.start())} #{match.group(1)}"
        if entry not in ids:
            ids.append(entry)
        if len(ids) >= 40:
            break
    scripts = []
    for match in _HTML_SCRIPT_FUNC.finditer(content):
        name = match.group(1) or match.group(2)
        entry = f"L{_line_of(content, match.start())} {name}()"
        if name and entry not in scripts:
            scripts.append(entry)
        if len(scripts) >= 30:
            break
    endpoints = []
    for match in _HTML_ENDPOINT.finditer(content):
        path = match.group(1)
        if path not in endpoints:
            endpoints.append(path)
        if len(endpoints) >= 20:
            break
    if ids:
        outline["ids"] = ids
    if scripts:
        outline["scripts"] = scripts
    if endpoints:
        outline["endpoints"] = endpoints
    if not (ids or scripts or endpoints):
        return _text_outline(content, "html")
    return _fit(outline)


def _text_outline(content, kind="text"):
    lines = content.count("\n") + (0 if content.endswith("\n") else 1)
    head = [line.strip() for line in content.splitlines() if line.strip()][:8]
    return _fit({"kind": kind, "lines": lines, "head": [_clip(line, 160) for line in head]})


def outline_for(content, kind="python"):
    """Return a compact, deterministic outline for the given source kind."""
    if kind == "python":
        try:
            tree = ast.parse(content)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return _text_outline(content, "python")
        return _python_outline(content, tree)
    if kind == "json":
        return _json_outline(content)
    if kind == "html":
        return _html_outline(content)
    return _text_outline(content, kind or "text")


def kind_for_path(path, default="text"):
    lowered = str(path or "").lower()
    if lowered.endswith(".py"):
        return "python"
    if lowered.endswith(".json"):
        return "json"
    if lowered.endswith((".html", ".htm")):
        return "html"
    return default
