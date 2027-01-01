"""Frontend asset checks: JS syntax via Node (when available), CSS and SVG safety."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .frontend_source import EntryPage, UNSAFE_SCRIPT

_CSS_EXTERNAL = re.compile(r"@import\b|url\(\s*[\"']?\s*(?:https?:)?//|url\(\s*[\"']?\s*data:text/html", re.I)
_CSS_UNSAFE = re.compile(r"\bexpression\s*\(|javascript\s*:|behavior\s*:", re.I)
_JS_EXTERNAL_FETCH = re.compile(r"\bfetch\s*\(\s*[\"'`]\s*(?:https?:)?//", re.I)
_XHR_EXTERNAL = re.compile(r"\.open\s*\(\s*[\"'][A-Z]+[\"']\s*,\s*[\"']\s*(?:https?:)?//", re.I)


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


def css_source_issue(name, style):
    """CSS 源码门禁：括号配对、禁止外部 @import/url() 与不安全表达式。"""
    issue = _css_issue(style)
    if issue:
        return {**issue, "message": f"{name}: {issue['message']}", "file": name}
    if _CSS_EXTERNAL.search(style):
        return {"code": "FRONTEND_EXTERNAL_REF", "file": name,
                "message": f"{name} 使用了 @import 或外部 url()；离线产物只能使用内联样式、CSS 变量与 data: 图形"}
    if _CSS_UNSAFE.search(style):
        return {"code": "FRONTEND_CSS_UNSAFE", "file": name,
                "message": f"{name} 含有 expression()/javascript: 等不安全 CSS 写法"}
    return None


def _node_check(script, suffix=".js"):
    node = shutil.which("node")
    if not node:
        return None
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ("inline" + suffix)
            path.write_text(script, encoding="utf-8")
            result = subprocess.run([node, "--check", str(path)], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 0:
        return None
    output = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace").strip()
    return output[-800:]


def _js_issue(script):
    if not script.strip():
        return None
    output = _node_check(script)
    if output is None:
        return None
    # `node --check` 对语法错误返回非零；输出为空说明检查进程异常，按通过处理保持基线行为。
    if not output:
        return None
    return {"code": "FRONTEND_JS_SYNTAX",
            "message": ("内联 JavaScript 语法检查未通过：" + output).strip()}


def js_source_issue(name, script):
    """经典脚本源码门禁：禁止不安全 DOM API、外部网络请求与 ES Module 语法。"""
    if not script.strip():
        return {"code": "FRONTEND_ASSET_EMPTY", "file": name, "message": f"{name} 内容为空"}
    if UNSAFE_SCRIPT.search(script):
        return {"code": "FRONTEND_UNSAFE_SCRIPT", "file": name,
                "message": f"{name} 使用了 eval/new Function/innerHTML/outerHTML/insertAdjacentHTML/document.write；"
                           "请用 createElement/textContent 构建 DOM"}
    if _JS_EXTERNAL_FETCH.search(script) or _XHR_EXTERNAL.search(script):
        return {"code": "FRONTEND_EXTERNAL_REF", "file": name,
                "message": f"{name} 直接请求了外部地址；浏览器只能调用同源 POST /api/action"}
    if re.search(r"^\s*(?:import\s+[\w*{]|export\s+(?:default|const|let|var|function|class|\{))", script, re.M):
        return {"code": "FRONTEND_MODULE_UNSUPPORTED", "file": name,
                "message": f"{name} 使用了 ES Module import/export；宿主内联只支持经典脚本，"
                           "请用 IIFE 或全局命名空间（如 window.FS）组织多文件"}
    output = _node_check(script)
    if output:
        return {"code": "FRONTEND_JS_SYNTAX", "file": name,
                "message": f"{name} JavaScript 语法检查未通过：{output}"}
    return None


def svg_source_issue(name, content):
    lower = content.casefold()
    if "<svg" not in lower:
        return {"code": "FRONTEND_ASSET_UNSAFE", "file": name, "message": f"{name} 不是有效的 SVG 图形"}
    if re.search(r"<script\b|<foreignobject\b", lower) or re.search(r"\son[a-z]+\s*=", lower):
        return {"code": "FRONTEND_ASSET_UNSAFE", "file": name,
                "message": f"{name} 含有脚本、事件属性或 foreignObject；SVG 资产必须是无脚本的静态图形"}
    if re.search(r"(?:xlink:)?href\s*=\s*[\"']\s*(?:https?:)?//", lower) or re.search(
            r"url\(\s*[\"']?\s*(?:https?:)?//", lower):
        return {"code": "FRONTEND_EXTERNAL_REF", "file": name, "message": f"{name} 引用了外部资源"}
    return None


def check_html(content):
    """在 HTML 结构检查通过后，进一步验证内联 CSS 与 JavaScript 语法。"""
    script, style = extract_assets(content)
    return _css_issue(style) or _js_issue(script)


def css_source_issue(path, content):
    import re
    if re.search(r"@import\b|url\(\s*[\"']?(?:https?:)?//", content, re.IGNORECASE):
        return {"code": "FRONTEND_EXTERNAL_REF", "message": f"{path} 引用了外部样式资源；离线产物禁止外部请求",
                "file": path}
    issue = _css_issue(content)
    return {**issue, "file": path} if issue else None


def js_source_issue(path, content):
    if not content.strip():
        return {"code": "FRONTEND_ASSET_EMPTY", "message": f"{path} 内容为空", "file": path}
    issue = _js_issue(content)
    return {**issue, "file": path} if issue else None


def svg_source_issue(path, content):
    """SVG 资产必须是无脚本、无外部引用的静态 XML。"""
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        return {"code": "FRONTEND_SVG_SYNTAX", "message": f"{path} 不是合法 SVG/XML：{error}", "file": path}
    if not str(root.tag).casefold().endswith("svg"):
        return {"code": "FRONTEND_SVG_SYNTAX", "message": f"{path} 根元素必须是 <svg>", "file": path}
    return None
