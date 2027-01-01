(function auditPage(options) {
  "use strict";
  var MIN_TOUCH = options.minTouch || 24;
  var contrastThreshold = 4.5;
  var largeThreshold = 3.0;

  function describe(el) {
    if (!el || el.nodeType !== 1) { return String(el); }
    var name = el.tagName.toLowerCase();
    if (el.id) { name += "#" + el.id; }
    var cls = (el.getAttribute("class") || "").trim().split(/\s+/).filter(Boolean).slice(0, 2);
    if (cls.length) { name += "." + cls.join("."); }
    return name;
  }

  function visible(el) {
    if (!el || el.nodeType !== 1) { return false; }
    var style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity) === 0) { return false; }
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function accessibleName(el) {
    var aria = el.getAttribute("aria-label");
    if (aria && aria.trim()) { return aria.trim(); }
    var labelledby = el.getAttribute("aria-labelledby");
    if (labelledby) {
      var text = labelledby.split(/\s+/).map(function (id) {
        var node = document.getElementById(id);
        return node ? node.textContent.trim() : "";
      }).join(" ").trim();
      if (text) { return text; }
    }
    if (el.id) {
      var labels = document.querySelectorAll('label[for="' + (window.CSS && CSS.escape ? CSS.escape(el.id) : el.id) + '"]');
      if (labels.length && labels[0].textContent.trim()) { return labels[0].textContent.trim(); }
    }
    var wrapping = el.closest("label");
    if (wrapping && wrapping.textContent.trim()) { return wrapping.textContent.trim(); }
    var title = el.getAttribute("title");
    if (title && title.trim()) { return title.trim(); }
    if (el.tagName === "INPUT" && ["submit", "button", "reset"].indexOf((el.getAttribute("type") || "").toLowerCase()) >= 0) {
      return (el.value || "").trim();
    }
    var text = (el.innerText || el.textContent || "").trim();
    if (text) { return text; }
    var image = el.querySelector("img[alt]");
    return image ? (image.getAttribute("alt") || "").trim() : "";
  }

  function parseColor(value) {
    var match = /rgba?\(([^)]+)\)/.exec(value || "");
    if (!match) { return null; }
    var parts = match[1].split(/[\s,\/]+/).filter(Boolean).map(function (item) { return parseFloat(item); });
    if (parts.length < 3 || parts.some(function (item) { return isNaN(item); })) { return null; }
    return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
  }

  function luminance(color) {
    function channel(value) {
      var ratio = value / 255;
      return ratio <= 0.03928 ? ratio / 12.92 : Math.pow((ratio + 0.055) / 1.055, 2.4);
    }
    return 0.2126 * channel(color.r) + 0.7152 * channel(color.g) + 0.0722 * channel(color.b);
  }

  function contrastRatio(first, second) {
    var a = luminance(first), b = luminance(second);
    var light = Math.max(a, b), dark = Math.min(a, b);
    return (light + 0.05) / (dark + 0.05);
  }

  function effectiveBackground(el) {
    var node = el;
    while (node && node.nodeType === 1) {
      var style = getComputedStyle(node);
      if (style.backgroundImage && style.backgroundImage !== "none") { return { skip: true }; }
      var color = parseColor(style.backgroundColor);
      if (color && color.a > 0.5) { return color; }
      node = node.parentElement;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }

  function directText(el) {
    var text = "";
    for (var i = 0; i < el.childNodes.length; i += 1) {
      var node = el.childNodes[i];
      if (node.nodeType === 3 && node.nodeValue && node.nodeValue.trim()) { text += node.nodeValue.trim(); }
    }
    return text;
  }

  function layoutAudit() {
    var doc = document.documentElement;
    var innerWidth = window.innerWidth;
    // Mobile emulation may expand the layout viewport to content width when a page
    // has a fixed min-width; compare against the requested device width so that is
    // still reported as horizontal overflow.
    var targetWidth = options.width || innerWidth;
    var scrollWidth = Math.max(doc.scrollWidth, document.body ? document.body.scrollWidth : 0, doc.clientWidth || 0);
    var offenders = [];
    if (scrollWidth > targetWidth + 1) {
      var all = document.body ? document.body.getElementsByTagName("*") : [];
      for (var i = 0; i < all.length && offenders.length < 5; i += 1) {
        var el = all[i];
        if (!visible(el)) { continue; }
        var rect = el.getBoundingClientRect();
        if (rect.right > targetWidth + 1 && rect.width > 1) {
          offenders.push(describe(el) + " right=" + Math.round(rect.right));
        }
      }
    }
    return { innerWidth: innerWidth, targetWidth: targetWidth, scrollWidth: scrollWidth,
      overflow: scrollWidth > targetWidth + 1, offenders: offenders };
  }

  function touchAudit() {
    var selector = 'button, input:not([type="hidden"]), select, textarea, [role="button"], [role="link"], [role="tab"], [role="checkbox"], [role="switch"], [tabindex]:not([tabindex="-1"])';
    var nodes = Array.prototype.slice.call(document.querySelectorAll(selector));
    var violations = [];
    nodes.forEach(function (el) {
      if (!visible(el) || el.disabled) { return; }
      if (el.getAttribute("aria-disabled") === "true") { return; }
      var style = getComputedStyle(el);
      if (el.tagName === "A" && style.display === "inline") { return; }
      var rect = el.getBoundingClientRect();
      if (rect.width < MIN_TOUCH - 0.5 || rect.height < MIN_TOUCH - 0.5) {
        violations.push({ selector: describe(el), text: (accessibleName(el) || "").slice(0, 40),
          width: Math.round(rect.width), height: Math.round(rect.height) });
      }
    });
    return violations.slice(0, 12);
  }

  function contrastAudit() {
    var nodes = document.body ? document.body.getElementsByTagName("*") : [];
    var violations = [];
    for (var i = 0; i < nodes.length && violations.length < 12; i += 1) {
      var el = nodes[i];
      if (["SCRIPT", "STYLE", "NOSCRIPT", "OPTION"].indexOf(el.tagName) >= 0) { continue; }
      if (!visible(el) || el.closest(".fs-sr-only")) { continue; }
      var text = directText(el);
      if (!text) { continue; }
      var style = getComputedStyle(el);
      var fg = parseColor(style.color);
      if (!fg) { continue; }
      var bg = effectiveBackground(el);
      if (bg.skip) { continue; }
      var size = parseFloat(style.fontSize) || 16;
      var weight = parseInt(style.fontWeight, 10) || 400;
      var large = size >= 24 || (size >= 18.66 && weight >= 700);
      var required = large ? largeThreshold : contrastThreshold;
      var ratio = contrastRatio(fg, bg);
      if (ratio + 0.05 < required) {
        violations.push({ selector: describe(el), text: text.slice(0, 36), ratio: Math.round(ratio * 100) / 100,
          required: required });
      }
    }
    return violations;
  }

  function a11yAudit() {
    var violations = [];
    var html = document.documentElement;
    if (!(html.getAttribute("lang") || "").trim()) { violations.push({ rule: "html_lang", detail: "缺少 <html lang>" }); }
    if (!(document.title || "").trim()) { violations.push({ rule: "title", detail: "缺少页面 <title>" }); }
    if (!document.querySelector('meta[name="viewport"]')) { violations.push({ rule: "viewport", detail: "缺少 viewport meta" }); }
    if (!document.querySelector("main, [role=main]")) { violations.push({ rule: "landmark_main", detail: "缺少 main 地标" }); }
    var seen = {}, duplicates = [];
    Array.prototype.forEach.call(document.querySelectorAll("[id]"), function (el) {
      if (seen[el.id] && duplicates.indexOf(el.id) < 0) { duplicates.push(el.id); }
      seen[el.id] = true;
    });
    duplicates.slice(0, 3).forEach(function (id) { violations.push({ rule: "duplicate_id", detail: "重复 id: " + id }); });
    Array.prototype.forEach.call(document.querySelectorAll("img"), function (el) {
      if (!el.hasAttribute("alt")) { violations.push({ rule: "img_alt", detail: describe(el) + " 缺少 alt" }); }
    });
    Array.prototype.forEach.call(document.querySelectorAll('input:not([type="hidden"]), select, textarea'), function (el) {
      if (!accessibleName(el)) { violations.push({ rule: "control_label", detail: describe(el) + " 缺少可访问标签" }); }
    });
    Array.prototype.forEach.call(document.querySelectorAll('button, a[href], [role="button"], [role="link"]'), function (el) {
      if (!visible(el)) { return; }
      if (!accessibleName(el)) { violations.push({ rule: "control_name", detail: describe(el) + " 缺少可访问名称" }); }
    });
    var levels = [];
    Array.prototype.forEach.call(document.querySelectorAll("h1,h2,h3,h4,h5,h6"), function (el) {
      levels.push(parseInt(el.tagName.slice(1), 10));
    });
    if (!levels.length) {
      violations.push({ rule: "heading_missing", detail: "页面没有任何标题（h1-h6）" });
    } else {
      if (levels[0] !== 1) { violations.push({ rule: "heading_order", detail: "首个标题不是 h1，而是 h" + levels[0] }); }
      for (var i = 1; i < levels.length; i += 1) {
        if (levels[i] - levels[i - 1] > 1) {
          violations.push({ rule: "heading_order", detail: "标题层级从 h" + levels[i - 1] + " 跳到 h" + levels[i] });
          break;
        }
      }
    }
    return violations.slice(0, 12);
  }

  function performanceInfo() {
    var nav = (performance.getEntriesByType && performance.getEntriesByType("navigation")[0]) || null;
    var timing = performance.timing || null;
    var domContentLoaded = nav ? nav.domContentLoadedEventEnd : (timing ? timing.domContentLoadedEventEnd - timing.navigationStart : 0);
    var loaded = nav ? nav.loadEventEnd : (timing ? timing.loadEventEnd - timing.navigationStart : 0);
    var paint = "";
    try {
      var paints = performance.getEntriesByType("paint") || [];
      if (paints.length) { paint = paints[0].name; }
    } catch (error) { paint = ""; }
    return {
      domContentLoadedMs: Math.max(0, Math.round(domContentLoaded || 0)),
      loadMs: Math.max(0, Math.round(loaded || 0)),
      domNodes: document.getElementsByTagName("*").length,
      firstPaint: paint || null
    };
  }

  function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  function blockSignature() {
    var text = (document.body.innerText || "");
    var nodes = document.body ? document.body.getElementsByTagName("*").length : 0;
    return text.length + ":" + text.slice(0, 160) + ":" + nodes;
  }

  function findNextButton() {
    var direct = document.querySelector('[data-carousel-next], #next-slide, .carousel-next, [aria-label*="下一"], [aria-label*="Next" i]');
    if (direct && visible(direct)) { return direct; }
    var buttons = Array.prototype.slice.call(document.querySelectorAll("button, [role='button']"));
    return buttons.filter(function (button) {
      return visible(button) && /下一|next|›|→|>/i.test((button.innerText || "") + " " + (button.getAttribute("aria-label") || ""));
    })[0] || null;
  }

  async function probeCarousel() {
    var button = findNextButton();
    if (!button) { return { capability: "carousel", status: "skipped", detail: "未找到轮播下一张按钮" }; }
    var container = button.closest("[data-carousel], .carousel, .fs-carousel, [aria-roledescription='carousel'], section") || button.parentElement;
    var before = JSON.stringify(Array.prototype.map.call(container.querySelectorAll("[aria-current],[aria-hidden], [data-slide]"), function (el) {
      return [el.getAttribute("aria-current"), el.getAttribute("aria-hidden"), el.hidden, el.dataset.slide || ""];
    })) + "|" + (container.innerText || "").slice(0, 200);
    button.click();
    await sleep(60);
    var after = JSON.stringify(Array.prototype.map.call(container.querySelectorAll("[aria-current],[aria-hidden], [data-slide]"), function (el) {
      return [el.getAttribute("aria-current"), el.getAttribute("aria-hidden"), el.hidden, el.dataset.slide || ""];
    })) + "|" + (container.innerText || "").slice(0, 200);
    return after !== before
      ? { capability: "carousel", status: "passed", detail: "点击下一张后轮播状态变化" }
      : { capability: "carousel", status: "failed", detail: "点击轮播下一张后当前项/内容没有变化" };
  }

  async function probeSearch() {
    var input = document.querySelector('input[type="search"], input[name*="search" i], input[name*="filter" i], input[id*="search" i], input[placeholder*="搜索"], input[placeholder*="search" i], input[aria-label*="搜索"], input[aria-label*="search" i]');
    if (!input) { return { capability: "search_filter", status: "skipped", detail: "未找到搜索输入框" }; }
    var before = blockSignature();
    var setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(input, "zz-no-match-zz");
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    await sleep(120);
    var after = blockSignature();
    setter.call(input, "");
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await sleep(60);
    return after !== before
      ? { capability: "search_filter", status: "passed", detail: "输入搜索词后页面结果发生变化" }
      : { capability: "search_filter", status: "failed", detail: "在搜索框输入无匹配关键词后，列表/结果/空状态没有任何变化" };
  }

  async function probeSelection() {
    var cells = Array.prototype.slice.call(document.querySelectorAll('[aria-pressed]')).filter(function (el) {
      return visible(el) && el.getAttribute("aria-disabled") !== "true" && !el.disabled && el.tagName !== "INPUT";
    });
    if (!cells.length) { return { capability: "selection_grid", status: "skipped", detail: "未找到 aria-pressed 选择单元" }; }
    var cell = cells[0];
    var before = cell.getAttribute("aria-pressed");
    cell.click();
    await sleep(60);
    var after = cell.getAttribute("aria-pressed");
    return before !== after
      ? { capability: "selection_grid", status: "passed", detail: "点击选择单元后 aria-pressed 正确切换" }
      : { capability: "selection_grid", status: "failed", detail: describe(cell) + " 点击后 aria-pressed 仍为 " + before };
  }

  function probeChart() {
    var shapes = document.querySelectorAll("svg rect, svg path, svg line, svg polyline, svg circle, svg polygon");
    var canvas = Array.prototype.filter.call(document.querySelectorAll("canvas"), function (el) {
      return el.width > 0 && el.height > 0 && visible(el);
    });
    if (shapes.length || canvas.length) {
      return { capability: "analytics_dashboard", status: "passed", detail: "检测到可视化图形元素" };
    }
    return { capability: "analytics_dashboard", status: "skipped", detail: "未找到 SVG 图形或 canvas 画布" };
  }

  async function probeAdmin() {
    var trigger = document.querySelector("[data-dialog-open]") || Array.prototype.filter.call(
      document.querySelectorAll("button, [role=button]"), function (button) {
        return visible(button) && /新增|新建|添加|编辑|删除|create|add|edit|delete/i.test(accessibleName(button));
      })[0];
    if (!trigger) { return { capability: "admin_console", status: "skipped", detail: "未找到新增/编辑等管理操作按钮" }; }
    var dialogId = trigger.getAttribute("data-dialog-open");
    var dialog = dialogId ? document.getElementById(dialogId) : trigger.closest("dialog, [role=dialog]");
    if (!dialog) { dialog = document.querySelector("dialog, [role=dialog]"); }
    if (!dialog) { return { capability: "admin_console", status: "skipped", detail: "未找到对话框/抽屉容器" }; }
    var before = visible(dialog) || dialog.open;
    trigger.click();
    await sleep(80);
    var after = visible(dialog) || dialog.open;
    if (!before && after) {
      var close = dialog.querySelector("[data-dialog-close]");
      if (close) { close.click(); }
      return { capability: "admin_console", status: "passed", detail: "点击管理操作按钮后对话框正常打开" };
    }
    return before
      ? { capability: "admin_console", status: "passed", detail: "对话框初始已展开" }
      : { capability: "admin_console", status: "failed", detail: "点击 " + describe(trigger) + " 后对话框没有打开" };
  }

  function probeForm() {
    var form = document.getElementById("app") || document.querySelector("form");
    if (!form) { return { capability: "booking_flow", status: "skipped", detail: "未找到表单" }; }
    var submit = form.querySelector('button[type="submit"], input[type="submit"], button:not([type])');
    if (!submit) { return { capability: "booking_flow", status: "failed", detail: "表单缺少提交按钮" }; }
    return { capability: "booking_flow", status: "passed", detail: "表单包含提交按钮" };
  }

  function probeTicket() {
    var text = (document.body.innerText || "");
    if (/取票码|电子票|票券|订单号|凭证|receipt|voucher|ticket/i.test(text)) {
      return { capability: "ticket_record", status: "passed", detail: "页面呈现票据/记录信息" };
    }
    return { capability: "ticket_record", status: "skipped", detail: "当前页面未显示票据/记录内容" };
  }

  async function interactions(requested) {
    var probes = {
      carousel: probeCarousel, search_filter: probeSearch, selection_grid: probeSelection,
      analytics_dashboard: probeChart, admin_console: probeAdmin, booking_flow: probeForm, ticket_record: probeTicket
    };
    var results = [];
    for (var i = 0; i < requested.length; i += 1) {
      var probe = probes[requested[i]];
      if (!probe) { continue; }
      try {
        var outcome = await probe();
        outcome.capability = requested[i];
        results.push(outcome);
      } catch (error) {
        results.push({ capability: requested[i], status: "failed", detail: String(error && error.message || error) });
      }
    }
    return results;
  }

  return (async function () {
    var result = {
      viewport: options.viewport,
      layout: layoutAudit(),
      touch: touchAudit(),
      contrast: contrastAudit(),
      a11y: a11yAudit(),
      performance: performanceInfo(),
      interactions: await interactions(options.capabilities || [])
    };
    return result;
  })();
})(__AUDIT_OPTIONS__)
