export const MAX_WORKFLOW_BYTES = 128 * 1024;

type WorkflowDefinition = {
  schema_version: 'workflow-definition/v1';
  nodes: unknown[];
  stages: unknown[];
  control_edges: unknown[];
  data_bindings: unknown[];
  delivery?: { profile?: string };
};

type WorkflowInput = { status: 'empty' } | { status: 'invalid'; message: string }
  | { status: 'ready'; workflow: WorkflowDefinition };

export function parseWorkflow(text: string): WorkflowInput {
  if (text.length > MAX_WORKFLOW_BYTES || new TextEncoder().encode(text).length > MAX_WORKFLOW_BYTES) {
    return { status: 'invalid', message: '工作流 JSON 不能超过 128 KiB。' };
  }
  if (!text.trim()) return { status: 'empty' };

  let value: unknown;
  try {
    value = JSON.parse(text.trim());
  } catch {
    return { status: 'invalid', message: '工作流定义不是有效的 JSON。' };
  }
  const workflow = value as Partial<WorkflowDefinition> | null;
  if (!workflow || workflow.schema_version !== 'workflow-definition/v1') {
    return { status: 'invalid', message: '请选择 schema_version 为 workflow-definition/v1 的定义。' };
  }
  if (!Array.isArray(workflow.nodes) || !workflow.nodes.length ||
    !Array.isArray(workflow.stages) || !workflow.stages.length ||
    !Array.isArray(workflow.control_edges) || !Array.isArray(workflow.data_bindings)) {
    return { status: 'invalid', message: '请提供节点、阶段、控制边和数据绑定数组。' };
  }
  // 仅检查界面输入结构，节点权限与依赖关系由编排器验证。
  return { status: 'ready', workflow: workflow as WorkflowDefinition };
}

export type WorkflowNode = {
  node_id: string;
  title: string;
  status: string;
  stage_id?: string | null;
  kind?: string | null;
  outcome?: string | null;
  error_code?: string | null;
  details?: {
    source_task_id: string | null;
    objective: string | null;
    requirement_refs: string[];
    acceptance_criteria: string[];
    input_artifacts: { node_id: string; deliverable_id: string; port: string }[];
    work_packages: { id: string; title: string }[];
  };
};

export type WorkflowStage = { stage_id: string; node_ids: string[] };

export function groupWorkflowNodes(nodes: WorkflowNode[], stages: WorkflowStage[] = []) {
  if (!stages.length && !nodes.some(node => node.kind && node.stage_id)) return [{ stageId: null, nodes }];

  const remaining = new Map(nodes.map(node => [node.node_id, node]));
  const groups = new Map<string | null, WorkflowNode[]>();
  for (const stage of stages) {
    const group = groups.get(stage.stage_id) ?? [];
    for (const id of stage.node_ids) {
      const node = remaining.get(id);
      if (!node) continue;
      group.push(node);
      remaining.delete(id);
    }
    groups.set(stage.stage_id, group);
  }
  for (const node of remaining.values()) {
    const stageId = node.stage_id ?? null;
    const group = groups.get(stageId) ?? [];
    group.push(node);
    groups.set(stageId, group);
  }
  return [...groups].filter(([, group]) => group.length).map(([stageId, group]) => ({ stageId, nodes: group }));
}

export function workflowOutcomeLabel(outcome: unknown): string | null {
  if (outcome === 'pass') return '通过';
  if (outcome === 'changes_required') return '需修改';
  if (outcome === 'reused') return '复用已验证工件';
  return null;
}
