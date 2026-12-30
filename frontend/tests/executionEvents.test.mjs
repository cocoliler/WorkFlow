import assert from 'node:assert/strict';
import test from 'node:test';
import { groupAgentSessions, sessionTokens } from '../src/execution/agentSessions.ts';
import {
  acceptSnapshot, activityRows, cancelState, modelUsage, optimizationEventDetail,
  readRunEvent, terminalRunEvent,
} from '../src/execution/runEvents.ts';

import { parseRequiredNames } from '../src/execution/runOptions.ts';
import { finishRequestIntent, pendingRequestKey } from '../src/requestIntent.ts';

test('an unresolved start reuses its key after navigation or reload until acknowledged', t => {
  const values = new Map();
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value),
      removeItem: key => values.delete(key) },
  });
  t.after(() => previous
    ? Object.defineProperty(globalThis, 'sessionStorage', previous)
    : Reflect.deleteProperty(globalThis, 'sessionStorage'));
  const slot = 'workflow:pending-run:project-a:binding-a';
  const memory = new Map();
  const unknown = pendingRequestKey(memory, slot);
  assert.equal(pendingRequestKey(memory, slot), unknown);
  const afterReload = new Map();
  assert.equal(pendingRequestKey(afterReload, slot), unknown);
  assert.notEqual(pendingRequestKey(afterReload, 'workflow:pending-run:project-b:binding-a'), unknown);
  finishRequestIntent(afterReload, slot);
  assert.notEqual(pendingRequestKey(new Map(), slot), unknown);
});

test('start still works using workspace memory when session storage is denied', t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true, get() { throw new DOMException('Denied', 'SecurityError'); },
  });
  t.after(() => previous
    ? Object.defineProperty(globalThis, 'sessionStorage', previous)
    : Reflect.deleteProperty(globalThis, 'sessionStorage'));
  const memory = new Map();
  const slot = 'workflow:pending-run:project-a:binding-a';
  const first = pendingRequestKey(memory, slot);
  assert.equal(pendingRequestKey(memory, slot), first);
  finishRequestIntent(memory, slot);
  assert.notEqual(pendingRequestKey(memory, slot), first);
});

const event = {
  schema_version: 'run-event/v1', event_id: 'evt-4', project_id: 'project-a',
  run_id: 'run-a', seq: 4, timestamp: '2026-12-04T09:00:00Z', type: 'tool.completed',
  node_id: 'task-a', stage_id: 'build', agent_id: null, attempt_id: 'attempt-a',
  activity_id: 'act-a', correlation_id: 'request-a', payload: { tool: 'write_text', status: 'SUCCEEDED' },
};
const decode = (value, cursor = 3) => readRunEvent(JSON.stringify(value), 'project-a', 'run-a', cursor);

test('execution activity reads only the next committed event in the selected project and run', () => {
  assert.deepEqual(decode(event), { event });
  assert.equal(decode(event, 4), null);
  assert.equal(decode({ ...event, project_id: 'project-b' }), null);
  assert.equal(decode({ ...event, run_id: 'run-b' }), null);
  assert.equal(decode({ ...event, seq: 5 }).gap, true);
});

test('execution activity disregards malformed frames and recognizes only run terminal events', () => {
  assert.equal(readRunEvent('not JSON', 'project-a', 'run-a', 0), null);
  assert.equal(decode({ ...event, seq: '4' }), null);
  assert.equal(decode({ ...event, payload: ['unexpected'] }), null);
  assert.equal(terminalRunEvent('run.succeeded'), true);
  assert.equal(terminalRunEvent('run.failed'), true);
  assert.equal(terminalRunEvent('run.interrupted'), true);
  assert.equal(terminalRunEvent('node.succeeded'), false);
});

test('activity pairs only adjacent receipts for the same call and keeps technical events available', () => {
  const start = { ...event, seq: 2, type: 'tool.started' };
  const heartbeat = { ...event, seq: 3, type: 'attempt.heartbeat' };
  assert.deepEqual(activityRows([start, heartbeat, event], false), [{ main: event, start }]);
  assert.deepEqual(activityRows([start, heartbeat, event], true), [{ main: start }, { main: heartbeat }, { main: event }]);
  assert.deepEqual(activityRows([{ ...start, activity_id: 'other' }, event], false).map(row => row.main.seq), [2, 4]);
});

test('a late snapshot cannot overwrite the current receipt or a newer control revision', () => {
  const prior = { snapshot_seq: 10, control_revision: 2, status: 'SUCCEEDED' };
  assert.equal(acceptSnapshot(prior, { ...prior, snapshot_seq: 9, status: 'RUNNING' }), prior);
  assert.equal(acceptSnapshot(prior, { ...prior, control_revision: 1, snapshot_seq: 11 }), prior);
  assert.equal(acceptSnapshot(prior, { ...prior, status: 'RUNNING' }), prior);
  const retried = { snapshot_seq: 11, control_revision: 3, status: 'QUEUED' };
  assert.equal(acceptSnapshot(prior, retried), retried);
});

test('cancel request does not present the run as canceled before the terminal snapshot', () => {
  assert.equal(cancelState('QUEUED', null, false), 'available');
  assert.equal(cancelState('RUNNING', null, true), 'requested');
  assert.equal(cancelState('INTERRUPTED', 'EXECUTION_CANCELED', true), 'canceled');
  assert.equal(cancelState('INTERRUPTED', 'PROCESS_RESTARTED', false), 'unavailable');
  assert.equal(cancelState('SUCCEEDED', null, true), 'unavailable');
  assert.equal(terminalRunEvent('run.cancel_requested'), false);
});

test('model usage is shown only for a model result with a coherent numeric count', () => {
  const result = { ...event, type: 'model.completed',
    payload: { model: 'deepseek-flash', input_tokens: 400, output_tokens: 120, total_tokens: 520 } };
  assert.deepEqual(modelUsage(result), { input: 400, output: 120, total: 520 });
  assert.equal(modelUsage({ ...result, payload: { ...result.payload, output_tokens: '120' } }), null);
  assert.equal(modelUsage({ ...result, payload: { ...result.payload, total_tokens: 519 } }), null);
  assert.equal(modelUsage({ ...result, type: 'tool.completed' }), null);
});

test('verification names honor Python and JSON contracts before sending a request', () => {
  assert.deepEqual(parseRequiredNames(' slugify, make_index， count ', 'python'), ['slugify', 'make_index', 'count']);
  assert.deepEqual(parseRequiredNames('item-id', 'json'), ['item-id']);
  assert.deepEqual(parseRequiredNames('createGame, $step', 'javascript'), ['createGame', '$step']);
  assert.deepEqual(parseRequiredNames(' ', 'json'), []);
  assert.equal(parseRequiredNames('item-id', 'python'), null);
  assert.equal(parseRequiredNames('item-id', 'javascript'), null);
  assert.equal(parseRequiredNames('name， name', 'json'), null);
  assert.equal(parseRequiredNames(Array.from({ length: 17 }, (_, i) => 'item' + i).join(','), 'json'), null);
});

test('a simple run shows its real main session without creating a placeholder child', () => {
  const primary = { id: 'main-a', node_id: 'task-a', parent_agent_id: null };
  assert.deepEqual(groupAgentSessions([primary]), [{ parent: primary, children: [] }]);
  assert.deepEqual(groupAgentSessions([]), []);
});

test('subagent grouping uses both the parent identity and the workflow node', () => {
  const mainA = { id: 'main-a', node_id: 'task-a', parent_agent_id: null };
  const mainB = { id: 'main-b', node_id: 'task-b', parent_agent_id: null };
  const implementation = { id: 'implementation-a', node_id: 'task-a', parent_agent_id: 'main-a' };
  const review = { id: 'review-a', node_id: 'task-a', parent_agent_id: 'main-a' };
  const other = { id: 'child-b', node_id: 'task-b', parent_agent_id: 'main-b' };
  const unrelated = { id: 'different-node', node_id: 'task-b', parent_agent_id: 'main-a' };
  assert.deepEqual(groupAgentSessions([review, mainB, other, mainA, implementation, unrelated]), [
    { parent: mainB, children: [other] },
    { parent: mainA, children: [review, implementation] },
    { parent: null, children: [unrelated] },
  ]);
});

test('session accounting preserves a real zero and distinguishes missing or malformed values', () => {
  assert.deepEqual(sessionTokens({ budget: { total_tokens: 4500 }, usage: { total_tokens: 0 } }),
    { budget: 4500, used: 0, unknownCalls: null });
  assert.deepEqual(sessionTokens({ budget: { total_tokens: 4500 }, usage: { total_tokens: 1722 } }),
    { budget: 4500, used: 1722, unknownCalls: null });
  assert.deepEqual(sessionTokens({ budget: null, usage: { total_tokens: '1722' } }),
    { budget: null, used: null, unknownCalls: null });
  assert.deepEqual(sessionTokens({ budget: { total_tokens: -1 } }), { budget: null, used: null, unknownCalls: null });
});

test('session accounting keeps confirmed usage separate from unknown model calls', () => {
  const budget = { total_tokens: 4500 };
  assert.deepEqual(sessionTokens({ budget, usage: { total_tokens: 0, unknown_model_calls: 1 } }),
    { budget: 4500, used: null, unknownCalls: 1 });
  assert.deepEqual(sessionTokens({ budget, usage: { total_tokens: 0, model_calls: 2, unknown_model_calls: 1 } }),
    { budget: 4500, used: 0, unknownCalls: 1 });
  assert.deepEqual(sessionTokens({ budget, usage: { total_tokens: 1722, unknown_model_calls: 2 } }),
    { budget: 4500, used: 1722, unknownCalls: 2 });
  assert.deepEqual(sessionTokens({ budget, usage: { total_tokens: 0, unknown_model_calls: 0 } }),
    { budget: 4500, used: 0, unknownCalls: 0 });
  assert.deepEqual(sessionTokens({ usage: { unknown_model_calls: '1' } }),
    { budget: null, used: null, unknownCalls: null });
});

test('subagent frames retain their parent identity and do not end the run', () => {
  const child = { ...event, type: 'agent.completed', agent_id: 'child-a', parent_agent_id: 'main-a' };
  assert.deepEqual(decode(child), { event: child });
  assert.equal(terminalRunEvent(child.type), false);
  assert.equal(terminalRunEvent('agent.canceled'), false);
});

test('optimization events expose cache, budget and reclamation evidence', () => {
  assert.equal(optimizationEventDetail({ ...event, type: 'verification.cache.hit',
    payload: { cases: 4 } }), '复用 4 项宿主验证结果');
  assert.equal(optimizationEventDetail({ ...event, type: 'verification.cache.miss',
    payload: { cases: 4, stored: true } }), '执行并写入 4 项宿主验证结果');
  assert.match(optimizationEventDetail({ ...event, type: 'node.budget.adapted', payload: {
    reason: 'RECOVERABLE_HISTORY',
    budget: { model_calls: 8, total_tokens: 96000 },
  } }) ?? '', /历史可恢复失败.*96,000 token/);
  assert.match(optimizationEventDetail({ ...event, type: 'budget.recovered', payload: {
    released_calls: 1, recovered_tokens: 1200, unknown_tokens_reserved: 3000,
  } }) ?? '', /回收 1,200 token.*保守保留 3,000/);
  assert.match(optimizationEventDetail({ ...event, type: 'node.budget.soft_exceeded', payload: {
    node_limit_tokens: 72000, reservation_tokens: 9000,
  } }) ?? '', /节点目标 72,000 token.*本次预留 9,000 token/);
});
