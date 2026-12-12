import assert from 'node:assert/strict';
import test from 'node:test';
import { discussionArtifact, discussionBudgetError, groupDiscussionMessages, timelineEntries, visibleMessages, workingDraftStatus } from '../src/discussionTimeline.ts';

const message = (seq, role, kind, text = '', round_no = 1) => ({ seq, role, kind, text, round_no });

test('display modes preserve the source records and a referenced item can be revealed', () => {
  const messages = [
    message(1, 'user', 'user_input'), message(2, 'architect', 'statement'),
    message(3, 'host', 'decision', '点名回应：architect'), message(4, 'challenger', 'challenge'),
    message(5, 'host', 'decision', '采纳方案 A'), message(6, 'host', 'integration'),
    message(7, 'reviewer', 'review'), message(8, 'reviewer', 'clarification'),
  ];
  assert.deepEqual(visibleMessages(messages, 'compact', null).map(({ seq }) => seq), [1, 4, 5, 6, 7, 8]);
  assert.deepEqual(visibleMessages(messages, 'compact', 2).map(({ seq }) => seq), [1, 2, 4, 5, 6, 7, 8]);
  assert.equal(visibleMessages(messages, 'standard', null), messages);
  assert.equal(visibleMessages(messages, 'detailed', null), messages);
  assert.equal(messages.length, 8);
});

test('execution events group only when their role, round and adjacency match', () => {
  const entries = timelineEntries([
    message(1, 'host', 'system'), message(2, 'host', 'system'),
    message(3, 'host', 'system', '', 2), message(4, 'architect', 'system', '', 2),
    message(5, 'host', 'decision', '采纳方案 A'), message(6, 'host', 'integration'),
  ]);
  assert.deepEqual(entries.map((entry) => entry.type), ['Progress', 'Progress', 'Progress', 'Decision', 'Summary']);
  assert.deepEqual(entries[0].messages.map(({ seq }) => seq), [1, 2]);
});

test('compact mode shows specialist findings and requested analysis', () => {
  const messages = [
    message(1, 'product', 'statement'),
    { ...message(2, 'architect', 'statement'), issue_ids: ['I-1'] },
    { ...message(3, 'designer', 'statement'), task_id: 's:analysis:9' },
  ];
  assert.deepEqual(visibleMessages(messages, 'compact', null).map(({ seq }) => seq), [2, 3]);
});

test('compact mode preserves the Host agenda that anchors the working draft', () => {
  const agenda = message(2, 'host', 'agenda', '已生成工作草稿', 0);
  assert.deepEqual(visibleMessages([agenda, message(3, 'product', 'statement')], 'compact', null), [agenda]);
});

test('working draft lifecycle is derived from backend task and session state', () => {
  const starting = { status: 'clarifying', waiting_for: 'host_agenda', participants: [{ role: 'host', status: 'running' }] };
  assert.equal(workingDraftStatus(starting), '正在生成');
  assert.equal(workingDraftStatus({ ...starting, participants: [{ role: 'host', status: 'failed' }] }), '生成失败');
  const draft = { initial_draft: { revision: 1 }, status: 'discussing', waiting_for: 'role_results', phase: 'statements' };
  assert.equal(workingDraftStatus({ ...draft, participants: [] }), '专业审查中');
  assert.equal(workingDraftStatus({ ...draft, participants: [{ role: 'architect', status: 'failed' }] }), '后续讨论有执行失败，草稿已保留');
  assert.equal(workingDraftStatus({ ...draft, status: 'reviewing' }), '候选稿正接受独立评审');
  assert.equal(workingDraftStatus({ ...draft, status: 'paused' }), '讨论已暂停');
  assert.equal(workingDraftStatus({ ...draft, status: 'awaiting_confirmation', waiting_for: 'user_input' }), '等待用户确认');
  assert.equal(workingDraftStatus({ ...draft, status: 'clarifying', waiting_for: 'user_input' }), '等待用户补充');
});

test('ordinary answers remain visible in compact mode without relying on a task ID pattern', () => {
  const entries = [
    { seq: 1, role: 'user', kind: 'user_input', substantive: false, interaction_type: 'question' },
    { seq: 2, role: 'architect', kind: 'statement', substantive: false, interaction_type: 'question', reply_to_seq: 1 },
    { seq: 3, role: 'architect', kind: 'statement' },
  ];
  assert.deepEqual(visibleMessages(entries, 'compact', null).map((message) => message.seq), [1, 2]);
});

test('a pending draft stays separate from a signed artifact', () => {
  const draft = { draft_id: 'd1', version: 1, content: {} };
  const session = { active_draft: draft, drafts: [{ draft_id: 'd1', signed: false }], status: 'awaiting_confirmation' };
  assert.equal(discussionArtifact(session).signed, false);
  assert.equal(discussionArtifact({ ...session, status: 'completed' }).signed, true);
  assert.equal(discussionArtifact(null), null);
});

test('progress does not merge distinct tasks, topics, or failure records', () => {
  const active = { ...message(1, 'host', 'system', '执行任务'), task_id: 'a', topic_id: 'T1' };
  const entries = timelineEntries([active, { ...active, seq: 2, task_id: 'b' },
    { ...active, seq: 3, task_id: 'b', topic_id: 'T2' }, { ...active, seq: 4, text: '执行超时' }]);
  assert.deepEqual(entries.map(entry => entry.type), ['Progress', 'Progress', 'Progress', 'Message']);
  assert.deepEqual(visibleMessages([entries[3].message], 'compact', null).map(item => item.seq), [4]);
});

test('round and topic grouping preserves order and lets untagged replies stay with their round', () => {
  const first = { ...message(1, 'host', 'agenda'), topic_id: 'T1' };
  const groups = groupDiscussionMessages([first, message(2, 'user', 'user_input'),
    { ...first, seq: 3, topic_id: 'T2' }, { ...first, seq: 4, round_no: 2 }]);
  assert.deepEqual(groups.map(group => [group.round, group.topic, group.messages.map(item => item.seq)]),
    [[1, 'T1', [1, 2]], [1, 'T2', [3]], [2, 'T1', [4]]]);
});

test('budget errors distinguish token and call limits from validation failures', () => {
  assert.equal(discussionBudgetError('discussion_budget_exhausted'), '会话剩余 token 不足');
  assert.equal(discussionBudgetError('discussion_call_budget_exhausted'), '会话模型调用次数已用完');
  assert.equal(discussionBudgetError('invalid_output'), null);
  assert.equal(discussionBudgetError(null), null);
});
