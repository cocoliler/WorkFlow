export type Point = { x: number; y: number };
export type Port = { port: string; fields?: string[] };
export type WorkflowKind = 'software_development' | 'application_runtime';
export type RuntimeFlow = { id: string; name: string; step_count: number; configured: boolean };

export type DataBinding = {
  binding_id: string;
  source: { kind: 'node_output'; node_id: string; field: string } |
    { kind: 'spec_field'; pointer: string } | { kind: 'workflow_input'; input_id: string } |
    { kind: 'constant'; value: string };
  target: { node_id: string; field: string };
};

export type BoundaryEdge = {
  source_module_id: string;
  source_task_id: string;
  target_module_id: string;
  target_task_id: string;
};

export type WorkflowNode = {
  node_id: string;
  type: string;
  name: string;
  task_refs?: string[];
  requirement_refs?: string[];
  inputs?: Port[];
  outputs?: Port[];
  config: Record<string, unknown>;
};

export type ControlEdge = {
  source_node_id: string;
  target_node_id: string;
  source_port: string;
  target_port: string;
};

export type WorkflowModule = {
  module_id: string;
  name: string;
  summary?: string;
  nodes: WorkflowNode[];
  edges: ControlEdge[];
  data_bindings?: DataBinding[];
  task_refs?: string[];
};

export type Definition = {
  workflow_id: string;
  revision: number;
  workflow_type: string;
  nodes: WorkflowNode[];
  edges: ControlEdge[];
  data_bindings?: DataBinding[];
  modules: WorkflowModule[];
  execution_policy?: {
    module_edges?: 'overview_only';
    boundary_edges?: BoundaryEdge[];
    work_packages?: Record<string, string>;
    blueprint?: { integration_strategy: string; delivery_strategy: string };
    runtime_design?: {
      flow_id: string;
      step_sources: Record<string, { id: string; module_id: string; outcome: string }>;
    };
  };
};

export type Issue = { code: string; path: string; message: string };
export type Validation = {
  valid: boolean;
  errors: Issue[];
  warnings: Issue[];
  readiness: { structure_valid: boolean; config_complete: boolean; execution_ready: boolean };
  rules_version: string;
};

export type Draft = {
  id: string;
  workflow_type: string;
  plan_revision_id: string | null;
  spec_revision_id: string | null;
  name: string | null;
  revision: number;
  content_hash: string;
  created_at: string;
  updated_at: string;
  definition: Definition;
  validation: Validation;
  source_state?: {
    stale: boolean;
    superseded: boolean;
    source_matches: boolean;
    needs_regeneration: boolean;
    mode: 'REAL' | 'TEST' | null;
  };
};

export type Version = {
  id: string;
  workflow_id: string;
  revision: number;
  name: string | null;
  content_hash: string;
  created_at: string;
};

export type WorkflowLayout = {
  workflow_id: string;
  revision: number;
  positions: Record<string, Point>;
  viewport: Point & { zoom: number };
};

export type NodeSpec = {
  type: string;
  display_name: string;
  category: string;
  description: string;
  icon_key: string;
  input_ports: string[];
  output_ports: string[];
  execution_support: string;
  workflow_types?: WorkflowKind[];
  config_schema?: { required?: string[] };
};

export const MAIN = 'main';

export function emptyLayout(workflowId = ''): WorkflowLayout {
  return { workflow_id: workflowId, revision: 0, positions: {}, viewport: { x: 0, y: 0, zoom: 1 } };
}

/**
 * 后端与 emptyLayout 都用原点视口表示「没有保存过视口」，两者不可区分；
 * 因此把它当成未保存，交给画布自适应，避免节点落在可视区外。
 */
export function savedViewport(viewport: Point & { zoom: number }): (Point & { zoom: number }) | null {
  return viewport.x === 0 && viewport.y === 0 && viewport.zoom === 1 ? null : viewport;
}

/** 布局键是 `作用域:节点 id`：同名节点在模块里不会互相覆盖坐标。 */
export function layoutKey(scope: string, nodeId: string): string {
  return scope + ':' + nodeId;
}

export function scopeGraph(definition: Definition, scope: string) {
  if (scope === MAIN) return { nodes: definition.nodes, edges: definition.edges, bindings: definition.data_bindings ?? [], module: undefined as WorkflowModule | undefined };
  const module = definition.modules.find((row) => row.module_id === scope);
  return { nodes: module?.nodes ?? [], edges: module?.edges ?? [], bindings: module?.data_bindings ?? [], module };
}

/** 只取当前作用域内的边，避免模块边被画到主图上。 */
export function graphEdges(edges: ControlEdge[], scope: string) {
  return edges.map((edge, index) => ({
    id: [scope, edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port, index].join('|'),
    source: edge.source_node_id,
    target: edge.target_node_id,
  }));
}

/**
 * 没有保存过布局时的兜底坐标：按最长路径分层，同层按节点顺序排列。
 * 有环时退化为同层平铺，不抛错——画布要能显示带环的草稿。
 */
export function workflowNodeSize(node: WorkflowNode) {
  return node.type === 'start' || node.type === 'end' ? { width: 138, height: 52 } : { width: 242, height: 104 };
}

export function layeredPositions(nodes: WorkflowNode[], edges: ControlEdge[]): Record<string, Point> {
  const pending = new Map<string, number>(nodes.map((node) => [node.node_id, 0]));
  const depth = new Map<string, number>(nodes.map((node) => [node.node_id, 0]));
  const incoming = new Map<string, string[]>();
  const outgoing = new Map<string, string[]>();
  for (const edge of edges) {
    if (pending.has(edge.source_node_id) && pending.has(edge.target_node_id)) {
      pending.set(edge.target_node_id, (pending.get(edge.target_node_id) ?? 0) + 1);
      const targets = outgoing.get(edge.source_node_id) ?? [];
      targets.push(edge.target_node_id);
      outgoing.set(edge.source_node_id, targets);
      const sources = incoming.get(edge.target_node_id) ?? [];
      sources.push(edge.source_node_id);
      incoming.set(edge.target_node_id, sources);
    }
  }
  const queue = nodes.filter((node) => pending.get(node.node_id) === 0).map((node) => node.node_id);
  for (let index = 0; index < queue.length; index += 1) {
    const id = queue[index];
    for (const target of outgoing.get(id) ?? []) {
      depth.set(target, Math.max(depth.get(target) ?? 0, (depth.get(id) ?? 0) + 1));
      const left = (pending.get(target) ?? 0) - 1;
      pending.set(target, left);
      if (left === 0) queue.push(target);
    }
  }
  const groups = new Map<number, WorkflowNode[]>();
  for (const node of nodes) {
    const column = depth.get(node.node_id) ?? 0;
    const group = groups.get(column) ?? [];
    group.push(node);
    groups.set(column, group);
  }
  const columns = [...groups.keys()].sort((a, b) => a - b);
  const rows = new Map<string, number>();
  function order(direction: number[], links: Map<string, string[]>) {
    for (const column of direction) {
      const group = groups.get(column)!;
      const scores = new Map(group.map((node, index) => {
        const near = (links.get(node.node_id) ?? []).map(id => rows.get(id)).filter((row): row is number => row !== undefined);
        return [node.node_id, near.length ? near.reduce((sum, row) => sum + row, 0) / near.length : index];
      }));
      group.sort((a, b) => scores.get(a.node_id)! - scores.get(b.node_id)!);
      group.forEach((node, index) => rows.set(node.node_id, index));
    }
  }
  order(columns, incoming);
  order([...columns].reverse(), outgoing);
  order(columns, incoming);
  const positions: Record<string, Point> = {};
  for (const column of columns) {
    const group = groups.get(column)!;
    const total = group.reduce((sum, node) => sum + workflowNodeSize(node).height + 42, -42);
    let row = -total / 2;
    for (const node of group) {
      const size = workflowNodeSize(node);
      positions[node.node_id] = { x: column * 334 + (242 - size.width) / 2, y: row };
      row += size.height + 42;
    }
  }
  return positions;
}

export function resolvePositions(
  scope: string, nodes: WorkflowNode[], edges: ControlEdge[], saved: Record<string, Point>,
): Record<string, Point> {
  const fallback = layeredPositions(nodes, edges);
  return Object.fromEntries(nodes.map((node) => [
    node.node_id, saved[layoutKey(scope, node.node_id)] ?? fallback[node.node_id] ?? { x: 0, y: 0 },
  ]));
}

export function readinessLabel(validation: Validation): string {
  if (!validation.readiness.structure_valid) return '结构错误';
  if (!validation.readiness.config_complete) return '结构有效 · 配置未完整';
  return validation.readiness.execution_ready ? '执行就绪' : '结构有效 · 配置完整';
}

export function nodeLabel(specs: NodeSpec[], type: string): string {
  return specs.find((spec) => spec.type === type)?.display_name ?? type;
}

export function nodeCategory(specs: NodeSpec[], type: string): string {
  return specs.find((spec) => spec.type === type)?.category ?? 'other';
}

export function planLabel(plans: { id: string; revision: number }[], planId: string | null): string {
  const plan = plans.find((row) => row.id === planId);
  return plan ? '计划 v' + plan.revision : '未选择计划';
}

export function draftSummary(draft: Draft): string {
  return 'r' + draft.revision + ' · ' + draft.definition.nodes.length + ' 个节点 · ' + draft.content_hash.slice(0, 10);
}
