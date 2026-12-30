// Deterministic local Chromium gate used by the host, never by task code.
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, dirname, extname, join, normalize, resolve, sep } from 'node:path';

const [browserPath, profilePath, entryPath = 'index.html'] = process.argv.slice(2);
if (!browserPath || !profilePath) {
  process.stderr.write('browser executable and profile path are required\n');
  process.exit(2);
}

const workspace = resolve(process.cwd());
const entryAbsolute = resolve(workspace, ...entryPath.replaceAll('\\', '/').split('/'));
if (!entryAbsolute.startsWith(workspace + sep)) {
  process.stderr.write('browser entry path escapes workspace\n');
  process.exit(2);
}
const root = dirname(entryAbsolute);
const entryName = basename(entryAbsolute);
let profile = {};
try {
  profile = JSON.parse(await readFile(profilePath, 'utf8'));
} catch {
  profile = {};
}

const mime = {
  '.html': 'text/html; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.ico': 'image/x-icon',
  '.wasm': 'application/wasm',
};

const server = createServer(async (request, response) => {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    response.writeHead(405).end();
    return;
  }
  let raw;
  try {
    raw = decodeURIComponent((request.url || '/').split('?')[0]);
  } catch {
    response.writeHead(400).end();
    return;
  }
  const relative = raw === '/' ? `/${entryName}` : raw;
  if (relative.split('/').some(part => part === '..' || part.startsWith('.'))) {
    response.writeHead(403).end();
    return;
  }
  const target = resolve(root, `.${normalize(relative)}`);
  if (target !== root && !target.startsWith(root + sep)) {
    response.writeHead(403).end();
    return;
  }
  try {
    const info = await stat(target);
    if (!info.isFile()) throw new Error('not a file');
    const data = await readFile(target);
    response.writeHead(200, {
      'Content-Type': mime[extname(target).toLowerCase()] || 'application/octet-stream',
      'Content-Length': data.length,
      'Cache-Control': 'no-store',
    });
    response.end(request.method === 'HEAD' ? undefined : data);
  } catch {
    if (relative === '/favicon.ico') {
      response.writeHead(204).end();
      return;
    }
    response.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    response.end('Not found');
  }
});

function listen() {
  return new Promise((accept, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => accept(server.address().port));
  });
}

function waitFor(check, timeoutMs, message, intervalMs = 50) {
  const started = Date.now();
  return new Promise((accept, reject) => {
    const poll = async () => {
      try {
        const value = await check();
        if (value) {
          accept(value);
          return;
        }
      } catch {
        // The condition owns its retry semantics; only the deadline is fixed here.
      }
      if (Date.now() - started >= timeoutMs) {
        reject(new Error(message));
      } else {
        setTimeout(poll, intervalMs);
      }
    };
    void poll();
  });
}

async function terminate(child) {
  if (!child || child.exitCode !== null) return;
  const exited = new Promise(accept => child.once('exit', accept));
  try { child.kill(); } catch {}
  await Promise.race([
    exited,
    new Promise(accept => setTimeout(accept, 2000)),
  ]);
}

async function removeProfile(path) {
  for (let attempt = 0; attempt < 8; attempt += 1) {
    try {
      await rm(path, { recursive: true, force: true });
      return;
    } catch {
      await new Promise(accept => setTimeout(accept, 100));
    }
  }
}

class CDP {
  constructor(url) {
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Set();
    this.socket = new WebSocket(url);
  }

  async open() {
    await new Promise((accept, reject) => {
      this.socket.addEventListener('open', accept, { once: true });
      this.socket.addEventListener('error', () => reject(new Error('cdp connect failed')), { once: true });
    });
    this.socket.addEventListener('message', event => {
      const message = JSON.parse(event.data);
      if (message.id) {
        const pending = this.pending.get(message.id);
        if (!pending) return;
        this.pending.delete(message.id);
        if (message.error) pending.reject(new Error(message.error.message || 'cdp command failed'));
        else pending.accept(message.result);
      } else {
        for (const listener of this.listeners) listener(message);
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((accept, reject) => {
      this.pending.set(id, { accept, reject });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  on(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  event(method, timeoutMs = 10000) {
    return new Promise((accept, reject) => {
      const timer = setTimeout(() => {
        remove();
        reject(new Error(`timed out waiting for ${method}`));
      }, timeoutMs);
      const remove = this.on(message => {
        if (message.method !== method) return;
        clearTimeout(timer);
        remove();
        accept(message.params);
      });
    });
  }

  close() {
    this.socket.close();
  }
}

async function evaluate(cdp, expression) {
  const result = await cdp.send('Runtime.evaluate', {
    expression,
    awaitPromise: true,
    returnByValue: true,
    userGesture: true,
  });
  if (result.exceptionDetails) {
    throw new Error(`page expression failed: ${expression.slice(0, 120)}`);
  }
  return result.result?.value;
}

function equal(actual, expected) {
  const canonical = value => {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
    }
    return value;
  };
  return JSON.stringify(canonical(actual)) === JSON.stringify(canonical(expected));
}

let browser;
let cdp;
let profileDirectory;
let port;
const consoleErrors = [];
const externalRequests = [];
let browserVersion = null;
let currentStep = null;
let lastActual;
let failureDetail = {};
try {
  const httpPort = await listen();
  profileDirectory = await mkdtemp(join(tmpdir(), 'flowstudio-browser-'));
  const args = [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-component-update', '--disable-sync',
    '--disable-extensions', '--metrics-recording-only', '--mute-audio',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost',
    '--remote-debugging-port=0', `--user-data-dir=${profileDirectory}`, 'about:blank',
  ];
  browser = spawn(browserPath, args, { stdio: 'ignore', windowsHide: true });
  const activePort = join(profileDirectory, 'DevToolsActivePort');
  const endpoint = await waitFor(async () => {
    const text = await readFile(activePort, 'utf8');
    const [debugPort, path] = text.trim().split(/\r?\n/);
    return debugPort && path ? { port: Number(debugPort), path } : null;
  // Cold Windows and malware-scanned machines can take well over ten seconds
  // to initialize a brand-new Chromium profile.  The outer host timeout still
  // bounds the complete gate, so allow the local debug endpoint a realistic
  // startup window instead of turning a slow host into a product failure.
  }, 30000, 'browser did not expose a debugging endpoint');
  const targets = await (await fetch(`http://127.0.0.1:${endpoint.port}/json/list`)).json();
  const target = targets.find(item => item.type === 'page' && item.webSocketDebuggerUrl);
  if (!target) throw new Error('browser did not create a page target');
  cdp = new CDP(target.webSocketDebuggerUrl);
  await cdp.open();
  await Promise.all([
    cdp.send('Page.enable'), cdp.send('Runtime.enable'),
    cdp.send('Network.enable'), cdp.send('Log.enable'),
  ]);
  for (const source of profile.init_scripts || []) {
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source });
  }

  cdp.on(message => {
    if (message.method === 'Runtime.exceptionThrown') {
      consoleErrors.push(message.params?.exceptionDetails?.text || 'uncaught exception');
    } else if (message.method === 'Log.entryAdded'
        && message.params?.entry?.level === 'error'
        && message.params?.entry?.source !== 'deprecation') {
      consoleErrors.push(message.params?.entry?.text || 'console error');
    } else if (message.method === 'Runtime.consoleAPICalled'
        && message.params?.type === 'error') {
      consoleErrors.push('console.error');
    } else if (message.method === 'Network.requestWillBeSent') {
      const raw = message.params?.request?.url || '';
      try {
        const url = new URL(raw);
        if (!['127.0.0.1', 'localhost'].includes(url.hostname)
            && !['data:', 'blob:', 'about:'].includes(url.protocol)) {
          externalRequests.push(raw);
        }
      } catch {
        // Ignore URLs that are not externally actionable.
      }
    }
  });

  const viewport = profile.viewport || { width: 1280, height: 720 };
  await cdp.send('Emulation.setDeviceMetricsOverride', {
    width: viewport.width, height: viewport.height, deviceScaleFactor: 1, mobile: false,
  });
  const initialLoad = cdp.event('Page.loadEventFired', Number(profile.timeout_ms || 15000));
  const navigation = await cdp.send('Page.navigate', { url: `http://127.0.0.1:${httpPort}/` });
  if (navigation.errorText) throw new Error(`page navigation failed: ${navigation.errorText}`);
  await initialLoad;
  if (await evaluate(cdp, 'Boolean(document.body)') !== true) {
    throw new Error('page has no body');
  }
  browserVersion = await evaluate(cdp, 'navigator.userAgent');

  for (const [index, step] of (profile.steps || []).entries()) {
    const action = step.action;
    let actual;
    currentStep = {
      index: index + 1,
      action,
      ...(step.selector ? { selector: step.selector } : {}),
      ...('expect' in step ? { expected: step.expect } : {}),
    };
    lastActual = undefined;
    if (action === 'evaluate' || action === 'expect') {
      actual = await evaluate(cdp, step.expression);
      lastActual = actual;
      if ('expect' in step && !equal(actual, step.expect)) {
        throw new Error(`step ${index + 1} expected ${JSON.stringify(step.expect)} but got ${JSON.stringify(actual)}`);
      }
    } else if (action === 'waitFor') {
      await waitFor(
        async () => Boolean(await evaluate(cdp, step.expression)),
        Number(step.timeout_ms || 5000), `step ${index + 1} waitFor timed out`,
      );
    } else if (action === 'click') {
      actual = await evaluate(cdp, `(() => {
        const target = document.querySelector(${JSON.stringify(step.selector)});
        if (!target) return null;
        target.scrollIntoView({block: 'center', inline: 'center'});
        const rect = target.getBoundingClientRect();
        return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
      })()`);
      if (!actual) throw new Error(`step ${index + 1} click target missing`);
      await cdp.send('Input.dispatchMouseEvent', {
        type: 'mousePressed', x: actual.x, y: actual.y,
        button: 'left', buttons: 1, clickCount: 1,
      });
      await cdp.send('Input.dispatchMouseEvent', {
        type: 'mouseReleased', x: actual.x, y: actual.y,
        button: 'left', buttons: 0, clickCount: 1,
      });
    } else if (action === 'key') {
      actual = await evaluate(cdp, `(() => {
        const event = new KeyboardEvent('keydown', {key:${JSON.stringify(step.key)}, code:${JSON.stringify(step.code || '')}, bubbles:true});
        (document.body || document.documentElement).dispatchEvent(event);
        window.dispatchEvent(new KeyboardEvent('keyup', {key:${JSON.stringify(step.key)}, code:${JSON.stringify(step.code || '')}, bubbles:true}));
        return true;
      })()`);
    } else if (action === 'input') {
      actual = await evaluate(cdp, `(() => {
        const target = document.querySelector(${JSON.stringify(step.selector)});
        if (!target) return false;
        target.value = ${JSON.stringify(step.value)};
        target.dispatchEvent(new Event('input', {bubbles:true}));
        target.dispatchEvent(new Event('change', {bubbles:true}));
        return true;
      })()`);
      if (actual !== true) throw new Error(`step ${index + 1} input target missing`);
    } else if (action === 'pointer') {
      await cdp.send('Input.dispatchMouseEvent', {
        type: 'mousePressed', x: step.x1, y: step.y1,
        button: 'left', buttons: 1, clickCount: 1,
      });
      await cdp.send('Input.dispatchMouseEvent', {
        type: 'mouseMoved', x: step.x2, y: step.y2,
        button: 'left', buttons: 1,
      });
      await cdp.send('Input.dispatchMouseEvent', {
        type: 'mouseReleased', x: step.x2, y: step.y2,
        button: 'left', buttons: 0, clickCount: 1,
      });
    } else if (action === 'swipe') {
      actual = await evaluate(cdp, `(() => {
        const target = document.querySelector(${JSON.stringify(step.selector)});
        if (!target) return false;
        const rect = target.getBoundingClientRect();
        const startX = rect.left + rect.width / 2;
        const startY = rect.top + rect.height / 2;
        const init = {pointerId: 7, pointerType: 'touch', bubbles: true};
        target.dispatchEvent(new PointerEvent('pointerdown', {...init, clientX: startX, clientY: startY}));
        target.dispatchEvent(new PointerEvent('pointerup', {
          ...init, clientX: startX + ${Number(step.dx)}, clientY: startY + ${Number(step.dy)},
        }));
        return true;
      })()`);
      if (actual !== true) throw new Error(`step ${index + 1} swipe target missing`);
    } else if (action === 'viewport') {
      await cdp.send('Emulation.setDeviceMetricsOverride', {
        width: Number(step.width), height: Number(step.height), deviceScaleFactor: 1, mobile: false,
      });
    } else if (action === 'reload') {
      const reloaded = cdp.event('Page.loadEventFired', Number(step.timeout_ms || 10000));
      await cdp.send('Page.reload');
      await reloaded;
    } else {
      throw new Error(`step ${index + 1} uses unsupported action`);
    }
  }
  await evaluate(cdp, 'new Promise(resolve => requestAnimationFrame(() => resolve(true)))');

  if (profile.responsive !== false) {
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 320, height: 640, deviceScaleFactor: 1, mobile: false,
    });
    const overflow = await evaluate(cdp,
      '({width: window.innerWidth, scroll: document.documentElement.scrollWidth})');
    if (!overflow || overflow.scroll > overflow.width + 1) {
      throw new Error(`320px viewport overflows horizontally (${overflow?.scroll} > ${overflow?.width})`);
    }
  }
  const baseline = profile.baseline_checks || {};
  if (baseline.duplicate_ids) {
    const duplicates = await evaluate(cdp, `(() => {
      const counts = new Map();
      for (const element of document.querySelectorAll('[id]')) {
        const id = element.id;
        counts.set(id, (counts.get(id) || 0) + 1);
      }
      return [...counts.entries()]
        .filter(([, count]) => count > 1)
        .map(([id, count]) => ({id, count}));
    })()`);
    if (!Array.isArray(duplicates) || duplicates.length) {
      failureDetail = {duplicate_ids: (duplicates || []).slice(0, 32)};
      throw new Error(
        `duplicate DOM ids: ${(duplicates || []).map(row => row.id).slice(0, 8).join(', ')}`,
      );
    }
  }
  if (baseline.hidden_elements) {
    const visibleHidden = await evaluate(cdp, `(() => {
      return [...document.querySelectorAll('[hidden]')].filter(element => {
        const style = getComputedStyle(element);
        const rect = element.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden'
          && rect.width > 0 && rect.height > 0;
      }).map(element => element.id || element.tagName.toLowerCase());
    })()`);
    if (!Array.isArray(visibleHidden) || visibleHidden.length) {
      throw new Error(`hidden elements remain visible: ${(visibleHidden || []).slice(0, 3).join(', ')}`);
    }
  }
  if (baseline.accessible_names) {
    const unnamed = await evaluate(cdp, `(() => {
      const candidates = [...document.querySelectorAll(
        'button, a[href], input:not([type="hidden"]), select, textarea'
      )];
      return candidates.filter(element => {
        if (element.getAttribute('aria-hidden') === 'true') return false;
        const rect = element.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return false;
        const labelledby = element.getAttribute('aria-labelledby');
        const referenced = labelledby
          ? labelledby.split(/\\s+/).map(id => document.getElementById(id)?.textContent || '').join(' ')
          : '';
        const name = element.getAttribute('aria-label') || referenced
          || element.getAttribute('title') || element.textContent
          || element.getAttribute('alt') || element.getAttribute('placeholder') || '';
        return !name.trim();
      }).map(element => element.id || element.tagName.toLowerCase());
    })()`);
    if (!Array.isArray(unnamed) || unnamed.length) {
      throw new Error(`controls without accessible names: ${(unnamed || []).slice(0, 3).join(', ')}`);
    }
  }
  if (baseline.focus_visible || baseline.reduced_motion) {
    const baselineStyles = await evaluate(cdp, `(() => {
      const parts = [...document.querySelectorAll('style')]
        .map(node => node.textContent || '');
      for (const sheet of document.styleSheets) {
        try {
          parts.push(...[...sheet.cssRules].map(rule => rule.cssText || ''));
        } catch {}
      }
      return { css: parts.join('\\n') };
    })()`);
    if (baseline.focus_visible && !/:focus-visible/.test(baselineStyles?.css || '')) {
      throw new Error('focus-visible baseline rule is missing');
    }
    if (baseline.reduced_motion
        && (!/prefers-reduced-motion/.test(baselineStyles?.css || '')
            || !/@media/.test(baselineStyles?.css || ''))) {
      throw new Error('prefers-reduced-motion baseline rule is missing');
    }
  }
  if (profile.console_errors !== false && consoleErrors.length) {
    throw new Error(`console errors: ${consoleErrors.slice(0, 3).join('; ')}`);
  }
  if (profile.external_requests !== false && externalRequests.length) {
    throw new Error(`external requests: ${externalRequests.slice(0, 3).join('; ')}`);
  }
  process.stdout.write(JSON.stringify({
    status: 'PASS', steps: (profile.steps || []).length + 1,
    browser_version: browserVersion,
    console_errors: consoleErrors.length, external_requests: externalRequests.length,
    baseline_checks: Object.keys(profile.baseline_checks || {}).sort(),
  }));
} catch (error) {
  const message = (error instanceof Error ? error.message : 'browser gate failed').slice(0, 1000);
  let actual = lastActual;
  try {
    const encoded = JSON.stringify(actual);
    if (encoded && encoded.length > 1000) actual = encoded.slice(0, 1000) + '…';
  } catch {
    actual = String(actual).slice(0, 1000);
  }
  const code = /^duplicate DOM ids/.test(message) ? 'duplicate-id'
    : /^console errors/.test(message) ? 'console-error'
    : /^external requests/.test(message) ? 'external-request'
    : /viewport overflows/.test(message) ? 'responsive-overflow'
    : /waitFor timed out|timed out waiting/.test(message) ? 'wait-timeout'
    : currentStep && 'expected' in currentStep ? 'assertion'
    : 'browser-check';
  process.stdout.write(JSON.stringify({
    status: 'FAIL',
    browser_version: browserVersion,
    failure: {
      code,
      message,
      ...(currentStep || {}),
      ...(lastActual !== undefined ? {actual} : {}),
      ...failureDetail,
    },
    console_errors: consoleErrors.slice(0, 8),
    external_requests: externalRequests.slice(0, 8),
  }));
  process.stderr.write(message);
  process.exitCode = 1;
} finally {
  try { cdp?.close(); } catch {}
  await terminate(browser);
  await new Promise(accept => server.close(accept));
  if (profileDirectory) await removeProfile(profileDirectory);
}
