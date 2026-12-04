import assert from 'node:assert/strict';
import test from 'node:test';
import { readRunEvent, terminalRunEvent } from '../src/execution/runEvents.ts';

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
