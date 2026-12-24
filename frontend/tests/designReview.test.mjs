import assert from 'node:assert/strict';
import test from 'node:test';
import { revisionProposal, needsAutomaticCheck, answerSelection, gapReviewItem, groupReviewItems, reviewQuestion, reviewOption } from '../src/designReview.ts';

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

import { reviewGate, reviewTitle } from '../src/designReview.ts';

test('签收后的下一步随当前版本的工程报告和评审结果变化', () => {
  const signed = { signed: true, handoff_ready: false, report_id: null, blockers: [] };
  assert.equal(reviewGate(false, signed).recovery, 'check');
  assert.equal(reviewGate(false, {...signed, review_accepted: false}).recovery, 'revise');
  const checked = {...signed, report_id: 'new', blockers: [{ description: '目标平台待确认', target_object_refs: [] }]};
  assert.equal(reviewGate(false, checked).recovery, 'revise');
  assert.equal(reviewGate(false, checked).label, '');
  assert.equal(reviewGate(false, {...checked, handoff_ready: true}).recovery, undefined);
  assert.equal(reviewGate(true, {...checked, signed: false}).recovery, undefined);
});
test('工程报告独立于浅检查，不能绕过签收门禁', () => {
  const gap = {gap_id: 'g', description: 'Windows + APK', target_object_refs: ['delivery_requirements']};
  const status = {report_id: 'r', signed: false, blockers: [gap, gap], handoff_ready: false};
  assert.equal(reviewGate(true, status).blockers.length, 1);
  assert.equal(reviewGate(true, status).label, '仅签收规格');
  assert.equal(reviewGate(false, status).label, '');
  assert.equal(reviewGate(true, undefined, true).title, '检查未完成，可重试');
  assert.equal(reviewGate(true, {...status, signed: true}).label, '');
  assert.equal(reviewGate(true, {...status, blockers: []}).title, '规格可签收 · 工程预检通过');
  assert.equal(reviewGate(false, {...status, signed: true, handoff_ready: true}).title, '已签收 · 可交接');
  assert.deepEqual(reviewGate(false, {...status, signed: true, handoff_ready: true}).blockers, []);
});

import { automaticDepth } from '../src/designReview.ts';
test('自动检查只使用当前版本的前端策略', () => {
  assert.equal(automaticDepth('working_draft'), 'outline');
  assert.equal(automaticDepth('candidate'), 'structured');
});

import { semanticSummary } from '../src/designReview.ts';
test('复核描述区分抽查、无适用对象、未完成与旧报告', () => {
  const obs = {scope:'@semantic', outcome:'pass', targets:['a','b'], rule:{detection_method:'semantic'}};
  const result = {semantic_status:'complete', observations:[obs]};
  assert.match(semanticSummary(result), /覆盖范围未知/);
  assert.match(semanticSummary({...result,semantic_total:30,semantic_reused:1}), /未调用模型。已复核 2 \/ 30 个对象，所选范围内未发现新风险/);
  assert.match(semanticSummary({...result,observations:[{...obs,outcome:'not_applicable'}]}), /没有适用/);
  assert.match(semanticSummary({semantic_status:'failed',semantic_error:'timeout'}), /未完成.*超时/);
});


test('revision source follows the review, independently of supplementary input', () => {
  for (const note of ['', '保留本地导出']) {
    assert.deepEqual(revisionProposal('revise', 'r3', false, note), {
      source: 'review_remediation', reviewId: 'r3', description: note || '按本版评审意见修订',
    });
  }
  assert.equal(revisionProposal('revise', undefined, false, '补充'), null);
  assert.equal(revisionProposal('pass', 'r2', false, '修改').reviewId, undefined);
  assert.equal(revisionProposal('pass', 'r2', false, '修改').source, 'candidate_revision');
  assert.equal(revisionProposal('revise', 'r2', true, '重开').source, 'candidate_revision');
});


test('暂停或失效时，共识规格与审查卡都以当前会话为准', () => {
  assert.equal(reviewTitle(reviewGate(false), '已暂停'), '已暂停');
  assert.equal(reviewTitle(reviewGate(false), '待处理评审问题'), '待处理评审问题');
  assert.equal(reviewTitle(reviewGate(true), '待签收'), '工程尚未检查');
  assert.equal(reviewTitle(undefined, '修订中'), '修订中');
});
