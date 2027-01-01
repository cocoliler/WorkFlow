import assert from 'node:assert/strict';
import test from 'node:test';
import { acceptanceHeadline, acceptanceTone, layerFailureText, layerStatusText, layerTone,
  repairTaskTarget, repairTaskTone } from '../src/execution/acceptanceView.ts';
import { assemblyPhase } from '../src/execution/runEvents.ts';

test('acceptance headline and tones reflect passed, skipped and failed layers', () => {
  const passed = { status: 'PASSED', layers: [], skipped_layers: ['L5'] };
  assert.equal(acceptanceTone(passed), 'ok');
  assert.match(acceptanceHeadline(passed), /五层验收通过/);
  assert.match(acceptanceHeadline(passed), /L5 已跳过/);
  const failed = { status: 'FAILED', layers: [], failed_layer: 'L4', failed_layers: ['L4'] };
  assert.equal(acceptanceTone(failed), 'bad');
  assert.equal(acceptanceHeadline(failed), '验收未通过 · 失败层级 L4');
  assert.equal(acceptanceHeadline(null), '');
});

test('layer status labels, tones and failure codes are rendered consistently', () => {
  assert.equal(layerStatusText('PASS'), 'PASS');
  assert.equal(layerStatusText('N/A'), '不适用');
  assert.equal(layerStatusText('SKIPPED'), '已跳过');
  assert.equal(layerTone('PASS'), 'ok');
  assert.equal(layerTone('FAIL'), 'bad');
  assert.equal(layerTone('N/A'), undefined);
  assert.equal(layerTone('SKIPPED'), undefined);
  assert.equal(layerFailureText({ id: 'L4', status: 'FAIL', failures: [{ code: 'L4_SERVICE_API_FAILED', message: '' }] }),
    ' · L4_SERVICE_API_FAILED');
  assert.equal(layerFailureText({ id: 'L1', status: 'PASS', failures: [] }), '');
});

test('repair task target falls back from module to node to global', () => {
  const base = { task_id: 'repair-2-1', attempt: 2, layer: 'L4', status: 'OPEN', code: 'API_ENDPOINT_ERROR',
    reason: 'POST /api/orders 500' };
  assert.equal(repairTaskTarget({ ...base, module: 'api', node_id: 'n1' }), 'api');
  assert.equal(repairTaskTarget({ ...base, module: null, node_id: 'n1' }), 'n1');
  assert.equal(repairTaskTarget({ ...base, module: null, node_id: null }), '全局');
  assert.equal(repairTaskTone('RESOLVED'), 'ok');
  assert.equal(repairTaskTone('FAILED'), 'bad');
  assert.equal(repairTaskTone('OPEN'), undefined);
});

test('new acceptance and repair events map to meaningful assembly phases', () => {
  const event = type => ({ type });
  assert.equal(assemblyPhase([event('assembly.started'), event('assembly.imports.completed')]),
    '模块导入与接口检查已完成');
  assert.equal(assemblyPhase([event('assembly.service.completed')]), '服务启动与 API 集成测试已完成');
  assert.equal(assemblyPhase([event('repair.started')]), '正在执行自动修复任务');
  assert.equal(assemblyPhase([event('regression.completed')]), '全量回归测试已完成');
  assert.equal(assemblyPhase([event('acceptance.completed')]), '五层验收已完成');
});
