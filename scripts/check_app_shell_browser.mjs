// Run against the S1 and baseline builds with separate simulation databases.
import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { setTimeout as delay } from 'node:timers/promises';

const [browser, destination, after = 'http://127.0.0.1:18825', before = 'http://127.0.0.1:18826'] = process.argv.slice(2);
const output = resolve(destination);
await mkdir(output, { recursive: true });
const chrome = spawn(browser, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-debugging-port=18837',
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
    try { return await (await fetch('http://127.0.0.1:18837/json/new?about:blank', { method: 'PUT' })).json(); }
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

  const check = (expression, label) => waitFor(() => evaluate(expression)).catch(async error => {
    const detail = await evaluate("({title:document.querySelector('h1')?.textContent,text:document.body.innerText.slice(-700)})");
    throw new Error(label + ': ' + JSON.stringify(detail), { cause: error });
  });
  const setSize = (width, height) => command('Emulation.setDeviceMetricsOverride',
    { width, height, deviceScaleFactor: 1, mobile: false });
  async function capture(file) {
    await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
    const { data } = await command('Page.captureScreenshot', { format: 'png' });
    await writeFile(join(output, file + '.png'), Buffer.from(data, 'base64'));
  }
  async function click(selector) {
    const query = "document.querySelector(" + JSON.stringify(selector) + ")";
    await check("!!(" + query + " && !" + query + ".disabled)", selector);
    await evaluate(query + ".click()");
  }
  async function textButton(label, scope) {
    const ref = "[...document.querySelectorAll(" + JSON.stringify(scope + " button") +
      ")].find(e=>e.textContent.trim()===" + JSON.stringify(label) + ")";
    await check("!!(" + ref + " && !" + ref + ".disabled)", label);
    await evaluate("(" + ref + ").click()");
  }
  async function type(selector, value) {
    await evaluate("(() => { const field = document.querySelector(" + JSON.stringify(selector) +
      "); const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field),'value').set;" +
      "setter.call(field," + JSON.stringify(value) + "); field.dispatchEvent(new Event('input',{bubbles:true})); })()");
  }
  const getState = "(async()=>{const id=localStorage.getItem('design-room.discussion');return id ? (await fetch('/api/v1/discussions/'+id)).json() : {};})()";
  async function create(idea) {
    await check("!!document.querySelector('form.welcome textarea')", 'New discussion form');
    if (await evaluate("!!document.querySelector('form.welcome input[required]')")) {
      await type('form.welcome input[required]', '工作台回归项目');
    }
    await type('form.welcome textarea', idea);
    await click('form.welcome button.primary');
    return check(getState + ".then(state=>state.initial_draft ? state : null)", 'Initial draft');
  }
  async function theme(label) {
    await click('button[aria-label="设置"]');
    await textButton(label, ':popover-open');
  }
  const idea = '名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。';
  await command('Page.enable');
  await setSize(1440, 900);
  await command('Page.navigate', { url: before });
  await create(idea);
  await check("!!document.querySelector('#working-draft-card')", 'Baseline working draft');
  await click('button[aria-label="工作草稿"]');
  await check("!document.querySelector('#live-spec-panel').hidden", 'Baseline inspector');
  await capture('01-before-dark');
  await theme('浅色主题');
  await capture('02-before-light');

  await command('Page.navigate', { url: after });
  await check("!!document.querySelector('.flowstudio-shell')", 'S1 shell');
  const missingProject = '11111111-1111-4111-8111-111111111111';
  const missingDiscussion = '22222222-2222-4222-8222-222222222222';
  await evaluate(`localStorage.setItem('design-room.project', '${missingProject}');
    localStorage.setItem('design-room.discussion', '${missingDiscussion}');`);
  const { identifier: delayProject } = await command('Page.addScriptToEvaluateOnNewDocument', { source: `
    const fetchOriginal = window.fetch.bind(window);
    const projectPath = '/api/v1/projects/${missingProject}';
    window.staleRequests = [];
    window.releaseProject = null;
    const waitForProject = new Promise(resolve => { window.releaseProject = resolve; });
    window.fetch = async (path, init) => {
      window.staleRequests.push({ path: String(path), method: init?.method });
      if (path === projectPath) await waitForProject;
      return fetchOriginal(path, init);
    };
  ` });
  await command('Page.reload');
  await check("!!document.querySelector('form.welcome .project-settings') && !localStorage.getItem('design-room.discussion')",
    'Stale discussion returns to the create form while the project is still loading');
  await type('form.welcome textarea', idea);
  await click('form.welcome button.primary');
  await check(`staleRequests.filter(request=>request.path==='/api/v1/projects/${missingProject}').length >= 2`,
    'Create verifies the saved project before posting');
  await evaluate('window.releaseProject()');
  await check("!!document.querySelector('form.welcome input[required]') && !localStorage.getItem('design-room.project')",
    'Stale project is discarded and the project name field returns');
  if (!await evaluate(`document.querySelector('form.welcome textarea').value===${JSON.stringify(idea)} &&
      !document.querySelector('.workbench-error') &&
      staleRequests.every(request => request.method !== 'POST' &&
        !request.path.startsWith('/api/v1/discussions/${missingDiscussion}/'))`)) {
    throw Error('Stale references lost the draft, leaked a write or showed a duplicate error');
  }
  await command('Page.removeScriptToEvaluateOnNewDocument', { identifier: delayProject });
  const initial = await create(idea);
  await check("!!document.querySelector('#working-draft-card')", 'S1 working draft');
  await click('button[aria-label="工作草稿"]');
  await check("!document.querySelector('#live-spec-panel').hidden", 'Discussion inspector');
  await capture('03-after-dark');
  await theme('浅色主题');
  await capture('04-after-light');
  await theme('深色主题');

  await evaluate("window.discussionWrites=[]; const originalFetch=window.fetch.bind(window);" +
    "window.fetch=(input,init)=>{if(init?.method==='POST') discussionWrites.push(String(input)); return originalFetch(input,init);};");
  await textButton('开始完善', '#working-draft-card');
  await textButton('规划', '.workspace-header');
  await check("document.querySelector('.live-workspace').dataset.workspace==='planning'", 'Planning stage');
  await click('.stage-main button[aria-label="展开检查器"]');
  await check("!!document.querySelector('.workspace-inspector')", 'Planning inspector');
  await check("document.querySelector('.stage-workspace').getBoundingClientRect().height > 700 && document.querySelector('.workspace-inspector').getBoundingClientRect().height > 700".replace(/\s+/g,' '), 'Stage grid occupies the workspace');
  await capture('05-planning-inspector');
  await click('.workspace-inspector button[aria-label="关闭检查器"]');
  await check("!document.querySelector('.workspace-inspector')", 'Planning inspector closes');
  await textButton('执行', '.workspace-header');
  await click('.stage-main button[aria-label="展开检查器"]');
  await check("document.querySelector('.workspace-inspector h2')?.textContent==='执行详情'", 'Execution inspector');
  await textButton('交付', '.workspace-header');
  await click('.stage-main button[aria-label="展开检查器"]');
  await check("document.querySelector('.workspace-inspector h2')?.textContent==='交付详情'", 'Delivery inspector');
  await check(getState + ".then(s=>s.status==='awaiting_confirmation')", 'Discussion continues in background');
  await textButton('讨论', '.workspace-header');
  if ((await evaluate('discussionWrites.length')) !== 1) throw Error('Stage changes issued extra discussion writes');
  await check("!!document.querySelector('.workbench-artifact')", 'Reviewed candidate');
  await textButton('查看规格', '.workbench-artifact');
  await check("!!document.querySelector('#live-spec-panel .spec-tabs')", 'Candidate inspector');

  await check("!!document.querySelector('.composer-text')", 'Composer');
  await type('.composer-text', '暂未发送的备注');
  await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
  await evaluate("window.keptThread=document.querySelector('#discussion-thread');" +
    "window.keptSpec=document.querySelector('#live-spec-panel');" +
    "keptThread.scrollTop=100; window.keptOffset=keptThread.scrollTop;");
  await check("window.keptOffset>0", 'Scrollable thread');
  for (const label of ['规划', '执行', '交付', '讨论']) await textButton(label, '.workspace-header');
  if (!await evaluate("document.querySelector('.composer-text').value==='暂未发送的备注' &&" +
      "document.querySelector('#discussion-thread')===keptThread && keptThread.scrollTop===keptOffset &&" +
      "document.querySelector('#live-spec-panel')===keptSpec && !keptSpec.hidden")) {
    const actual = await evaluate(`({value: document.querySelector('.composer-text').value,
      sameThread: document.querySelector('#discussion-thread') === keptThread,
      offset: keptThread.scrollTop, expectedOffset: keptOffset, inspectorHidden: keptSpec.hidden,
      maxOffset: keptThread.scrollHeight - keptThread.clientHeight})`);
    throw Error('Draft, scroll or inspector state reset across stages: ' + JSON.stringify(actual));
  }
  if ((await evaluate("localStorage.getItem('design-room.discussion')")) !== initial.id) throw Error('Session changed');
  await theme('浅色主题');
  await check("document.querySelector('.flowstudio-shell').dataset.workbenchTheme==='light'", 'Light theme');
  await capture('07-reviewed-light');
  await click('button[aria-label="折叠左侧栏"]');
  await check("document.querySelector('.sidebar-slot').dataset.collapsed==='true'", 'Collapse project sidebar');
  await click('button[aria-label="展开左侧栏"]');
  await click('button[aria-label="搜索会话"]');
  await check("document.activeElement?.matches('input[type=search]')", 'Search focus');
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await check("document.activeElement?.getAttribute('aria-label')==='搜索会话'", 'Search Escape restores focus');

  await setSize(390, 844);
  await textButton('规划', '.workspace-header');
  await click('.sidebar-mobile-trigger');
  await check("document.querySelector('.sidebar-slot').dataset.drawerOpen==='true'", 'Mobile project drawer');
  await capture('06-mobile-drawer');
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await check("document.querySelector('.sidebar-slot').dataset.drawerOpen==='false'", 'Mobile keyboard closes drawer');
  await setSize(1440, 900);
  await textButton('讨论', '.workspace-header');
  await check("[...document.querySelectorAll('#live-spec-panel button')].some(b=>/^(?:直接)?签收 v/.test(b.textContent.trim())&&!b.disabled)", 'Sign-off command');
  await evaluate("[...document.querySelectorAll('#live-spec-panel button')].find(b=>/^(?:直接)?签收 v/.test(b.textContent.trim())).click()");
  await check(getState + ".then(s=>s.status==='completed')", 'Sign-off persists');
  await textButton('进入规划', '.workbench-artifact');
  await check("document.querySelector('.live-workspace').dataset.workspace==='planning'", 'Signed artifact opens planning');
  await check("document.querySelector('.planning-workspace select')?.selectedOptions[0]?.textContent.includes('会议室预约')", 'Signed specification selected in the same project');
  await textButton('讨论', '.workspace-header');
  await click('button[aria-label="新建协作"]');
  const second = await create('名称：总部访客登记。用户：前台。目标：登记当天到访。约束：仅保存必要字段。');
  if (second.id === initial.id || second.project_id !== initial.project_id) throw Error('New discussion did not stay in the project');
  await check("document.querySelector('.project-history-group')?.querySelectorAll('.history-open').length===2", 'Two discussions in one project');
  await textButton('规划', '.workspace-header');
  const oldDiscussion = '[data-project-id="' + initial.project_id + '"] .history-open[aria-label="会议室预约"]';
  await click(oldDiscussion);
  await check("localStorage.getItem('design-room.discussion')===" + JSON.stringify(initial.id) +
    " && document.querySelector('.live-workspace').dataset.workspace==='discussion'", 'History restores project discussion');
  const { identifier: temporaryFailure } = await command('Page.addScriptToEvaluateOnNewDocument', { source: `
    const fetchOriginal = window.fetch.bind(window);
    let failOnce = true;
    window.fetch = (path, init) => {
      if (failOnce && path === '/api/v1/discussions/${initial.id}') {
        failOnce = false;
        return Promise.resolve(new Response(JSON.stringify({ error: { message: '测试中的暂时故障' } }),
          { status: 503, headers: { 'Content-Type': 'application/json' } }));
      }
      return fetchOriginal(path, init);
    };
  ` });
  await command('Page.reload');
  await check(`document.querySelector('.workbench-error')?.textContent.includes('测试中的暂时故障') &&
    localStorage.getItem('design-room.discussion')===${JSON.stringify(initial.id)}`, 'Transient failure preserves the cached discussion');
  await textButton('重新读取', '.workbench-error');
  await check("!!document.querySelector('.workbench-artifact') && !document.querySelector('.workbench-error')",
    'Retry restores the same discussion');
  await command('Page.removeScriptToEvaluateOnNewDocument', { identifier: temporaryFailure });

  await evaluate(`localStorage.setItem('design-room.discussion', '${missingDiscussion}');`);
  await command('Page.reload');
  await check(`document.querySelector('form.welcome .project-settings')?.textContent.includes('工作台回归项目') &&
    localStorage.getItem('design-room.project')===${JSON.stringify(initial.project_id)} &&
    !localStorage.getItem('design-room.discussion') && !document.querySelector('.workbench-error')`,
    'Missing discussion keeps a valid project selected');
  console.log('PASS: stale selection recovery, transient retry, simulated draft, discussion, review/sign-off, workspace state, theme and mobile drawer');

} finally {
  socket?.close();
  chrome.kill();
}
