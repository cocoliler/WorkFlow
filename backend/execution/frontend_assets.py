"""Frozen design tokens and component baseline shared by generated frontend pages.

Pages reference these files by their virtual path (``frontend/design-tokens.css``
...); the host injects them while bundling, so every delivered app starts from the
same colour/space/radius scale and accessible component behaviour instead of
re-inventing (and drifting) them on each generation.
"""

from __future__ import annotations

from hashlib import sha256

VERSION = "1.0"

DESIGN_TOKENS_PATH = "frontend/design-tokens.css"
DESIGN_COMPONENTS_CSS_PATH = "frontend/design-components.css"
DESIGN_COMPONENTS_JS_PATH = "frontend/design-components.js"

DESIGN_TOKENS_CSS = """/* FlowStudio design tokens v1.0 - use var(--fs-*) everywhere */
:root {
  color-scheme: light;
  --fs-bg: #f5f6fa;
  --fs-surface: #ffffff;
  --fs-surface-alt: #eef1f7;
  --fs-ink: #141923;
  --fs-muted: #566074;
  --fs-line: #d8dde8;
  --fs-accent: #1d4ed8;
  --fs-accent-ink: #ffffff;
  --fs-success: #15803d;
  --fs-warning: #9a4a06;
  --fs-danger: #b91c1c;
  --fs-radius-sm: 8px;
  --fs-radius: 14px;
  --fs-shadow: 0 10px 30px rgba(15, 23, 42, 0.08);
  --fs-space-1: 4px;
  --fs-space-2: 8px;
  --fs-space-3: 12px;
  --fs-space-4: 16px;
  --fs-space-5: 24px;
  --fs-space-6: 32px;
  --fs-font: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  --fs-touch: 44px;
  --fs-measure: 68ch;
}
[data-theme="dark"], :root[data-theme="dark"] {
  color-scheme: dark;
  --fs-bg: #0b0f1a;
  --fs-surface: #151c2c;
  --fs-surface-alt: #1d2739;
  --fs-ink: #f4f7fc;
  --fs-muted: #aab5c9;
  --fs-line: #2a3550;
  --fs-accent: #fbbf24;
  --fs-accent-ink: #1f2937;
  --fs-success: #4ade80;
  --fs-warning: #fbbf24;
  --fs-danger: #fca5a5;
  --fs-shadow: 0 10px 30px rgba(0, 0, 0, 0.45);
}
*, *::before, *::after { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background: var(--fs-bg);
  color: var(--fs-ink);
  font-family: var(--fs-font);
  line-height: 1.5;
  overflow-x: hidden;
}
img, svg { max-width: 100%; height: auto; }
:where(a, button, input, select, textarea, summary, [tabindex]):focus-visible {
  outline: 3px solid var(--fs-accent);
  outline-offset: 2px;
  border-radius: var(--fs-radius-sm);
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }
}
"""

DESIGN_COMPONENTS_CSS = """/* FlowStudio component baseline v1.0 - semantic classes used with tokens */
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
.fs-btn--danger { background: var(--fs-danger); border-color: var(--fs-danger); color: #ffffff; }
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
.fs-table-wrap { overflow-x: auto; border: 1px solid var(--fs-line); border-radius: var(--fs-radius-sm); }
.fs-table { width: 100%; border-collapse: collapse; background: var(--fs-surface); }
.fs-table th, .fs-table td { padding: var(--fs-space-2) var(--fs-space-3); text-align: left; border-bottom: 1px solid var(--fs-line); }
.fs-table th { background: var(--fs-surface-alt); font-weight: 600; }
.fs-empty { padding: var(--fs-space-5); text-align: center; color: var(--fs-muted);
  border: 1px dashed var(--fs-line); border-radius: var(--fs-radius); background: var(--fs-surface); }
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

DESIGN_COMPONENTS_JS = """/* FlowStudio component helpers v1.0 - safe DOM only (no innerHTML / eval) */
(function (global) {
  "use strict";
  var FS = global.FS || (global.FS = {});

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

  function clear(node) { while (node && node.firstChild) { node.removeChild(node.firstChild); } return node; }

  function toast(message, tone) {
    var live = byId("fs-toast");
    if (!live) {
      live = el("div", { id: "fs-toast", role: "status", "aria-live": "polite", className: "fs-toast" });
      live.style.cssText = "position:fixed;left:50%;bottom:24px;transform:translateX(-50%);padding:12px 18px;" +
        "border-radius:10px;background:#141923;color:#fff;z-index:50;max-width:90vw";
      document.body.appendChild(live);
    }
    live.textContent = String(message);
    live.dataset.tone = tone || "info";
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { live.textContent = ""; }, 3200);
    return live;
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

  FS.byId = byId;
  FS.all = all;
  FS.el = el;
  FS.clear = clear;
  FS.toast = toast;
  FS.carousel = carousel;
  FS.openDialog = openDialog;
  FS.closeDialog = closeDialog;
  FS.bindDialogs = bindDialogs;
  FS.rovingGrid = rovingGrid;
})(typeof window !== "undefined" ? window : globalThis);
"""

_ASSETS = {
    DESIGN_TOKENS_PATH: DESIGN_TOKENS_CSS,
    DESIGN_COMPONENTS_CSS_PATH: DESIGN_COMPONENTS_CSS,
    DESIGN_COMPONENTS_JS_PATH: DESIGN_COMPONENTS_JS,
}


def asset_digests():
    """资产名 -> sha256，进入任务上下文与报告，便于审计视觉资产版本。"""
    return {name: sha256(text.encode("utf-8")).hexdigest() for name, text in sorted(_ASSETS.items())}
