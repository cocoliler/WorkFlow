import assert from 'node:assert/strict';
import test from 'node:test';
import { messagePreview } from '../src/messagePreview.ts';

test('early previews preserve a complete paragraph or Markdown block', () => {
  const natural = '这是一段没有句号但必须完整保留的原文'.repeat(35);
  const table = '| 事项 | 条件 |\n| --- | --- |\n| 审查 | 通过 |'.replaceAll('\\n', '\n');
  const code = '```text\n' + '不可截断'.repeat(220) + '\n```';
  for (const block of [natural, table, code]) {
    assert.equal(messagePreview(block + '\n\n' + '其余分析。'.repeat(110)), block);
  }
  assert.equal(messagePreview(natural), natural);
  assert.equal(messagePreview('简短消息'), '简短消息');
  assert.equal(messagePreview('中等长度的消息。'.repeat(44)), '中等长度的消息。'.repeat(44));
});
