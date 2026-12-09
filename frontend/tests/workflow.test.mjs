import assert from 'node:assert/strict';
import test from 'node:test';
import {
  MAIN, graphEdges, layoutKey, layeredPositions, readinessLabel, resolvePositions, savedViewport, scopeGraph,
} from '../src/planning/workflow.ts';

const node = (id, type = 'task', extra = {}) => ({ node_id: id, type, name: id, config: {}, ...extra });
const edge = (source, target) => ({ source_node_id: source, target_node_id: target, source_port: 'result', target_port: 'in' });

const definition = {
  workflow_id: 'w1', revision: 1, workflow_type: 'software_development',
  nodes: [node('start', 'start'), node('mod-build', 'subflow'), node('end', 'end')],
  edges: [edge('start', 'mod-build'), edge('mod-build', 'end')],
  modules: [{
    module_id: 'mod-build', name: '构建', nodes: [node('start', 'start'), node('T1'), node('end', 'end')],
    edges: [edge('start', 'T1'), edge('T1', 'end')],
  }],
};

test('layout keys are scoped so module nodes never share coordinates with the main graph', () => {
  assert.equal(layoutKey(MAIN, 'start'), 'main:start');
  assert.equal(layoutKey('mod-build', 'start'), 'mod-build:start');
  assert.notEqual(layoutKey(MAIN, 'start'), layoutKey('mod-build', 'start'));
});

test('scopeGraph switches between the main graph and a module', () => {
  const main = scopeGraph(definition, MAIN);
  assert.deepEqual(main.nodes.map((row) => row.node_id), ['start', 'mod-build', 'end']);
  assert.equal(main.module, undefined);

  const module = scopeGraph(definition, 'mod-build');
  assert.equal(module.module?.name, '构建');
  assert.deepEqual(module.nodes.map((row) => row.node_id), ['start', 'T1', 'end']);

  const missing = scopeGraph(definition, 'mod-unknown');
  assert.deepEqual(missing.nodes, []);
});

test('layeredPositions puts a chain in increasing columns and siblings on separate rows', () => {
  const chain = layeredPositions([node('a'), node('b'), node('c')], [edge('a', 'b'), edge('b', 'c')]);
  assert.equal(chain.a.x, 0);
  assert.equal(chain.b.x, 334);
  assert.equal(chain.c.x, 668);

  const fan = layeredPositions([node('a'), node('b'), node('c')], [edge('a', 'b'), edge('a', 'c')]);
  assert.equal(fan.b.x, fan.c.x);
  assert.notEqual(fan.b.y, fan.c.y);
});

test('layeredPositions survives a cyclic draft instead of throwing', () => {
  const positions = layeredPositions([node('a'), node('b')], [edge('a', 'b'), edge('b', 'a')]);
  assert.deepEqual(Object.keys(positions).sort(), ['a', 'b']);
});

test('resolvePositions prefers saved layout and falls back per node', () => {
  const nodes = [node('a'), node('b')];
  const edges = [edge('a', 'b')];
  const resolved = resolvePositions('main', nodes, edges, { 'main:b': { x: 42, y: 7 } });
  assert.deepEqual(resolved.b, { x: 42, y: 7 });
  assert.equal(resolved.a.x, 0);
});

test('graphEdges keeps ids unique per scope', () => {
  const edges = [edge('a', 'b')];
  assert.notEqual(graphEdges(edges, MAIN)[0].id, graphEdges(edges, 'mod')[0].id);
  assert.deepEqual(graphEdges(edges, MAIN)[0].source, 'a');
});

test('savedViewport treats the origin viewport as "never saved" so the canvas can fit', () => {
  assert.equal(savedViewport({ x: 0, y: 0, zoom: 1 }), null);
  assert.deepEqual(savedViewport({ x: -20, y: 4, zoom: 0.8 }), { x: -20, y: 4, zoom: 0.8 });
});

test('readinessLabel reports the three states honestly', () => {
  const base = { valid: true, errors: [], warnings: [], rules_version: 'structure-1' };
  assert.equal(readinessLabel({ ...base, readiness: { structure_valid: false, config_complete: false, execution_ready: false } }), '结构错误');
  assert.equal(readinessLabel({ ...base, readiness: { structure_valid: true, config_complete: false, execution_ready: false } }), '结构有效 · 配置未完整');
  assert.equal(readinessLabel({ ...base, readiness: { structure_valid: true, config_complete: true, execution_ready: false } }), '结构有效 · 配置完整');
  assert.equal(readinessLabel({ ...base, readiness: { structure_valid: true, config_complete: true, execution_ready: true } }), '执行就绪');
});
