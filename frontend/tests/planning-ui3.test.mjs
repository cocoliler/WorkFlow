import assert from 'node:assert/strict';
import test from 'node:test';
import { canApplyPreview, changedFields, listDelta } from '../src/planning/change-model.ts';
import { groupActivity, mergeEvents } from '../src/planning/activity-model.ts';

test('semantic diff identifies task fields and preserves duplicate item changes', () => {
  assert.deepEqual(changedFields({name:'alpha', dependencies:['A']}, {name:'alpha', dependencies:['B']}), ['dependencies']);
  assert.deepEqual(listDelta(['条件 A','条件 A','条件 B'], ['条件 B','条件 C','条件 A']),
    {removed:['条件 A'], added:['条件 C'], reordered:false});
  assert.equal(listDelta(['one','two'], ['two','one']).reordered, true);
});

test('proposal approval is bound to draft revision and exact assistant target', () => {
  const preview = {can_apply:true, base_revision:4, target_kind:'task', target_id:'A'};
  assert.equal(canApplyPreview(preview,4,'task','A'), true);
  assert.equal(canApplyPreview(preview,5,'task','A'), false);
  assert.equal(canApplyPreview(preview,4,'task','B'), false);
  assert.equal(canApplyPreview(preview,4,'package','A'), false);
  assert.equal(canApplyPreview({...preview,can_apply:false},4,'task','A'), false);
});

test('paged activity deduplicates by event id without collapsing parallel package events', () => {
  const event = (id, phase, unit, state) => ({event_id:id,event_type:'planning.stage',payload:{phase,unit,state}});
  const a = event('1','modules','A','started');
  const b = event('2','modules','B','started');
  const aDone = event('3','modules','A','validated');
  const fixing = event('4','repair','B','repairing');
  const bDone = event('5','repair','B','validated');
  const result = mergeEvents([a,b], [b,aDone,aDone,fixing,bDone]);
  assert.equal(result.length,5);
  const groups = groupActivity(result,{A:'Core',B:'Audit'});
  assert.deepEqual(groups.map(group => group.phase),['modules','repair']);
  assert.deepEqual(groups[0].rows.map(row => row.label),['Core · 开始处理','Audit · 开始处理','Core · 校验通过']);
  assert.equal(groups[1].rows[0].label,'Audit · 开始定向修复');
});

test('terminal history distinguishes failed, canceled and waiting for real user input', () => {
  const terminal = (id,status) => ({event_id:id,event_type:'planning.finished',payload:{status}});
  assert.deepEqual(['FAILED','CANCELED','NEEDS_INPUT'].map(status =>
    groupActivity([terminal(status,status)],{})[0].title),['规划失败','规划已取消','等待补充信息']);
});
