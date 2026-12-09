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
