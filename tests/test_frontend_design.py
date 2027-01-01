import copy
import json
from pathlib import Path

from backend.execution.compiler import (FRONTEND_MODEL_CALLS, FRONTEND_TOOL_CALLS, FRONTEND_TOKENS_PER_CALL,
                                        node_budget)
from backend.execution.frontend_design import FRONTEND_ARTIFACT_BYTES, FRONTEND_DESIGN_GUIDANCE, frontend_design_guidance
from backend.execution.frontend_source import feature_signals, inspect_html
from backend.execution.web_entry import PAGE
from backend.planning.pm.prompt import build_prompt
from backend.planning.se_contracts import DesignSpecContent, PlanningConfig, SpecRevision, content_hash
from backend.planning.ui_requirements import CAPABILITY_IDS, frontend_task_issues, ui_design_context

ALL_CAPABILITIES = list(CAPABILITY_IDS)


def campus_content():
    spec = json.loads((Path(__file__).resolve().parents[1] / "spec_handoff/samples/campus-meeting.spec.json").read_text(encoding="utf-8"))
    return DesignSpecContent.model_validate(spec)


def movie_content():
    """一份与具体代码无关的签收规格：覆盖截图里的电影票务站界面能力。"""
    base = json.loads((Path(__file__).resolve().parents[1] / "spec_handoff/samples/campus-meeting.spec.json").read_text(encoding="utf-8"))
    movie = copy.deepcopy(base)
    movie.update({
        "product_name": "光影影院在线选座与票务平台",
        "background": "影院希望提供深色电影主题的在线购票网站，包含电影海报首页、宽幅轮播、影片搜索与筛选、"
                      "可视化座位图、电子票、管理后台与数据可视化看板，并适配移动端。",
        "goals": ["首页展示热映电影海报与轮播推荐", "搜索筛选影片并按场次选座购票", "生成电子票与取票码",
                  "管理后台维护影片场次与订单", "数据看板统计票房与上座率趋势"],
        "target_users": ["观众", "影院运营人员"],
        "delivery_requirements": ["交付电影海报首页、影片搜索筛选、可视化座位图、电子票与管理后台、数据可视化看板",
                                  "移动端适配"],
        "requirements": [
            {"id": "R01", "kind": "functional", "priority": "must",
             "text": "首页展示电影海报主视觉与宽幅轮播推荐，支持深色电影主题。", "acceptance_criteria": ["轮播可左右切换"]},
            {"id": "R02", "kind": "functional", "priority": "must", "text": "支持按片名搜索、类型筛选和排序。",
             "acceptance_criteria": ["筛选结果正确"]},
            {"id": "R03", "kind": "functional", "priority": "must", "text": "购票流程提供可视化座位图并可选择座位。",
             "acceptance_criteria": ["已选座位高亮"]},
            {"id": "R04", "kind": "functional", "priority": "must", "text": "支付成功后生成电子票和取票码。",
             "acceptance_criteria": ["电子票展示订单信息"]},
            {"id": "R05", "kind": "functional", "priority": "must", "text": "管理后台可维护影片、场次与订单。",
             "acceptance_criteria": ["后台列表可编辑"]},
            {"id": "R06", "kind": "functional", "priority": "must",
             "text": "数据可视化看板展示票房统计、趋势图表与上座率。", "acceptance_criteria": ["图表随数据更新"]},
            {"id": "R07", "kind": "nonfunctional", "priority": "must", "text": "移动端适配，手机浏览器可正常操作。",
             "acceptance_criteria": ["窄屏布局不溢出"]},
        ],
    })
    return DesignSpecContent.model_validate(movie)


def task(task_id, target, inputs=None):
    return {"task_id": task_id, "name": task_id, "description": "实现业务功能", "category": "development",
            "stage": "implementation", "priority": "medium", "assigned_role": "developer",
            "dependencies": ["logic"] if inputs else [], "inputs": inputs or [],
            "deliverables": [{"id": "out", "text": "交付物", "target_path": target}],
            "acceptance_criteria": ["可验收"], "source_requirement_ids": ["R1"], "rationale": "依据需求",
            "assumptions": [], "estimated_effort": None}


class Proposal:
    def __init__(self, tasks):
        from backend.planning.se_contracts import Task
        self.tasks = [Task.model_validate(row) for row in tasks]


def rich_page(padding=22_000):
    """模拟一份带全部能力的自包含产品页面；padding 用于超过旧 16KB 产物上限。"""
    filler = "/* " + ("layout grid token " * max(1, padding // 18)) + " */"
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>光影影院 · 在线选座购票</title>
<style>
:root {{ color-scheme: dark; --bg: #0b0f1a; --card: #151b2b; --ink: #f8fafc; --accent: #f59e0b; }}
body {{ margin: 0; background: var(--bg); color: var(--ink); font-family: system-ui, sans-serif; }}
.carousel .slide {{ display: grid; }}
.seat-map {{ display: grid; grid-template-columns: repeat(8, 1fr); gap: 6px; }}
@media (max-width: 760px) {{ .seat-map {{ grid-template-columns: repeat(4, 1fr); }} }}
{filler}
</style>
</head>
<body>
<header class="top"><h1>光影影院</h1><nav aria-label="主导航"><a href="#films">影片</a></nav></header>
<main>
  <section class="carousel" aria-label="推荐影片">
    <button type="button" id="prev-slide">上一张</button>
    <div class="slide" data-slide="1">热映推荐</div>
    <div class="dots"><button type="button" aria-current="true">1</button></div>
    <button type="button" id="next-slide">下一张</button>
  </section>
  <form id="app" aria-label="购票流程">
    <section class="booking steps">
      <h2>选座购票</h2>
      <label for="q">搜索影片</label>
      <input id="q" name="search" type="search" placeholder="搜索影片">
      <label for="genre">类型筛选</label>
      <select id="genre" name="filter"><option>全部</option><option>科幻</option></select>
      <section class="seat-map" role="grid" aria-label="座位图">
        <button type="button" class="seat" aria-pressed="false" aria-label="A排1座">A1</button>
        <button type="button" class="seat" aria-pressed="true" aria-label="A排2座">A2</button>
      </section>
      <label for="phone">手机号</label>
      <input id="phone" name="phone" type="tel" placeholder="用于接收取票码">
      <button type="submit" id="pay">确认购票并支付</button>
    </section>
  </form>
  <section class="receipt">
    <h2>电子票</h2>
    <p>取票码 <strong>FS-2027</strong></p>
    <button type="button" id="print">打印电子票</button>
  </section>
  <section class="admin">
    <h2>管理后台</h2>
    <table><thead><tr><th>影片</th><th>场次</th></tr></thead><tbody><tr><td>星际</td><td>19:30</td></tr></tbody></table>
    <dialog id="edit"><form method="dialog"><label for="title">影片名称</label><input id="title"></form></dialog>
  </section>
  <section class="dashboard">
    <h2>数据看板</h2>
    <svg role="img" aria-label="票房趋势" viewBox="0 0 120 40"><rect width="20" height="30" x="10" y="10"></rect></svg>
    <table><caption>上座率统计</caption><tr><td>今日</td><td>82%</td></tr></table>
  </section>
</main>
<script>
const state = {{ seats: [] }};
async function action(payload) {{ return fetch('/api/action', {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }}, body: JSON.stringify(payload) }}).then(r => r.json()); }}
document.getElementById('app').addEventListener('submit', event => {{ event.preventDefault(); action({{ action: 'pay', seats: state.seats }}); }});
</script>
</body>
</html>'''


def test_ui_requirements_are_derived_from_signed_spec_and_respect_opt_out():
    content = campus_content()
    context = ui_design_context(content)
    assert context["required"] is True
    assert context["deliverable"] == "frontend.html"
    assert any("预约界面" in line for line in context["evidence"])

    shipping = DesignSpecContent.model_validate({
        **content.model_dump(mode="json"),
        "background": "用现成的本地网页 JSON 输入框提交参数，不另建前端。",
        "delivery_requirements": ["运行环境：离线"],
        "technical_constraints": [],
    })
    assert ui_design_context(shipping)["required"] is False


def test_ui_capabilities_cover_rich_ticketing_site_and_generic_products():
    movie = ui_design_context(movie_content())
    assert movie["required"] is True
    found = [item["id"] for item in movie["capabilities"]]
    assert found == ALL_CAPABILITIES
    assert any("深色电影主题" in line for line in movie["capabilities"][0]["evidence"])
    assert all(item["label"] and item["evidence"] for item in movie["capabilities"])
    # 非电影需求也能识别出通用能力，不把行业词写死在判断里。
    campus = ui_design_context(campus_content())
    campus_ids = {item["id"] for item in campus["capabilities"]}
    assert {"search_filter", "booking_flow", "selection_grid"} <= campus_ids
    assert "carousel" not in campus_ids


def test_frontend_task_must_be_standalone_wired_and_frontend_hint_reaches_prompt():
    content = movie_content()
    missing = frontend_task_issues(Proposal([task("logic", "logic.py")]), content)
    assert missing[0]["code"] == "FRONTEND_PAGE_MISSING"
    assert "ui_design.capabilities" in missing[0]["suggestion"]

    wired = task("ui", "frontend.html", inputs=[{"kind": "task", "task_id": "logic", "deliverable_id": "out"}])
    mixed = frontend_task_issues(Proposal([wired, task("logic", "logic.py")]), content)
    assert mixed == []
    unwired = frontend_task_issues(Proposal([task("ui", "frontend.html"), task("logic", "logic.py")]), content)
    assert any(item["code"] == "FRONTEND_TASK_UNWIRED" for item in unwired)

    from backend.planning.se_contracts import Task
    bad_task = Task.model_validate({**wired,
                                    "deliverables": [{"id": "page", "text": "页面", "target_path": "frontend.html"},
                                                     {"id": "logic", "text": "逻辑", "target_path": "logic.py"}]})
    issues = frontend_task_issues(Proposal([bad_task]), content)
    assert issues[0]["code"] == "FRONTEND_TASK_MIXED"

    revision = SpecRevision(id="11111111-1111-4111-8111-111111111111",
                            spec_id="22222222-2222-4222-8222-222222222222", revision=1,
                            content=content, hash=content_hash(content), created_at="2026-11-16T08:00:00Z")
    config = PlanningConfig.model_validate({"model": "test-model", "granularity": "standard",
                                            "planning_constraints": []})
    system, user = build_prompt(revision, config).messages
    assert "ui_design.required=true" in system["content"] and "frontend.html" in system["content"]
    assert "ui_design.capabilities" in system["content"] and "POST /api/action" in system["content"]
    material = json.loads(user["content"])
    assert material["ui_design"]["required"] is True and material["ui_design"]["deliverable"] == "frontend.html"
    assert [item["id"] for item in material["ui_design"]["capabilities"]] == ALL_CAPABILITIES


def test_html_validation_requires_action_endpoint_responsive_and_accessible_controls():
    assert inspect_html(PAGE) is None
    assert inspect_html("<html><title>x</title><style>body{}</style><main><form id=app>"
                        "<textarea></textarea><button></button><script>fetch('/api/action')</script></form></main></html>"
                        )["code"] == "HTML_VIEWPORT_MISSING"
    base = ('<html><head><meta name="viewport" content="width=device-width"><title>x</title><style>body{color:#000}</style>'
            '</head><body><main><form id="app"><label for="a">A</label><input id="a"><button>Go</button></form>'
            '<script>fetch("/api/action")</script></main></body></html>')
    assert inspect_html(base) is None
    assert inspect_html(base.replace('/api/action', '/other'))["code"] == "HTML_ACTION_ENDPOINT_MISSING"
    assert inspect_html(base.replace('<label for="a">A</label>', ''))["code"] == "HTML_ACCESSIBILITY_MISSING"
    assert inspect_html(base.replace('<input id="a"><button>Go</button>', ''))["code"] == "HTML_INTERACTIVE_MISSING"
    assert inspect_html(base.replace('<title>x</title>', '<title> </title>'))["code"] == "HTML_TITLE_MISSING"
    assert inspect_html("```html\n" + base + "\n```")["code"] == "HTML_SYNTAX"


def test_html_capability_signals_and_requirement_enforcement():
    page = rich_page()
    signals = feature_signals(page)
    assert all(signals[key] for key in ALL_CAPABILITIES), [key for key in ALL_CAPABILITIES if not signals[key]]
    assert inspect_html(page) is None
    assert inspect_html(page, ALL_CAPABILITIES) is None
    base = ('<html><head><meta name="viewport" content="width=device-width"><title>x</title><style>body{color:#000}</style>'
            '</head><body><main><form id="app"><label for="a">A</label><input id="a"><button>Go</button></form>'
            '<script>fetch("/api/action")</script></main></body></html>')
    missing = inspect_html(base, ["analytics_dashboard", "carousel"])
    assert missing["code"] == "HTML_CAPABILITY_MISSING" and missing["feature"] == "analytics_dashboard"
    assert "图表" in missing["message"] or "看板" in missing["message"]


def test_frontend_design_guidance_requires_product_interface_not_json_console():
    assert "not a developer console" in FRONTEND_DESIGN_GUIDANCE
    for phrase in ("responsive", "aria-live", "POST /api/action", "form id=app", "empty states", "error"):
        assert phrase in FRONTEND_DESIGN_GUIDANCE
    ui = ui_design_context(movie_content())
    guidance = frontend_design_guidance(ui)
    assert guidance.startswith(FRONTEND_DESIGN_GUIDANCE)
    for phrase in ("append_candidate", "write_candidate", "read every upstream artifact", "POST /api/action",
                   "dark", "carousel", "seat map", "SVG", "dialog", "mobile"):
        assert phrase.casefold() in guidance.casefold(), phrase
    assert "analytics dashboard" in frontend_design_guidance(ui).casefold()
    assert len(guidance.encode("utf-8")) < 16_000


def test_frontend_budget_and_artifact_limit_are_larger_than_generic_tasks():
    assert FRONTEND_ARTIFACT_BYTES > 16_384
    budget = node_budget(1, frontend=True)
    assert budget["model_calls"] >= FRONTEND_MODEL_CALLS
    assert budget["tool_calls"] >= FRONTEND_TOOL_CALLS
    assert budget["total_tokens"] >= FRONTEND_MODEL_CALLS * FRONTEND_TOKENS_PER_CALL
    assert budget["duration_seconds"] >= 180
    assert node_budget(1)["model_calls"] < budget["model_calls"]
    assert len(rich_page().encode("utf-8")) > 16_384
    assert len(rich_page().encode("utf-8")) < FRONTEND_ARTIFACT_BYTES


def test_rich_frontend_packages_and_smoke_serves_with_backend_action(tmp_path):
    from io import BytesIO
    from uuid import uuid4
    from zipfile import ZipFile

    from backend.execution import delivery_build
    from backend.execution.runtime import prepare_workspace

    logic = (
        "def handle(state, request):\n"
        "    if request['action'] == 'list':\n"
        "        return {'state': state, 'result': {'films': ['星际穿越']}}\n"
        "    return {'state': state, 'result': {'ok': False}}\n"
    )
    page = rich_page()
    sources = {"frontend.html": page.encode("utf-8"), "logic.py": logic.encode("utf-8")}
    app = delivery_build._app(sources)
    with ZipFile(BytesIO(app)) as archive:
        embedded = archive.read("ui_page.py").decode("utf-8")
        assert "光影影院" in embedded and "append_candidate" not in embedded
        assert len(embedded.encode("utf-8")) > 16_384
    cases = [{"id": "C1", "requirement_ids": ["R1"],
              "steps": [{"request": {"action": "list"}, "expected": {"films": ["星际穿越"]}}]}]
    workspace = prepare_workspace(tmp_path / "delivery", str(uuid4()))
    report, code = delivery_build._run(
        workspace, delivery_build.BUILD_TOOL, app, cases, lambda *_: None, lambda: False, "")
    assert code == 0 and report["smoke"] == "PASS"
    assert report["homepage"] == 200 and report["http_steps"] == 1
