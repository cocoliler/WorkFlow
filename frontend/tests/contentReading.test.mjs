import assert from 'node:assert/strict';
import test from 'node:test';
import { groupedClarificationAnswers, legacyClarificationAnswers, legacyClarificationQuestions } from '../src/clarificationReading.ts';
import { messagePreview } from '../src/messagePreview.ts';

test('historical records preserve matching question numbers, multiline answers and exact equality', () => {
  const text = '1. 保留哪些范围？\n回答：原样保留\n含验证条件\n\n2. 是否增加范围？\n回答：不同意\n\n3. 怎样处理例外？\n回答：原样保留\n含验证条件';
  const records = legacyClarificationAnswers(text);
  assert.deepEqual(records.map(record => record.question), ['保留哪些范围？', '是否增加范围？', '怎样处理例外？']);
  assert.deepEqual(groupedClarificationAnswers(records), [
    { answer: '原样保留\n含验证条件', numbers: [1, 3] }, { answer: '不同意', numbers: [2] },
  ]);
  assert.equal(legacyClarificationAnswers(text.replace('3. 怎样', '4. 怎样')).length, 0);
  assert.equal(legacyClarificationAnswers('这是用户的普通回复').length, 0);
  assert.equal(groupedClarificationAnswers([{answer: '同意'}, {answer: '同意 ' }]).length, 2);
});

test('legacy questions only separate on the original question delimiter with question endings', () => {
  assert.deepEqual(legacyClarificationQuestions('是否保存？；失败时怎样处理？'), ['是否保存？', '失败时怎样处理？']);
  assert.deepEqual(legacyClarificationQuestions('补充背景；是否保存？'), []);
});

test('a Markdown preview retains trailing link definitions and a complete code block', () => {
  const source = '## 推荐方案\n\n[依据][ref]\n\n下一步\n\n[ref]: https://example.com';
  assert.equal(messagePreview(source, 0), '## 推荐方案\n\n[依据][ref]\n\n[ref]: https://example.com');
  assert.equal(messagePreview('```json\n{"seq": 12}\n```\n\n解释', 0), '```json\n{"seq": 12}\n```');
});

test('clarification keeps concrete choices and never presents a generic answer as a decision', async () => {
  const { clarificationOptions } = await import('../src/clarificationReading.ts');
  const q = '刷新后计数归零还是保留？';
  assert.deepEqual(clarificationOptions(q, ['保留读数', '归零']), ['保留读数', '归零']);
  assert.equal(clarificationOptions(q).length, 2);
  assert.deepEqual(clarificationOptions('冲突按谁的版本处理？', ['沿用讨论中已确认的信息，继续推进']), []);
  assert.deepEqual(clarificationOptions('谁有权撤销付款？'), []);
});
