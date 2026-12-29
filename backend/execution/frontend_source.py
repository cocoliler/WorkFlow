"""Static checks for the self-contained HTML entrypoint of a Python Web delivery."""

from html.parser import HTMLParser


class EntryPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = set()
        self.form_ids = set()
        self.external_asset = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.add(tag)
        if tag == "form":
            self.form_ids.add(attrs.get("id"))
        if (tag in {"iframe", "object", "embed", "base", "link"}
                or "src" in attrs or "srcset" in attrs
                or tag == "meta" and (attrs.get("http-equiv") or "").casefold() == "refresh"):
            self.external_asset = True

    handle_startendtag = handle_starttag


def inspect_html(content):
    page = EntryPage()
    try:
        page.feed(content)
        page.close()
    except (ValueError, RecursionError):
        return {"code": "HTML_SYNTAX"}
    if page.external_asset:
        return {"code": "HTML_EXTERNAL_ASSET"}
    if not {"html", "title", "main", "script", "style"} <= page.tags or "app" not in page.form_ids or 'id="app"' not in content:
        return {"code": "HTML_ENTRYPOINT_MISSING",
                "message": "Supply a complete HTML page with inline style/script and a form with id=app."}
    return None
