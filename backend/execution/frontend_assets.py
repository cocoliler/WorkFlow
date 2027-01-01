"""Theme-aware design tokens, enumerable component templates and safe DOM helpers.

Instead of one fixed palette for every generated app, the host ships a curated
catalogue of contrast-checked theme presets (light business themes, warm/cool
brand palettes, editorial paper, cinema/midnight/noir dark themes).  The theme
for a project is resolved deterministically:

1. an explicit declaration in the entry page (``<html data-fs-theme="cinema">``
   or ``<meta name="fs-theme" content="cinema">``);
2. an explicit context value passed by the caller (``ui_design.theme``);
3. requirement keywords found in the frozen contract / signed text
   (e.g. 影院 → cinema, 森林 → forest, 暖色餐饮 → terracotta);
4. otherwise a deterministic palette family derived from a project seed, so
   two unrelated projects do not automatically share the same look.

Projects may also override only the accent colour via ``<meta name="fs-accent"
content="#rrggbb">``; the matching foreground token (``--fs-accent-ink``) is
recomputed for contrast.  All presets below are verified by unit tests for
WCAG AA contrast (4.5:1) on every text token pair.

Pages reference the virtual files ``frontend/design-tokens.css`` (rendered for
the resolved theme), ``frontend/design-components.css`` and
``frontend/design-components.js``; the host injects them while bundling.
"""

from __future__ import annotations

from hashlib import sha256
import re

VERSION = "2.0"

DESIGN_TOKENS_PATH = "frontend/design-tokens.css"
DESIGN_COMPONENTS_CSS_PATH = "frontend/design-components.css"
DESIGN_COMPONENTS_JS_PATH = "frontend/design-components.js"

DEFAULT_THEME = "slate"

_SANS = 'system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif'
_SERIF = 'Georgia, "Songti SC", "Noto Serif SC", "SimSun", serif'

#: 主题预设目录：每个预设都带完整令牌与检测关键词，顺序即关键词匹配优先级（深色优先）。
THEME_PRESETS = {
    "slate": {
        "label": "中性石板", "scheme": "light",
        "description": "浅色中性底与蓝色主操作色，适合通用业务、工作台与后台",
        "bg": "#f5f6fa", "surface": "#ffffff", "surface_alt": "#eef1f7",
        "ink": "#141923", "muted": "#566074", "line": "#d8dde8",
        "accent": "#1d4ed8", "accent_ink": "#ffffff",
        "success": "#15803d", "warning": "#9a4a06", "danger": "#b91c1c", "danger_ink": "#ffffff",
        "chart": ["#1d4ed8", "#0f766e", "#b45309", "#9f1239"],
        "radius_sm": "8px", "radius": "14px",
        "shadow": "0 10px 30px rgba(15, 23, 42, 0.08)", "font": _SANS,
    },
    "terracotta": {
        "label": "暖陶橙", "scheme": "light",
        "description": "暖色米白底与陶土橙强调色，适合餐饮、家居、手作与生活方式产品",
        "bg": "#faf5ef", "surface": "#fffdf9", "surface_alt": "#f3e8dc",
        "ink": "#2b1b12", "muted": "#6b4f40", "line": "#e6d4c3",
        "accent": "#a8431a", "accent_ink": "#ffffff",
        "success": "#2f6f3e", "warning": "#8a4a0f", "danger": "#a4261b", "danger_ink": "#ffffff",
        "chart": ["#a8431a", "#3f6f4a", "#8a6d1f", "#7c2d4f"],
        "radius_sm": "10px", "radius": "16px",
        "shadow": "0 12px 28px rgba(90, 52, 20, 0.12)", "font": _SANS,
    },
    "forest": {
        "label": "森系绿", "scheme": "light",
        "description": "自然浅绿底与森林绿强调色，适合健康、农业、环保与户外场景",
        "bg": "#f3f8f3", "surface": "#ffffff", "surface_alt": "#e4efe5",
        "ink": "#10201a", "muted": "#46604f", "line": "#cddfd2",
        "accent": "#17624a", "accent_ink": "#ffffff",
        "success": "#166534", "warning": "#855500", "danger": "#9f1f1f", "danger_ink": "#ffffff",
        "chart": ["#17624a", "#0e7490", "#a16207", "#9f1239"],
        "radius_sm": "8px", "radius": "14px",
        "shadow": "0 10px 28px rgba(16, 60, 38, 0.10)", "font": _SANS,
    },
    "ocean": {
        "label": "海蓝", "scheme": "light",
        "description": "清爽冷蓝底与海蓝强调色，适合旅行、物流、医疗与数据类产品",
        "bg": "#f1f7fc", "surface": "#ffffff", "surface_alt": "#e1eef8",
        "ink": "#0d2133", "muted": "#44607a", "line": "#c6daea",
        "accent": "#0b5f8a", "accent_ink": "#ffffff",
        "success": "#146c43", "warning": "#8a5200", "danger": "#a42323", "danger_ink": "#ffffff",
        "chart": ["#0b5f8a", "#0f766e", "#b45309", "#9d174d"],
        "radius_sm": "8px", "radius": "14px",
        "shadow": "0 10px 30px rgba(11, 70, 110, 0.10)", "font": _SANS,
    },
    "plum": {
        "label": "梅紫", "scheme": "light",
        "description": "淡紫底与梅紫强调色，适合艺术、演出、美妆与婚庆类产品",
        "bg": "#f8f3fb", "surface": "#ffffff", "surface_alt": "#efe3f5",
        "ink": "#25142e", "muted": "#5f4a6c", "line": "#e0cfe9",
        "accent": "#74298a", "accent_ink": "#ffffff",
        "success": "#2f6a3a", "warning": "#875000", "danger": "#a0243a", "danger_ink": "#ffffff",
        "chart": ["#74298a", "#0e7490", "#a16207", "#9f1239"],
        "radius_sm": "10px", "radius": "16px",
        "shadow": "0 12px 30px rgba(70, 30, 90, 0.12)", "font": _SANS,
    },
    "paper": {
        "label": "纸本墨", "scheme": "light",
        "description": "米色纸张质感、衬线字体与克制圆角，适合出版、文化、阅读与极简品牌",
        "bg": "#f7f3ea", "surface": "#fffdf7", "surface_alt": "#efe8d8",
        "ink": "#241f17", "muted": "#5e5442", "line": "#ddd3be",
        "accent": "#7a3e12", "accent_ink": "#ffffff",
        "success": "#3d6b35", "warning": "#7d5000", "danger": "#9c2a1e", "danger_ink": "#ffffff",
        "chart": ["#7a3e12", "#3f5e52", "#8a6d1f", "#7c2d4f"],
        "radius_sm": "4px", "radius": "6px",
        "shadow": "0 6px 18px rgba(60, 44, 20, 0.08)", "font": _SERIF,
    },
    "blossom": {
        "label": "柔粉", "scheme": "light",
        "description": "柔和粉调与玫红强调色，适合母婴、亲子、宠物与甜品护理类产品",
        "bg": "#fdf4f6", "surface": "#ffffff", "surface_alt": "#f9e4ea",
        "ink": "#2c1620", "muted": "#6d4a56", "line": "#efd1da",
        "accent": "#a3245a", "accent_ink": "#ffffff",
        "success": "#2f6f45", "warning": "#8a5200", "danger": "#a32030", "danger_ink": "#ffffff",
        "chart": ["#a3245a", "#4f6d9a", "#8a6d1f", "#3f7a6a"],
        "radius_sm": "12px", "radius": "18px",
        "shadow": "0 12px 28px rgba(120, 40, 70, 0.10)", "font": _SANS,
    },
    "cinema": {
        "label": "影院黑金", "scheme": "dark",
        "description": "深色影院底与琥珀金强调色，适合电影票务、夜间与沉浸式展示",
        "bg": "#0b0f1a", "surface": "#151c2c", "surface_alt": "#1d2739",
        "ink": "#f4f7fc", "muted": "#aab5c9", "line": "#2a3550",
        "accent": "#f5b13d", "accent_ink": "#1f2937",
        "success": "#4ade80", "warning": "#fbbf24", "danger": "#fca5a5", "danger_ink": "#1f2937",
        "chart": ["#f5b13d", "#38bdf8", "#4ade80", "#f472b6"],
        "radius_sm": "10px", "radius": "16px",
        "shadow": "0 10px 30px rgba(0, 0, 0, 0.45)", "font": _SANS,
    },
    "midnight": {
        "label": "午夜靛蓝", "scheme": "dark",
        "description": "深蓝夜色与青色强调色，适合科技、监控、电竞与数据大屏",
        "bg": "#081120", "surface": "#101c30", "surface_alt": "#17273f",
        "ink": "#eef4ff", "muted": "#a3b6d4", "line": "#24385a",
        "accent": "#5cc8ff", "accent_ink": "#042033",
        "success": "#6ee7b7", "warning": "#fcd34d", "danger": "#fda4af", "danger_ink": "#2a0a10",
        "chart": ["#5cc8ff", "#6ee7b7", "#fcd34d", "#f0abfc"],
        "radius_sm": "6px", "radius": "12px",
        "shadow": "0 10px 30px rgba(0, 8, 24, 0.55)", "font": _SANS,
    },
    "noir": {
        "label": "极简黑白", "scheme": "dark",
        "description": "炭黑底与朱红强调色、利落小圆角，适合时尚、精品与高对比展示",
        "bg": "#111111", "surface": "#1c1c1c", "surface_alt": "#262626",
        "ink": "#f5f5f5", "muted": "#b8b8b8", "line": "#383838",
        "accent": "#ff6b6b", "accent_ink": "#1a0b0b",
        "success": "#7ee2a8", "warning": "#ffd166", "danger": "#ff8a8a", "danger_ink": "#1f0a0a",
        "chart": ["#ff6b6b", "#9ecbff", "#ffd166", "#b9f6ca"],
        "radius_sm": "2px", "radius": "4px",
        "shadow": "0 14px 34px rgba(0, 0, 0, 0.55)", "font": _SANS,
    },
}
THEME_IDS = tuple(THEME_PRESETS)

#: 每个主题的关键词（按优先级从高到低匹配）；显式出现的主题 ID 优先于关键词。
_THEME_KEYWORDS = (
    ("cinema", r"影院|电影|影城|深色|暗色|暗黑|暗夜|夜间|黑夜|dark\s*(?:theme|mode)|电影主题|观影"),
    ("midnight", r"午夜|赛博|霓虹|cyber|neon|太空|星际|电子竞技|电竞|数据大屏|监控大屏"),
    ("noir", r"黑金|奢华|高端|精品|极简黑|黑白|时尚|luxury|noir|premium|高级感"),
    ("forest", r"森林|森系|绿色|绿意|自然|生态|环保|农场|植物|园艺|中医|茶道|户外"),
    ("terracotta", r"暖色|暖调|橙色|橙红|陶土|餐饮|餐厅|外卖|咖啡|烘焙|美食|手作|家居|木作|复古"),
    ("ocean", r"海洋|海蓝|蓝色|海滨|航海|旅行|旅游|航空|物流|医疗|医院|药品|清洁"),
    ("plum", r"紫色|紫调|艺术|美妆|婚庆|婚礼|花店|浪漫|音乐|演出|剧场|展览|画廊"),
    ("blossom", r"粉色|粉调|母婴|儿童|亲子|宠物|甜品|甜蜜|少女|护理|月子"),
    ("paper", r"纸本|宣纸|出版|书店|图书馆|博物馆|文化|阅读|报刊|极简|素雅|水墨|国风"),
)


def _normalize_hex(value):
    text = str(value or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.casefold()
    return None


def _luminance(hex_color):
    value = hex_color.lstrip("#")
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(first, second):
    """WCAG 2.1 相对亮度对比度；用于校验主题令牌与自定义强调色。"""
    a, b = _luminance(first), _luminance(second)
    light, dark = max(a, b), min(a, b)
    return (light + 0.05) / (dark + 0.05)


def accent_ink_for(accent):
    """为自定义强调色挑选对比度更高的前景色（白或深墨）。"""
    best, best_ratio = "#ffffff", 0.0
    for candidate in ("#ffffff", "#141923"):
        ratio = contrast_ratio(candidate, accent)
        if ratio > best_ratio:
            best, best_ratio = candidate, ratio
    return best, best_ratio


def _choice(theme_id, source, reason=""):
    preset = THEME_PRESETS[theme_id]
    return {"id": theme_id, "label": preset["label"], "scheme": preset["scheme"],
            "source": source, "reason": str(reason)[:120], "version": VERSION}


def select_theme(evidence="", seed=""):
    """按需求证据选择主题；无主题词时按 project seed 稳定分配浅色主题族。"""
    text = str(evidence or "")
    lowered = text.casefold()
    for theme_id in THEME_IDS:
        matched = re.search(rf"(?:主题|配色|视觉风格|theme|style)\s*[:：=]?\s*[\"'`]?{theme_id}\b", lowered)
        if matched:
            return _choice(theme_id, "explicit", matched.group(0)[:120])
    for theme_id, pattern in _THEME_KEYWORDS:
        matched = re.search(pattern, lowered)
        if matched:
            return _choice(theme_id, "keyword", matched.group(0)[:60])
    families = [theme_id for theme_id in THEME_IDS if THEME_PRESETS[theme_id]["scheme"] == "light"]
    if str(seed or "").strip():
        digest = sha256(str(seed).encode("utf-8")).hexdigest()
        index = int(digest[:8], 16) % len(families)
        return _choice(families[index], "deterministic", f"seed:{digest[:8]}")
    return _choice(DEFAULT_THEME, "default", "")


def theme_tokens(theme=None, accent=None):
    """返回某主题的完整令牌；``accent`` 可覆盖强调色并自动重算前景令牌。"""
    if isinstance(theme, dict):
        theme_id = theme.get("id") if theme.get("id") in THEME_PRESETS else DEFAULT_THEME
        extra = {key: theme[key] for key in ("source", "reason") if key in theme}
    else:
        theme_id = theme if theme in THEME_PRESETS else DEFAULT_THEME
        extra = {}
    preset = THEME_PRESETS[theme_id]
    tokens = {**preset}
    if accent:
        normalized = _normalize_hex(accent)
        if normalized:
            ink, _ = accent_ink_for(normalized)
            tokens["accent"], tokens["accent_ink"] = normalized, ink
    return {"id": theme_id, "label": preset["label"], "scheme": preset["scheme"], "tokens": tokens, **extra}


def catalog():
    """主题目录（供指导语、任务上下文与报告枚举）。"""
    return [{"id": theme_id, "label": preset["label"], "scheme": preset["scheme"],
             "description": preset["description"]} for theme_id, preset in THEME_PRESETS.items()]


def render_tokens_css(theme=None, accent=None):
    """按选定主题生成 ``frontend/design-tokens.css`` 内容。"""
    resolved = theme_tokens(theme, accent)
    tokens, theme_id = resolved["tokens"], resolved["id"]
    lines = [
        f"/* FlowStudio design tokens v{VERSION} - theme: {theme_id} ({tokens['label']}, {tokens['scheme']}) */",
        ":root {",
        f"  color-scheme: {tokens['scheme']};",
        f'  --fs-theme: "{theme_id}";',
        f"  --fs-bg: {tokens['bg']};",
        f"  --fs-surface: {tokens['surface']};",
        f"  --fs-surface-alt: {tokens['surface_alt']};",
        f"  --fs-ink: {tokens['ink']};",
        f"  --fs-muted: {tokens['muted']};",
        f"  --fs-line: {tokens['line']};",
        f"  --fs-accent: {tokens['accent']};",
        f"  --fs-accent-ink: {tokens['accent_ink']};",
        f"  --fs-success: {tokens['success']};",
        f"  --fs-warning: {tokens['warning']};",
        f"  --fs-danger: {tokens['danger']};",
        f"  --fs-danger-ink: {tokens['danger_ink']};",
        *[f"  --fs-chart-{index}: {color};" for index, color in enumerate(tokens["chart"], 1)],
        f"  --fs-radius-sm: {tokens['radius_sm']};",
        f"  --fs-radius: {tokens['radius']};",
        f"  --fs-shadow: {tokens['shadow']};",
        "  --fs-space-1: 4px;",
        "  --fs-space-2: 8px;",
        "  --fs-space-3: 12px;",
        "  --fs-space-4: 16px;",
        "  --fs-space-5: 24px;",
        "  --fs-space-6: 32px;",
        f"  --fs-font: {tokens['font']};",
        "  --fs-touch: 44px;",
        "  --fs-measure: 68ch;",
        "}",
        "*, *::before, *::after { box-sizing: border-box; }",
        "html { -webkit-text-size-adjust: 100%; }",
        "body {",
        "  margin: 0;",
        "  background: var(--fs-bg);",
        "  color: var(--fs-ink);",
        "  font-family: var(--fs-font);",
        "  line-height: 1.5;",
        "  overflow-x: hidden;",
        "}",
        "img, svg { max-width: 100%; height: auto; }",
        ":where(a, button, input, select, textarea, summary, [tabindex]):focus-visible {",
        "  outline: 3px solid var(--fs-accent);",
        "  outline-offset: 2px;",
        "  border-radius: var(--fs-radius-sm);",
        "}",
        "@media (prefers-reduced-motion: reduce) {",
        "  *, *::before, *::after { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }",
        "}",
    ]
    return "\n".join(lines) + "\n"


#: 兼容既有引用：默认主题（slate）的令牌样式。
DESIGN_TOKENS_CSS = render_tokens_css(DEFAULT_THEME)

DESIGN_COMPONENTS_CSS = """/* FlowStudio component template library v2.0 - use with tokens var(--fs-*) */
.fs-shell { max-width: 1120px; margin: 0 auto; padding: var(--fs-space-4); }
.fs-header { display: flex; flex-wrap: wrap; align-items: center; gap: var(--fs-space-3);
  padding: var(--fs-space-3) var(--fs-space-4); background: var(--fs-surface);
  border-bottom: 1px solid var(--fs-line); }
.fs-grid { display: grid; gap: var(--fs-space-4); grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); }
.fs-stack { display: grid; gap: var(--fs-space-3); }
.fs-row { display: flex; flex-wrap: wrap; align-items: center; gap: var(--fs-space-2); }
.fs-card { background: var(--fs-surface); border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius); box-shadow: var(--fs-shadow); padding: var(--fs-space-4); }
.fs-card h2, .fs-card h3 { margin-top: 0; }
.fs-muted { color: var(--fs-muted); }
.fs-btn { display: inline-flex; align-items: center; justify-content: center; gap: var(--fs-space-1);
  min-height: var(--fs-touch); min-width: var(--fs-touch); padding: 0 var(--fs-space-4);
  border-radius: var(--fs-radius-sm); border: 1px solid var(--fs-line);
  background: var(--fs-surface); color: var(--fs-ink); font: inherit; cursor: pointer; }
.fs-btn:hover { background: var(--fs-surface-alt); }
.fs-btn:disabled { opacity: 0.55; cursor: not-allowed; }
.fs-btn--primary { background: var(--fs-accent); border-color: var(--fs-accent); color: var(--fs-accent-ink); font-weight: 600; }
.fs-btn--ghost { background: transparent; }
.fs-btn--danger { background: var(--fs-danger); border-color: var(--fs-danger); color: var(--fs-danger-ink); font-weight: 600; }
.fs-field { display: grid; gap: var(--fs-space-1); }
.fs-label { font-weight: 600; }
.fs-input, .fs-select, .fs-textarea {
  width: 100%; min-height: var(--fs-touch); padding: var(--fs-space-2) var(--fs-space-3);
  border: 1px solid var(--fs-line); border-radius: var(--fs-radius-sm);
  background: var(--fs-surface); color: var(--fs-ink); font: inherit; }
.fs-textarea { min-height: 96px; resize: vertical; }
.fs-hint { color: var(--fs-muted); font-size: 0.9rem; }
.fs-error { color: var(--fs-danger); font-weight: 600; }
.fs-badge { display: inline-flex; align-items: center; padding: 2px 10px; border-radius: 999px;
  font-size: 0.85rem; font-weight: 600; background: var(--fs-surface-alt); color: var(--fs-ink); }
.fs-badge--ok { background: #dcfce7; color: #14532d; }
.fs-badge--warn { background: #fef3c7; color: #78350f; }
.fs-badge--err { background: #fee2e2; color: #7f1d1d; }
.fs-table-wrap { overflow-x: auto; border: 1px solid var(--fs-line); border-radius: var(--fs-radius-sm); background: var(--fs-surface); }
.fs-table { width: 100%; border-collapse: collapse; background: var(--fs-surface); color: var(--fs-ink); }
.fs-table caption { padding: var(--fs-space-2) var(--fs-space-3); text-align: left; font-weight: 600; }
.fs-table th, .fs-table td { padding: var(--fs-space-2) var(--fs-space-3); text-align: left; border-bottom: 1px solid var(--fs-line); }
.fs-table th { background: var(--fs-surface-alt); font-weight: 600; }
.fs-empty { display: grid; gap: var(--fs-space-2); justify-items: center; padding: var(--fs-space-5); text-align: center;
  color: var(--fs-muted); border: 1px dashed var(--fs-line); border-radius: var(--fs-radius); background: var(--fs-surface); }
.fs-empty__title { margin: 0; color: var(--fs-ink); font-weight: 600; }
.fs-empty__message { margin: 0; }
.fs-kpi-grid { display: grid; gap: var(--fs-space-3); grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); }
.fs-kpi { background: var(--fs-surface); border: 1px solid var(--fs-line); border-radius: var(--fs-radius);
  box-shadow: var(--fs-shadow); padding: var(--fs-space-4); }
.fs-kpi__label { margin: 0; color: var(--fs-muted); font-size: 0.9rem; }
.fs-kpi__value { margin: 4px 0 0; color: var(--fs-ink); font-size: 1.6rem; font-weight: 700; }
.fs-kpi__hint { margin: 4px 0 0; color: var(--fs-muted); font-size: 0.85rem; }
.fs-chart { display: grid; gap: var(--fs-space-2); margin: 0; padding: var(--fs-space-4);
  background: var(--fs-surface); border: 1px solid var(--fs-line); border-radius: var(--fs-radius); box-shadow: var(--fs-shadow); }
.fs-chart figcaption { color: var(--fs-ink); font-weight: 600; }
.fs-chart svg { display: block; width: 100%; height: auto; }
.fs-chart-table { color: var(--fs-muted); font-size: 0.9rem; }
.fs-legend { display: flex; flex-wrap: wrap; gap: var(--fs-space-2) var(--fs-space-3); margin: 0; padding: 0; list-style: none; color: var(--fs-ink); }
.fs-legend__swatch { display: inline-block; width: 12px; height: 12px; margin-right: 6px; border-radius: 3px; vertical-align: -1px; }
.fs-carousel { position: relative; display: grid; gap: var(--fs-space-3); }
.fs-carousel [data-carousel-slide][hidden] { display: none; }
.fs-carousel-dots { display: flex; gap: var(--fs-space-2); justify-content: center; }
.fs-carousel-dots button { min-width: 36px; min-height: 36px; border-radius: 999px; border: 1px solid var(--fs-line);
  background: var(--fs-surface); color: var(--fs-ink); cursor: pointer; }
.fs-carousel-dots button[aria-current="true"] { background: var(--fs-accent); border-color: var(--fs-accent); color: var(--fs-accent-ink); }
.fs-seat-grid { display: grid; gap: var(--fs-space-2); grid-template-columns: repeat(var(--fs-cols, 8), minmax(44px, 1fr)); }
.fs-seat { min-height: var(--fs-touch); border-radius: var(--fs-radius-sm); border: 1px solid var(--fs-line);
  background: var(--fs-surface); color: var(--fs-ink); font: inherit; cursor: pointer; }
.fs-seat[aria-pressed="true"] { background: var(--fs-accent); border-color: var(--fs-accent); color: var(--fs-accent-ink); }
.fs-seat[aria-disabled="true"], .fs-seat:disabled { opacity: 0.45; cursor: not-allowed; text-decoration: line-through; }
.fs-dialog { border: 1px solid var(--fs-line); border-radius: var(--fs-radius); padding: var(--fs-space-5);
  background: var(--fs-surface); color: var(--fs-ink); box-shadow: var(--fs-shadow); max-width: min(560px, 92vw); }
.fs-dialog::backdrop { background: rgba(15, 23, 42, 0.55); }
.fs-toast { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); max-width: 90vw;
  padding: var(--fs-space-3) var(--fs-space-4); border-radius: var(--fs-radius-sm);
  background: var(--fs-ink); color: var(--fs-bg); z-index: 50; }
.fs-channel { display: grid; gap: var(--fs-space-2); }
.fs-map { display: grid; gap: var(--fs-space-2); padding: var(--fs-space-3); background: var(--fs-surface-alt);
  border-radius: var(--fs-radius-sm); }
.fs-meter { height: 10px; border-radius: 999px; background: var(--fs-surface-alt); overflow: hidden; }
.fs-meter > span { display: block; height: 100%; background: var(--fs-accent); }
.fs-sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
[hidden] { display: none !important; }
@media (max-width: 720px) {
  .fs-shell { padding: var(--fs-space-3); }
  .fs-grid { grid-template-columns: 1fr; }
  .fs-seat-grid { grid-template-columns: repeat(4, minmax(44px, 1fr)); }
}
"""

DESIGN_COMPONENTS_JS = """/* FlowStudio component template helpers v2.0 - safe DOM only (no innerHTML / eval) */
(function (global) {
  "use strict";
  var FS = global.FS || (global.FS = {});
  var SVG_NS = "http://www.w3.org/2000/svg";

  function byId(id) { return document.getElementById(id); }
  function all(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }

  function setAttrs(node, attrs) {
    if (!attrs) { return; }
    Object.keys(attrs).forEach(function (key) {
      var value = attrs[key];
      if (value === undefined || value === null || value === false) { return; }
      if (key === "text") { node.textContent = String(value); return; }
      if (key === "className") { node.className = String(value); return; }
      if (key.slice(0, 2) === "on" && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
        return;
      }
      if (key === "dataset" && typeof value === "object") {
        Object.keys(value).forEach(function (name) { node.dataset[name] = String(value[name]); });
        return;
      }
      node.setAttribute(key, value === true ? "" : String(value));
    });
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    setAttrs(node, attrs);
    (children || []).forEach(function (child) {
      if (child === null || child === undefined) { return; }
      node.appendChild(typeof child === "string" || typeof child === "number"
        ? document.createTextNode(String(child)) : child);
    });
    return node;
  }

  function svgEl(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, String(attrs[key])); });
    return node;
  }

  function clear(node) { while (node && node.firstChild) { node.removeChild(node.firstChild); } return node; }

  function toast(message, tone) {
    var live = byId("fs-toast");
    if (!live) {
      live = el("div", { id: "fs-toast", role: "status", "aria-live": "polite", className: "fs-toast" });
      document.body.appendChild(live);
    }
    live.textContent = String(message);
    live.dataset.tone = tone || "info";
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { live.textContent = ""; }, 3200);
    return live;
  }

  function setBusy(control, busy, label) {
    if (!control) { return; }
    if (!control.dataset.fsLabel) { control.dataset.fsLabel = control.textContent; }
    control.disabled = Boolean(busy);
    control.setAttribute("aria-busy", busy ? "true" : "false");
    control.textContent = busy ? (label || "处理中…") : control.dataset.fsLabel;
    return control;
  }

  function empty(container, options) {
    var config = options || {};
    clear(container);
    var box = el("div", { className: "fs-empty" }, [
      el("p", { className: "fs-empty__title", text: config.title || "暂无内容" }),
      config.message ? el("p", { className: "fs-empty__message", text: config.message }) : null,
    ]);
    if (config.actionLabel && typeof config.onAction === "function") {
      box.appendChild(el("button", { type: "button", className: "fs-btn fs-btn--primary",
        text: config.actionLabel, onClick: config.onAction }));
    }
    container.appendChild(box);
    return box;
  }

  function table(container, options) {
    var config = options || {};
    var columns = config.columns || [];
    var rows = config.rows || [];
    clear(container);
    if (!rows.length) {
      empty(container, { title: config.emptyText || "暂无记录", message: config.emptyHint || "" });
      return null;
    }
    var tableNode = el("table", { className: "fs-table" });
    if (config.caption) { tableNode.appendChild(el("caption", { text: config.caption })); }
    var headRow = el("tr");
    columns.forEach(function (column) {
      headRow.appendChild(el("th", { scope: "col", text: column.label || column.key }));
    });
    tableNode.appendChild(el("thead", null, [headRow]));
    var body = el("tbody");
    rows.forEach(function (row) {
      var tr = el("tr");
      columns.forEach(function (column) {
        var value = row ? row[column.key] : "";
        tr.appendChild(el("td", { text: value === null || value === undefined ? "" : String(value) }));
      });
      body.appendChild(tr);
    });
    tableNode.appendChild(body);
    container.appendChild(el("div", { className: "fs-table-wrap" }, [tableNode]));
    return tableNode;
  }

  function kpi(container, items) {
    clear(container);
    var grid = el("div", { className: "fs-kpi-grid" });
    (items || []).forEach(function (item) {
      grid.appendChild(el("article", { className: "fs-kpi" }, [
        el("p", { className: "fs-kpi__label", text: item.label || "" }),
        el("p", { className: "fs-kpi__value", text: item.value === undefined ? "" : String(item.value) }),
        item.hint ? el("p", { className: "fs-kpi__hint", text: item.hint }) : null,
      ]));
    });
    container.appendChild(grid);
    return grid;
  }

  function chart(container, options) {
    var config = options || {};
    var type = config.type || "bar";
    var labels = config.labels || [];
    var values = (config.values || []).map(function (value) { return Number(value) || 0; });
    clear(container);
    var figure = el("figure", { className: "fs-chart" });
    if (config.title) { figure.appendChild(el("figcaption", { text: config.title })); }
    if (!labels.length || !values.length) {
      figure.appendChild(el("p", { className: "fs-empty__message", text: config.emptyText || "暂无图表数据" }));
      container.appendChild(figure);
      return figure;
    }
    var width = 320, height = 160, pad = 18;
    var description = (config.title || "数据图表") + "：" + labels.map(function (label, index) {
      return label + " " + values[index];
    }).join("，");
    var drawing = svgEl("svg", { viewBox: "0 0 " + width + " " + height, role: "img",
      "aria-label": description, preserveAspectRatio: "xMidYMid meet" });
    if (type === "donut") {
      var total = values.reduce(function (sum, value) { return sum + Math.max(0, value); }, 0) || 1;
      var radius = 52, circumference = 2 * Math.PI * radius, offset = 0, center = width / 2;
      values.forEach(function (value, index) {
        var portion = Math.max(0, value) / total;
        drawing.appendChild(svgEl("circle", { cx: center, cy: center, r: radius, fill: "none", "stroke-width": 28,
          stroke: "var(--fs-chart-" + ((index % 4) + 1) + ")",
          "stroke-dasharray": (portion * circumference).toFixed(2) + " " + circumference.toFixed(2),
          "stroke-dashoffset": (-offset).toFixed(2), transform: "rotate(-90 " + center + " " + center + ")" }));
        offset += portion * circumference;
      });
    } else if (type === "line") {
      var lineMax = Math.max.apply(null, values.concat([1]));
      var stepX = (width - pad * 2) / Math.max(1, values.length - 1);
      var points = values.map(function (value, index) {
        return [pad + index * stepX, height - pad - (value / lineMax) * (height - pad * 2)];
      });
      drawing.appendChild(svgEl("polyline", { fill: "none", stroke: "var(--fs-accent)", "stroke-width": 3,
        "stroke-linejoin": "round", "stroke-linecap": "round",
        points: points.map(function (point) { return point[0].toFixed(1) + "," + point[1].toFixed(1); }).join(" ") }));
      points.forEach(function (point) {
        drawing.appendChild(svgEl("circle", { cx: point[0].toFixed(1), cy: point[1].toFixed(1), r: 4, fill: "var(--fs-accent)" }));
      });
    } else {
      var barMax = Math.max.apply(null, values.concat([1]));
      var slot = (width - pad * 2) / values.length;
      var barWidth = Math.max(6, slot * 0.56);
      values.forEach(function (value, index) {
        var barHeight = Math.max(2, (value / barMax) * (height - pad * 2));
        drawing.appendChild(svgEl("rect", {
          x: (pad + index * slot + (slot - barWidth) / 2).toFixed(1), y: (height - pad - barHeight).toFixed(1),
          width: barWidth.toFixed(1), height: barHeight.toFixed(1), rx: 4,
          fill: "var(--fs-chart-" + ((index % 4) + 1) + ")" }));
      });
    }
    figure.appendChild(drawing);
    var legend = el("ul", { className: "fs-legend" });
    labels.forEach(function (label, index) {
      legend.appendChild(el("li", null, [
        el("span", { className: "fs-legend__swatch", style: "background:var(--fs-chart-" + ((index % 4) + 1) + ")" }),
        document.createTextNode(String(label) + "：" + String(values[index])),
      ]));
    });
    figure.appendChild(legend);
    var details = el("details", { className: "fs-chart-table" }, [el("summary", { text: "查看数据表" })]);
    var dataTable = el("table", { className: "fs-table" });
    var headRow = el("tr");
    headRow.appendChild(el("th", { scope: "col", text: config.categoryLabel || "项目" }));
    headRow.appendChild(el("th", { scope: "col", text: config.valueLabel || "数值" }));
    dataTable.appendChild(el("thead", null, [headRow]));
    var dataBody = el("tbody");
    labels.forEach(function (label, index) {
      dataBody.appendChild(el("tr", null, [
        el("td", { text: String(label) }), el("td", { text: String(values[index]) }),
      ]));
    });
    dataTable.appendChild(dataBody);
    details.appendChild(el("div", { className: "fs-table-wrap" }, [dataTable]));
    figure.appendChild(details);
    container.appendChild(figure);
    return figure;
  }

  function carousel(root) {
    var slides = all("[data-carousel-slide]", root);
    var dots = all("[data-carousel-dot]", root);
    var state = { index: 0 };
    function go(next) {
      if (!slides.length) { return; }
      state.index = (next + slides.length) % slides.length;
      slides.forEach(function (slide, i) {
        slide.hidden = i !== state.index;
        slide.setAttribute("aria-hidden", i === state.index ? "false" : "true");
      });
      dots.forEach(function (dot, i) { dot.setAttribute("aria-current", i === state.index ? "true" : "false"); });
      root.dispatchEvent(new CustomEvent("fs:slide", { detail: { index: state.index } }));
    }
    all("[data-carousel-prev]", root).forEach(function (button) {
      button.addEventListener("click", function () { go(state.index - 1); });
    });
    all("[data-carousel-next]", root).forEach(function (button) {
      button.addEventListener("click", function () { go(state.index + 1); });
    });
    dots.forEach(function (dot, i) { dot.addEventListener("click", function () { go(i); }); });
    root.addEventListener("keydown", function (event) {
      if (event.key === "ArrowLeft") { go(state.index - 1); }
      if (event.key === "ArrowRight") { go(state.index + 1); }
    });
    go(0);
    return { go: go, next: function () { go(state.index + 1); }, state: state };
  }

  function openDialog(dialog, opener) {
    if (!dialog) { return; }
    dialog._fsOpener = opener || document.activeElement;
    if (typeof dialog.showModal === "function") {
      if (!dialog.open) { dialog.showModal(); }
    } else {
      dialog.hidden = false;
      dialog.setAttribute("role", "dialog");
      dialog.setAttribute("aria-modal", "true");
    }
    var first = all("input,select,textarea,button,a[href]", dialog)[0];
    if (first) { first.focus(); }
  }

  function closeDialog(dialog) {
    if (!dialog) { return; }
    if (typeof dialog.close === "function" && dialog.open) { dialog.close(); }
    dialog.hidden = true;
    if (dialog._fsOpener && typeof dialog._fsOpener.focus === "function") { dialog._fsOpener.focus(); }
  }

  function bindDialogs(root) {
    all("[data-dialog-open]", root || document).forEach(function (trigger) {
      trigger.addEventListener("click", function () {
        openDialog(byId(trigger.getAttribute("data-dialog-open")), trigger);
      });
    });
    all("[data-dialog-close]", root || document).forEach(function (trigger) {
      trigger.addEventListener("click", function () {
        closeDialog(trigger.closest("dialog,[role=dialog]"));
      });
    });
    all("dialog", root || document).forEach(function (dialog) {
      dialog.addEventListener("keydown", function (event) {
        if (event.key === "Escape") { closeDialog(dialog); }
      });
    });
  }

  function rovingGrid(root) {
    var cells = all("[role=gridcell], [data-cell], button", root).filter(function (cell) {
      return !cell.disabled && cell.getAttribute("aria-disabled") !== "true";
    });
    if (!cells.length) { return; }
    cells.forEach(function (cell, index) {
      if (!cell.hasAttribute("tabindex")) { cell.setAttribute("tabindex", index === 0 ? "0" : "-1"); }
      cell.addEventListener("keydown", function (event) {
        var delta = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: 1, ArrowUp: -1 }[event.key];
        if (!delta) { return; }
        event.preventDefault();
        var next = cells[(index + delta + cells.length) % cells.length];
        cells.forEach(function (item) { item.setAttribute("tabindex", "-1"); });
        next.setAttribute("tabindex", "0");
        next.focus();
      });
    });
  }

  FS.templates = ["carousel", "table", "chart", "empty", "kpi", "dialog", "selection_grid", "toast", "form"];
  FS.byId = byId;
  FS.all = all;
  FS.el = el;
  FS.clear = clear;
  FS.toast = toast;
  FS.setBusy = setBusy;
  FS.empty = empty;
  FS.table = table;
  FS.kpi = kpi;
  FS.chart = chart;
  FS.carousel = carousel;
  FS.openDialog = openDialog;
  FS.closeDialog = closeDialog;
  FS.bindDialogs = bindDialogs;
  FS.rovingGrid = rovingGrid;
})(typeof window !== "undefined" ? window : globalThis);
"""

#: 可枚举组件模板目录：类/JS 入口与适用场景。
COMPONENT_TEMPLATES = (
    {"id": "carousel", "label": "轮播", "api": "FS.carousel(root) + .fs-carousel [data-carousel-slide] [data-carousel-next] [data-carousel-prev] [data-carousel-dot]"},
    {"id": "table", "label": "数据表格", "api": "FS.table(el, {caption, columns, rows, emptyText}) / .fs-table-wrap .fs-table"},
    {"id": "chart", "label": "图表", "api": "FS.chart(el, {type: 'bar'|'line'|'donut', title, labels, values}) / .fs-chart (with data table fallback)"},
    {"id": "kpi", "label": "指标卡", "api": "FS.kpi(el, [{label, value, hint}]) / .fs-kpi-grid .fs-kpi"},
    {"id": "empty", "label": "空状态", "api": "FS.empty(el, {title, message, actionLabel, onAction}) / .fs-empty"},
    {"id": "dialog", "label": "弹窗", "api": "FS.bindDialogs() / FS.openDialog / FS.closeDialog + .fs-dialog [data-dialog-open] [data-dialog-close]"},
    {"id": "selection_grid", "label": "选择网格", "api": ".fs-seat-grid .fs-seat[aria-pressed] + FS.rovingGrid(root)"},
    {"id": "toast", "label": "轻提示", "api": "FS.toast(message, tone) / .fs-toast"},
    {"id": "form", "label": "表单", "api": ".fs-field .fs-label .fs-input .fs-select .fs-textarea .fs-error .fs-hint + FS.setBusy(button, busy)"},
)

_ASSETS = {
    DESIGN_COMPONENTS_CSS_PATH: DESIGN_COMPONENTS_CSS,
    DESIGN_COMPONENTS_JS_PATH: DESIGN_COMPONENTS_JS,
}


def component_templates():
    return [dict(item) for item in COMPONENT_TEMPLATES]


def asset_digests(theme=None):
    """资产名 -> sha256，进入任务上下文与报告，便于审计视觉资产版本。"""
    assets = {DESIGN_TOKENS_PATH: render_tokens_css(theme), **_ASSETS}
    return {name: sha256(text.encode("utf-8")).hexdigest() for name, text in sorted(assets.items())}
