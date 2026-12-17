import assert from 'node:assert/strict';
import test from 'node:test';
import { compareRequirements, requirementTarget, describeRevision } from '../src/specDiff.ts';

test('version diff uses stable IDs and preserves unchanged criteria', () => {
  const previous = [
    { id: 'FR-1', text: 'before', kind: 'functional', priority: 'must', acceptance_criteria: ['same', 'replace', 'same'] },
    { id: 'FR-2', text: 'removed' },
    { id: 'FR-3', text: 'unchanged' },
  ];
  const current = [
    { id: 'FR-1', text: 'after', kind: 'nonfunctional', priority: 'should', acceptance_criteria: ['same', 'added', 'same'] },
    { id: 'FR-3', text: 'unchanged' },
    { id: 'FR-4', text: 'added' },
  ];
  const changes = compareRequirements(previous, current);
  assert.deepEqual(changes.map(item => [item.id, item.status]), [
    ['FR-1','modified'], ['FR-3','unchanged'], ['FR-4','added'], ['FR-2','removed'],
  ]);
  assert.deepEqual(changes[0].fields, ['text', 'priority', 'kind']);
  assert.deepEqual(changes[0].removed, ['replace']);
  assert.deepEqual(changes[0].added, ['added']);
  assert.equal(requirementTarget('/requirements/1/text', previous), 'FR-2');
  assert.equal(requirementTarget('/requirements/1/text', current), 'FR-3');
  assert.equal(requirementTarget('FR-2', current), undefined);
});

test('reordering and duplicate acceptance clauses are compared independently', () => {
  const previous = [{ id: 'FR-1', text: 'A', acceptance_criteria: ['a', 'b', 'a'] }];
  const current = [{ id: 'FR-1', text: 'A', acceptance_criteria: ['b', 'a'] }];
  const [change] = compareRequirements(previous, current);
  assert.deepEqual(change.removed, ['a']);
  assert.deepEqual(change.added, []);
  assert.equal(change.reordered, true);
});


test('revision counts retained IDs independently of priority and explains removed items', () => {
  const before = Array.from({ length: 122 }, (_, i) => ({ id: 'R-' + i, text: '原条款', priority: i < 74 ? 'must' : 'could' }));
  const after = before.slice(0, 48).map(r => ({ ...r, text: '更新条款' }));
  const changes = before.slice(48).map((r, i) => ({
    previous_id: r.id, replacement_ids: i < 43 ? ['R-1'] : [], reason: i < 43 ? '合并' : '待裁决',
  }));
  const result = describeRevision(compareRequirements(before, after), changes);
  assert.equal(result.summary, '原 122 条，移出 74 条，保留 48 条，新增 0 条');
  assert.equal(result.destinations.size, 74);
  assert.equal(result.destinations.get('R-48').label, '合并至 R-1');
  assert.equal(result.destinations.get('R-121').label, '待用户裁决');
  assert.deepEqual(result.counts, { '合并': 43, '待用户裁决': 31 });
});

test('a replacement must exist in the new draft and pending work is not a deletion', () => {
  const rows = compareRequirements(['A', 'B', 'C', 'D'].map(id => ({ id, text: id })), [{id:'X',text:'X'}]);
  const result = describeRevision(rows, [
    {previous_id:'A', replacement_ids:['missing'], reason:'合并'},
    {previous_id:'B', replacement_ids:[], reason:'暂存至下版'},
    {previous_id:'C', replacement_ids:['X'], reason:'更名'},
  ]);
  assert.equal(result.summary, '原 4 条，移出 4 条，保留 0 条，新增 1 条');
  assert.equal(result.destinations.get('A').label, '去向待核对');
  assert.equal(result.destinations.get('B').label, '暂存');
  assert.equal(result.destinations.get('C').label, '改为 X');
  assert.equal(result.destinations.get('D').label, '未记录去向');
});
