"""Host-provided frontend engineering project support.

A frontend deliverable is normally one self-contained ``frontend.html``.  For
larger products the same task may additionally deliver plain source files under
the reserved ``frontend/`` namespace (``frontend/styles.css``,
``frontend/components/seat-grid.js``, ``frontend/assets/logo.svg`` ...) while
the entry page references them with relative local paths.  The host resolves
and inlines those files into one self-contained page (``bundle_project``) so the
existing offline/CSP delivery profile keeps working unchanged.

The host also provides a small set of *virtual* assets that model output may
reference but never has to write itself:

* ``frontend/design-tokens.css``  - shared colour/space/radius tokens + themes
* ``frontend/design-components.css`` - accessible component baseline styles
* ``frontend/design-components.js``  - safe DOM/carousel/dialog/grid helpers
* ``frontend/api-client.js`` - contract-driven ``FS_API`` client for POST /api/action

Everything here is pure static analysis/transform: no model-authored code is
executed and no external resource is ever allowed into a bundle.
"""

from __future__ import annotations

import base64
from hashlib import sha256
import json
import re

from . import frontend_assets
from .frontend_contract import action_catalog, render_api_client

FRONTEND_ENTRY = "frontend.html"
COMPANION_PREFIX = "frontend/"
EXTENSIONS = (".css", ".js", ".svg")
#: 单个前端源文件（含伴随文件）允许的大小上限，与单页 HTML 产物上限一致。
FRONTEND_SOURCE_BYTES = 64 * 1024
#: 宿主内联打包后允许的总大小；多文件工程合计可超过单文件上限但仍受总预算约束。
FRONTEND_BUNDLE_BYTES = 192 * 1024
_SVG_BYTES = 24 * 1024
_JS_BYTES = 144 * 1024
_CSS_BYTES = 48 * 1024

_SEGMENT = re.compile(r"[a-z0-9_][a-z0-9_-]{0,40}\Z")
_FULL_NAME = re.compile(r"[a-z0-9_][a-z0-9_-]{0,40}\.(?:css|js|svg)\Z")

#: 宿主虚拟资产：路径 -> (内容, 类别)。模型不需要也不能自行交付这些路径。
VIRTUAL_ASSETS = {
    frontend_assets.DESIGN_TOKENS_PATH: ("css", frontend_assets.DESIGN_TOKENS_CSS),
    frontend_assets.DESIGN_COMPONENTS_CSS_PATH: ("css", frontend_assets.DESIGN_COMPONENTS_CSS),
    frontend_assets.DESIGN_COMPONENTS_JS_PATH: ("js", frontend_assets.DESIGN_COMPONENTS_JS),
}
API_CLIENT_PATH = "frontend/api-client.js"

_TAG = re.compile(r"<(link|script|img)\b[^>]*>", re.IGNORECASE | re.DOTALL)
_ATTR = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")
_TAG_NAME = re.compile(r"<\s*/?\s*([a-zA-Z][a-zA-Z0-9-]*)")


class BundleIssue(dict):
    """兼容宿主现有的 dict 报文约定。"""


def _issue(code, message, **extra):
    return {"code": code, "message": message, **extra}


def normalize_path(path):
    """把引用路径归一为项目相对路径；越界或非法的相对路径返回 None。"""
    if not isinstance(path, str):
        return None
    value = path.strip()
    if not value or "\\" in value or "\x00" in value or ":" in value:
        return None
    if value.startswith("/"):
        value = value.lstrip("/")
    while value.startswith("./"):
        value = value[2:]
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return "/".join(parts)


def is_entry_path(path) -> bool:
    return isinstance(path, str) and path.replace("\\", "/").casefold() == FRONTEND_ENTRY


def is_companion_path(path) -> bool:
    """合法的伴随源码路径：``frontend/<dirs?>/<name>.(css|js|svg)``。"""
    if not isinstance(path, str):
        return False
    value = path.replace("\\", "/")
    if not value.startswith(COMPANION_PREFIX) or ".." in value.split("/"):
        return False
    segments = value.split("/")[1:]
    if not segments or not _FULL_NAME.fullmatch(segments[-1]):
        return False
    return all(_SEGMENT.fullmatch(segment) for segment in segments[:-1])


def is_virtual_path(path) -> bool:
    return isinstance(path, str) and (path in VIRTUAL_ASSETS or path == API_CLIENT_PATH)


def is_frontend_path(path) -> bool:
    return is_entry_path(path) or is_companion_path(path)


def companion_kind(path):
    suffix = path.replace("\\", "/").rsplit(".", 1)[-1].casefold()
    return {"css": "css", "js": "js", "svg": "svg"}.get(suffix)


def _attrs(open_tag):
    inner = re.sub(r"^\s*<\s*[a-zA-Z0-9-]+", "", open_tag).rstrip(">").rstrip("/")
    return {match.group(1).casefold(): next((group for group in match.groups()[1:] if group is not None), "")
            for match in _ATTR.finditer(inner)}


def _refs(entry_html):
    """提取页面里的本地/外部资源引用（link[stylesheet]、script[src]、img[src]）。"""
    refs = []
    for match in _TAG.finditer(entry_html):
        tag = match.group(1).casefold()
        open_tag = match.group(0)
        attrs = _attrs(open_tag)
        if tag == "link":
            if attrs.get("rel", "").casefold().split() and "stylesheet" not in attrs.get("rel", "").casefold().split():
                refs.append({"tag": "link", "kind": "unsupported", "raw": open_tag, "url": attrs.get("href", "")})
                continue
            if not attrs.get("href"):
                continue
            refs.append({"tag": "link", "kind": "style", "raw": open_tag, "url": attrs["href"]})
        elif tag == "script":
            if "src" not in attrs:
                continue
            refs.append({"tag": "script", "kind": "script", "raw": open_tag, "url": attrs["src"],
                         "attrs": attrs})
        elif tag == "img":
            if "src" not in attrs:
                continue
            refs.append({"tag": "img", "kind": "asset", "raw": open_tag, "url": attrs["src"]})
    return refs


def _classify(url):
    value = (url or "").strip()
    if not value:
        return "empty", None
    if value.casefold().startswith("data:"):
        return "data", None
    if value.startswith("//") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", value):
        return "external", None
    normalized = normalize_path(value)
    if normalized is None:
        return "invalid", None
    return "local", normalized


def inspect_companion(path, content):
    """校验一个伴随源码文件；返回首个问题或 None。"""
    from .frontend_lint import css_source_issue, js_source_issue, svg_source_issue

    if not is_companion_path(path):
        return _issue("FRONTEND_ASSET_PATH", f"不支持的伴随文件路径 {path}；只允许 frontend/**/*.css|js|svg", file=str(path))
    if is_virtual_path(path):
        return _issue("FRONTEND_RESERVED_ASSET",
                      f"{path} 是宿主内置资产，不能作为交付物提交；页面可直接引用它，宿主会在打包时注入", file=path)
    if not isinstance(content, str) or not content.strip():
        return _issue("FRONTEND_ASSET_EMPTY", f"{path} 内容为空", file=path)
    size = len(content.encode("utf-8"))
    if size > FRONTEND_SOURCE_BYTES:
        return _issue("FRONTEND_SIZE_BUDGET", f"{path} 超过单文件上限 {FRONTEND_SOURCE_BYTES} 字节", file=path)
    kind = companion_kind(path)
    if kind == "css":
        return css_source_issue(path, content)
    if kind == "js":
        return js_source_issue(path, content)
    if kind == "svg":
        if len(content.encode("utf-8")) > _SVG_BYTES:
            return _issue("FRONTEND_SIZE_BUDGET", f"{path} 超过 SVG 资产大小上限 {_SVG_BYTES} 字节", file=path)
        return svg_source_issue(path, content)
    return _issue("FRONTEND_ASSET_PATH", f"不支持的伴随文件类型 {path}", file=path)


_HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")


def _page_theme_declarations(entry_html):
    """读取页面里的主题声明：<html data-fs-theme/data-fs-accent> 或 <meta name=fs-theme/fs-accent>。"""
    theme_id, accent = None, None
    opened = re.search(r"<html\b[^>]*>", entry_html or "", re.I)
    if opened:
        attrs = _attrs(opened.group(0))
        theme_id = attrs.get("data-fs-theme") or None
        accent = attrs.get("data-fs-accent") or None
    for meta in re.finditer(r"<meta\b[^>]*>", entry_html or "", re.I):
        attrs = _attrs(meta.group(0))
        name = attrs.get("name", "").casefold()
        if name == "fs-theme" and attrs.get("content"):
            theme_id = attrs["content"]
        elif name == "fs-accent" and attrs.get("content"):
            accent = attrs["content"]
    return theme_id, accent


def resolve_theme(entry_html, theme=None, contract=None):
    """按「页面声明 > 显式上下文 > 契约/需求关键词 > 项目种子」解析主题与强调色覆盖。"""
    issues, source, explicit = [], None, ""
    declared_id, declared_accent = _page_theme_declarations(entry_html)
    chosen = None
    if declared_id:
        candidate = declared_id.strip().casefold()
        if candidate in frontend_assets.THEME_PRESETS:
            chosen, source, explicit = candidate, "page", declared_id
        else:
            issues.append(_issue("FRONTEND_THEME_UNKNOWN",
                                 f"页面声明的主题 {declared_id} 不存在；可用主题: {', '.join(frontend_assets.THEME_IDS)}"))
    if chosen is None and theme:
        candidate = theme.get("id") if isinstance(theme, dict) else str(theme)
        candidate = str(candidate or "").strip().casefold()
        if candidate in frontend_assets.THEME_PRESETS:
            chosen, source = candidate, "context"
        elif candidate:
            issues.append(_issue("FRONTEND_THEME_UNKNOWN",
                                 f"上下文中指定的主题 {candidate} 不存在；可用主题: {', '.join(frontend_assets.THEME_IDS)}"))
    if chosen is None:
        evidence, seed = "", ""
        if contract:
            evidence = json.dumps(contract, ensure_ascii=False, sort_keys=True)
            seed = evidence
        picked = frontend_assets.select_theme(evidence, seed)
        chosen, source, explicit = picked["id"], picked["source"], picked.get("reason", "")
    accent_override = None
    if declared_accent:
        normalized = declared_accent.strip()
        if not _HEX.fullmatch(normalized):
            issues.append(_issue("FRONTEND_THEME_INVALID",
                                 f"强调色声明 {declared_accent[:20]} 不是 #rrggbb 格式的十六进制颜色"))
        else:
            normalized = normalized.casefold()
            ink, ratio = frontend_assets.accent_ink_for(normalized)
            if ratio < 4.5:
                issues.append(_issue("FRONTEND_THEME_INVALID",
                                     f"强调色 {normalized} 与自动前景色 {ink} 对比度仅 {ratio:.2f}，低于 4.5:1，请换更深/更浅的强调色"))
            else:
                accent_override = normalized
    resolved = frontend_assets.theme_tokens({"id": chosen, "source": source, "reason": explicit}, accent_override)
    resolved["accent_override"] = accent_override
    return resolved, issues


def virtual_sources(contract=None, theme=None, accent=None):
    """返回本次打包可用的宿主虚拟资产：path -> 内容；令牌样式按项目主题渲染。"""
    if isinstance(theme, dict) and "tokens" in theme:
        tokens_css = frontend_assets.render_tokens_css(theme.get("id"), accent or theme.get("accent_override"))
    else:
        tokens_css = frontend_assets.render_tokens_css(theme, accent)
    assets = {path: content for path, (_, content) in VIRTUAL_ASSETS.items()}
    assets[frontend_assets.DESIGN_TOKENS_PATH] = tokens_css
    assets[API_CLIENT_PATH] = render_api_client(action_catalog(contract))
    return assets


def bundle_project(entry_html, companions=None, *, contract=None, capabilities=(), theme=None):
    """把入口页与其伴随/虚拟文件打包为单个自包含 HTML。

    返回 ``{"html", "issues", "warnings", "inlined", "bytes", "theme"}``；``issues``
    非空时 ``html`` 为原始入口页，调用方必须先阻断。
    """
    companions = dict(companions or {})
    issues, warnings, inlined = [], [], []
    resolved_theme, theme_issues = resolve_theme(entry_html, theme, contract)
    issues.extend(theme_issues)
    virtual = virtual_sources(contract, resolved_theme, resolved_theme.get("accent_override"))
    theme_info = {"id": resolved_theme["id"], "label": resolved_theme["label"], "scheme": resolved_theme["scheme"],
                  "source": resolved_theme.get("source"), "reason": resolved_theme.get("reason", ""),
                  "accent_override": resolved_theme.get("accent_override")}
    available = {**companions, **virtual}
    # 伴随文件本身先校验（路径、大小、语法、安全），即使未被引用也拒绝非法文件。
    for path in sorted(companions):
        issue = inspect_companion(path, companions[path])
        if issue:
            issues.append(issue)
    if issues:
        return {"html": entry_html, "issues": issues, "warnings": warnings, "inlined": inlined,
                "bytes": len(entry_html.encode("utf-8")), "theme": theme_info}

    replacements = []
    referenced = set()
    for ref in _refs(entry_html):
        kind, value = _classify(ref["url"])
        if kind == "data":
            continue
        if kind == "empty":
            continue
        if kind == "external":
            issues.append(_issue("FRONTEND_EXTERNAL_REF",
                                 f"页面引用了外部资源 {ref['url'][:120]}；离线产物只允许本地伴随文件或宿主资产",
                                 reference=ref["url"][:160]))
            continue
        if kind == "invalid":
            issues.append(_issue("FRONTEND_ASSET_PATH", f"页面引用了非法资源路径 {ref['url'][:120]}"))
            continue
        name = value
        if ref["kind"] == "unsupported" and name not in available:
            issues.append(_issue("FRONTEND_ASSET_UNSUPPORTED",
                                 f"不支持的 <link> 引用 {name}；除样式表外不要链接外部/本地资源"))
            continue
        if name not in available:
            issues.append(_issue("FRONTEND_ASSET_MISSING",
                                 f"页面引用的本地文件 {name} 不在本任务交付物中；请同时交付 {name}"
                                 f"（或改用宿主资产 {', '.join(sorted(VIRTUAL_ASSETS))}）",
                                 reference=name))
            continue
        if ref["kind"] == "unsupported":
            issues.append(_issue("FRONTEND_ASSET_UNSUPPORTED", f"不支持的 <link> 引用 {name}"))
            continue
        expected_kind = {"style": "css", "script": "js", "asset": "svg"}[ref["kind"]]
        if companion_kind(name) != expected_kind:
            issues.append(_issue("FRONTEND_ASSET_KIND",
                                 f"{name} 被当作 {expected_kind} 引用，但文件类型不匹配；"
                                 "样式表用 .css、脚本用 .js、图片用 .svg"))
            continue
        content = available[name]
        if ref["kind"] == "script":
            attrs = ref.get("attrs") or {}
            script_type = attrs.get("type", "").casefold().strip()
            if script_type == "module":
                issues.append(_issue("FRONTEND_MODULE_UNSUPPORTED",
                                     f"{name} 以 type=module 引入；宿主内联打包只支持经典脚本"
                                     "（共享全局作用域、按引用顺序执行），请去掉 type=module 并用 IIFE/命名空间组织"))
                continue
            if attrs.get("defer") is not None or attrs.get("async") is not None:
                issues.append(_issue("FRONTEND_SCRIPT_ATTR",
                                     f"本地脚本 {name} 不要使用 defer/async；把 <script src> 放在 </body> 前即可按顺序内联执行"))
                continue
            replacement = f'<script data-source="{name}">\n{content}\n</script>'
        elif ref["kind"] == "style":
            replacement = f'<style data-source="{name}">\n{content}\n</style>'
        else:
            encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
            replacement = ref["raw"].replace(ref["url"], f"data:image/svg+xml;base64,{encoded}")
        replacements.append((ref["raw"], replacement))
        referenced.add(name)
        if name not in inlined:
            inlined.append(name)

    for path in sorted(companions):
        if path not in referenced:
            warnings.append(_issue("FRONTEND_ASSET_UNUSED",
                                   f"伴随文件 {path} 未被 frontend.html 引用，不会进入打包结果", file=path))

    bundled = entry_html
    for raw, replacement in replacements:
        if raw not in bundled:
            issues.append(_issue("FRONTEND_ASSET_MISSING", "页面结构在打包前发生变化，请重新提交"))
            break
        bundled = bundled.replace(raw, replacement, 1)

    size = len(bundled.encode("utf-8"))
    if size > FRONTEND_BUNDLE_BYTES:
        issues.append(_issue("FRONTEND_SIZE_BUDGET",
                             f"内联打包后共 {size} 字节，超过总预算 {FRONTEND_BUNDLE_BYTES} 字节；请精简代码或拆分资源"))
    if issues:
        return {"html": entry_html, "issues": issues, "warnings": warnings, "inlined": inlined,
                "bytes": len(entry_html.encode("utf-8")), "theme": theme_info}
    return {"html": bundled, "issues": [], "warnings": warnings, "inlined": inlined, "bytes": size,
            "theme": theme_info}


def bundle_from_files(files, *, contract=None, capabilities=(), theme=None):
    """从 ``{target_path: text}`` 的交付物集合里取出入口页和伴随文件并打包。"""
    files = {str(path).replace("\\", "/"): content for path, content in files.items()}
    entry = files.get(FRONTEND_ENTRY)
    if not isinstance(entry, str):
        return None
    companions = {path: content for path, content in files.items()
                  if path != FRONTEND_ENTRY and is_companion_path(path)}
    return bundle_project(entry, companions, contract=contract, capabilities=capabilities, theme=theme)


def usage_digest(paths):
    return sha256("\n".join(sorted(paths)).encode("utf-8")).hexdigest()[:16]


_CLIENT_MARKER = 'data-source="frontend/api-client.js"'
_CALL_LITERAL = re.compile(r"""FS_API\s*\.\s*call\s*\(\s*(['"])([A-Za-z0-9_]+)\1""")
_PAYLOAD_TYPES = {"array", "object", "string", "number", "integer", "boolean"}


def _split_top_level(body):
    """把对象字面量内部按顶层逗号拆成字段片段（跳过字符串与嵌套括号）。"""
    parts, start, depth, quote, escaped = [], 0, 0, None, False
    for index, char in enumerate(body):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'`":
            quote = char
        elif char in "{([":
            depth += 1
        elif char in "})]":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:index])
            start = index + 1
    parts.append(body[start:])
    return parts


def _object_literal_fields(source, start):
    """从 ``source[start] == '{'`` 起读取对象字面量的顶层字段；无法闭合返回 None。"""
    depth, quote, escaped = 0, None, False
    for index in range(start, len(source)):
        char = source[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'`":
            quote = char
        elif char in "{([":
            depth += 1
        elif char in "})]":
            depth -= 1
            if depth == 0:
                if char != "}":
                    return None
                body = source[start + 1:index]
                fields = {}
                for part in _split_top_level(body):
                    if ":" not in part or part.strip().startswith("..."):
                        continue
                    key, _, value = part.partition(":")
                    key = key.strip().strip("\"'`")
                    if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$-]*", key):
                        continue
                    fields[key] = value.strip()
                return fields
    return None


def _literal_kind(value):
    if not value:
        return None
    head = value[0]
    if head == "[":
        return "array"
    if head == "{":
        return "object"
    if head in "\"'`":
        return "string"
    if value in {"true", "false"}:
        return "boolean"
    if value in {"null", "undefined"}:
        return None
    if re.match(r"^-?(?:\d+\.?\d*|\.\d+)", value):
        return "number"
    return None


def _type_mismatch(declared, actual):
    if declared not in _PAYLOAD_TYPES or actual not in _PAYLOAD_TYPES:
        return False
    if declared == "number" and actual in {"number"}:
        return False
    return declared != actual


def payload_type_issues(scanned, catalog):
    """检查 FS_API.call(action, {...}) 的字面量载荷字段类型是否与冻结契约一致。

    典型场景：前端把图片以数组提交，而后端接口契约声明该字段为对象映射
    （文件名 -> 内容）；这类跨模块数据结构不一致必须在提交/组装时拦截，
    不能等到运行期或人工验收才暴露。
    """
    if not scanned or not isinstance(catalog, list):
        return []
    actions = {item.get("name"): item for item in catalog
               if isinstance(item, dict) and isinstance(item.get("name"), str)}
    issues = []
    for match in _CALL_LITERAL.finditer(scanned):
        action = actions.get(match.group(2))
        if not action:
            continue
        cursor = match.end()
        while cursor < len(scanned) and scanned[cursor].isspace():
            cursor += 1
        if cursor >= len(scanned) or scanned[cursor] != ",":
            continue
        cursor += 1
        while cursor < len(scanned) and scanned[cursor].isspace():
            cursor += 1
        if cursor >= len(scanned) or scanned[cursor] != "{":
            continue
        fields = _object_literal_fields(scanned, cursor)
        if not fields:
            continue
        declared = {field["name"]: field.get("type", "any")
                    for field in action.get("fields") or () if isinstance(field, dict) and field.get("name")}
        for name, raw in sorted(fields.items()):
            declared_type = declared.get(name)
            actual = _literal_kind(raw)
            if declared_type and _type_mismatch(declared_type, actual):
                issues.append({
                    "code": "FRONTEND_CONTRACT_FIELD_TYPE", "action": action["name"],
                    "field": name, "declared": declared_type, "actual": actual,
                    "message": (f"FS_API.call('{action['name']}') 的字段 {name} 在冻结契约中声明为 "
                                f"{declared_type}，但页面传入 {actual} 字面量；前后端必须使用同一数据结构，"
                                "数组与对象映射（如文件名 -> 图片内容）不能混用"),
                })
    return issues


def contract_usage_issue(bundled_html, contract=None):
    """打包后的页面与冻结契约一致性：必须真正引入客户端，字面量 action 必须在导出目录内。"""
    from .frontend_contract import action_catalog

    text = bundled_html or ""
    scanned = re.sub(r'<script data-source="frontend/api-client\.js">.*?</script>', "", text, flags=re.S)
    if re.search(r"\bFS_API\b", scanned) and _CLIENT_MARKER not in text:
        return {"code": "FRONTEND_API_CLIENT_MISSING",
                "message": f"页面使用了 FS_API，但没有引入宿主契约客户端；请在 </body> 前添加 "
                           f'<script src="{API_CLIENT_PATH}"></script>（由宿主按冻结契约生成）'}
    try:
        catalog = action_catalog(contract) if contract else []
    except Exception:  # 契约投影缺失/异常时退化为仅做客户端存在性检查
        catalog = []
    names = {item.get("name") for item in catalog if isinstance(item, dict) and isinstance(item.get("name"), str)}
    if not names:
        return None
    for match in _CALL_LITERAL.finditer(scanned):
        if match.group(2) not in names:
            return {"code": "FRONTEND_CONTRACT_ACTION_UNKNOWN", "action": match.group(2),
                    "message": f"FS_API.call('{match.group(2)}') 不在冻结契约导出的操作目录中；"
                               f"可用操作: {'、'.join(sorted(names))}"}
    type_issues = payload_type_issues(scanned, catalog)
    return type_issues[0] if type_issues else None


def embed_contract_issue(bundled_html, ui_design=None, host_integration=False):
    """P1-10：要求嵌入宿主页面时，必须提供可挂载组件接口而不是独立弹窗页。"""
    required = bool(host_integration)
    if not required and isinstance(ui_design, dict):
        info = ui_design.get("host_integration")
        if isinstance(info, dict):
            required = bool(info.get("required"))
        elif isinstance(info, bool):
            required = info
    if not required:
        return None
    text = bundled_html or ""
    scripts = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script>", text, flags=re.S | re.I))
    scanned = re.sub(r'<script data-source="frontend/api-client\.js">.*?</script>', "", scripts, flags=re.S)
    if not re.search(r"\bFS_COMPONENT\b", scanned) or not re.search(r"\bmount\b", scanned):
        return {
            "code": "FRONTEND_EMBED_API_MISSING",
            "message": ("签收需求要求该界面嵌入宿主页面/作为表单片段集成：页面必须暴露可挂载组件接口 "
                        "window.FS_COMPONENT = { mount(container, options), unmount() }，在宿主提供的容器内"
                        "就地渲染表单/编辑器；不能只生成独立页面或独立弹窗作为唯一入口"),
        }
    return None
