import assert from 'node:assert/strict';
import test from 'node:test';
import { compareRequirements, requirementTarget } from '../src/specDiff.ts';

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
