"""Inline frontend asset checks: JS syntax via Node (when available) and CSS brace balance."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile

from .frontend_source import EntryPage


def extract_assets(content):
    page = EntryPage()
    try:
        page.feed(content)
        page.close()
    except (ValueError, RecursionError):
        return "", ""
    return "".join(page.script_parts), "".join(page.style_parts)


def _css_issue(style):
    depth, quote, comment, index = 0, None, False, 0
    while index < len(style):
        char = style[index]
        following = style[index + 1] if index + 1 < len(style) else ""
        if comment:
            if char == "*" and following == "/":
                comment = False
                index += 2
                continue
        elif quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char == "/" and following == "*":
            comment = True
            index += 2
            continue
        elif char in "\"'":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return {"code": "FRONTEND_CSS_SYNTAX", "message": "CSS 中出现了多余的右花括号 }"}
        index += 1
    if comment:
        return {"code": "FRONTEND_CSS_SYNTAX", "message": "CSS 注释没有闭合"}
    if quote:
        return {"code": "FRONTEND_CSS_SYNTAX", "message": "CSS 字符串引号没有闭合"}
    if depth != 0:
        return {"code": "FRONTEND_CSS_SYNTAX", "message": "CSS 花括号没有成对闭合"}
    return None


def _js_issue(script):
    if not script.strip():
        return None
    node = shutil.which("node")
    if not node:
        return None
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inline.js"
            path.write_text(script, encoding="utf-8")
            result = subprocess.run([node, "--check", str(path)], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 0:
        return None
    output = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace").strip()
    return {"code": "FRONTEND_JS_SYNTAX",
            "message": ("内联 JavaScript 语法检查未通过：" + output[-800:]).strip()}


def check_html(content):
    """在 HTML 结构检查通过后，进一步验证内联 CSS 与 JavaScript 语法。"""
    script, style = extract_assets(content)
    return _css_issue(style) or _js_issue(script)
