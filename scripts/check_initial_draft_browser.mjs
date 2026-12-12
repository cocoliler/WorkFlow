// Browser timing and screenshots through Edge/Chromium DevTools. Both URLs
// should serve this build with separate simulation databases and workflow modes.
import { spawn } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { setTimeout as delay } from 'node:timers/promises';

const [browser, casesFile, destination, after = 'http://127.0.0.1:18825', before = 'http://127.0.0.1:18826'] = process.argv.slice(2);
const output = resolve(destination);
const inputs = new Map((await readFile(casesFile, 'utf8')).trim().split('\n').map((line) => {
  const row = JSON.parse(line);
  return [row.scenario, row.input];
}));
await mkdir(output, { recursive: true });
const chrome = spawn(browser, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-debugging-port=18827',
  '--remote-allow-origins=*', `--user-data-dir=${join(tmpdir(), `initial-draft-browser-${process.pid}`)}`,
  'about:blank'], { windowsHide: true, stdio: 'ignore' });

async function waitFor(action, timeout = 20000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await action();
    if (value) return value;
    await delay(40);
  }
  throw new Error('Browser condition timed out');
}

let socket;
try {
  const target = await waitFor(async () => {
    try { return await (await fetch('http://127.0.0.1:18827/json/new?about:blank', { method: 'PUT' })).json(); }
    catch { return null; }
  });
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolveSocket, reject) => {
    socket.addEventListener('open', resolveSocket, { once: true });
    socket.addEventListener('error', reject, { once: true });
  });
  let sequence = 0;
  const inflight = new Map();
  socket.addEventListener('close', ({ code }) => {
    for (const callback of inflight.values()) callback.reject(new Error(`DevTools closed (${code})`));
    inflight.clear();
  });
  socket.addEventListener('message', ({ data }) => {
    const response = JSON.parse(data);
    const callback = inflight.get(response.id);
    if (!callback) return;
    inflight.delete(response.id);
    if (response.error) callback.reject(new Error(response.error.message));
    else callback.resolve(response.result);
  });
  function command(method, params = {}) {
    return new Promise((resolveCommand, reject) => {
      inflight.set(++sequence, { resolve: resolveCommand, reject });
      socket.send(JSON.stringify({ id: sequence, method, params }));
    });
  }
  async function evaluate(expression) {
    const reply = await command('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (reply.exceptionDetails) throw new Error(reply.exceptionDetails.exception?.description ?? 'Browser script failed');
    return reply.result?.value;
  }
  await command('Page.enable');
  await command('Emulation.setDeviceMetricsOverride', { width: 1560, height: 1020, deviceScaleFactor: 1, mobile: false });
  async function openPreview() {
    await evaluate("[...document.querySelectorAll('#working-draft-card button')].find(b => b.textContent === '查看完整结构').click()");
    await waitFor(() => evaluate("!!document.querySelector('#working-draft-preview')"));
  }
  const results = [];
  let campusUrl;
  for (const [scenario, input] of inputs) {
    for (const [workflow, url] of [['discussion_first', before], ['draft_first', after]]) {
      await command('Page.navigate', { url });
      await waitFor(() => evaluate(`location.origin === ${JSON.stringify(url)} && document.readyState === 'complete'`));
      const projectId = await evaluate(`fetch('/api/v1/projects', {
        method: 'POST', headers: {'Content-Type':'application/json', 'Idempotency-Key':crypto.randomUUID()},
        body: JSON.stringify({name:'初稿回归项目'})
      }).then(r => r.json()).then(p => p.id)`);
      await command('Page.navigate', { url: url + '/projects/' + projectId + '/discussion' });
      await waitFor(() => evaluate("!!document.querySelector('form.welcome textarea')"));
      const selector = workflow === 'draft_first' ? '#working-draft-card' : 'section[aria-label="规格成果"]';
      await evaluate(`(() => {
        const form = document.querySelector('form.welcome');
        const project = form.querySelector('input[required]');
        if (project) {
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(project, '初稿回归项目');
          project.dispatchEvent(new InputEvent('input', { bubbles: true }));
        }
        const field = form.querySelector('textarea');
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(field, ${JSON.stringify(input.idea)});
        field.dispatchEvent(new InputEvent('input', { bubbles: true }));
      })()`);
      await waitFor(() => evaluate("!document.querySelector('form.welcome button.primary')?.disabled"));
      await evaluate(`(() => {
        window.firstDraftVisibleMs = null;
        const started = performance.now();
        const check = () => {
          const candidate = document.querySelector(${JSON.stringify(selector)});
          if (candidate) {
            const rect = candidate.getBoundingClientRect();
            const frame = candidate.closest('.thread')?.getBoundingClientRect();
            const top = Math.max(rect.top, frame?.top ?? 0, 0);
            const bottom = Math.min(rect.bottom, frame?.bottom ?? innerHeight, innerHeight);
            if (rect.width > 0 && rect.right > 0 && rect.left < innerWidth && bottom > top) {
              window.firstDraftVisibleMs = performance.now() - started;
              return;
            }
          }
          requestAnimationFrame(check);
        };
        requestAnimationFrame(check);
        document.querySelector('form.welcome button.primary').click();
      })()`);
      if (scenario === 'ambiguous') {
        await waitFor(() => evaluate("!!document.querySelector('.clarification-card') || window.firstDraftVisibleMs"));
        await evaluate(`(async () => {
          if (window.firstDraftVisibleMs !== null) return;
          const id = localStorage.getItem('design-room.discussion.' + location.pathname.split('/')[2]);
          const path = '/api/v1/discussions/' + id;
          const state = await (await fetch(path)).json();
          if (state.waiting_for !== 'user_input') return;
          const result = await fetch(path + '/messages', { method: 'POST', headers: {
            'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID()
          }, body: JSON.stringify({ text: ${JSON.stringify(input.supplements[0])}, substantive: true,
            expected_state_version: state.state_version, input_version: state.input_version,
            reply_to_seq: state.clarification.message_seq }) });
          if (!result.ok) throw new Error('Clarification request failed: ' + result.status);
        })()`);
      }
      const visibleMs = await waitFor(() => evaluate('window.firstDraftVisibleMs')).catch(async (error) => {
        const detail = await evaluate(`JSON.stringify({
          status: document.querySelector('#next-step-title')?.textContent,
          error: document.querySelector('.workbench-error')?.textContent,
          cardRect: document.querySelector(${JSON.stringify(selector)})?.getBoundingClientRect()
        })`);
        throw new Error(`${scenario} ${workflow}: ${detail}`, { cause: error });
      });
      results.push({ scenario, workflow, first_visible_ms: Math.round(visibleMs) });
      await writeFile(join(output, 'browser-timings.json'), JSON.stringify(results, null, 2) + '\n');
      console.log(scenario, workflow, Math.round(visibleMs));

      if (scenario === 'campus' && workflow === 'draft_first') {
        campusUrl = await evaluate("location.href");
        await delay(400);
        await evaluate("document.getElementById('working-draft-card').scrollIntoView({ block: 'center' })");
        await waitFor(() => evaluate(`(() => {
          const card = document.getElementById('working-draft-card');
          const frame = card.closest('.thread').getBoundingClientRect();
          const rect = card.getBoundingClientRect();
          return rect.top >= frame.top && rect.bottom <= frame.bottom;
        })()`));
        const capture = async (filename) => {
          const { data } = await command('Page.captureScreenshot', { format: 'png' });
          await writeFile(join(output, filename), Buffer.from(data, 'base64'));
        };
        await capture('working-draft-card.png');
        await openPreview();
        await waitFor(() => evaluate("!!document.querySelector('#working-draft-preview .draft-view')"));
        await evaluate(`(() => {
          const card = document.getElementById('working-draft-preview');
          const views = card.querySelectorAll('.draft-view');
          for (const view of views) if (view.querySelector('summary').textContent.includes('业务流程')) view.open = true;
          card.scrollIntoView({ block: 'start' });
        })()`);
        await delay(180);
        await capture('working-draft-structure.png');
        for (const width of [320, 400, 520, 'full']) {
          await evaluate(`(() => {
            const panel = document.querySelector('#live-spec-panel');
            if ('${width}' === 'full') panel.querySelector('[aria-label=专注审阅]').click();
            else panel.closest('.live-workspace').style.setProperty('--spec-width', '${width}px');
          })()`);
          await delay(250);
          const actual = await evaluate(`(() => {
            const body = document.querySelector('.spec-working-content');
            const heading = body.querySelector('h3');
            const original = heading.textContent;
            heading.textContent = '网页计数器' + 'https://example.com/' + 'x'.repeat(200);
            body.scrollTop = 0;
            const fits = body.scrollWidth <= body.clientWidth + 1 && heading.getBoundingClientRect().top >= body.getBoundingClientRect().top;
            heading.textContent = original;
            if (!fits) throw Error('Working draft overflow or hidden title');
            return body.closest('aside').getBoundingClientRect().width;
          })()`);
          if (width === 'full' && actual <= 520) throw Error('Focus mode did not expand');
          if (width !== 'full' && Math.abs(actual - width) > 1) throw Error('Unexpected width ' + actual);
          console.log('working draft', width, actual);
          await capture('working-draft-' + width + '.png');
        }
      }
    }
  }
  if (campusUrl) {
        // Test recovery after collecting timing so the offline emulation cannot affect later samples.
        await command('Page.navigate', { url: campusUrl });
        await waitFor(() => evaluate("!!document.querySelector('#working-draft-card')"));
        await evaluate(`(async () => {
          const id = localStorage.getItem('design-room.discussion.' + location.pathname.split('/')[2]);
          const path = '/api/v1/discussions/' + id;
          const state = await (await fetch(path)).json();
          const result = await fetch(path + '/messages', { method: 'POST', headers: {
            'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID()
          }, body: JSON.stringify({ text: '补充：老师也可预订场馆。', substantive: true,
            expected_state_version: state.state_version, input_version: state.input_version }) });
          if (!result.ok) throw new Error('Revision request failed: ' + result.status);
        })()`);
        await openPreview();
        await waitFor(() => evaluate("document.querySelector('#working-draft-preview .draft-history > summary')?.offsetHeight > 0"));
        await evaluate("document.querySelector('.draft-history > summary').click()");
        await waitFor(() => evaluate("document.querySelector('.draft-history select')?.options.length > 1"));
        await evaluate(`(() => {
          const select = document.querySelector('.draft-history select');
          if (!select.options[1].textContent.includes('已失效')) throw new Error('Old input version is not labeled');
          select.selectedIndex = 1;
          select.dispatchEvent(new Event('change', { bubbles: true }));
        })()`);
        await waitFor(() => evaluate("!!document.querySelector('.draft-history .initial-outline-body')"));
        if (await evaluate("!!document.querySelector('.draft-history .action-row')")) throw Error('History must be read-only');
        await command('Network.enable');
        await command('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0 });
        await waitFor(() => evaluate("!!document.querySelector('.workbench-error') && !!document.querySelector('#working-draft-card')"));
        await command('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
        await waitFor(() => evaluate("!document.querySelector('.workbench-error') && !!document.querySelector('#working-draft-card')"));
        console.log('campus recovery: reload, archived revision, offline, reconnect');
  }
} finally {
  socket?.close();
  chrome.kill();
}
