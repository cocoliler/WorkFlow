import type { Task } from './plan';
import type { ControlEdge, DataBinding, Definition, Issue, WorkflowNode } from './workflow';

export type Relation = {
  id: string;
  source: string;
  target: string;
  from: string;
  to: string;
  kind: 'control' | 'overview' | 'data';
  issues: Issue[];
};

export const relationLabel = { control: '控制依赖', overview: '工作包概览', data: '产物 / 数据' };

export function issuesAt(issues: Issue[], path: string) {
  return issues.filter(issue => issue.path === path || issue.path.startsWith(path + '/'));
}

export function scopedRelations(scope: string, nodes: WorkflowNode[], control: ControlEdge[],
                                bindings: DataBinding[], overview: boolean, issues: Issue[]) {
  const ids = new Set(nodes.map(node => node.node_id));
  const prefix = scope === 'main' ? '' : '/modules/' + scope;
  const relations: Relation[] = control.flatMap((edge, index) => {
    if (!ids.has(edge.source_node_id) || !ids.has(edge.target_node_id)) return [];
    return [{ id: scope + ':edge:' + index, source: edge.source_node_id, target: edge.target_node_id,
      from: edge.source_port, to: edge.target_port, kind: overview ? 'overview' : 'control',
      issues: issuesAt(issues, prefix + '/edges/' + index) }];
  });
  bindings.forEach((binding, index) => {
    if (binding.source.kind !== 'node_output' || !ids.has(binding.source.node_id) || !ids.has(binding.target.node_id)) return;
    relations.push({ id: scope + ':binding:' + index, source: binding.source.node_id, target: binding.target.node_id,
      from: binding.source.field, to: binding.target.field, kind: 'data',
      issues: issuesAt(issues, prefix + '/data_bindings/' + index) });
  });
  return relations;
}

export function dependencyFocus(relations: Relation[], selected: string, transitive: boolean) {
  const nodes = new Set([selected]);
  const edges = new Set<string>();
  for (const direction of ['source', 'target'] as const) {
    const other = direction === 'source' ? 'target' : 'source';
    const adjacent = new Map<string, Relation[]>();
    for (const edge of relations) {
      const group = adjacent.get(edge[direction]) ?? [];
      group.push(edge);
      adjacent.set(edge[direction], group);
    }
    const visited = new Set([selected]);
    const queue = [selected];
    for (let index = 0; index < queue.length; index++) {
      for (const edge of adjacent.get(queue[index]) ?? []) {
        const id = edge[other];
        edges.add(edge.id);
        nodes.add(id);
        if (transitive && !visited.has(id)) { visited.add(id); queue.push(id); }
      }
    }
  }
  return { nodes, edges };
}

export function findTask(definition: Definition, taskId: string) {
  for (const group of [{ module_id: 'main', nodes: definition.nodes }, ...definition.modules]) {
    const node = group.nodes.find(row => row.type === 'task' && row.task_refs?.includes(taskId));
    if (node) return { scope: group.module_id, nodeId: node.node_id };
  }
  return null;
}

const reviewStages = new Set(['review', 'audit']);
const verificationStages = new Set(['test', 'testing', 'qa', 'verify', 'verification']);

export function engineeringTaskKind(task: Pick<Task, 'category' | 'stage'> | undefined) {
  if (!task) return null;
  for (const label of [task.category, task.stage]) {
    const key = label.toLowerCase();
    if (reviewStages.has(key)) return 'review';
    if (verificationStages.has(key)) return 'verification';
  }
  return null;
}

export function zoomDetail(zoom: number) {
  return zoom < 0.48 ? 'low' : zoom >= 1.05 ? 'high' : 'normal';
}

export function relationTarget(path: string, scope: string, nodes: WorkflowNode[], control: ControlEdge[] = [], bindings: DataBinding[] = []) {
  const prefix = scope === 'main' ? '' : '/modules/' + scope;
  if (!path.startsWith(prefix + '/')) return null;
  const [, collection, index] = path.slice(prefix.length).split('/');
  if (!/^\d+$/.test(index ?? '')) return null;
  if (collection === 'nodes') return nodes[Number(index)]?.node_id ?? null;
  const known = (id: string) => nodes.some(node => node.node_id === id);
  if (collection === 'edges') {
    const edge = control[Number(index)];
    if (!edge) return control.length ? null : scope + ':edge:' + index;
    if (!known(edge.source_node_id)) return known(edge.target_node_id) ? edge.target_node_id : null;
    return known(edge.target_node_id) ? scope + ':edge:' + index : edge.source_node_id;
  }
  if (collection === 'data_bindings') {
    const binding = bindings[Number(index)];
    if (!binding) return bindings.length ? null : scope + ':binding:' + index;
    if (!known(binding.target.node_id)) return binding.source.kind === 'node_output' && known(binding.source.node_id)
      ? binding.source.node_id : null;
    return binding.source.kind === 'node_output' && known(binding.source.node_id) ? scope + ':binding:' + index : binding.target.node_id;
  }
  return null;
}
