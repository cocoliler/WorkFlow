import assert from 'node:assert/strict';
import test from 'node:test';
import { workingDraftPresentation } from '../src/workingDraftPresentation.ts';

const legacy = { content: { positioning: 'asm-1 API open seq7 不得共享', assumptions: ['旧版'] }, source_seqs: [6, 2, 6] };

test('legacy text stays literal and source order is stable', () => {
  const result = workingDraftPresentation(legacy);
  assert.equal(result.positioning, legacy.content.positioning);
  assert.equal(result.assumption, undefined);
  assert.deepEqual(result.sources, [6, 2]);
  assert.deepEqual(legacy.source_seqs, [6, 2, 6]);
});

for (const count of [0, 1, 3]) {
  test(`counter v2 prioritizes all ${count} blockers without mutating the full list`, () => {
    const blocking = Array.from({ length: count }, (_, i) => ({ category: 'blocking', question_id: String(i), question: '同文' }));
    const shared = { category: 'important', question_id: 'a', question: '是否需要多人共享同一计数？' };
    const refresh = { category: 'important', question_id: 'b', question: '刷新后是否保留数值？' };
    const content = {
      positioning: { text: '用户打开网页即可查看数值，并通过加减按钮调整计数。' },
      assumptions: [{ text: ' ' }, { text: '每位访问者独立计数。', status: 'assumed' }],
      open_questions: [shared, { category: 'deferred' }, ...blocking, refresh],
    };
    const draft = { ...legacy, revision: 2, source_seqs: [1,2,3,4,5,6], working_draft: { content } };
    const original = structuredClone(draft);
    const result = workingDraftPresentation(draft);
    assert.equal(result.positioning, content.positioning.text);
    assert.equal(result.assumption, content.assumptions[1]);
    assert.deepEqual(result.questions, [...blocking, ...[shared, refresh].slice(0, Math.max(0, 2-count))]);
    assert.equal(result.remaining, Math.min(count, 2));
    assert.deepEqual(draft, original);
  });
}
