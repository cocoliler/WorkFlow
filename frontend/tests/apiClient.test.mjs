import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError, api } from '../src/apiClient.ts';

const json = (body, status = 200) => new Response(body, {
  status,
  headers: { 'content-type': 'application/json' },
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
