"""Generate-app frontend design guidance shared by planning/execution prompts.

The delivered Python Web app is a real product surface, not a developer console.
Guidance combines a stable base (structure, feedback, accessibility, offline
self-containment, secure DOM handling) with capability playbooks derived from the
signed requirements: theme/visual identity, landing hero, carousel, search/filter,
visual selection grid, booking flow, ticket/receipt, admin console, analytics
dashboard and mobile adaptation. Playbooks are generic patterns, not tied to any
one industry, so the agent can compose them for any product requirement.
"""

from __future__ import annotations

#: 前端 HTML 单产物允许的最大字节数；它比普通源码/JSON 产物更大，因为富交互页面需要
#: 完整的样式、结构、脚本与多个视图。执行器仍通过分块写入避免单次输出超限。
FRONTEND_ARTIFACT_BYTES = 64 * 1024

_BASE_GUIDANCE = (
    "Build the delivered application's user interface as a complete, polished product page, not a developer console. "
    "Derive the page title, sections, field labels, actions and result wording from the signed requirements and the "
    "frozen engineering contract; translate request fields into real business controls (text, number, date, select, "
    "textarea) with visible <label for> elements, sensible input types, placeholders and validation hints. "
    "Visual system: use CSS custom properties and a deliberate theme (default light theme with a soft neutral canvas, "
    "white cards, clear ink/muted text, one confident accent color, subtle borders/radius/shadow, an 8px spacing "
    "rhythm, readable system font stack and a 68-character text measure; switch to a dark or brand theme only when "
    "the signed requirements ask for it). Layout: a compact header with product name and short context, a centered "
    "responsive main area with a clear primary workspace and supporting panels that stack cleanly below 760px; "
    "never cause horizontal scrolling. "
    "Feedback: every request shows loading/disabled state, clear Chinese success confirmation, human-readable error "
    "messages for network/HTTP/business errors, and friendly empty states; render results as structured cards, "
    "key-value summaries, status badges, tables or lists instead of raw JSON or code, and keep raw JSON at most in a "
    "collapsed secondary details element. "
    "Accessibility and interaction: semantic landmarks (header/main/section), heading hierarchy, keyboard-operable "
    "controls, :focus-visible outlines, aria-live for status updates, sufficient contrast, large touch targets, and "
    "submit on Enter. Security and offline constraints: keep everything in one self-contained HTML file with inline "
    "CSS and JavaScript, no external assets/fonts/libraries/CDNs, no network calls other than POST /api/action, "
    "escape any server-provided text before insertion, and preserve form id=app. If an engineering contract lists "
    "API operations, keep its field names, status values and ownership, but transport every browser action through "
    "POST /api/action JSON requests. "
    "Optional frontend project files: besides frontend.html you may deliver companion source files under "
    "frontend/ (for example frontend/styles.css, frontend/components/*.js, frontend/assets/*.svg) and reference "
    "them with local relative paths (<link rel='stylesheet' href='frontend/styles.css'>, "
    "<script src='frontend/components/grid.js'></script>, <img src='frontend/assets/logo.svg' alt=''>); the host "
    "inlines them into one self-contained page. Prefer classic scripts (no type=module, defer or async). The host "
    "also provides virtual assets you can reference without writing them yourself: frontend/design-tokens.css "
    "(--fs-* colour/space/radius/chart tokens rendered for this project's theme preset, light or dark), "
    "frontend/design-components.css (.fs-* component template classes), frontend/design-components.js "
    "(window.FS helpers: DOM, carousel, dialog, grid, table, chart, kpi, empty state, toast, busy state) and "
    "frontend/api-client.js (window.FS_API generated from the frozen engineering contract: FS_API.list(), "
    "FS_API.describe(name), FS_API.call(name, payload) posting {action, ...payload} to /api/action with required-field "
    "validation). Never reference external URLs; total bundled HTML must stay within the artifact budget. "
    "Read the frozen prior-frontend.html input if present and retain its established interface, accessibility and "
    "behavior while implementing the signed scope. Use write_and_submit for the HTML deliverable."
)

#: 各能力的设计手册片段：id 与 backend.planning.ui_requirements.CAPABILITY_SPECS 对齐。
CAPABILITY_PLAYBOOK = {
    "theme_styling": (
        "Theme and visual identity: the host renders frontend/design-tokens.css for this project's theme preset "
        "(light or dark, brand keywords or deterministic project seed); consume its var(--fs-*) tokens instead of "
        "redefining :root colours, and keep success/warning/danger semantics accessible. Add visual interest with "
        "layered CSS gradients, geometric shapes, subtle patterns and inline SVG artwork; never rely on default "
        "browser styling or hardcoded palette values."
    ),
    "landing_hero": (
        "Landing hero: lead with a compact brand header, a strong hero/overview section that states the product "
        "proposition, the primary call to action and key highlights or live stats from the app state; keep the core "
        "task reachable within one click and place secondary sections below."
    ),
    "carousel": (
        "Carousel: render slides from a small data array, with previous/next buttons, indicator dots, aria-current on "
        "the active slide, keyboard arrow support, an optional auto-advance that pauses on hover/focus and respects "
        "prefers-reduced-motion. Each slide must remain readable on mobile and without JavaScript-driven images."
    ),
    "search_filter": (
        "Search and filter: provide a labelled search input plus filter chips/selects/sort control, show result count, "
        "selected filters with a clear-all action, and a helpful empty state when nothing matches. Filtering may be "
        "client-side over fetched data or call POST /api/action; keep the filter state visible and consistent."
    ),
    "selection_grid": (
        "Visual selection grid (e.g. seat map, slot picker): render the grid from data with explicit available, "
        "selected and unavailable states, use aria-pressed and descriptive aria-label per cell, support keyboard "
        "activation, ignore unavailable cells, and show a legend, selected count and summary. Keep grid layout "
        "readable on narrow screens without horizontal page overflow."
    ),
    "booking_flow": (
        "Multi-step business flow: break the core task into clear steps or grouped form sections with inline "
        "validation, disabled/loading submit state, preserved input on failure, a review summary and a success "
        "confirmation. Every request field must match the backend action's actual field names and result shape."
    ),
    "ticket_record": (
        "Ticket/receipt/record detail: present the generated record as a structured ticket or receipt card with code, "
        "status badge, schedule/amount details, actions such as copy or print, and clear empty/not-found handling. "
        "Re-render from the latest server response instead of leaving stale local values."
    ),
    "admin_console": (
        "Admin console: provide a management view with a searchable/filterable data table or card list, create/edit "
        "forms in a dialog or drawer, inline validation, delete confirmation, loading/error/empty states and a "
        "refresh after each mutation. Use the same action contract as the customer-facing views."
    ),
    "analytics_dashboard": (
        "Analytics dashboard: show KPI stat cards and inline SVG/CSS charts (bar, line or donut) computed from real "
        "server data, with legends, value labels, trend or range filters when required, and an accessible table or "
        "text alternative for the same numbers. No external chart libraries are allowed."
    ),
    "mobile_responsive": (
        "Mobile adaptation: use mobile-first CSS with breakpoints, collapse navigation into a compact menu, stack "
        "multi-column layouts, allow data tables to scroll inside their own container or become cards, keep touch "
        "targets at least 44px and prevent horizontal page scrolling at 375px width."
    ),
}

_COMPOSITION_GUIDANCE = (
    "Composition and module hand-off: before designing the UI, read every upstream artifact listed in workspace "
    "inputs (for example the backend logic module) and use its actual request fields, action names and result shapes; "
    "never invent field names. Route every browser action through one small request helper calling fetch('/api/action', "
    "POST, JSON) and derive views from the returned state/result; handle loading, error and empty responses in that "
    "helper. "
    "Authoring long pages: a rich product page may exceed one model output. Build it in ordered chunks: first call "
    "write_candidate with the opening chunk (doctype, head, style), then append_candidate with the current candidate "
    "SHA for each following markup/script chunk, then submit (or append_candidate followed by submit in the same "
    "final batch). Each chunk must stay comfortably under the per-call output limit; never rewrite the whole page per "
    "chunk and never emit Markdown fences. Small pages may use one write_and_submit call. "
    "Client code: keep a small explicit state object, use hash tabs or view switching for multiple sections (landing, "
    "search, booking, tickets, admin, dashboard) when the requirements include them, and re-use render functions. "
    "Build DOM with textContent/createElement or a strict escape helper; never assign untrusted data through "
    "innerHTML, eval or Function. Keep CSS/JS inline and compact enough to fit the artifact budget."
)


_THEME_AND_TEMPLATES_GUIDANCE = (
    "Theme and template library: the host renders frontend/design-tokens.css for this project's theme "
    "(selected from ui_design.theme, requirement keywords or a deterministic project seed) from presets "
    "slate, terracotta, forest, ocean, plum, paper, blossom (light) and cinema, midnight, noir (dark); do not "
    "hardcode palette colors, consume var(--fs-bg|surface|surface-alt|ink|muted|line|accent|accent-ink|success|"
    "warning|danger|danger-ink|chart-1..4|radius|radius-sm|shadow|font|touch). To pin a preset or brand accent, "
    "declare <html data-fs-theme='<preset>' data-fs-accent='#rrggbb'> or <meta name='fs-theme' content='...'> / "
    "<meta name='fs-accent' content='#rrggbb'>; the accent foreground is recomputed for contrast and unknown "
    "themes are rejected. Reusable component templates (prefer them over ad-hoc markup): "
    "FS.table(el, {caption, columns, rows, emptyText}); FS.chart(el, {type: 'bar'|'line'|'donut', title, "
    "labels, values}) with accessible legend and data-table fallback; FS.kpi(el, [{label, value, hint}]); "
    "FS.empty(el, {title, message, actionLabel, onAction}); FS.carousel(root); FS.bindDialogs() with "
    "FS.openDialog/FS.closeDialog; FS.rovingGrid(root) with .fs-seat-grid/.fs-seat; FS.toast(message, tone); "
    "FS.setBusy(button, true|false, label) for loading states."
)


HOST_EMBED_GUIDANCE = (
    "Host page embedding: the signed requirements ask for this feature to be embedded into an existing host "
    "page/host system as a component or form fragment, not as a standalone popup. Expose a stable mountable "
    "component API on window: window.FS_COMPONENT = { mount: function (container, options) { ... return "
    "{ unmount: ... }; }, unmount: function () {} }. mount(container) must render the form/editor inline inside "
    "the host-provided element (preserving its own scoped state), and must not rely on opening a modal dialog "
    "as the only entry point or on owning document-level navigation/title. Keep form id=app and FS_API actions "
    "working inside the mounted container so the host can embed the fragment without an iframe."
)


def frontend_design_guidance(ui_design=None) -> str:
    """按签收需求识别出的能力拼装前端设计指导；无上下文时返回基础指导 + 组合指导。"""
    parts = [_BASE_GUIDANCE]
    theme = ui_design.get("theme") if isinstance(ui_design, dict) else None
    if isinstance(theme, dict) and theme.get("id"):
        parts.append(f"Resolved project theme: {theme['id']} ({theme.get('label', '')}, {theme.get('scheme', '')}); "
                     "reference frontend/design-tokens.css and style with its var(--fs-*) tokens.")
    if isinstance(ui_design, dict):
        capabilities = ui_design.get("capabilities") or []
        if isinstance(capabilities, str):
            capabilities = [{"id": capabilities}]
        seen = []
        for item in capabilities:
            key = item.get("id") if isinstance(item, dict) else str(item)
            if key in CAPABILITY_PLAYBOOK and key not in seen:
                seen.append(key)
        if seen:
            parts.append("Apply these capability playbooks from the signed requirements: " +
                         " ".join(CAPABILITY_PLAYBOOK[key] for key in seen))
        host = ui_design.get("host_integration")
        if isinstance(host, dict) and host.get("required"):
            parts.append(HOST_EMBED_GUIDANCE)
    parts.append(_COMPOSITION_GUIDANCE)
    parts.append(_THEME_AND_TEMPLATES_GUIDANCE)
    return " ".join(parts)


# 保持向后兼容：基础指导字符串仍包含既有验收短语。
FRONTEND_DESIGN_GUIDANCE = _BASE_GUIDANCE
FRONTEND_COMPOSITION_GUIDANCE = _COMPOSITION_GUIDANCE
