import assert from 'node:assert/strict';
import test from 'node:test';
import { MAX_WORKFLOW_BYTES, groupWorkflowNodes, parseWorkflow, workflowOutcomeLabel } from '../src/execution/workflowOptions.ts';

const sample = {
  schema_version: 'workflow-definition/v1',
  nodes: [{ node_id: 'start', kind: 'start' }, { node_id: 'finish', kind: 'end' }],
  stages: [{ stage_id: 'review', node_ids: ['start', 'finish'], gate: null }],
  control_edges: [{ from: 'start', to: 'finish', on: 'success' }],
  data_bindings: [],
};

test('empty workflow preserves legacy launch and a valid workflow retains exact routing content', () => {
  assert.deepEqual(parseWorkflow(' \n \t'), { status: 'empty' });
  assert.deepEqual(parseWorkflow('\ufeff' + JSON.stringify(sample)), { status: 'ready', workflow: sample });
});

test('rejects malformed, unsupported, incomplete and oversized workflow JSON before binding', () => {
  for (const text of ['{', '[]', '{"schema_version":"workflow-definition/v1"}',
    JSON.stringify({ ...sample, schema_version: 'unknown' }), JSON.stringify({ ...sample, stages: [] }),
    JSON.stringify({ ...sample, data_bindings: null }), JSON.stringify({ ...sample, title: '需'.repeat(MAX_WORKFLOW_BYTES / 2) })]) {
    assert.equal(parseWorkflow(text).status, 'invalid');
  }
});

test('keeps the declared stage and node order while preserving unmatched snapshot nodes', () => {
  const start = { node_id: 'start', title: '入口', status: 'SUCCEEDED', stage_id: 'first', kind: 'start' };
  const a = { node_id: 'a', title: '任务甲', status: 'SUCCEEDED', stage_id: 'second', kind: 'agent' };
  const b = { node_id: 'b', title: '任务乙', status: 'SKIPPED', stage_id: 'second', kind: 'agent' };
  const other = { node_id: 'other', title: '附加节点', status: 'PENDING', stage_id: 'third', kind: 'tool' };
  const ordered = [{ stage_id: 'first', node_ids: ['start'] }, { stage_id: 'second', node_ids: ['b', 'a'] }];
  assert.deepEqual(groupWorkflowNodes([a, b, other, start], ordered), [
    { stageId: 'first', nodes: [start] }, { stageId: 'second', nodes: [b, a] }, { stageId: 'third', nodes: [other] },
  ]);
});

test('legacy snapshots retain a flat node list and known condition outcomes have readable labels', () => {
  const nodes = [{ node_id: 'a', title: '旧任务甲', status: 'RUNNING', stage_id: 'before' },
    { node_id: 'b', title: '旧任务乙', status: 'PENDING', stage_id: 'after' }];
  assert.deepEqual(groupWorkflowNodes(nodes), [{ stageId: null, nodes }]);
  assert.equal(workflowOutcomeLabel('pass'), '通过');
  assert.equal(workflowOutcomeLabel('changes_required'), '需修改');
  assert.equal(workflowOutcomeLabel('success'), null);
  assert.equal(workflowOutcomeLabel(null), null);
});
