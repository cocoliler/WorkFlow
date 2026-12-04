import assert from 'node:assert/strict';
import test from 'node:test';
import { groupAgentSessions, sessionTokens } from '../src/execution/agentSessions.ts';
import { cancelState, modelUsage, readRunEvent, terminalRunEvent } from '../src/execution/runEvents.ts';

import { parseRequiredNames } from '../src/execution/runOptions.ts';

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
  assert.deepEqual(parseRequiredNames(' ', 'json'), []);
  assert.equal(parseRequiredNames('item-id', 'python'), null);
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
