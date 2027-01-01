#!/usr/bin/env node
/*
 * FlowStudio headless browser probe.
 *
 * Uses the system Chrome/Edge through the DevTools protocol (CDP) with Node's
 * built-in WebSocket, so no npm dependency is required. Given a plan JSON it
 * serves the page from a local mock origin, audits every viewport (layout
 * overflow, touch targets, colour contrast, accessibility, keyboard focus,
 * capability interaction probes, performance), runs declarative E2E scenarios
 * and writes a JSON report. Any failure is reported as data, never guessed.
 */
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const AUDIT_SOURCE = fs.readFileSync(path.join(HERE, "browser_audit.js"), "utf8");
const DEFAULT_VIEWPORTS = ["375x812", "768x1024", "1440x900"];

function parseArgs(argv) {
  const args = {};
  for (let i = 2; i < argv.length; i += 1) {
    const item = argv[i];
    if (item.startsWith("--")) {
      args[item.slice(2)] = argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : true;
    }
  }
  return args;
}

function sleep(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }

function findBrowser(explicit) {
  const candidates = [];
  if (explicit) { candidates.push(explicit); }
  if (process.env.FLOWSTUDIO_BROWSER_PATH) { candidates.push(process.env.FLOWSTUDIO_BROWSER_PATH); }
  if (process.env.CHROME_PATH) { candidates.push(process.env.CHROME_PATH); }
  if (process.platform === "win32") {
    for (const base of [process.env.PROGRAMFILES, process.env["PROGRAMFILES(X86)"], process.env.LOCALAPPDATA]) {
      if (!base) { continue; }
      candidates.push(path.join(base, "Google", "Chrome", "Application", "chrome.exe"));
      candidates.push(path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"));
      candidates.push(path.join(base, "Chromium", "Application", "chrome.exe"));
    }
  } else if (process.platform === "darwin") {
    candidates.push("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
    candidates.push("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge");
    candidates.push("/Applications/Chromium.app/Contents/MacOS/Chromium");
  } else {
    candidates.push("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
      "/usr/bin/microsoft-edge", "/snap/bin/chromium");
  }
  return candidates.find((candidate) => candidate && fs.existsSync(candidate)) || null;
}

async function waitForDevTools(profileDir, timeoutMs) {
  const target = path.join(profileDir, "DevToolsActivePort");
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (fs.existsSync(target)) {
      const lines = fs.readFileSync(target, "utf8").split(/\r?\n/).filter(Boolean);
      if (lines.length >= 2) { return { port: Number(lines[0]), wsPath: lines[1] }; }
    }
    await sleep(100);
  }
  throw new Error("browser_start_timeout");
}

class Cdp {
  constructor(url) {
    this.url = url;
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Set();
  }

  connect() {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(this.url);
      this.socket = socket;
      socket.addEventListener("open", () => resolve());
      socket.addEventListener("error", (event) => reject(new Error("cdp_socket_error:" + (event && event.message || ""))));
      socket.addEventListener("message", (event) => {
        let message;
        try { message = JSON.parse(String(event.data)); } catch (error) { return; }
        if (message.id && this.pending.has(message.id)) {
          const entry = this.pending.get(message.id);
          this.pending.delete(message.id);
          if (message.error) { entry.reject(new Error(message.error.message || "cdp_error")); }
          else { entry.resolve(message.result || {}); }
          return;
        }
        for (const listener of this.listeners) { listener(message); }
      });
    });
  }

  send(method, params = {}, sessionId) {
    const id = this.nextId++;
    const payload = { id, method, params };
    if (sessionId) { payload.sessionId = sessionId; }
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.has(id)) { this.pending.delete(id); reject(new Error("cdp_timeout:" + method)); }
      }, 20000);
      this.pending.set(id, {
        resolve: (value) => { clearTimeout(timer); resolve(value); },
        reject: (error) => { clearTimeout(timer); reject(error); },
      });
      this.socket.send(JSON.stringify(payload));
    });
  }

  close() { try { this.socket.close(); } catch (error) { /* ignore */ } }
}

function startServer(plan) {
  const state = { origin: "", requests: [], mocks: plan.defaultMocks || {}, server: null };
  state.server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://127.0.0.1");
    if (req.method === "GET" && (url.pathname === "/" || url.pathname === "/index.html")) {
      const body = Buffer.from(plan.html, "utf8");
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Content-Length": body.length });
      res.end(body);
      return;
    }
    if (req.method === "GET" && url.pathname === "/favicon.ico") { res.writeHead(204); res.end(); return; }
    if (req.method === "GET" && url.pathname === "/health") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end('{"ok":true}');
      return;
    }
    if (req.method === "POST" && url.pathname === "/api/action") {
      let body = "";
      req.on("data", (chunk) => { body += chunk; });
      req.on("end", () => {
        let payload = {};
        try { payload = JSON.parse(body || "{}"); } catch (error) { payload = {}; }
        const action = payload && typeof payload === "object" ? payload.action : undefined;
        state.requests.push({ action, keys: Object.keys(payload || {}) });
        const mock = action !== undefined ? state.mocks[action] : state.mocks["*"];
        let status = 200;
        let responseBody = {};
        if (mock && typeof mock === "object" && ("status" in mock) && ("body" in mock)) {
          status = Number(mock.status) || 200;
          responseBody = mock.body;
        } else if (mock !== undefined) {
          responseBody = mock;
        }
        if (status < 200 || status >= 300) { state.requests[state.requests.length - 1].status = status; }
        const text = JSON.stringify(responseBody === undefined ? {} : responseBody);
        res.writeHead(status, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(text) });
        res.end(text);
      });
      return;
    }
    res.writeHead(404, { "Content-Type": "application/json" });
    res.end('{"error":"not_found"}');
  });
  return new Promise((resolve, reject) => {
    state.server.on("error", reject);
    state.server.listen(0, "127.0.0.1", () => {
      state.origin = `http://127.0.0.1:${state.server.address().port}`;
      resolve(state);
    });
  });
}

function parseViewport(text) {
  const [width, height] = String(text).split("x").map(Number);
  return { width: width || 1280, height: height || 800, label: String(text) };
}

function descriptorOfExpression() {
  return `(() => {
    const el = document.activeElement;
    if (!el || el === document.body || el === document.documentElement) { return null; }
    let name = el.tagName.toLowerCase();
    if (el.id) { name += "#" + el.id; }
    const cls = (el.getAttribute("class") || "").trim().split(/\\s+/).filter(Boolean).slice(0, 2);
    if (cls.length) { name += "." + cls.join("."); }
    const style = getComputedStyle(el);
    return { target: name, text: (el.innerText || el.getAttribute("aria-label") || el.value || "").trim().slice(0, 30),
      outlineStyle: style.outlineStyle, outlineWidth: style.outlineWidth, boxShadow: style.boxShadow };
  })()`;
}

const KEY_CODES = { Enter: [13, "Enter"], Escape: [27, "Escape"], Tab: [9, "Tab"], " ": [32, "Space"],
  ArrowDown: [40, "ArrowDown"], ArrowUp: [38, "ArrowUp"], ArrowLeft: [37, "ArrowLeft"], ArrowRight: [39, "ArrowRight"] };

async function main() {
  const args = parseArgs(process.argv);
  if (!args.plan) { throw new Error("missing --plan"); }
  const plan = JSON.parse(fs.readFileSync(args.plan, "utf8"));
  const outPath = args.out || plan.outPath || path.join(os.tmpdir(), "browser-report.json");
  const model = {
    htmlPath: plan.htmlPath || null,
    capabilities: plan.capabilities || [],
    viewports: plan.viewports && plan.viewports.length ? plan.viewports : DEFAULT_VIEWPORTS,
    e2e: plan.e2e || [],
    keyboard: plan.keyboard !== false,
    touchMin: plan.touchMin || 24,
  };
  if (!plan.html && model.htmlPath) { plan.html = fs.readFileSync(model.htmlPath, "utf8"); }
  const browserPath = findBrowser(plan.browser);
  if (!browserPath) { throw new Error("browser_not_found"); }

  const server = await startServer(plan);
  const profileDir = fs.mkdtempSync(path.join(os.tmpdir(), "fs-browser-"));
  const chrome = spawn(browserPath, [
    "--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars",
    "--mute-audio", "--disable-extensions", "--no-first-run", "--disable-background-networking",
    "--remote-debugging-port=0", `--user-data-dir=${profileDir}`, "about:blank",
  ], { stdio: "ignore", windowsHide: true });

  const report = {
    status: "completed", viewports: {}, audits: {}, keyboard: null, e2e: [], screenshots: {},
    consoleErrors: [], pageErrors: [], networkViolations: [], failedRequests: [], apiRequests: [],
    environment: { platform: process.platform, browser: path.basename(browserPath) },
  };
  let cdp = null;
  const timings = {};
  const started = Date.now();
  try {
    const devtools = await waitForDevTools(profileDir, 20000);
    timings.devtoolsMs = Date.now() - started;
    cdp = new Cdp(`ws://127.0.0.1:${devtools.port}${devtools.wsPath}`);
    await cdp.connect();
    timings.connectMs = Date.now() - started;
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const send = (method, params = {}) => cdp.send(method, params, sessionId);
    await send("Page.enable");
    await send("Runtime.enable");
    await send("Log.enable");
    await send("Network.enable");
    await send("Network.setCacheDisabled", { cacheDisabled: true });

    const events = { load: [], consoleErrors: [], pageErrors: [], networkViolations: [], failedRequests: [] };
    const requestUrls = new Map();
    const waiters = new Set();
    cdp.listeners.add((message) => {
      if (message.sessionId !== sessionId) { return; }
      const { method, params } = message;
      if (method === "Page.loadEventFired") {
        for (const waiter of Array.from(waiters)) { if (waiter.method === "Page.loadEventFired") { waiters.delete(waiter); waiter.resolve(); } }
        return;
      }
      if (method === "Runtime.consoleAPICalled" && params.type === "error") {
        events.consoleErrors.push({ kind: "console.error", text: (params.args || []).map((arg) => arg.value !== undefined ? String(arg.value) : (arg.description || arg.type || "")).join(" ").slice(0, 400) });
      } else if (method === "Runtime.exceptionThrown") {
        const details = params.exceptionDetails || {};
        events.pageErrors.push({ kind: "exception", text: String(details.exception && (details.exception.description || details.exception.value) || details.text || "exception").slice(0, 500) });
      } else if (method === "Log.entryAdded") {
        const entry = params.entry || {};
        if (entry.level === "error" && entry.source !== "network") {
          events.consoleErrors.push({ kind: entry.source || "log", text: String(entry.text || "").slice(0, 400) });
        }
      } else if (method === "Network.requestWillBeSent") {
        const url = params.request && params.request.url || "";
        requestUrls.set(params.requestId, url);
        const allowed = url.startsWith(server.origin) || url.startsWith("data:") || url.startsWith("about:") || url.startsWith("blob:");
        if (!allowed) { events.networkViolations.push({ url: url.slice(0, 240) }); }
      } else if (method === "Network.responseReceived") {
        const response = params.response || {};
        if (response.status >= 400 && !String(response.url || "").endsWith("/favicon.ico")) {
          events.failedRequests.push({ url: String(response.url || "").slice(0, 200), status: response.status });
        }
      } else if (method === "Network.loadingFailed") {
        const url = requestUrls.get(params.requestId) || "";
        if (url && !url.startsWith("data:") && params.errorText !== "net::ERR_ABORTED") {
          events.failedRequests.push({ url: url.slice(0, 200), error: String(params.errorText || "") });
        }
      }
    });
    const waitEvent = (method, timeoutMs = 12000) => new Promise((resolve, reject) => {
      const waiter = { method, resolve };
      waiters.add(waiter);
      setTimeout(() => { if (waiters.delete(waiter)) { reject(new Error("event_timeout:" + method)); } }, timeoutMs);
    });
    const evaluate = async (expression) => {
      const result = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (result.exceptionDetails) {
        throw new Error("evaluate_error:" + (result.exceptionDetails.exception && result.exceptionDetails.exception.description || result.exceptionDetails.text));
      }
      return result.result ? result.result.value : undefined;
    };
    const navigate = async (url) => {
      const loaded = waitEvent("Page.loadEventFired").catch(() => null);
      await send("Page.navigate", { url });
      await loaded;
      await sleep(180);
    };
    const setViewport = async (viewport) => {
      // 固定桌面式视口模拟：mobile 模式会因内容超宽自动扩张布局视口，导致 innerWidth 被撑大而漏报横向溢出。
      await send("Emulation.setDeviceMetricsOverride", { width: viewport.width, height: viewport.height,
        deviceScaleFactor: 1, mobile: false });
    };
    const screenshot = async (label) => {
      if (!plan.screenshotsDir) { return null; }
      const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      const buffer = Buffer.from(shot.data, "base64");
      fs.mkdirSync(plan.screenshotsDir, { recursive: true });
      const file = path.join(plan.screenshotsDir, label.replace(/[^0-9a-zA-Z_-]/g, "_") + ".png");
      fs.writeFileSync(file, buffer);
      return { path: file, sha256: createHash("sha256").update(buffer).digest("hex"), bytes: buffer.length };
    };

    const auditScript = (options) => AUDIT_SOURCE.replace("__AUDIT_OPTIONS__", JSON.stringify(options));

    // 1) Per-viewport audit
    for (let index = 0; index < model.viewports.length; index += 1) {
      const viewport = parseViewport(model.viewports[index]);
      await setViewport(viewport);
      events.consoleErrors.length = 0;
      events.pageErrors.length = 0;
      events.networkViolations.length = 0;
      events.failedRequests.length = 0;
      await navigate(`${server.origin}/?viewport=${index}`);
      const audit = await evaluate(auditScript({ viewport: viewport.label, width: viewport.width,
        height: viewport.height, capabilities: model.capabilities, minTouch: model.touchMin }));
      report.audits[viewport.label] = audit;
      report.consoleErrors.push(...events.consoleErrors.map((item) => ({ viewport: viewport.label, ...item })));
      report.pageErrors.push(...events.pageErrors.map((item) => ({ viewport: viewport.label, ...item })));
      report.networkViolations.push(...events.networkViolations.map((item) => ({ viewport: viewport.label, ...item })));
      report.failedRequests.push(...events.failedRequests.map((item) => ({ viewport: viewport.label, ...item })));
      const shot = await screenshot(viewport.label);
      if (shot) { report.screenshots[viewport.label] = shot; }
      report.viewports[viewport.label] = { width: viewport.width, height: viewport.height };
    }

    // 2) Keyboard focus order at the desktop viewport
    if (model.keyboard) {
      await setViewport({ width: 1440, height: 900, label: "1440x900" });
      await navigate(`${server.origin}/?keyboard=1`);
      await evaluate(`(() => { const main = document.querySelector('main') || document.body; if (!main.hasAttribute('tabindex')) main.setAttribute('tabindex','-1'); main.focus(); return true; })()`);
      const order = [];
      for (let step = 0; step < 18; step += 1) {
        await send("Input.dispatchKeyEvent", { type: "rawKeyDown", windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9, key: "Tab", code: "Tab" });
        await send("Input.dispatchKeyEvent", { type: "keyUp", windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9, key: "Tab", code: "Tab" });
        await sleep(25);
        const active = await evaluate(descriptorOfExpression());
        if (!active) { continue; }
        const indicator = !(active.outlineStyle === "none" || active.outlineWidth === "0px") || (active.boxShadow && active.boxShadow !== "none");
        order.push({ target: active.target, text: active.text, focusIndicator: Boolean(indicator) });
      }
      const unique = [];
      const seen = new Set();
      for (const item of order) { if (!seen.has(item.target)) { seen.add(item.target); unique.push(item.target); } }
      const withoutIndicator = order.filter((item) => !item.focusIndicator).map((item) => item.target);
      report.keyboard = { stops: order.length, uniqueTargets: unique, withoutIndicator: Array.from(new Set(withoutIndicator)) };
    }

    // 3) Declarative E2E scenarios (fresh page per case, per-case mocks)
    for (const spec of model.e2e) {
      for (const testCase of spec.cases || []) {
        const viewport = parseViewport(testCase.viewport || "1280x800");
        await setViewport(viewport);
        server.mocks = Object.assign({}, plan.defaultMocks || {}, testCase.mocks || {});
        events.consoleErrors.length = 0;
        events.pageErrors.length = 0;
        await navigate(`${server.origin}/?case=${encodeURIComponent(testCase.id)}&t=${Date.now()}`);
        const stepResults = [];
        let failure = null;
        for (let index = 0; index < testCase.steps.length; index += 1) {
          const step = testCase.steps[index];
          let detail = "";
          let passed = true;
          try {
            const outcome = await runStep(step, { send, evaluate, navigate, origin: server.origin });
            passed = outcome.ok;
            detail = outcome.detail || "";
          } catch (error) {
            passed = false;
            detail = String(error && error.message || error);
          }
          stepResults.push({ index, action: step.action, selector: step.selector || null, status: passed ? "PASS" : "FAIL", detail });
          if (!passed) {
            failure = `E2E_STEP_FAILED: case=${testCase.id} step=${index} action=${step.action}` +
              (step.selector ? ` selector=${step.selector}` : "") + ` detail=${detail}`;
            break;
          }
          if (["click", "fill", "select", "press", "reload"].includes(step.action)) { await sleep(90); }
        }
        report.e2e.push({
          spec: spec.spec || spec.name || "e2e", case_id: testCase.id,
          status: failure ? "FAIL" : "PASS", failure, steps: stepResults,
          consoleErrors: events.consoleErrors.slice(0, 5),
          pageErrors: events.pageErrors.slice(0, 5),
        });
      }
    }
    report.apiRequests = server.requests;
    timings.workMs = Date.now() - started;
  } finally {
    timings.beforeCloseMs = Date.now() - started;
    try { if (cdp) { await cdp.send("Browser.close").catch(() => null); cdp.close(); } } catch (error) { /* ignore */ }
    try { chrome.kill(); } catch (error) { /* ignore */ }
    try { if (typeof server.server.closeAllConnections === "function") { server.server.closeAllConnections(); } } catch (error) { /* ignore */ }
    try { server.server.close(); } catch (error) { /* ignore */ }
    try { fs.rmSync(profileDir, { recursive: true, force: true }); } catch (error) { /* ignore */ }
  }
  report.timings = { ...timings, totalMs: Date.now() - started };
  fs.writeFileSync(outPath, JSON.stringify(report, null, 2), "utf8");
  if (!args.out) { process.stdout.write(JSON.stringify(report)); }
  // Chrome child handles can keep the event loop alive after the report is written.
  process.exit(0);
}

function jsLiteral(value) { return JSON.stringify(value); }

async function runStep(step, context) {
  const { send, evaluate, navigate } = context;
  const selector = step.selector || "";
  const findExpression = (action) => `(() => {
    const selector = ${jsLiteral(selector)};
    const nodes = Array.from(document.querySelectorAll(selector));
    const visible = (el) => { const style = getComputedStyle(el); const r = el.getBoundingClientRect();
      return style.display !== 'none' && style.visibility !== 'hidden' && (r.width > 0 || r.height > 0); };
    const element = nodes.find(visible) || nodes[0];
    if (!element) { return { ok: false, detail: "selector not found: " + selector }; }
    element.scrollIntoView({ block: 'center', inline: 'center' });
    ${action}
  })()`;
  switch (step.action) {
    case "click":
      return evaluate(findExpression(`element.click(); return { ok: true, detail: "clicked" };`));
    case "fill":
      return evaluate(findExpression(`const proto = element.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        setter.call(element, ${jsLiteral(step.value)});
        element.dispatchEvent(new Event('input', { bubbles: true }));
        element.dispatchEvent(new Event('change', { bubbles: true }));
        return { ok: true, detail: "filled" };`));
    case "select":
      return evaluate(findExpression(`const option = Array.from(element.options || []).find((item) => item.value === ${jsLiteral(step.value)});
        if (!option) { return { ok: false, detail: "option not found: " + ${jsLiteral(step.value)} }; }
        element.value = ${jsLiteral(step.value)};
        element.dispatchEvent(new Event('input', { bubbles: true }));
        element.dispatchEvent(new Event('change', { bubbles: true }));
        return { ok: true, detail: "selected" };`));
    case "press": {
      if (selector) {
        const focus = await evaluate(findExpression(`element.focus(); return { ok: true, detail: "focused" };`));
        if (!focus.ok) { return focus; }
      }
      const mapped = KEY_CODES[step.key] || [step.key.length === 1 ? step.key.toUpperCase().charCodeAt(0) : 0, step.key];
      const [code, text] = mapped;
      await send("Input.dispatchKeyEvent", { type: "rawKeyDown", windowsVirtualKeyCode: code, nativeVirtualKeyCode: code, key: step.key.length === 1 ? step.key : text, code: step.key });
      await send("Input.dispatchKeyEvent", { type: "keyUp", windowsVirtualKeyCode: code, nativeVirtualKeyCode: code, key: step.key.length === 1 ? step.key : text, code: step.key });
      return { ok: true, detail: "pressed " + step.key };
    }
    case "reload":
      await navigate(`${context.origin}/?reload=${Date.now()}`);
      return { ok: true, detail: "reloaded" };
    case "wait":
      if (step.ms) { await sleep(step.ms); return { ok: true, detail: "waited " + step.ms + "ms" }; }
      for (let attempt = 0; attempt < 30; attempt += 1) {
        const seen = await evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
          if (!el) { return false; } const style = getComputedStyle(el); const r = el.getBoundingClientRect();
          return style.display !== 'none' && style.visibility !== 'hidden' && r.width > 0 && r.height > 0; })()`);
        if (seen) { return { ok: true, detail: "visible" }; }
        await sleep(50);
      }
      return { ok: false, detail: "等待元素可见超时: " + selector };
    case "expect_text":
      return evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
        if (!el) { return { ok: false, detail: "selector not found: " + ${jsLiteral(selector)} }; }
        const text = (el.innerText || el.textContent || '');
        return text.includes(${jsLiteral(step.text)})
          ? { ok: true, detail: "text found" }
          : { ok: false, detail: "text not found; actual=" + text.replace(/\\s+/g, ' ').trim().slice(0, 120) }; })()`);
    case "expect_not_text":
      return evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
        if (!el) { return { ok: true, detail: "selector absent" }; }
        const text = (el.innerText || el.textContent || '');
        return !text.includes(${jsLiteral(step.text)})
          ? { ok: true, detail: "text absent" }
          : { ok: false, detail: "unexpected text present: " + ${jsLiteral(step.text)} }; })()`);
    case "expect_visible":
      return evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
        if (!el) { return { ok: false, detail: "selector not found" }; }
        const style = getComputedStyle(el); const r = el.getBoundingClientRect();
        const shown = style.display !== 'none' && style.visibility !== 'hidden' && r.width > 0 && r.height > 0;
        return shown ? { ok: true, detail: "visible" } : { ok: false, detail: "element is hidden" }; })()`);
    case "expect_hidden":
      return evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
        if (!el) { return { ok: true, detail: "absent" }; }
        const style = getComputedStyle(el); const r = el.getBoundingClientRect();
        const hidden = style.display === 'none' || style.visibility === 'hidden' || r.width === 0 || r.height === 0;
        return hidden ? { ok: true, detail: "hidden" } : { ok: false, detail: "element is still visible" }; })()`);
    case "expect_attr":
      return evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
        if (!el) { return { ok: false, detail: "selector not found" }; }
        const actual = el.getAttribute(${jsLiteral(step.attr)});
        return actual === ${jsLiteral(step.value)}
          ? { ok: true, detail: "attr ok" }
          : { ok: false, detail: "attr " + ${jsLiteral(step.attr)} + " expected=" + ${jsLiteral(step.value)} + " actual=" + String(actual) }; })()`);
    case "expect_value":
      return evaluate(`(() => { const el = document.querySelector(${jsLiteral(selector)});
        if (!el) { return { ok: false, detail: "selector not found" }; }
        return String(el.value) === ${jsLiteral(step.value)}
          ? { ok: true, detail: "value ok" }
          : { ok: false, detail: "value expected=" + ${jsLiteral(step.value)} + " actual=" + String(el.value) }; })()`);
    case "expect_count":
      return evaluate(`(() => { const count = document.querySelectorAll(${jsLiteral(selector)}).length;
        return count === ${Number(step.value)}
          ? { ok: true, detail: "count=" + count }
          : { ok: false, detail: "count expected=" + ${Number(step.value)} + " actual=" + count }; })()`);
    default:
      return { ok: false, detail: "unknown action: " + step.action };
  }
}

main().catch((error) => {
  const args = parseArgs(process.argv);
  const outPath = args.out || path.join(os.tmpdir(), "browser-report.json");
  const report = { status: "error", error: String(error && error.stack || error).slice(0, 1000) };
  try { fs.writeFileSync(outPath, JSON.stringify(report, null, 2), "utf8"); } catch (writeError) { /* ignore */ }
  if (!args.out) { process.stdout.write(JSON.stringify(report)); }
  process.exit(1);
});
