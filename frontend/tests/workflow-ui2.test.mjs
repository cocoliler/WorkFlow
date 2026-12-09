import assert from 'node:assert/strict';
import test from 'node:test';
import { performance } from 'node:perf_hooks';
import { dependencyFocus, engineeringTaskKind, findTask, relationTarget, scopedRelations, zoomDetail } from '../src/planning/workflow-relations.ts';
import { layeredPositions, workflowNodeSize } from '../src/planning/workflow.ts';

const node = (id, type = 'task') => ({ node_id: id, type, name: '工程任务 ' + id, config: {}, task_refs: type === 'task' ? [id] : [] });
const control = (a, b) => ({ source_node_id: a, source_port: 'out', target_node_id: b, target_port: 'in' });
const binding = (a, b) => ({ binding_id: a, source: { kind: 'node_output', node_id: a, field: 'deliverable' },
  target: { node_id: b, field: 'input-1' } });
const issue = { path: '/modules/M/data_bindings/0/source', code: 'BINDING_OUTPUT', message: '产物不存在' };

test('separates overview, control and data edges and targets validation paths in scope', () => {
  const nodes = [node('a'), node('b')];
  const bindings = [binding('a', 'b'), binding('external', 'b'), {
    binding_id: 'spec', source: { kind: 'spec_field', pointer: '/requirements/0' }, target: { node_id: 'a', field: 'in' },
  }];
  const main = scopedRelations('main', nodes, [control('a', 'b')], [], true, []);
  const module = scopedRelations('M', nodes, [control('a', 'b')], bindings, false, [issue]);
  assert.equal(main[0].kind, 'overview');
  assert.deepEqual(module.map(edge => edge.kind), ['control', 'data']);
  assert.equal(module[1].from, 'deliverable');
  assert.deepEqual(module[1].issues, [issue]);
  assert.equal(relationTarget(issue.path, 'M', nodes), module[1].id);
  assert.equal(relationTarget('/modules/M/nodes/1/config', 'M', nodes), 'b');
  assert.equal(relationTarget('/modules/other/nodes/1', 'M', nodes), null);
  assert.equal(relationTarget('/modules/M/data_bindings/1/source', 'M', nodes, [], bindings), 'b');
});

test('direct and transitive traversal keeps upstream and downstream independent', () => {
  const nodes = ['a','b','c','d','unrelated','branch'].map(id => node(id));
  const edges = scopedRelations('main', nodes, [control('a','b'), control('b','c'), control('c','d'),
    control('a','branch')], [binding('a','b')], false, []);
  assert.deepEqual([...dependencyFocus(edges,'c',false).nodes].sort(), ['b','c','d']);
  assert.deepEqual([...dependencyFocus(edges,'c',true).nodes].sort(), ['a','b','c','d']);
  assert.equal(dependencyFocus(edges,'c',true).edges.size, 4);
  const cycle = scopedRelations('main', nodes, [control('a','b'),control('b','a')], [], false, []);
  assert.equal(dependencyFocus(cycle,'a',true).edges.size, 2);
});

test('task navigation resolves real task references, not a package or runtime card ID', () => {
  const def = { nodes: [node('shared', 'subflow'), node('runtime', 'llm')], modules: [
    { module_id: 'M', nodes: [{ ...node('projected'), task_refs: ['shared'] }] },
  ] };
  assert.deepEqual(findTask(def, 'shared'), { scope: 'M', nodeId: 'projected' });
  assert.equal(findTask(def, 'runtime'), null);
});

test('engineering verification and review are presentation roles for real task metadata', () => {
  assert.equal(engineeringTaskKind({category:'development',stage:'verification'}), 'verification');
  assert.equal(engineeringTaskKind({category:'audit',stage:'build'}), 'review');
  assert.equal(engineeringTaskKind({category:'development',stage:'build'}), null);
});

test('semantic zoom changes presentation tier at deterministic viewport thresholds', () => {
  assert.deepEqual([.25,.479,.48,1,1.05,1.5].map(zoomDetail), ['low','low','normal','normal','high','high']);
  assert.deepEqual(workflowNodeSize(node('begin','start')), { width: 138, height: 52 });
});

test('10/30/60/100 task layout stays stable and focus covers a branched graph', (t) => {
  for (const count of [10,30,60,100]) {
    const nodes = Array.from({length:count}, (_, n) => node('T'+n));
    const edges = nodes.flatMap((row, n) => n < 5 ? [] : [control('T'+(n-5), row.node_id),
      ...(n % 5 ? [control('T'+(n-6), row.node_id)] : [])]);
    const relations = scopedRelations('main', nodes, edges, [], false, []);
    const started = performance.now();
    for (let sample = 0; sample < 25; sample++) {
      const positions = layeredPositions(nodes, edges);
      assert.equal(new Set(Object.values(positions).map(({x,y}) => x+':'+y)).size, count);
      assert.ok(edges.every(edge => positions[edge.source_node_id].x < positions[edge.target_node_id].x));
      assert.ok(dependencyFocus(relations, 'T'+(count-1), true).nodes.size > 1);
    }
    t.diagnostic(count + ' tasks, layout + focus mean ' + ((performance.now()-started)/25).toFixed(2) + ' ms');
  }
});
