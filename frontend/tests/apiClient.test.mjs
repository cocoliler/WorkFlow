import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError, api } from '../src/apiClient.ts';

const json = (body, status = 200) => new Response(body, {
  status,
  headers: { 'content-type': 'application/json' },
});

test('变更生成与恢复使用独立超时，不影响进度查询、暂停和显式超时', async t => {
  const delays = [];
  t.mock.method(AbortSignal, 'timeout', ms => {
    delays.push(ms);
    return new AbortController().signal;
  });
  t.mock.method(globalThis, 'fetch', async () => json('{}'));
  const base = '/discussions/session/changes/item';
  await api(base + '/patches/generate', {}, 'key');
  await api(base + '/execution/actions', { action: 'replan' }, 'key');
  await api(base + '/execution/actions', { action: 'pause' }, 'key');
  await api(base + '/execution');
  await api(base + '/patches/generate', {}, 'key', undefined, undefined, 500);
  assert.deepEqual(delays, [120000, 120000, 10000, 10000, 500]);
});

test('公共请求保留 HTTP 错误，并区分无效响应、断网、取消和超时', async t => {
  await t.test('业务错误保留状态、业务代码和校验详情', async t => {
    t.mock.method(globalThis, 'fetch', async () => json(JSON.stringify({
      error: { code: 'CONFLICT', message: '冲突', issues: [{ loc: ['body', 'id'], msg: '无效' }] },
    }), 409));
    await assert.rejects(api('/test'), error =>
      error instanceof ApiError && error.status === 409 && error.code === 'CONFLICT'
      && error.message === '冲突。body.id 无效');
  });

  await t.test('损坏的 500 JSON 仍报告 HTTP 500', async t => {
    t.mock.method(globalThis, 'fetch', async () => json('{', 500));
    await assert.rejects(api('/test'), error => error instanceof ApiError && error.status === 500);
  });

  await t.test('成功状态必须返回有效 JSON', async t => {
    t.mock.method(globalThis, 'fetch', async () => json('{'));
    await assert.rejects(api('/test'), /服务返回了无效响应/);
  });

  await t.test('传输错误显示网络提示', async t => {
    t.mock.method(globalThis, 'fetch', async () => { throw new TypeError('Failed to fetch'); });
    await assert.rejects(api('/test'), /无法连接到服务/);
  });

  await t.test('主动取消保留原始原因', async t => {
    const controller = new AbortController();
    t.mock.method(globalThis, 'fetch', async (_url, { signal }) => {
      controller.abort();
      signal.throwIfAborted();
    });
    await assert.rejects(api('/test', undefined, undefined, controller.signal),
      error => error === controller.signal.reason && error.name === 'AbortError');
  });

  await t.test('读取响应体时的超时仍显示超时提示', async t => {
    t.mock.method(globalThis, 'fetch', async (_url, { signal }) => {
      const body = new ReadableStream({
        start(stream) {
          const keepAlive = setTimeout(() => stream.close(), 1000);
          signal.addEventListener('abort', () => {
            clearTimeout(keepAlive);
            stream.error(signal.reason);
          }, { once: true });
        },
      });
      return new Response(body, { headers: { 'content-type': 'application/json' } });
    });
    await assert.rejects(api('/test', undefined, undefined, undefined, undefined, 20),
      error => error.name === 'TimeoutError' && /请求超时/.test(error.message));
  });
});

test('专业检查等待十二秒，共享进行中的请求', async t => {
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async (_, options) => {
    calls++;
    await new Promise((resolve, reject) => {
      const timer = setTimeout(resolve, 12000);
      options.signal.addEventListener('abort', () => { clearTimeout(timer); reject(options.signal.reason); });
    });
    return json('{"report_id":"completed"}');
  });
  const body = { kind: 'candidate', semantic: true, expected_state_version: 1 };
  const call = () => api('/discussions/slow/spec-gaps', body, crypto.randomUUID());
  const [first, second] = await Promise.all([call(), call()]);
  assert.equal(calls, 1);
  assert.equal(first.report_id, second.report_id);
});

test('超时先核对原请求，用户重试沿用原幂等键和正文', async t => {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (_, options) => {
    requests.push(options);
    if (options.method === 'GET') return json('{"pending":true}', 202);
    if (requests.length === 1) throw new DOMException('timeout', 'TimeoutError');
    return json('{"report_id":"ok"}');
  });
  const call = () => api('/discussions/a/changes/b/impact', { expected_state_version: 1 }, crypto.randomUUID());
  await assert.rejects(call(), /尚未确认/);
  assert.equal((await call()).report_id, 'ok');
  const writes = requests.filter(r => r.method === 'POST');
  assert.equal(requests[1].method, 'GET');
  assert.equal(writes[0].headers['Idempotency-Key'], writes[1].headers['Idempotency-Key']);
  assert.equal(writes[0].body, writes[1].body);
});

test('超时核对已完成的专业报告，无需重发', async t => {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (_, options) => {
    calls.push(options.method);
    if (options.method === 'POST') throw new DOMException('timeout', 'TimeoutError');
    return json('{"report_id":"stored"}');
  });
  const result = await api('/discussions/c/spec-gaps', { semantic: true }, 'same');
  assert.equal(result.report_id, 'stored');
  assert.deepEqual(calls, ['POST', 'GET']);
});

test('同一版本的工程预检共享请求，不合并下一版本', async t => {
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async () => json(JSON.stringify({number: ++calls})));
  const check = version => api('/discussions/mock/spec-gaps', {kind:'candidate', depth:'handoff_ready',
    automatic:true, semantic:false, expected_state_version:version}, crypto.randomUUID());
  assert.deepEqual(await Promise.all([check(1), check(1), check(2)]), [{number:1},{number:1},{number:2}]);
});
