"""Theme diversity / project-level theme overrides and the component template library."""

import json

import pytest

from test_engineering_contract import frozen_contract

from backend.execution import browser_verify, frontend_assets, frontend_project
from backend.execution.frontend_design import frontend_design_guidance
from backend.execution.frontend_lint import css_source_issue, js_source_issue
from backend.planning.ui_requirements import ui_design_context

GOOD_ENTRY = (
    '<html><head><meta name="viewport" content="width=device-width"><title>工作台</title>'
    '<link rel="stylesheet" href="frontend/design-tokens.css"></head><body><main>'
    '<form id="app"><label for="a">名称</label><input id="a"><button type="submit">保存</button></form>'
    '<script>fetch("/api/action")</script></main></body></html>'
)


def test_every_theme_preset_passes_wcag_aa_contrast_for_all_text_tokens():
    assert len(frontend_assets.THEME_IDS) == 10
    assert {"slate", "terracotta", "forest", "ocean", "plum", "paper", "blossom",
            "cinema", "midnight", "noir"} == set(frontend_assets.THEME_IDS)
    for theme_id, preset in frontend_assets.THEME_PRESETS.items():
        checks = [
            ("ink/bg", preset["ink"], preset["bg"], 7.0),
            ("ink/surface", preset["ink"], preset["surface"], 7.0),
            ("muted/bg", preset["muted"], preset["bg"], 4.5),
            ("muted/surface", preset["muted"], preset["surface"], 4.5),
            ("accent-ink/accent", preset["accent_ink"], preset["accent"], 4.5),
            ("accent/surface", preset["accent"], preset["surface"], 4.5),
            ("accent/bg", preset["accent"], preset["bg"], 4.5),
            ("success/surface", preset["success"], preset["surface"], 4.5),
            ("warning/surface", preset["warning"], preset["surface"], 4.5),
            ("danger/surface", preset["danger"], preset["surface"], 4.5),
            ("danger-ink/danger", preset["danger_ink"], preset["danger"], 4.5),
        ]
        for label, first, second, minimum in checks:
            ratio = frontend_assets.contrast_ratio(first, second)
            assert ratio >= minimum, f"{theme_id} {label} contrast {ratio:.2f} < {minimum}"
        assert len(preset["chart"]) == 4
        assert preset["scheme"] in {"light", "dark"}


def test_theme_selection_is_requirement_driven_and_varies_between_projects():
    expected = {
        "影院在线选座深色电影主题": "cinema",
        "午夜霓虹赛博数据大屏": "midnight",
        "黑金奢华精品时尚": "noir",
        "森林生态农场健康": "forest",
        "暖色餐饮咖啡烘焙": "terracotta",
        "海洋旅行航空物流": "ocean",
        "艺术画廊美妆婚庆": "plum",
        "母婴亲子宠物甜品": "blossom",
        "纸本出版书店水墨国风": "paper",
        "视觉风格：ocean 的通用后台": "ocean",
    }
    for evidence, theme_id in expected.items():
        picked = frontend_assets.select_theme(evidence)
        assert picked["id"] == theme_id, (evidence, picked)
        assert picked["label"] and picked["reason"]
    # 无主题词的项目按种子确定性分配：同项目稳定，不同项目多数不同（不再千篇一律）。
    seeds = [f"项目-{index}-业务" for index in range(30)]
    picked = [frontend_assets.select_theme("", seed)["id"] for seed in seeds]
    assert len(set(picked)) >= 4
    assert picked[0] == frontend_assets.select_theme("", seeds[0])["id"]
    assert all(frontend_assets.THEME_PRESETS[item]["scheme"] == "light" for item in picked)
    assert frontend_assets.select_theme("", "")["id"] == frontend_assets.DEFAULT_THEME
    # 主题词优先于种子；显式主题声明优先于关键词。
    assert frontend_assets.select_theme("影院主题", "任意种子")["id"] == "cinema"
    assert frontend_assets.select_theme("影院主题，主题: paper", "任意种子")["id"] == "paper"


def test_tokens_css_is_rendered_per_theme_and_project_accent_override():
    cinema = frontend_assets.render_tokens_css("cinema")
    assert "theme: cinema" in cinema and "color-scheme: dark" in cinema
    assert '--fs-theme: "cinema"' in cinema and "--fs-chart-4:" in cinema
    paper = frontend_assets.render_tokens_css("paper")
    assert "theme: paper" in paper and "Georgia" in paper and "--fs-radius: 6px" in paper
    assert cinema != paper != frontend_assets.DESIGN_TOKENS_CSS
    override = frontend_assets.render_tokens_css("slate", "#0f766e")
    assert "--fs-accent: #0f766e" in override
    ink, ratio = frontend_assets.accent_ink_for("#0f766e")
    assert ink == "#ffffff" and ratio >= 4.5
    assert f"--fs-accent-ink: {ink}" in override
    assert frontend_assets.asset_digests("cinema")[frontend_assets.DESIGN_TOKENS_PATH] != \
        frontend_assets.asset_digests("slate")[frontend_assets.DESIGN_TOKENS_PATH]


def test_bundle_resolves_page_theme_declarations_and_rejects_bad_ones():
    plain = frontend_project.bundle_project(GOOD_ENTRY, {})
    assert plain["issues"] == [] and plain["theme"]["id"] in frontend_assets.THEME_IDS
    declared = GOOD_ENTRY.replace("<html>", '<html data-fs-theme="cinema" data-fs-accent="#22d3ee">')
    bundle = frontend_project.bundle_project(declared, {})
    assert bundle["issues"] == []
    assert bundle["theme"]["id"] == "cinema" and bundle["theme"]["source"] == "page"
    assert bundle["theme"]["accent_override"] == "#22d3ee"
    assert "--fs-accent: #22d3ee" in bundle["html"] and "color-scheme: dark" in bundle["html"]
    by_meta = GOOD_ENTRY.replace("</head>", '<meta name="fs-theme" content="plum"></head>')
    assert frontend_project.bundle_project(by_meta, {})["theme"]["id"] == "plum"
    unknown = GOOD_ENTRY.replace("<html>", '<html data-fs-theme="neon-wonderland">')
    issue = frontend_project.bundle_project(unknown, {})["issues"][0]
    assert issue["code"] == "FRONTEND_THEME_UNKNOWN" and "cinema" in issue["message"]
    bad_accent = GOOD_ENTRY.replace("</head>", '<meta name="fs-accent" content="blue"></head>')
    assert frontend_project.bundle_project(bad_accent, {})["issues"][0]["code"] == "FRONTEND_THEME_INVALID"
    low_contrast = GOOD_ENTRY.replace("</head>", '<meta name="fs-accent" content="#fef08a"></head>')
    resolved, issues = frontend_project.resolve_theme(low_contrast, None, None)
    # 浅黄强调色配白字对比度不足时不能静默通过（深墨前景可用则接受，不可用则报错）。
    ink, ratio = frontend_assets.accent_ink_for("#fef08a")
    if ratio < 4.5:
        assert issues and issues[0]["code"] == "FRONTEND_THEME_INVALID"
    else:
        assert resolved["accent_override"] == "#fef08a"
    assert frontend_project.bundle_project(low_contrast, {})["issues"] == [] or ratio < 4.5


def test_contract_keywords_and_context_select_theme_for_projects():
    movies = {"architecture": "影院在线选座票务系统，深色电影主题", "api_endpoints": []}
    picked = frontend_project.bundle_project(GOOD_ENTRY, {}, contract=movies)["theme"]
    assert picked["id"] == "cinema" and picked["source"] == "keyword"
    explicit = frontend_project.bundle_project(GOOD_ENTRY, {}, contract=movies, theme="paper")["theme"]
    assert explicit["id"] == "paper" and explicit["source"] == "context"
    # 页面声明优先于上下文。
    page_wins = GOOD_ENTRY.replace("<html>", '<html data-fs-theme="ocean">')
    assert frontend_project.bundle_project(page_wins, {}, contract=movies, theme="paper")["theme"]["id"] == "ocean"
    # 不同契约在无主题词时得到稳定的差异化主题族。
    contracts = [{"architecture": f"通用库存管理 {index}", "api_endpoints": []} for index in range(12)]
    themes = {frontend_project.bundle_project(GOOD_ENTRY, {}, contract=item)["theme"]["id"] for item in contracts}
    assert len(themes) >= 3


def test_ui_design_context_carries_theme_and_guidance_lists_templates():
    from test_frontend_design import campus_content, movie_content

    movie = ui_design_context(movie_content())
    assert movie["theme"]["id"] == "cinema" and movie["theme"]["scheme"] == "dark"
    campus = ui_design_context(campus_content())
    assert campus["theme"]["id"] in frontend_assets.THEME_IDS
    guidance = frontend_design_guidance(movie)
    assert "Resolved project theme: cinema" in guidance
    assert "data-fs-theme" in guidance and "design-tokens.css" in guidance
    for name in ("FS.table", "FS.chart", "FS.kpi", "FS.empty", "FS.setBusy", "FS.carousel", "FS.rovingGrid"):
        assert name in guidance, name
    assert len(guidance.encode("utf-8")) < 16_000
    assert len(frontend_assets.component_templates()) == 9
    assert js_source_issue("frontend/design-components.js", frontend_assets.DESIGN_COMPONENTS_JS) is None
    assert css_source_issue("frontend/design-components.css", frontend_assets.DESIGN_COMPONENTS_CSS) is None


def theme_page():
    return '''<!doctype html>
<html lang="zh-CN" data-fs-theme="cinema">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>票房看板</title>
<link rel="stylesheet" href="frontend/design-tokens.css">
<link rel="stylesheet" href="frontend/design-components.css">
</head>
<body>
<main class="fs-shell fs-stack">
  <header><h1>票房看板</h1></header>
  <form id="app" class="fs-card fs-stack">
    <div class="fs-field"><label class="fs-label" for="city">城市</label>
      <input class="fs-input" id="city" name="city" value="上海"></div>
    <button class="fs-btn fs-btn--primary" id="refresh" type="submit">刷新数据</button>
  </form>
  <section id="kpis" aria-label="核心指标"></section>
  <section id="chart" aria-label="趋势图表"></section>
  <section id="table" aria-label="订单表格"></section>
</main>
<script src="frontend/design-components.js"></script>
<script>
document.addEventListener("DOMContentLoaded", function () {
  FS.kpi(document.getElementById("kpis"), [
    { label: "今日票房", value: "¥ 128,400", hint: "较昨日 +12%" },
    { label: "上座率", value: "82%", hint: "热映 6 部" }
  ]);
  FS.chart(document.getElementById("chart"), { type: "bar", title: "近三日票房",
    labels: ["周一", "周二", "周三"], values: [88, 102, 128] });
  var rows = [{ film: "星际穿越", seats: 42 }, { film: "流浪地球", seats: 37 }];
  FS.table(document.getElementById("table"), { caption: "热映影片", rows: rows,
    columns: [{ key: "film", label: "影片" }, { key: "seats", label: "已售" }] });
  document.getElementById("refresh").addEventListener("click", function (event) {
    event.preventDefault();
    FS.table(document.getElementById("table"), { caption: "热映影片", rows: [],
      columns: [{ key: "film", label: "影片" }], emptyText: "暂无排片数据" });
    FS.toast("已刷新");
  });
});
</script>
</body>
</html>'''


def test_real_browser_accepts_dark_theme_page_and_rendered_component_templates():
    if browser_verify.unavailable_reason():
        pytest.skip("headless browser is unavailable")
    scenario = {"schema": "frontend-e2e/v1", "cases": [{
        "id": "refresh-empty", "requirement_ids": ["R1"],
        "steps": [
            {"action": "expect_text", "selector": "#kpis", "text": "今日票房"},
            {"action": "expect_text", "selector": "#table", "text": "星际穿越"},
            {"action": "click", "selector": "#refresh"},
            {"action": "expect_text", "selector": "#table", "text": "暂无排片数据"},
        ],
    }]}
    outcome = browser_verify.verify_project(
        {"frontend.html": theme_page()}, capabilities=["analytics_dashboard", "booking_flow"],
        e2e_documents={"tests/theme.e2e.json": json.dumps(scenario, ensure_ascii=False)})
    assert outcome["status"] == "passed", outcome.get("failures")
    assert outcome["bundle"]["theme"]["id"] == "cinema"
    report = outcome["report"]
    probes = report["audits"]["1440x900"]["interactions"]
    chart_probe = next(item for item in probes if item["capability"] == "analytics_dashboard")
    assert chart_probe["status"] == "passed"
    assert report["e2e"][0]["status"] == "PASS"
    tokens = report["apiRequests"]
    assert tokens == []
