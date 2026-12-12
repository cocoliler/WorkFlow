// Use a dedicated Chrome DevTools session and two local servers backed by copied test databases.
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';

const [debug, planningOrigin, discussionOrigin] = process.argv.slice(2);
for (const origin of [debug, planningOrigin, discussionOrigin]) {
  const url = new URL(origin);
  assert.equal(url.origin, origin);
  assert.equal(url.hostname, '127.0.0.1');
}

async function json(url, init) {
  const response = await fetch(url, init);
  assert.ok(response.ok, `${url}: ${response.status}`);
  return response.json();
}

const target = await json(debug + '/json/new?about:blank', { method: 'PUT' });
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, { once: true });
  socket.addEventListener('error', reject, { once: true });
});
let sequence = 0;
const pending = new Map();
socket.addEventListener('message', ({ data }) => {
  const reply = JSON.parse(data);
  const task = pending.get(reply.id);
  if (!task) return;
  pending.delete(reply.id);
  if (reply.error) task.reject(new Error(reply.error.message));
  else task.resolve(reply.result);
});
function command(method, params = {}) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const reply = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (reply.exceptionDetails) throw new Error(reply.exceptionDetails.exception?.description ?? '浏览器断言执行失败');
  return reply.result.value;
}
async function wait(expression) {
  const end = Date.now() + 12_000;
  while (Date.now() < end) {
    if (await evaluate(expression)) return;
    await delay(75);
  }
  throw new Error(`等待页面状态超时 ${expression}\n` + await evaluate('document.body.innerText.slice(-900)'));
}
async function clickButton(label, scope = '') {
  const buttons = JSON.stringify((scope + ' button').trim());
  const button = `[...document.querySelectorAll(${buttons})].find(b=>b.textContent.trim()===${JSON.stringify(label)}&&b.getClientRects().length&&!b.disabled)`;
  await wait(`!!(${button})`);
  await evaluate(`(${button}).click()`);
}
async function withBrowserFixture(url, source, verify) {
  const { identifier } = await command('Page.addScriptToEvaluateOnNewDocument', { source });
  try {
    await command('Page.navigate', { url });
    await verify();
  } finally {
    await command('Page.removeScriptToEvaluateOnNewDocument', { identifier });
  }
}

try {
  await command('Page.enable');
  const [planning] = await json(planningOrigin + '/api/v1/projects');
  const base = '/projects/' + planning.id;
  const [run] = await json(planningOrigin + '/api/v1' + base + '/planning-runs');
  const frozen = await json(planningOrigin + '/api/v1' + base + '/planning-plans?mode=REAL');
  assert.ok(frozen.length);
  const restart = "Array.from(document.querySelectorAll('.planning-run-panel button')).some(b=>['重试规划','从检查点恢复'].includes(b.textContent.trim()))";
  const active = { ...run, status: 'RUNNING', result: null };
  const canceled = { ...run, status: 'CANCELED', result: null };

  await withBrowserFixture(planningOrigin + base + '/planning', `{
    const f=window.fetch; window.requests=0;
    window.fetch=(url, options)=>{
      if(typeof url!=='string'||!url.endsWith('/planning-runs')||options?.method!=='GET') return f(url, options);
      const count=++window.requests;
      if(count===2) return Promise.resolve(Response.json({error:{message:'F2 测试临时错误'}},{status:503}));
      if(count>=3) return new Promise(resolve=>window.finishPoll=()=>resolve(Response.json([${JSON.stringify(canceled)}])));
      return Promise.resolve(Response.json([${JSON.stringify(active)}]));
    };
  }`, async () => {
    await clickButton('规划历史');
    await wait("document.querySelector('.planning-run-panel').innerText.includes('F2 测试临时错误')");
    await wait("typeof window.finishPoll==='function'");
    await evaluate('window.finishPoll()');
    await wait(restart);
    assert.ok(await evaluate("!document.querySelector('.planning-run-panel').innerText.includes('F2 测试临时错误')"));
    const count = await evaluate('window.requests');
    await delay(1150);
    assert.equal(await evaluate('window.requests'), count);
    console.log('通过：规划轮询恢复清除旧错误，终态停止轮询');
  });

  await withBrowserFixture(planningOrigin + base + '/planning', `{
    const f=window.fetch; window.requests=0; window.canceled=false;
    window.fetch=(url, options)=>{
      if(typeof url==='string'&&url.endsWith('/cancel')&&options?.method==='POST'){
        window.canceled=true;return Promise.resolve(Response.json(${JSON.stringify(canceled)}));
      }
      if(typeof url!=='string'||!url.endsWith('/planning-runs')||options?.method!=='GET') return f(url, options);
      if(++window.requests===2) return new Promise(resolve=>window.releaseOld=()=>resolve(Response.json([${JSON.stringify(active)}])));
      return Promise.resolve(Response.json([window.canceled?${JSON.stringify(canceled)}:${JSON.stringify(active)}]));
    };
  }`, async () => {
    await clickButton('规划历史');
    await wait("typeof window.releaseOld==='function'");
    await clickButton('取消规划', '.planning-run-panel');
    await wait(restart);
    await evaluate('window.releaseOld()');
    await delay(150);
    assert.ok(await evaluate(restart));
    assert.ok(await evaluate("!Array.from(document.querySelectorAll('.planning-run-panel button')).some(b=>b.textContent==='取消规划')"));
    console.log('通过：取消后的终态不受迟到的运行中响应覆盖');
  });

  await withBrowserFixture(planningOrigin + base + '/planning', `{
    const f=window.fetch;window.optionReads=0;window.replans=0;
    sessionStorage.setItem(${JSON.stringify('workflow.review.' + base)},${JSON.stringify(frozen[0].id)});
    window.fetch=async (url, options)=>{
      if(typeof url!=='string') return f(url, options);
      if(url.endsWith('/planning-options')) ++window.optionReads;
      if(url.endsWith('/impact')){
        const response=await f(url, options);
        if(response.ok) return Response.json({...await response.json(),replan_available:true,replan_unavailable_reason:null});
        return response;
      }
      if(url.endsWith('/incremental-replans')&&options?.method==='POST'){
        ++window.replans;return Response.json(${JSON.stringify(run)},{status:202});
      }
      return f(url, options);
    };
  }`, async () => {
    await clickButton('审核中心');
    await clickButton('版本差异', '.planning-review-drawer');
    await clickButton('查看变更影响', '.planning-review-drawer');
    const before = await evaluate('window.optionReads');
    await clickButton('发起增量规划', '.planning-review-drawer');
    await wait('window.replans===1');
    await wait('window.optionReads>' + before);
    await wait("!!document.querySelector('.planning-run-panel [aria-pressed=true]')");
    assert.equal(await evaluate('window.optionReads'), before + 1);
    console.log('通过：增量规划通知只触发一轮加载并选中运行');
  });

  const [discussionProject] = await json(discussionOrigin + '/api/v1/projects');
  const history = await json(discussionOrigin + '/api/v1/discussions?project_id=' + discussionProject.id);
  const signed = history.items.find(row => row.status === 'completed');
  assert.ok(signed, '交接夹具需有已签收讨论');
  await withBrowserFixture(discussionOrigin + '/projects/' + discussionProject.id + '/discussion', `{
    localStorage.setItem(${JSON.stringify('design-room.discussion.' + discussionProject.id)},${JSON.stringify(signed.id)});
    const f=window.fetch;
    window.fetch=(url, options)=>{
      if(typeof url==='string'&&url.includes(${JSON.stringify('/discussions/' + signed.id + '/drafts/')})&&url.endsWith('/engineering-handoff')){
        return new Promise(resolve=>window.releaseHandoff=()=>resolve(Response.json({submissions:[{status:'SUCCEEDED'}]})));
      }
      return f(url, options);
    };
  }`, async () => {
    await clickButton('进入规划', '.workbench-artifact');
    await wait("typeof window.releaseHandoff==='function'");
    await evaluate("document.querySelector('a[aria-label=全局设置]').click()");
    await wait("location.pathname==='/settings'");
    await evaluate('window.releaseHandoff()');
    await delay(300);
    assert.equal(await evaluate('location.pathname'), '/settings');
    console.log('通过：迟到的规格交接响应不会将用户从已切换的页面带回规划');
  });
} finally {
  socket.close();
  await fetch(debug + '/json/close/' + target.id);
}
