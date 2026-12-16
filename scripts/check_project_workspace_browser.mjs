// Run against a WorkFlow test instance seeded with the SE-lib sample.
import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { setTimeout as delay } from 'node:timers/promises';

const [browser, destination, after = 'http://127.0.0.1:18825', before = 'http://127.0.0.1:18826'] = process.argv.slice(2);
const output = resolve(destination);
await mkdir(output, { recursive: true });
const chrome = spawn(browser, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-debugging-port=18947',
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
    try { return await (await fetch('http://127.0.0.1:18947/json/new?about:blank', { method: 'PUT' })).json(); }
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

  await command('Page.enable');
  socket.addEventListener('message', ({data}) => {
    if (JSON.parse(data).method === 'Page.javascriptDialogOpening') void command('Page.handleJavaScriptDialog', { accept: true });
  });
  await setSize(1440, 900);
  await command('Page.navigate', { url: after });
  await check("!!document.querySelector('.workflow-home') && location.pathname==='/'", 'global project home');
  await check("document.querySelectorAll('.global-navigation a').length===7 && !document.querySelector('.workspace-header nav')",
    'navigation is consolidated into the fixed rail');
  await click('.global-navigation button[aria-label="展开功能栏"]');
  await check("document.querySelector('.global-navigation').getBoundingClientRect().width>130", 'expand navigation labels');
  await click('.global-navigation button[aria-label="收起功能栏"]');
  await check("document.querySelector('.global-navigation').getBoundingClientRect().width===60", 'compact rail is 60px');
  await evaluate("document.querySelector('.global-navigation a[aria-label=项目首页]').focus()");
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowDown', code: 'ArrowDown' });
  await check("document.activeElement?.getAttribute('aria-label')==='需求讨论'", 'rail keyboard navigation');
  await click('.global-navigation a[aria-label="需求讨论"]');
  await check("document.querySelector('.workflow-home [role=status]')?.textContent.includes('选择或创建项目')", 'project required for business workspace');
  await capture('05-workflow-home-dark');
  await textButton('新建项目', '.workflow-home header');
  await type('.home-form input', '端到端回归项目');
  await type('.home-form textarea', '名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。');
  await textButton('创建项目', '.home-form');
  await check("!!document.querySelector('.discussion-workspace-root:not([hidden]) #working-draft-card')", 'creates a project and working draft');
  const id = await evaluate("location.pathname.split('/')[2]");
  const idea = '名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。';
  await click('button[aria-label="工作草稿"]');
  await check("!document.querySelector('#live-spec-panel').hidden", 'spec panel opens');
  await capture('06-workflow-discussion-dark');
  for (const [width,height] of [[1280,800],[1920,1080]]) {
    await setSize(width,height);
    await check("document.documentElement.scrollWidth<=innerWidth && document.querySelector('#discussion-thread').clientWidth>390 && document.querySelector('#live-spec-panel').clientWidth>=290".replace(/\s+/g, ' '), 'discussion stays readable at '+width);
    await capture('10-discussion-'+width+'-dark');
  }
  await setSize(1440,900);
  await textButton('开始完善', '#working-draft-card');
  await click('.global-navigation a[aria-label="运行观测"]');
  await check("!!document.querySelector('.observation-workspace-root') && !document.querySelector('.discussion-workspace-root')", 'observation has a separate workspace');
  const getCurrentDiscussion = "localStorage.getItem('design-room.discussion.'+location.pathname.split('/')[2])";
  await check("(async()=>{const sid="+getCurrentDiscussion+";return (await (await fetch('/api/v1/discussions/'+sid)).json()).status==='awaiting_confirmation'})()", 'discussion completes while hidden');
  await command('Page.getNavigationHistory').then(({entries,currentIndex}) => command('Page.navigateToHistoryEntry', { entryId: entries[currentIndex-1].id }));
  await check("location.pathname.endsWith('/discussion') && !!document.querySelector('.workbench-artifact')", 'browser back restores discussion');
  await type('.composer-text','未发送的项目备注');
  await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
  await evaluate("document.querySelector('#discussion-thread').scrollTop=110");
  await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
  const discussionOffset = await check("document.querySelector('#discussion-thread').scrollTop", 'discussion scroll position established');
  await click('.global-navigation a[aria-label="任务规划"]');
  await check("!!document.querySelector('.planning-workspace-root') && !document.querySelector('.sidebar-slot')", 'planning hides discussion sidebar');
  await click('.global-navigation a[aria-label="需求讨论"]');
  await check("document.querySelector('.composer-text')?.value==='未发送的项目备注' && Math.abs(document.querySelector('#discussion-thread').scrollTop-"+discussionOffset+")<=1",
    'unmounted discussion restores composer draft and scroll');
  await textButton('查看规格', '.workbench-artifact');
  await check("[...document.querySelectorAll('#live-spec-panel button')].some(b=>/^(?:直接)?签收 v/.test(b.textContent.trim())&&!b.disabled)", 'signoff is available');
  await evaluate("[...document.querySelectorAll('#live-spec-panel button')].find(b=>/^(?:直接)?签收 v/.test(b.textContent.trim())).click()");
  await check("(async()=>{const sid="+getCurrentDiscussion+";return (await (await fetch('/api/v1/discussions/'+sid)).json()).status==='completed'})()", 'signature persists');
  await textButton('进入规划', '.workbench-artifact');
  await check("location.pathname.endsWith('/planning') || !!document.querySelector('.workbench-error')", 'signed artifact attempts an engineering handoff');

  await click('.global-navigation a[aria-label="项目首页"]');
  await textButton('全部项目', '.home-tools');
  await check("[...document.querySelectorAll('.project-title')].some(b=>b.textContent.includes('会议室预约工具'))", 'equivalent fixture project visible');
  const planned = await evaluate("(async()=> (await (await fetch('/api/v1/projects')).json()).find(p=>p.name==='会议室预约工具').id)()");
  await evaluate("localStorage.setItem('design-room.workbench-theme', 'light')");
  await command('Page.navigate', { url: after + '/projects/' + planned + '/planning' });
  await check("location.pathname.endsWith('/planning') && !!document.querySelector('.planning-workspace-root')", 'planning deep link');
  await click('.planning-workspace-root .backend-panel .planning-history button');
  await textButton('打开候选并审核', '.planning-workspace-root [aria-label="规划结果"]');
  await check("document.querySelectorAll('.react-flow__node').length===3", 'server fixture graph rendered');
  await check("document.querySelector('.project-content').getBoundingClientRect().width > 850 && document.querySelector('.graph').getBoundingClientRect().width > 600 && getComputedStyle(document.querySelector('.planning-workspace-root')).getPropertyValue('--bg').trim()==='#f3f6fb'",
    'planning occupies its own full-width light workspace');
  await capture('07-workflow-planning-light');
  for (const [width,height] of [[1280,800],[1920,1080]]) {
    await setSize(width,height);
    await check("document.documentElement.scrollWidth<=innerWidth && document.querySelector('.graph').getBoundingClientRect().width>490",
      'canvas layout has usable width at '+width);
    await capture('09-planning-'+width+'-light');
  }
  await setSize(1440,900);
  await textButton('任务规划', '.planning-context-nav');
  await click('.task-table tbody button');
  await check("!!document.querySelector('.task-detail-column .inspector')", 'ported task editor opens');
  await capture('08-workflow-editor-light');
  await type('.task-detail-column .inspector fieldset input', '回归修订 · 定义预约规则');
  await click('button[aria-label="关闭任务详情"]');
  await check("!document.querySelector('.task-detail-column')", 'task inspector closes');
  await click('.global-navigation a[aria-label="软件交付"]');
  await check("!!document.querySelector('.delivery-workspace-root') && !document.querySelector('.planning-workspace-root')",
    'planning unmounts outside its route');
  await click('.global-navigation a[aria-label="任务规划"]');
  await textButton('展开任务详情', '.plan-bar');
  await check("document.querySelector('.task-detail-column .inspector fieldset input')?.value==='回归修订 · 定义预约规则'",
    'closed inspector restores unsaved task after stage navigation');
  await evaluate("document.querySelector('[aria-label=调整任务检查器宽度]').focus()");
  const inspectorWidth = await evaluate("document.querySelector('.inspector-region').getBoundingClientRect().width");
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowLeft', code: 'ArrowLeft' });
  await check("document.querySelector('.inspector-region').getBoundingClientRect().width>"+inspectorWidth, 'keyboard adjusts inspector width');
  await textButton('确认任务', '.task-detail-column');
  await check("document.querySelector('.task-table tbody').textContent.includes('回归修订')", 'server task edit persisted');
  await textButton('工作流', '.planning-context-nav');
  await check("!!document.querySelector('.react-flow__node.selected')", 'list selection preserved in canvas');
  await click('button[aria-label="自动布局"]');
  await click('button[aria-label="添加注释"]');
  await evaluate("(()=>{ const e=document.querySelector('.react-flow__pane'),r=e.getBoundingClientRect(); e.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:r.x+r.width*0.6,clientY:r.y+r.height*0.25})); })()");
  await check("!!document.querySelector('.note-input')", 'annotation created');
  await type('.note-input','会议室验收条件');
  await click('.global-navigation a[aria-label="运行观测"]');
  await check("!document.querySelector('.planning-workspace-root')", 'planning viewport was removed');
  await click('.global-navigation a[aria-label="任务规划"]');
  await check("document.querySelector('.note-input')?.value==='会议室验收条件'", 'unsaved layout restored');
  await textButton('保存布局', '.planning-workspace-root .sidebar-body');
  await check("document.querySelector('.workflow-review').textContent.includes('已保存画布布局')", 'layout persisted');
  await click('button[aria-label="导出 PNG"]');
  await check("document.querySelector('.workflow-review').textContent.includes('已导出画布 PNG')", 'PNG export works');
  await textButton('确认冻结 v1', '.workflow-review');
  await textButton('生成执行准备信息', '.workflow-review');
  await check("document.querySelector('.workflow-review').textContent.includes('执行准备仅供预览')", 'fixed fixture is preview only');
  await command('Page.reload');
  await check("document.querySelector('select[aria-label=选择规划版本]')?.selectedOptions[0]?.textContent.includes('冻结 v1') && document.querySelector('.note-input')?.value==='会议室验收条件'", 'deep link refresh restores frozen plan and layout');
  await click('.global-navigation a[aria-label="项目首页"]');
  await textButton('全部项目', '.home-tools');
  await check("document.querySelectorAll('.project-list li').length===3", 'two separate projects');
  await type('.home-tools input', '端到端');
  await check("document.querySelectorAll('.project-list li').length===1", 'project search');
  await textButton('重命名', '.project-list');
  await type('.project-list form input', '项目归档回归');
  await textButton('保存', '.project-list form');
  await check("!document.querySelector('.project-list li')", 'rename updates name search');
  await type('.home-tools input', '归档回归');
  await textButton('归档', '.project-list');
  await textButton('已归档', '.home-tools');
  await textButton('恢复', '.project-list');
  await textButton('全部项目', '.home-tools');
  await check("document.querySelector('.project-title')?.textContent.includes('项目归档回归')", 'archive and restore');
  await command('Page.navigate', { url: after + '/projects/' + id + '/discussion' });
  await check("document.querySelectorAll('.history-open').length===1", 'discussion list contains only this project');
  await check("!!document.querySelector('.workbench-artifact')", 'signed project restores its discussion');
  const originalSession = await evaluate(getCurrentDiscussion);
  await click('.sidebar-new');
  await check("!!document.querySelector('form.welcome')", 'explicit new discussion stays open');
  await command('Page.reload');
  await check(getCurrentDiscussion + '===' + JSON.stringify(originalSession) +
    " && !!document.querySelector('.workbench-artifact')", 'missing browser selection restores project history');
  await evaluate(`localStorage.setItem('design-room.discussion.' + location.pathname.split('/')[2], crypto.randomUUID())`);
  await command('Page.reload');
  await check(getCurrentDiscussion + '===' + JSON.stringify(originalSession) +
    " && !!document.querySelector('.workbench-artifact')", 'stale selection falls back to this project');
  const engineering = await evaluate("(async()=> (await (await fetch('/api/v1/projects')).json()).find(p=>p.name==='工程交接验收').id)()");
  await command('Page.navigate', { url: after + '/projects/' + engineering + '/discussion' });
  await check(`location.pathname==='/projects/${engineering}/discussion' && !!document.querySelector('.workbench-artifact')`,
    'signed engineering fixture opened without manually picking a history row');
  await textButton('进入规划', '.workbench-artifact');
  await check(`location.pathname==='/projects/${engineering}/planning' &&
    document.querySelector('.backend-panel[aria-label="项目规划服务"]')?.textContent.includes('规格已完成正式交接')`,
    'clicking the signed artifact submits engineering handoff and opens the same project');
  await click('.global-navigation a[aria-label="全局设置"]');
  await textButton('外观', '.settings-workspace nav');
  await evaluate("(()=>{const input=document.querySelector('.settings-content select');input.value='dark';input.dispatchEvent(new Event('change',{bubbles:true}));})()");
  await check("document.querySelector('.workflow-app').dataset.workbenchTheme==='dark'", 'global appearance updates');
  await capture('11-global-settings-dark');
  await command('Page.navigate', { url: after + '/projects/' + planned + '/planning' });
  await check("document.querySelector('.planning-workspace-root')?.dataset.theme==='dark' && getComputedStyle(document.querySelector('.planning-workspace-root')).getPropertyValue('--bg').trim()!=='#f3f6fb'",
    'planning inherits the dark application theme');
  await check("!!document.querySelector('.graph')", 'dark graph displayed');
  await capture('12-planning-dark');
  const listRuns = "(async()=> (await (await fetch('/api/v1/projects/'+location.pathname.split('/')[2]+'/planning-runs')).json()))()";
  const countBefore = (await evaluate(listRuns)).length;
  await evaluate("(()=>{const field=document.querySelector('.backend-panel form label:nth-of-type(2) select');field.value='TEST';field.dispatchEvent(new Event('change',{bubbles:true}));})()");
  await check("document.querySelectorAll('.backend-panel form select').length===3", 'fixture selector opens');
  await evaluate("(()=>{const field=document.querySelector('.backend-panel form label:nth-of-type(3) select');field.value='diamond';field.dispatchEvent(new Event('change',{bubbles:true}));})()");
  await textButton('发起规划', '.planning-workspace-root .backend-panel');
  await click('.global-navigation a[aria-label="运行观测"]');
  await click('.global-navigation a[aria-label="任务规划"]');
  await check(listRuns+".then(rows=>rows.length==="+(countBefore+1)+" && !['QUEUED','RUNNING','CANCELED'].includes(rows[0].status))",
    'one fixture request continues after unmount without duplicate submission');
  await command('Page.navigate', { url: after + '/projects/' + planned + '/observation' });
  await check("document.querySelector('.observation-view-header h1')?.textContent==='运行总览' && document.querySelector('.observation-run-empty h2')?.textContent==='暂无执行 Run' && !document.querySelector('.react-flow')",
    'observation overview has an honest pre-execution state');
  await capture('observation-overview-dark');
  for (const [view, evidence] of [
    ['实时工作流', 'observation-workflow-dark'],
    ['Agent 协作', 'observation-agents-dark'],
    ['运行分析', 'observation-analysis-dark'],
  ]) {
    await textButton(view, '.observation-workspace-root nav');
    await check("document.querySelector('.observation-view-header h1')?.textContent==="+JSON.stringify(view)+" && document.querySelector('.observation-run-empty h2')?.textContent==='暂无执行 Run' && !document.querySelector('.react-flow__node')", view + ' shows its empty state');
    await capture(evidence);
  }
  await textButton('运行总览', '.observation-workspace-root nav');
  await textButton('查看项目事件', '.observation-workspace-root');
  await check("!!document.querySelector('.observation-events')", 'read genuine project events');
  await evaluate("(()=>{const field=document.querySelector('.observation-filter select');field.value='planning';field.dispatchEvent(new Event('change',{bubbles:true}));})()");
  await check("[...document.querySelectorAll('.observation-events small')].every(e=>e.textContent.startsWith('规划'))",
    'source filter applies only to project planning events');
  const searchEvent = value => evaluate("(()=>{const field=document.querySelector('.observation-filters input');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(field,"+JSON.stringify(value)+");field.dispatchEvent(new Event('input',{bubbles:true}));})()");
  await searchEvent('planning.frozen');
  await check("document.querySelectorAll('.observation-events li').length===1 && document.querySelector('.observation-events').textContent.includes('planning.frozen')",
    'event type search narrows the current batch');
  await searchEvent('');
  await check("document.querySelectorAll('.observation-events li').length>1", 'clearing event search restores the source filter');
  await evaluate("[...document.querySelectorAll('.observation-events button')].find(e=>e.textContent.includes('planning.frozen')).click()");
  await check("document.querySelector('#workspace-inspector h3')?.textContent==='冻结计划'", 'event inspector reflects the selected event');
  await evaluate("document.querySelector('#workspace-inspector details').open=true");
  const selectedEvent = await evaluate("JSON.parse(document.querySelector('#workspace-inspector pre').textContent)");
  const ledgerEvent = await evaluate(`(async()=>{const page=await (await fetch('/api/v1/projects/${planned}/events')).json();
    return page.items.find(event=>event.event_id===${JSON.stringify(selectedEvent.event_id)});})()`);
  if (!ledgerEvent || selectedEvent.project_id !== planned || JSON.stringify(ledgerEvent) !== JSON.stringify(selectedEvent))
    throw Error('Inspector does not match the project ledger');
  await evaluate("document.querySelector('[aria-label=调整观测检查器宽度]').focus()");
  const beforeResize = Number(await evaluate("document.querySelector('[aria-label=调整观测检查器宽度]').getAttribute('aria-valuenow')"));
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowLeft', code: 'ArrowLeft' });
  await check("Number(document.querySelector('[aria-label=调整观测检查器宽度]').getAttribute('aria-valuenow'))>"+beforeResize,
    'observation inspector adjusts by keyboard');
  await capture('observation-events-dark');
  await click('#workspace-inspector button[aria-label="关闭检查器"]');
  await textButton('历史回放', '.observation-workspace-root nav');
  await check("document.querySelector('.observation-run-empty h2')?.textContent==='暂无执行 Run' && !document.querySelector('.observation-replay-controls')",
    'history replay waits for a registered run');
  await capture('observation-replay-dark');
  await evaluate("localStorage.setItem('design-room.workbench-theme', 'light')");
  await command('Page.reload');
  await check("document.querySelector('.workflow-app')?.dataset.workbenchTheme==='light'", 'observation restores light theme');
  await textButton('项目事件', '.observation-workspace-root nav');
  await check("document.querySelector('.observation-events')?.textContent.includes('planning.frozen')", 'project events load in light theme');
  await capture('observation-events-light');
  await command('Page.navigate', { url: after + '/projects/' + engineering + '/observation' });
  await textButton('项目事件', '.observation-workspace-root nav');
  await check("!!document.querySelector('.observation-events') && !document.querySelector('.observation-events').textContent.includes('planning.frozen')",
    'changing project cannot carry over a frozen plan event');
  console.log('PASS: project workspaces, qualified handoff, planning and project-scoped observation, source filter, provenance and inspector');
} finally {
  socket?.close();
  chrome.kill();
}
