import assert from 'node:assert/strict';
import test from 'node:test';
import { agentTeam, mergeHistory, sessionTitle } from '../src/sidebarModel.ts';

test('session titles prefer supplied draft names, then explicit names or the first request clause', () => {
  assert.equal(sessionTitle('名称：上线检查。首版有审批。', '上线核对工作台'), '上线核对工作台');
  assert.equal(sessionTitle('项目名称：园区预约。目标是避免冲突。'), '园区预约');
  assert.equal(sessionTitle('我想做一个简单的学生选课系统，支持退选。'), '学生选课系统');
  assert.equal(sessionTitle('   '), '未命名协作');
});

test('the selected session is shown once with current status and persisted metadata', () => {
  const row = { id: '1', title: '历史标题', updated_at: '2026-11-30', status: 'discussing' };
  assert.deepEqual(mergeHistory([row], { id: '1', title: '备用标题', status: 'reviewing' }),
    [{ ...row, status: 'reviewing' }]);
  assert.deepEqual(mergeHistory([], row), [row]);
});

test('actual team order is stable, and active work is not overwritten by old directed attempts', () => {
  const member = (role, status) => ({role, status, attempt_no: 1});
  const directed = (target_role, execution_status, focus_seq, input_version = 2) =>
    ({target_role, execution_status, focus_seq, input_version});
  const roles = agentTeam({
    input_version: 2,
    participants: [member('reviewer', 'succeeded'), member('architect', 'running'),
      member('user', 'done'), member('host', 'done'), member('product','done')],
    directed_tasks: [directed('architect', 'FAILED', 7), directed('research', 'FAILED', 9, 1),
      directed('product', 'RUNNING', 12), directed('product', 'QUEUED', 15), directed('new-role', 'QUEUED', 16),
      directed('reviewer', 'STALE', 17)],
  });
  assert.deepEqual(roles.map(({role, status}) => [role, status]), [['host','done'],['product','running'],
    ['architect','running'],['new-role','queued'],['reviewer','stale']]);
});
