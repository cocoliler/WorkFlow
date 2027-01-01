"""Static checks for the self-contained HTML entrypoint of a Python Web delivery."""

from html.parser import HTMLParser


class EntryPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = set()
        self.form_ids = set()
        self.external_asset = False
        self.interactive = set()
        self.has_viewport = False
        self.has_label = False
        self.script_parts = []
        self.style_parts = []
        self._current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.add(tag)
        if tag == "form":
            self.form_ids.add(attrs.get("id"))
        if tag in {"input", "select", "textarea", "button"}:
            self.interactive.add(tag)
        if tag == "label" or any(name in attrs for name in ("aria-label", "aria-labelledby")):
            self.has_label = True
        if tag == "meta" and str(attrs.get("name", "")).casefold() == "viewport":
            self.has_viewport = True
        if (tag in {"iframe", "object", "embed", "base", "link"}
                or "src" in attrs or "srcset" in attrs
                or tag == "meta" and (attrs.get("http-equiv") or "").casefold() == "refresh"):
            self.external_asset = True
        if tag in {"script", "style"}:
            self._current = tag

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._current == tag:
            self._current = None

    def handle_data(self, data):
        if self._current == "script":
            self.script_parts.append(data)
        elif self._current == "style":
            self.style_parts.append(data)


def inspect_html(content):
    page = EntryPage()
    try:
        page.feed(content)
        page.close()
    except (ValueError, RecursionError):
        return {"code": "HTML_SYNTAX"}
    if page.external_asset:
        return {"code": "HTML_EXTERNAL_ASSET"}
    if not {"html", "title", "main", "script", "style"} <= page.tags or "app" not in page.form_ids:
        return {"code": "HTML_ENTRYPOINT_MISSING",
                "message": "Supply a complete HTML page with inline style/script and a form with id=app."}
    script = "".join(page.script_parts)
    if "/api/action" not in script:
        return {"code": "HTML_ACTION_ENDPOINT_MISSING",
                "message": "The inline script must call POST /api/action for every business action."}
    if not page.interactive:
        return {"code": "HTML_INTERACTIVE_MISSING",
                "message": "The page must provide visible user controls inside the form (input, select, textarea or button)."}
    if not page.has_viewport:
        return {"code": "HTML_VIEWPORT_MISSING",
                "message": "Add <meta name=viewport content='width=device-width, initial-scale=1'> for responsive layout."}
    if not page.has_label:
        return {"code": "HTML_ACCESSIBILITY_MISSING",
                "message": "Provide visible <label> elements or aria-labels for user controls."}
    if not "".join(page.style_parts).strip():
        return {"code": "HTML_STYLE_MISSING",
                "message": "Provide inline CSS for a complete product interface instead of browser defaults."}
    return None
