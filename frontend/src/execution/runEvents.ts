export type RunEvent = {
  schema_version: 'run-event/v1'; event_id: string; project_id: string; run_id: string;
  seq: number; timestamp: string; type: string; node_id?: string | null;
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
