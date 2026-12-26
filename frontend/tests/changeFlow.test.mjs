import assert from 'node:assert/strict';
import test from 'node:test';
import { canPreparePreview, groupChanges } from '../src/changeFlow.ts';

test('only a bounded fresh report can advance to preview', () => {
  const report = { analysis_status: 'ready', requires_confirmation: false, effective_scope: 'TARGETED',
    risk_level: 'low', directly_affected: [{ permission: 'proposed_change' }], clarification_questions: [] };
  assert.ok(canPreparePreview(report));
  for (const fields of [{ requires_confirmation: true }, { requires_confirmation: undefined },
    { analysis_status: 'stale' }, { analysis_status: 'confirmed' }, { risk_level: 'high' },
    { effective_scope: 'GLOBAL' }, { directly_affected: [{ permission: 'protected' }] },
    { directly_affected: [] }, { clarification_questions: ['选择业务规则'] }]) {
    assert.equal(canPreparePreview({ ...report, ...fields }), false);
  }
});

test('recovery stays visible after a reload while closed requests collapse', () => {
  const proposed = ['failed', 'stale', 'needs_clarification', 'confirmed', 'canceled', 'no-report'];
  const proposals = proposed.map(change_id => ({ change_id, status: 'proposed', analysis_required: true }));
  const reports = proposed.slice(0, -1).map(change_id => ({ change_id, analysis_status: change_id }));
  const { active, history } = groupChanges(proposals, reports);
  assert.deepEqual(active.map(row => row.proposal.change_id), [...proposed.slice(0, 4), 'no-report']);
  assert.deepEqual(history.map(row => row.proposal.change_id), ['canceled']);
});
