import assert from 'node:assert/strict';
import test from 'node:test';
import { formatUsd, modelUsageCost, usageSummaryText } from '../src/execution/runEvents.ts';

const event = (payload) => ({ type: 'model.completed', payload });

test('model usage cost only reads valid non-negative completed numbers', () => {
  assert.equal(modelUsageCost(event({ estimated_cost_usd: 0.0123 })), 0.0123);
  assert.equal(modelUsageCost(event({ estimated_cost_usd: 0 })), 0);
  assert.equal(modelUsageCost(event({ estimated_cost_usd: -1 })), null);
  assert.equal(modelUsageCost(event({ estimated_cost_usd: '0.1' })), null);
  assert.equal(modelUsageCost(event({ estimated_cost_usd: Number.NaN })), null);
  assert.equal(modelUsageCost({ type: 'tool.completed', payload: { estimated_cost_usd: 0.1 } }), null);
});

test('formatUsd keeps tiny estimates readable and clamps invalid input', () => {
  assert.equal(formatUsd(0), '$0.0000');
  assert.equal(formatUsd(0.00042), '$0.00042');
  assert.equal(formatUsd(0.01234), '$0.0123');
  assert.equal(formatUsd(1.239), '$1.24');
  assert.equal(formatUsd(-1), '$0.00');
  assert.equal(formatUsd(Number.POSITIVE_INFINITY), '$0.00');
});

test('run usage summary shows calls, split tokens and estimated cost', () => {
  assert.equal(usageSummaryText(null), '');
  assert.equal(usageSummaryText({ model_calls: 0, input_tokens: 0, output_tokens: 0, total_tokens: 0,
    estimated_cost_usd: 0 }), '');
  const text = usageSummaryText({ model_calls: 3, input_tokens: 1400, output_tokens: 300, total_tokens: 1700,
    estimated_cost_usd: 0.0234 });
  assert.match(text, /3 次模型调用/);
  assert.match(text, /输入 1400 \/ 输出 300 token/);
  assert.match(text, /估算成本 \$0\.0234/);
});
