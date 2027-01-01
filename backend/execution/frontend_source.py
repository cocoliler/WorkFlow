"""Static checks and capability signals for the self-contained HTML entrypoint."""

from __future__ import annotations

from html.parser import HTMLParser
import re

from backend.planning.ui_requirements import CAPABILITY_SPECS


#: 不安全 DOM/脚本写法：直接写 HTML 或执行字符串代码会绕过转义，静态门禁一律拒绝。
UNSAFE_SCRIPT = re.compile(
    r"\beval\s*\(|\bnew\s+Function\s*\(|\bdocument\.write\s*\("
    r"|\.innerHTML\s*=|\.outerHTML\s*=|\binsertAdjacentHTML\s*\("
)
_CONTROL_TAGS = {"input", "select", "textarea"}
_NON_TEXT_INPUTS = {"hidden", "submit", "button", "reset", "image"}


class EntryPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = set()
        self.form_ids = set()
        self.external_asset = False
        self.interactive = set()
        self.has_viewport = False
        self.has_label = False
        self.title_parts = []
        self.script_parts = []
        self.style_parts = []
        self.ids = []
        self.images = []
        self.controls = []
        self.labels_for = set()
        self._label_depth = 0
        self._current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.add(tag)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag == "form":
            self.form_ids.add(attrs.get("id"))
        if tag in {"input", "select", "textarea", "button"}:
            self.interactive.add(tag)
        if tag == "label":
            self._label_depth += 1
            if attrs.get("for"):
                self.labels_for.add(attrs["for"])
        if tag == "label" or any(name in attrs for name in ("aria-label", "aria-labelledby")):
            self.has_label = True
        if tag == "meta" and str(attrs.get("name", "")).casefold() == "viewport":
            self.has_viewport = True
        if tag in _CONTROL_TAGS:
            kind = str(attrs.get("type", "")).casefold()
            if not (tag == "input" and kind in _NON_TEXT_INPUTS):
                self.controls.append({
                    "tag": tag, "id": attrs.get("id") or "",
                    "aria": bool(attrs.get("aria-label") or attrs.get("aria-labelledby") or attrs.get("title")),
                    "wrapped": self._label_depth > 0,
                })
        if tag == "img":
            self.images.append({"alt": "alt" in attrs})
        if tag in {"iframe", "object", "embed", "base", "link"} or "srcset" in attrs or (
                tag == "meta" and str(attrs.get("http-equiv", "")).casefold() == "refresh"):
            self.external_asset = True
        if "src" in attrs:
            value = str(attrs.get("src") or "").strip().casefold()
            # 打包后的内联图片使用 data:image/...，仍属于自包含资源；其余 src 一律视为外部引用。
            if not (tag == "img" and value.startswith("data:image/")):
                self.external_asset = True
        if tag in {"script", "style", "title"}:
            self._current = tag

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "label" and self._label_depth > 0:
            self._label_depth -= 1
        if tag in {"script", "style", "title"} and self._current == tag:
            self._current = None

    def handle_data(self, data):
        if self._current == "script":
            self.script_parts.append(data)
        elif self._current == "style":
            self.style_parts.append(data)
        elif self._current == "title":
            self.title_parts.append(data)

    def unlabeled_controls(self):
        missing = []
        for control in self.controls:
            labelled = control["aria"] or control["wrapped"] or (
                control["id"] and control["id"] in self.labels_for)
            if not labelled:
                missing.append(control)
        return missing

    def duplicate_ids(self):
        seen, duplicates = set(), []
        for value in self.ids:
            if value in seen and value not in duplicates:
                duplicates.append(value)
            seen.add(value)
        return duplicates


_SIGNAL_PATTERNS = {
    "carousel": r"carousel|轮播|slide|slides|banner|swiper|hero-track|data-slide",
    "search_filter": r"type=[\"']?search|role=[\"']?search|(?:placeholder|name|id|aria-label)=[\"'][^\"']*"
                     r"(?:search|filter|sort|搜索|筛选|过滤|排序)",
    "selection_grid": r"aria-pressed|role=[\"']?grid|seat|座位|选座|slot|grid-cell",
    "booking_flow": r"预约|购票|下单|结算|支付|提交订单|确认订单|booking|checkout|stepper|\bsteps?\b|流程",
    "ticket_record": r"电子票|取票码|票券|票据|凭证|回执|订单详情|receipt|voucher|ticket|二维码|qrcode",
    "admin_console": r"管理后台|后台管理|管理端|admin|crud|审核|运营|管理",
    "analytics_dashboard": r"看板|仪表盘|图表|dashboard|chart|趋势|统计|analytics|svg|canvas",
    "mobile_responsive": r"@media\b",
}


def _parse(content):
    page = EntryPage()
    page.feed(content)
    page.close()
    return page


def feature_signals(content: str, page: EntryPage | None = None) -> dict[str, bool]:
    """识别页面实际包含的界面能力信号，供需求约束校验与验收测试使用。"""
    page = page or _parse(content)
    lower = content.casefold()
    style = "".join(page.style_parts)
    signals = {
        "theme_styling": bool(re.search(r"--[a-z][a-z0-9-]*\s*:", style) or re.search(r":root\s*\{", style)),
        "landing_hero": "header" in page.tags or "h1" in page.tags,
        "carousel": bool(re.search(_SIGNAL_PATTERNS["carousel"], lower)),
        "search_filter": bool(re.search(_SIGNAL_PATTERNS["search_filter"], lower) or (
            "<input" in lower and re.search(r"搜索|search|筛选|filter", lower))),
        "selection_grid": bool(re.search(_SIGNAL_PATTERNS["selection_grid"], lower)),
        "booking_flow": bool(re.search(_SIGNAL_PATTERNS["booking_flow"], lower)),
        "ticket_record": bool(re.search(_SIGNAL_PATTERNS["ticket_record"], lower)),
        "admin_console": "table" in page.tags or "dialog" in page.tags or bool(
            re.search(_SIGNAL_PATTERNS["admin_console"], lower)),
        "analytics_dashboard": "svg" in page.tags or "canvas" in page.tags or bool(
            re.search(_SIGNAL_PATTERNS["analytics_dashboard"], lower)),
        "mobile_responsive": bool(re.search(_SIGNAL_PATTERNS["mobile_responsive"], content))
        and page.has_viewport,
    }
    return signals


def inspect_html(content, required_capabilities=()):
    """校验自包含 HTML；需求识别出的能力必须能在页面中找到对应实现信号。"""
    if content.lstrip().startswith("```") or content.rstrip().endswith("```"):
        return {"code": "HTML_SYNTAX", "message": "Return raw HTML without Markdown code fences."}
    try:
        page = _parse(content)
    except (ValueError, RecursionError):
        return {"code": "HTML_SYNTAX"}
    if page.external_asset:
        return {"code": "HTML_EXTERNAL_ASSET",
                "message": "The page must stay self-contained: no external scripts/styles/images or <link> tags."}
    if not {"html", "title", "main", "script", "style"} <= page.tags or "app" not in page.form_ids:
        return {"code": "HTML_ENTRYPOINT_MISSING",
                "message": "Supply a complete HTML page with inline style/script and a form with id=app."}
    script = "".join(page.script_parts)
    if "/api/action" not in script:
        return {"code": "HTML_ACTION_ENDPOINT_MISSING",
                "message": "The inline script must call POST /api/action for every business action."}
    if UNSAFE_SCRIPT.search(script):
        return {"code": "HTML_UNSAFE_SCRIPT",
                "message": "Do not use eval, new Function, document.write, innerHTML/outerHTML assignment or "
                           "insertAdjacentHTML; build DOM nodes safely with textContent/createElement."}
    if not page.interactive:
        return {"code": "HTML_INTERACTIVE_MISSING",
                "message": "The page must provide visible user controls inside the form (input, select, textarea or button)."}
    if not page.has_viewport:
        return {"code": "HTML_VIEWPORT_MISSING",
                "message": "Add <meta name=viewport content='width=device-width, initial-scale=1'> for responsive layout."}
    if not page.has_label:
        return {"code": "HTML_ACCESSIBILITY_MISSING",
                "message": "Provide visible <label> elements or aria-labels for user controls."}
    missing = page.unlabeled_controls()
    if missing:
        control = missing[0]
        name = f"<{control['tag']}" + (f" id={control['id']}" if control["id"] else "") + ">"
        return {"code": "HTML_LABEL_MISSING",
                "message": f"Form control {name} has no accessible label; add <label for=id>, a wrapping <label>, "
                           "aria-label or aria-labelledby."}
    bad_images = [index for index, image in enumerate(page.images, 1) if not image["alt"]]
    if bad_images:
        return {"code": "HTML_IMAGE_ALT_MISSING",
                "message": f"Image #{bad_images[0]} is missing an alt attribute; describe the image or use alt='' "
                           "for decorative graphics."}
    duplicates = page.duplicate_ids()
    if duplicates:
        return {"code": "HTML_DUPLICATE_ID",
                "message": f"Duplicate id '{duplicates[0]}' breaks labels and accessibility references."}
    if not "".join(page.style_parts).strip():
        return {"code": "HTML_STYLE_MISSING",
                "message": "Provide inline CSS for a complete product interface instead of browser defaults."}
    if not "".join(page.title_parts).strip():
        return {"code": "HTML_TITLE_MISSING", "message": "Provide a meaningful <title> for the product page."}
    signals = feature_signals(content, page)
    for capability in required_capabilities or ():
        if capability in CAPABILITY_SPECS and not signals.get(capability):
            label = CAPABILITY_SPECS[capability][0]
            return {"code": "HTML_CAPABILITY_MISSING", "feature": capability,
                    "message": f"Signed requirements call for {label} ({capability}); "
                               f"the page shows no implementation of it. {CAPABILITY_SPECS[capability][2]}"}
    return None
