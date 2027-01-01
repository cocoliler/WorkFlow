import shutil

from test_frontend_design import rich_page

from backend.execution.frontend_lint import check_html
from backend.execution.frontend_source import inspect_html
from backend.execution.real_runtime import _inspect_content


def test_valid_rich_page_passes_frontend_lint_and_runtime_inspection():
    page = rich_page()
    assert check_html(page) is None
    assert inspect_html(page) is None
    assert _inspect_content(page, {"kind": "html"}) is None


def test_css_brace_errors_are_rejected():
    page = rich_page().replace("</style>", ".broken { color: red;\n</style>", 1)
    issue = check_html(page)
    assert issue["code"] == "FRONTEND_CSS_SYNTAX"


def test_unsafe_inline_script_is_rejected_by_inspection():
    page = rich_page().replace("const state", "eval('unsafe'); const state", 1)
    issue = inspect_html(page)
    assert issue["code"] == "HTML_UNSAFE_SCRIPT"


def test_invalid_javascript_syntax_is_rejected_when_node_is_available():
    if not shutil.which("node"):
        return
    page = rich_page().replace(
        "const state = { seats: [] };",
        "const state = { seats: [] ;", 1)
    issue = _inspect_content(page, {"kind": "html"})
    assert issue["code"] == "FRONTEND_JS_SYNTAX"
