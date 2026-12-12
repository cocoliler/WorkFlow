import { spawn } from 'node:child_process';
import { join, resolve } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';
// Run against a local Design Room server with a disposable simulation database.
const [phase, port, debuggerPort, destination = '.tmp/stage06-screenshots',
  browser = 'C:/Program Files/Google/Chrome/Application/chrome.exe'] = process.argv.slice(2);
if (!phase || !port || !debuggerPort) throw new Error('Usage: node scripts/check_spec_evolution_browser.mjs <before|after> <app port> <debug port> [screenshots] [browser]');
const base = 'http://127.0.0.1:' + port;
const output = resolve(destination);
await mkdir(output, { recursive: true });
const chrome = spawn(browser, ['--headless=new','--disable-gpu','--no-first-run','--disable-background-networking',
  ...(process.env.WORKBENCH_BROWSER_NO_SANDBOX === '1' ? ['--no-sandbox'] : []), '--remote-debugging-port=' + debuggerPort,
  '--remote-allow-origins=*', `--user-data-dir=${resolve('.tmp/stage06-browser-' + process.pid)}`, 'about:blank'],
  {windowsHide:true, stdio:'ignore'});
async function until(fn, label, limit = 20000) {
  for (const end = Date.now() + limit; Date.now() < end;) {
    const result = await fn();
    if (result) return result;
    await delay(100);
  }
  throw new Error(label);
}
const keepAlive = setInterval(() => {}, 1000);
let ws;
try {
  const target = await until(async () => {
    try { return await (await fetch('http://127.0.0.1:' + debuggerPort + '/json/new?about:blank',{method:'PUT'})).json(); }
    catch { return null; }
  }, 'CDP startup failed');
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((done, fail) => {
    ws.addEventListener('open',done,{once:true});
    ws.addEventListener('error',fail,{once:true});
  });
  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', event => {
    const body = JSON.parse(event.data);
    if (pending.has(body.id)) {
      const [done, fail] = pending.get(body.id);
      pending.delete(body.id);
      body.error ? fail(new Error(body.error.message)) : done(body.result);
    }
  });
  function call(method, params={}) {
    return new Promise((done,fail) => {
      const timer = setTimeout(() => fail(Error('CDP timed out: ' + method)), 7000);
      pending.set(++id,[(value)=>{clearTimeout(timer);done(value);},(error)=>{clearTimeout(timer);fail(error);}]);
      ws.send(JSON.stringify({id,method,params}));
    });
  }
  async function evaluate(expression) {
    const reply = await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
    if (reply.exceptionDetails) throw new Error(reply.exceptionDetails.exception?.description ?? reply.exceptionDetails.text);
    return reply.result.value;
  }
  await call('Page.enable');
  async function size(width, height = 960) {
    await call('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: false});
    await evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))");
  }
  async function capture(name, selector) {
    if (selector) {
      await evaluate(`document.querySelector(${JSON.stringify(selector)}).scrollIntoView({block:'center',behavior:'instant'})`);
    }
    const snap = await call('Page.captureScreenshot', {format:'png'});
    await writeFile(join(output, `${phase}-${name}.png`), Buffer.from(snap.data, 'base64'));
  }
  async function button(label, scope = 'body') {
    const ref = `[...document.querySelectorAll(${JSON.stringify(scope + ' button')})].find(el => el.textContent.trim()===${JSON.stringify(label)})`;
    await until(() => evaluate(`!!(${ref}) && !(${ref}).disabled`), 'Missing button: ' + label);
    await evaluate(`(${ref}).click()`);
  }
  await size(1440);
  await call('Page.navigate',{url:base});
  await until(() => evaluate("document.readyState === 'complete' && location.origin === '" + base + "'"), 'Workbench did not load');
  const {session, project_id} = await evaluate(`(async () => {
    const created = await fetch('/api/v1/projects',{
      method:'POST', headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},
      body: JSON.stringify({name:'规格修订回归项目'})
    });
    if (!created.ok && created.status !== 404 && created.status !== 405) throw Error(await created.text());
    const project_id = created.ok ? (await created.json()).id : crypto.randomUUID();
    const response = await fetch('/api/v1/projects/'+project_id+'/discussions',{
      method:'POST', headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},
      body: JSON.stringify({idea:'名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。'})
    });
    if (!response.ok) throw Error(await response.text());
    const data = await response.json();
    localStorage.setItem('design-room.discussion.' + project_id,data.id);
    return {session:data.id, project_id};
  })()`);
  await call('Page.navigate', {url:base + '/projects/' + project_id + '/discussion'});
  await until(() => evaluate("!!document.querySelector('.workbench-shell')"), 'Discussion did not load');
  const root = '/api/v1/discussions/' + session;
  const getState = `fetch(${JSON.stringify(root)}).then(r=>r.json())`;
  const initial = await until(() => evaluate(`${getState}.then(s=>s.initial_draft ? s : null)`), 'Working draft was not generated');
  if (initial.awaiting_draft_direction) {
    if (initial.pending_tasks.length || initial.active_draft) throw Error('Initial draft eagerly launched specialist work');
    await until(() => evaluate("!!document.querySelector('#working-draft-card')"), 'Minimal draft card missing');
    await capture('minimal-draft', '#working-draft-card');
    await button('查看完整结构', '#working-draft-card');
    await until(() => evaluate("!!document.querySelector('#working-draft-preview')"), 'Working draft structure did not open');
    await evaluate("document.querySelector('button[aria-label=收起共识规格]').click()");
    await button('修改初稿', '#working-draft-card');
    await until(() => evaluate("!!document.querySelector('textarea[aria-label=需求变更]')"), 'Modify initial draft did not open the change composer');
    await button('开始完善', '#working-draft-card');
  }
  const before = await until(() => evaluate(`${getState}.then(s=>s.initial_draft && s.status==='awaiting_confirmation' ? s : null)`), 'Initial generation and review did not settle');
  await until(() => evaluate("document.querySelector('.spec-gap-card')?.textContent.includes('v1')"), 'Gap card did not load');
  if (!await evaluate("!!document.querySelector('.workbench-shell [aria-label=交互模式]')")) throw Error('Composer unavailable');
  if (initial.awaiting_draft_direction) {
    await button('查看规格', '.workbench-artifact');
    await until(() => evaluate("!!document.querySelector('#live-spec-panel:not([hidden]) .spec-tabs')"), 'Candidate panel did not open');
    await evaluate("document.querySelector('button[aria-label=收起共识规格]').click()");
  }
  await capture('discussion-dark', '.workbench-artifact');
  await capture('suggestions-dark', '.spec-gap-card');
  await evaluate("document.querySelector('button[aria-label=交互模式]').click()");
  await until(() => evaluate(`!![...document.querySelectorAll('[role=menuitemradio]')].find(x=>x.textContent.includes('修改需求'))`), 'Change mode did not open');
  await evaluate(`[...document.querySelectorAll('[role=menuitemradio]')].find(x=>x.textContent.includes('修改需求')).click()`);
  await evaluate(`(() => {
    const field = document.querySelector('textarea[aria-label=需求变更]');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(field,'将产品名称改为总部预约台');
    field.dispatchEvent(new InputEvent('input',{bubbles:true}));
  })()`);
  await until(() => evaluate('!!document.querySelector("button[aria-label=分析需求变更]:not(:disabled)")'), 'Analysis unavailable');
  await evaluate('document.querySelector("button[aria-label=分析需求变更]").click()');
  await until(() => evaluate("!![...document.querySelectorAll('.change-impact button')].find(el=>el.textContent.trim()==='确认计划' && !el.disabled)"), 'Impact did not become ready');
  await capture('impact-dark', '.change-impact');
  await button('确认计划', '.change-impact');
  await button('生成补丁预览', '[aria-label="规格补丁"]');
  await until(() => evaluate("!![...document.querySelectorAll('[aria-label=规格补丁] button')].find(el=>el.textContent.trim()==='应用补丁' && !el.disabled)"), 'Patch did not become applicable');
  await capture('patch-dark', '[aria-label="规格补丁"]');
  const mid = await evaluate(getState);
  if (mid.active_draft.draft_id !== before.active_draft.draft_id) throw Error('Preview mutated candidate');
  await button('应用补丁', '[aria-label="规格补丁"]');
  const after = await until(() => evaluate(`${getState}.then(s=>s.active_draft?.content.product_name==='总部预约台' && s.status==='awaiting_confirmation' ? s : null)`), 'Patch was not independently reviewed');
  if (after.active_draft.parent_id !== before.active_draft.draft_id || JSON.stringify(after.active_draft.content.requirements)!==JSON.stringify(before.active_draft.content.requirements)) throw Error('Patch did not preserve lineage or untouched requirements');
  await evaluate("localStorage.setItem('design-room.workbench-theme','light')");
  await call('Page.reload');
  await until(() => evaluate("document.querySelector('.workbench-shell')?.dataset.workbenchTheme==='light' && !!document.querySelector('.spec-gap-card')"), 'Light theme not restored');
  await button('查看规格', '.workbench-artifact');
  await until(() => evaluate("!!document.querySelector('#live-spec-panel:not([hidden]) .spec-tabs')"), 'Specification panel did not open');
  await button('变更', '#live-spec-panel');
  const comparison = `v${before.active_draft.version} → v${after.active_draft.version}`;
  await until(() => evaluate(`document.querySelector('#live-spec-panel div.spec-changes')?.textContent.includes('${comparison}')`), 'Version comparison was not loaded');
  await capture('diff-light');
  await evaluate("document.querySelector('button[aria-label=选择规格版本]').click()");
  await until(() => evaluate("!![...document.querySelectorAll(':popover-open button')].find(el => el.textContent.trim()==='v1')"), 'Historical version missing');
  await evaluate("[...document.querySelectorAll(':popover-open button')].find(el => el.textContent.trim()==='v1').click()");
  await until(() => evaluate("document.querySelector('#live-spec-panel .spec-meta')?.textContent.includes('历史版本')"), 'Historical view was not labelled');
  await capture('history-light');
  if (phase === 'after') {
    await button('设计包', '.spec-tabs');
    await until(() => evaluate("!!document.querySelector('.design-module-index button')"), 'Module index missing');
    await evaluate("document.querySelector('.design-module-index button').click()");
    const moduleName = await until(() => evaluate("document.querySelector('.design-module-heading h3')?.textContent"), 'Module did not load');
    await evaluate("[...document.querySelectorAll('.spec-tabs button')].find(el=>el.textContent.startsWith('需求')).click()");
    await until(() => evaluate("!!document.querySelector('.spec-row-actions .composer-command')"), 'Requirement actions missing');
    await evaluate(`(() => {
      const trigger = document.querySelector('.spec-row-actions .composer-command');
      trigger.scrollIntoView({block:'center'});
      trigger.click();
    })()`);
    await until(() => evaluate("!!document.querySelector('.spec-row-actions :popover-open')"), 'Row menu missing');
    const contained = await evaluate(`(() => {
      const menu = document.querySelector('.spec-row-actions :popover-open');
      const pane = menu.closest('.spec-content');
      const box = pane.getBoundingClientRect(), rect = menu.getBoundingClientRect();
      pane.scrollTop = pane.scrollHeight;
      return rect.top >= box.top - 1 && rect.bottom <= box.bottom + 1 &&
        rect.left >= box.left - 1 && rect.right <= box.right + 1;
    })()`);
    if (!contained) throw Error('Row menu escaped the specification pane');
    await until(() => evaluate(`(() => {
      const menu = document.querySelector('.spec-row-actions :popover-open');
      if (!menu) return true;
      const trigger = menu.parentElement.querySelector('.composer-command');
      return trigger.getBoundingClientRect().bottom > menu.closest('.spec-content').getBoundingClientRect().top;
    })()`), 'Menu remained open after its trigger scrolled out');
    await button('设计包', '.spec-tabs');
    await until(async () => (await evaluate("document.querySelector('.design-module-heading h3')?.textContent")) === moduleName,
      'Returning from requirements lost the selected module');
  }
  if ((await evaluate(getState)).active_draft.draft_id !== after.active_draft.draft_id) throw Error('Version browsing changed the active candidate');
  await evaluate("document.querySelector('button[aria-label=收起共识规格]').click()");
  await capture('discussion-light', '.workbench-artifact');
  const widths = [];
  for (const width of [1920, 1440, 1280, 1024, 390]) {
    await size(width, width === 390 ? 844 : 960);
    const result = await evaluate(`(() => {
      const shell=document.querySelector('.workbench-shell');
      const gap=document.querySelector('.spec-gap-card');
      const focus=document.querySelector('button[aria-label=交互模式]');
      return { viewport: innerWidth, document: document.documentElement.scrollWidth, shell: shell.scrollWidth,
        gapFits: gap.scrollWidth <= gap.clientWidth + 2, composer: focus && focus.getBoundingClientRect().width > 0 };
    })()`);
    widths.push(result);
    if (result.document > width + 2 || result.shell > width + 2 || !result.gapFits || !result.composer) throw Error('Viewport overflow: ' + JSON.stringify(result));
  }
  await capture('mobile-light', '.spec-gap-card');
  await until(() => evaluate("!!document.querySelector('button[aria-label=交互模式]:not(:disabled)')"), 'Composer did not become interactive');
  const focused = await evaluate(`(() => {
    const trigger = document.querySelector('button[aria-label=交互模式]');
    trigger.focus({preventScroll: true});
    return trigger === document.activeElement;
  })()`);
  if (!focused) throw Error('Could not focus composer mode trigger');
  await call('Input.dispatchKeyEvent', {type:'rawKeyDown', key:' ', code:'Space', windowsVirtualKeyCode:32});
  await call('Input.dispatchKeyEvent', {type:'keyUp', key:' ', code:'Space', windowsVirtualKeyCode:32});
  await until(() => evaluate("!!document.querySelector(':popover-open [role=menuitemradio]')"), 'Keyboard could not open composer menu');
  await call('Input.dispatchKeyEvent', {type:'keyDown', key:'Escape', code:'Escape', windowsVirtualKeyCode:27});
  await call('Input.dispatchKeyEvent', {type:'keyUp', key:'Escape', code:'Escape', windowsVirtualKeyCode:27});
  await until(() => evaluate("!document.querySelector(':popover-open')"), 'Escape did not close composer menu');
  if (!await evaluate("document.activeElement?.getAttribute('aria-label') === '交互模式'")) throw Error('Focus was not restored to menu trigger');
  console.log(JSON.stringify({phase, widths, working: before.initial_draft.revision, from: before.active_draft.version, to: after.active_draft.version, review: after.active_draft.review_verdict}));
} finally {
  clearInterval(keepAlive);
  ws?.close();
  chrome.kill();
}
