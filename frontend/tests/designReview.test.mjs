import assert from 'node:assert/strict';
import test from 'node:test';
import { needsAutomaticCheck, answerSelection, gapReviewItem, groupReviewItems, reviewQuestion, reviewOption } from '../src/designReview.ts';

test('the counter review groups repeated invalid references and retains each source', () => {
  const rows = [
    ['relations.invalid', 'REQUIRED', '加一 → counter（归属）'],
    ['relations.invalid', 'REQUIRED', '重置 → counter（归属）'],
    ['scope.overlap', 'NEEDS_USER', '重置后是否保留历史？'],
    ['quality.copy', 'RECOMMENDED', '可简化按钮文案'],
  ];
  const groups = groupReviewItems(rows.map(([rule, priority, source], index) => ({
    ...gapReviewItem(rule, priority, source, String(index)), source,
  })));
  assert.deepEqual(groups.map(group => [group.category, group.items.length]), [
    ['repair', 2], ['confirm', 1], ['advice', 1],
  ]);
  assert.equal(groups[0].label, '存在失效引用');
  assert.deepEqual(groups[0].items.map(row => row.source), ['加一 → counter（归属）', '重置 → counter（归属）']);
});

test('different roots and ambiguous references keep their own entries', () => {
  const rows = ['加一 → counter（归属）', '加一 → counter（依赖）', '重置 → storage（归属）',
    '基线包含无效的结构化关系', '基线包含无效的结构化关系'];
  assert.equal(groupReviewItems(rows.map((row, index) => gapReviewItem('relations.invalid', 'REQUIRED', row, String(index)))).length, 5);
  const sameQuestion = ['a', 'b'].map(id => gapReviewItem('scope.overlap', 'NEEDS_USER', '是否保留历史？', id, ['counter']));
  assert.equal(groupReviewItems(sameQuestion).length, 2);
});

test('the confirmation preview keeps the decision, conflict and impact while removing technical prose', () => {
  const raw = '复核 v4：REQ-a9a8ad182de6-6 仍 priority=must。当前规格对刷新行为有两处不同描述。'
    + '刷新页面后，计数器应该恢复为 0，还是保留当前数值？此决定影响后续任务规划。';
  assert.deepEqual(reviewQuestion(raw), {
    title: '',
    prompt: '刷新页面后，计数器应该恢复为 0，还是保留当前数值？',
    context: '当前规格对刷新行为有两处不同描述。',
    impact: '此决定影响后续任务规划。',
  });
  assert.equal(reviewOption('保留数值；source_map: [1]'), '保留数值；');
  assert.equal(reviewQuestion('content.requirements 仍需更新。').title, '确认待定事项');
});

test('重新进入时复用同版有效报告，换版和过期重新检查', () => {
  const report = { draft_id: 'v1', stale: false };
  assert.equal(needsAutomaticCheck(report, 'v1'), false);
  assert.equal(needsAutomaticCheck(report, 'v2'), true);
  assert.equal(needsAutomaticCheck({ ...report, stale: true }, 'v1'), true);
  assert.equal(needsAutomaticCheck(undefined, 'v1'), true);
});

test('清空回答只取消对应项目', () => {
  const selected = answerSelection(['a'], 'b', '明确结果');
  assert.deepEqual(answerSelection(selected, 'b', '  '), ['a']);
  assert.deepEqual(answerSelection(selected, 'b', '更改'), ['a', 'b']);
});
