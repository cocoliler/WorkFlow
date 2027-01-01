export type RunEvent = {
  schema_version: 'run-event/v1'; event_id: string; project_id: string; run_id: string;
  seq: number; timestamp: string; type: string; node_id?: string | null;
  agent_id?: string | null; parent_agent_id?: string | null; activity_id?: string | null;
  payload: Record<string, unknown>;
};

type ReadResult = { event: RunEvent; gap?: never } | { gap: true; event?: never } | null;

export function terminalRunEvent(type: string) {
  return type === 'run.succeeded' || type === 'run.failed' || type === 'run.interrupted';
}

// 只有收到连续的已提交事件才更新游标，重连时可从原游标补读。
export function readRunEvent(data: string, projectId: string, runId: string, after: number): ReadResult {
  let row: Partial<RunEvent> | null;
  try { row = JSON.parse(data); } catch { return null; }
  if (!row || row.schema_version !== 'run-event/v1' || row.project_id !== projectId || row.run_id !== runId ||
    typeof row.seq !== 'number' || !Number.isSafeInteger(row.seq) || row.seq <= after ||
    typeof row.event_id !== 'string' || typeof row.type !== 'string' || typeof row.timestamp !== 'string' ||
    !row.payload || typeof row.payload !== 'object' || Array.isArray(row.payload)) return null;
  return row.seq === after + 1 ? { event: row as RunEvent } : { gap: true };
}

export function cancelState(status: string, code: string | null, requested: boolean) {
  if (status === 'INTERRUPTED' && code === 'EXECUTION_CANCELED') return 'canceled';
  if (!['QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'WAITING_USER'].includes(status)) return 'unavailable';
  return requested ? 'requested' : 'available';
}

function tokenCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

export function modelUsage(event: RunEvent) {
  if (event.type !== 'model.completed') return null;
  const { input_tokens: input, output_tokens: output, total_tokens: total } = event.payload;
  if (!tokenCount(input) || !tokenCount(output) || !tokenCount(total) || input + output !== total) return null;
  return { input, output, total };
}

export type RunUsageModel = {
  calls: number; input_tokens: number; output_tokens: number; total_tokens: number; estimated_cost_usd: number;
};

export type RunUsage = {
  model_calls: number; input_tokens: number; output_tokens: number; total_tokens: number;
  estimated_cost_usd: number; models?: Record<string, RunUsageModel>;
};

export function modelUsageCost(event: RunEvent) {
  if (event.type !== 'model.completed') return null;
  const cost = event.payload.estimated_cost_usd;
  return typeof cost === 'number' && Number.isFinite(cost) && cost >= 0 ? cost : null;
}

export function formatUsd(value: number) {
  if (!Number.isFinite(value) || value < 0) return '$0.00';
  if (value === 0) return '$0.0000';
  if (value < 0.01) return '$' + value.toFixed(5);
  if (value < 1) return '$' + value.toFixed(4);
  return '$' + value.toFixed(2);
}

export function usageSummaryText(usage?: RunUsage | null) {
  if (!usage || !usage.model_calls) return '';
  return `${usage.model_calls} 次模型调用 · 输入 ${usage.input_tokens} / 输出 ${usage.output_tokens} token · `
    + `估算成本 ${formatUsd(usage.estimated_cost_usd)}`;
}

export function acceptSnapshot<T extends { snapshot_seq: number; control_revision: number }>(current: T | null, incoming: T): T {
  if (current && (incoming.snapshot_seq < current.snapshot_seq
      || incoming.control_revision < current.control_revision)) return current;
  return current && incoming.snapshot_seq === current.snapshot_seq
    && incoming.control_revision === current.control_revision ? current : incoming;
}

const technicalEvents = new Set([
  'run.created', 'run.checkpoint_restored', 'run.reconciled', 'run.requeued',
  'node.ready', 'attempt.started', 'attempt.completed', 'attempt.heartbeat',
  'agent.context.compacted', 'agent.context.reused',
]);

// 节点全部完成后仍在收尾：组装、宿主检查、独立验证、打包与冷复验。这些阶段没有
// 节点活动，只能靠 Run 事件本身告诉界面“现在进行到哪一步”。
const assemblyPhases: Record<string, string> = {
  'assembly.started': '正在组装产物',
  'assembly.host.completed': '宿主检查已完成',
  'assembly.agent.started': '正在独立验证',
  'assembly.agent.completed': '独立验证已完成',
  'assembly.cold.started': '正在复验交付包',
  'assembly.cold.completed': '复验已完成',
  'rework.started': '正在返工修复',
  'rework.stalled': '返工熔断，失败与上轮相同',
  'rework.exhausted': '返工轮次用尽',
  'assembly.imports.completed': '模块导入与接口检查已完成',
  'assembly.service.completed': '服务启动与 API 集成测试已完成',
  'acceptance.completed': '五层验收已完成',
  'repair.started': '正在执行自动修复任务',
  'regression.started': '正在全量回归测试',
  'regression.completed': '全量回归测试已完成',
  'repair.resolved': '修复任务已全部解决',
};

export function assemblyPhase(events: RunEvent[]) {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const label = assemblyPhases[events[index].type];
    if (label) return label;
  }
  return null;
}

export function assemblyChecks(event: RunEvent) {
  const value = event.payload.checks;
  if (!event.type.startsWith('assembly.') || !Array.isArray(value)) return [];
  return value.flatMap(item => {
    if (!item || typeof item !== 'object') return [];
    const row = item as Record<string, unknown>;
    return typeof row.case_id === 'string' && typeof row.status === 'string'
      ? [{ caseId: row.case_id, status: row.status }] : [];
  });
}

export function optimizationEventDetail(event: RunEvent) {
  const { payload, type } = event;
  const count = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value.toLocaleString('zh-CN') : null;
  if (type === 'verification.cache.hit' || type === 'verification.cache.miss') {
    const cases = count(payload.cases);
    return (type.endsWith('.hit') ? '复用' : '执行并写入') + (cases === null ? '' : ` ${cases} 项`)
      + '宿主验证结果';
  }
  if (type === 'node.budget.adapted') {
    const budget = payload.budget && typeof payload.budget === 'object'
      ? payload.budget as Record<string, unknown> : null;
    const calls = count(budget?.model_calls);
    const tokens = count(budget?.total_tokens);
    const reason = payload.reason === 'RECOVERABLE_HISTORY' ? '历史可恢复失败'
      : payload.reason === 'STABLE_SIMPLE_TASK' ? '连续稳定成功' : '静态预算';
    return reason + (calls === null ? '' : ` · ${calls} 次模型调用`)
      + (tokens === null ? '' : ` · ${tokens} token 上限`);
  }
  if (type === 'node.budget.soft_exceeded') {
    const limit = count(payload.node_limit_tokens);
    const reservation = count(payload.reservation_tokens);
    return '继续执行' + (limit === null ? '' : ` · 节点目标 ${limit} token`)
      + (reservation === null ? '' : ` · 本次预留 ${reservation} token`);
  }
  if (type === 'budget.recovered') {
    const calls = count(payload.released_calls);
    const tokens = count(payload.recovered_tokens);
    const unknown = count(payload.unknown_tokens_reserved);
    return (calls === null ? '' : `释放 ${calls} 次预留`)
      + (tokens === null ? '' : ` · 回收 ${tokens} token`)
      + (unknown === null || unknown === '0' ? '' : ` · 保守保留 ${unknown} 未知用量 token`);
  }
  if (type === 'cache.gc.completed') {
    const entries = count(payload.entries_deleted);
    const objects = count(payload.objects_deleted);
    const bytes = count(payload.bytes_deleted);
    return (entries === null ? '' : `${entries} 条缓存`)
      + (objects === null ? '' : ` · ${objects} 个对象`)
      + (bytes === null ? '' : ` · ${bytes} B`);
  }
  return null;
}

export function activityRows(events: RunEvent[], includeTechnical: boolean) {
  const rows: { main: RunEvent; start?: RunEvent }[] = [];
  for (const event of events) {
    if (!includeTechnical && technicalEvents.has(event.type)) continue;
    const previous = rows.at(-1);
    const completion = event.type === 'tool.completed' ? 'tool.started'
      : event.type === 'model.completed' ? 'model.started' : null;
    if (completion && previous && previous.main.type === completion
        && event.activity_id && previous.main.activity_id === event.activity_id) {
      rows[rows.length - 1] = { main: event, start: previous.main };
    } else rows.push({ main: event });
  }
  return rows;
}
