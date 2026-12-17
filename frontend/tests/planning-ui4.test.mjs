import assert from 'node:assert/strict';
import test from 'node:test';
import { compareTasks } from '../src/planning/change-model.ts';
import { coverageLabel, diagnosticTasks, freezeReasons, requirementLinks, resolveCriticalAssumption } from '../src/planning/review-model.ts';

test('review comparison uses task identity and shows added, removed and edited fields', () => {
  const row = (id, name) => ({ task_id:id, name, dependencies:[] });
  const changes = compareTasks([row('A','Before'),row('B','Removed')], [row('C','Added'),row('A','After')]);
  assert.deepEqual(changes.map(change => [change.task_id,change.kind]), [['A','updated'],['B','removed'],['C','added']]);
  assert.deepEqual(changes[0].fields,['name']);
  assert.deepEqual(compareTasks([row('A','Same'),row('B','Same')],[row('B','Same'),row('A','Same')]),[]);
});

test('traceability keeps task reference separate from coverage conclusions', () => {
  const tasks = [{task_id:'A',source_requirement_ids:['R1']},{task_id:'B',source_requirement_ids:['R2']}];
  const packages = [{id:'P',task_ids:['A']},{id:'Q',task_ids:[],requirement_ids:['R1']}];
  assert.deepEqual(requirementLinks('R1',tasks,packages).packages.map(row=>row.id),['P','Q']);
  assert.equal(coverageLabel('R1',{covered_ids:[],uncovered_ids:['R1']}),'未覆盖');
  assert.equal(coverageLabel('R2',{covered_ids:[],uncovered_ids:['R1']}),'无覆盖结论');
});

test('diagnostic location uses real edges and explicit task indices, and never guesses project paths', () => {
  const tasks = [{task_id:'A'},{task_id:'B'}];
  assert.deepEqual(diagnosticTasks({path:'/tasks/1/inputs',edges:[{source:'A',target:'B'}]},tasks),['A','B']);
  assert.deepEqual(diagnosticTasks({path:'/tasks/12'},tasks),[]);
  assert.deepEqual(diagnosticTasks({path:'/tasks/0/inputs'},tasks),['A']);
  assert.deepEqual(diagnosticTasks({path:'/workflow/nodes/1'},tasks),[]);
});

test('freeze requires current server checks and the version-specific human decisions', () => {
  const base = {canFreeze:true,dirty:false,stale:false,valid:true,questions:0,
    assumptions:[{id:'low',impact:'low'}],accepted:['low'],incremental:true,reviewed:true};
  assert.deepEqual(freezeReasons(base),[]);
  assert.equal(freezeReasons({...base,accepted:['old'],reviewed:false}).length,2);
  assert.equal(freezeReasons({...base,canFreeze:undefined}).length,1);
  assert.equal(freezeReasons({...base,canFreeze:false}).length,1);
  assert.equal(freezeReasons({...base,dirty:true,stale:true}).length,2);
});

test('critical assumption resolution changes only the selected assumption and preserves the task', () => {
  const proposal = { tasks: [
    { task_id:'A', assumptions:[{id:'keep',text:'keep',impact:'low'}] },
    { task_id:'B', assumptions:[{id:'confirm',text:'confirm',impact:'critical'}] },
  ] };
  const resolved = resolveCriticalAssumption(proposal, {
    code:'CRITICAL_ASSUMPTION', path:'/tasks/1/assumptions/0', message:'confirm',
  });
  assert.equal(resolved.assumption.id, 'confirm');
  assert.equal(resolved.proposal.tasks[1].assumptions[0].impact, 'low');
  assert.equal(resolved.proposal.tasks[0].assumptions[0].impact, 'low');
  assert.notEqual(resolved.proposal, proposal);
  assert.equal(resolveCriticalAssumption(proposal, {
    code:'DUPLICATE_ID', path:'/tasks/1/assumptions/0', message:'wrong issue',
  }), null);
});
