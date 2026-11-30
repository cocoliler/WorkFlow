import assert from 'node:assert/strict';
import test from 'node:test';
import { composerMode, resolveComposerMode, matchingRoles, mentionAt, nextOption, selectableRoles } from '../src/directedInteractions.ts';

test('mention selects supplied Chinese, English and custom role identities', () => {
  const roles = [{ role: 'architect', name: '技术架构师' }, { role: 'data-safety', name: '数据治理' }];
  const mention = (text) => mentionAt(text, text.length)?.query;
  assert.equal(mention('@'), '');
  assert.equal(mention('请核对 @ARCH'), 'ARCH');
  assert.equal(mention('说明 ＠架构'), '架构');
  assert.equal(mention('邮箱 user@example.com'), undefined);
  const draft = '先讲结论 @data-safety 然后说明依据';
  const range = mentionAt(draft, '先讲结论 @data'.length);
  assert.equal(range.query, 'data');
  assert.equal(draft.slice(0, range.start) + draft.slice(range.end), '先讲结论  然后说明依据');
  assert.deepEqual(matchingRoles(roles, '架构'), [roles[0]]);
  assert.deepEqual(matchingRoles(roles, 'DATA-s'), [roles[1]]);
});

test('picker navigation wraps and handles an empty result', () => {
  assert.equal(nextOption(0, -1, 5), 4);
  assert.equal(nextOption(4, 1, 5), 0);
  assert.equal(nextOption(-1, 1, 5), 0);
  assert.equal(nextOption(-1, -1, 5), 4);
  assert.equal(nextOption(0, 1, 0), -1);
});

test('the seven interaction types map to three visible modes', () => {
  assert.deepEqual(['question', 'ask_agent', 'focused_analysis', 'team_delegation', 'compare_options',
    'request_second_opinion', 'requirement_change'].map(composerMode),
    ['question','question','analysis','analysis','analysis','analysis','change']);
  assert.equal(resolveComposerMode('question', 'architect'), 'ask_agent');
  assert.equal(resolveComposerMode('ask_agent'), 'question');
  assert.equal(resolveComposerMode('focused_analysis'), 'team_delegation');
  assert.equal(resolveComposerMode('team_delegation', 'architect'), 'focused_analysis');
  assert.equal(resolveComposerMode('requirement_change','architect'), 'requirement_change');
  assert.equal(resolveComposerMode('compare_options'), 'compare_options');
  assert.equal(resolveComposerMode('request_second_opinion'), 'request_second_opinion');
});

test('the default picker shows callable session participants once and leaves other experts to the explicit action', () => {
  const architect = { role: 'architect', name: '技术架构师' };
  const researcher = { role: 'research', name: '用户研究员' };
  const roles = [architect, researcher, architect];
  const participants = new Set(['host', 'reviewer', 'architect']);
  assert.deepEqual(selectableRoles(roles, participants, '', false), [architect]);
  assert.deepEqual(selectableRoles(roles, participants, 'research', false), [architect, researcher]);
  assert.deepEqual(selectableRoles(roles, participants, '', true, 'architect'), [researcher]);
});
