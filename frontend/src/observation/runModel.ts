import { api } from '../apiClient';

export type RunCounters = {
  total: number; pending: number; running: number; waiting_approval: number;
  completed: number; failed: number; blocked: number; retrying: number;
};

export type RunItem = {
  run_id: string; plan_revision_id: string; spec_revision_id: string; spec_revision: number | null;
  plan_hash: string; observed: boolean; native?: boolean; status: string | null; profile_id: string | null;
  created_at: string | null; started_at: string | null; ended_at: string | null;
  correlation_id: string | null; snapshot_seq: number | null; progress: number | null;
  counters: RunCounters | null;
  binding_status: 'verified' | 'pending' | 'mismatch';
  source: string | null;
  mode: string | null;
};

export type RunPage = {
  schema_version: string; project_id: string;
  observatory: 'ok' | 'unavailable' | 'unchecked'; items: RunItem[];
  next_cursor: number; has_more: boolean;
};

export type RunTask = {
  task_id: string; name: string; stage_id: string; status: string; dependencies: string[];
  attempt_count: number; active_attempt_id: string | null; artifact_ids: string[];
  started_at?: string; ended_at?: string; error?: { code?: string; message?: string };
};

export type RunAttempt = {
  attempt_id: string; task_id: string; attempt_no: number; status: string; started_at: string;
  last_heartbeat_at?: string; ended_at?: string; duration_ms?: number;
  error?: { code?: string; message?: string };
};

export type RunTool = {
  tool_call_id: string; tool_name: string; task_id: string; status: string; attempt_id?: string;
  agent_id?: string | null;
  started_at?: string; ended_at?: string; duration_ms?: number; progress?: number;
  error?: { code?: string; message?: string };
};

export type RunApproval = {
  approval_id: string; task_id: string; status: string; requested_at: string;
  resolved_at?: string; resolved_by?: string; reason?: string;
};

export type RunArtifact = {
  artifact_id: string; producer_task_id: string; producer_attempt_id: string;
  deliverable_id: string; schema_id: string; content_hash: string; uri: string;
  validation_status: string; created_at: string;
};

export type RunLink = {
  project_id: string; run_id: string; plan_revision_id: string; plan_hash: string;
  spec_revision_id: string; spec_revision: number | null;
};

export type RunSnapshot = {
  schema_version: string;
  run: {
    id: string; status: string; snapshot_seq: number; last_event_id?: string;
    plan_revision_id?: string; plan_hash?: string; profile_id?: string; profile_version?: string;
    correlation_id?: string; created_at: string; started_at?: string; ended_at?: string;
    error?: { code?: string; message?: string };
  };
  tasks: RunTask[]; attempts: RunAttempt[]; tools: RunTool[]; approvals: RunApproval[];
  artifacts: RunArtifact[]; counters: RunCounters; link: RunLink; at_seq: number | null;
  as_of_time?: string;
  native?: boolean;
  agents?: { id: string; parent_agent_id: string | null; node_id: string; profile?: string; status: string;
    artifacts: { id: string; deliverable_id: string; sha256: string }[] }[];
};

export type RunEvent = {
  schema_version?: string; event_id: string; run_id: string; seq: number; type: string;
  occurred_at: string; recorded_at?: string; correlation_id?: string;
  actor?: { kind: string; id: string }; severity?: string; payload?: Record<string, unknown>;
  task_id?: string; attempt_id?: string;
};

export type RunEventPage = {
  schema_version: string; project_id: string; run_id: string; after_seq: number;
  items: RunEvent[]; next_cursor: number; has_more: boolean;
};

export type ReportTask = {
  task_id: string; name: string; stage_id: string; status: string; attempt_count: number;
  started_at?: string; ended_at?: string; duration_ms: number | null;
};

export type RunReport = {
  schema_version: string; run_id: string; generated_at: string; mode: string | null;
  profile: { id: string; version: string; hash: string | null };
  plan: { revision_id: string; hash: string };
  actual: {
    status: string; started_at: string; ended_at: string; duration_ms: number; task_count: number;
    completed: number; failed: number; retried: number; human_interventions: number;
  };
  metrics: {
    queue_wait_ms: number; execution_ms: number; approval_wait_ms: number;
    token_input: number | null; token_output: number | null; estimated_cost: number | null;
    token_total?: number | null; token_cache_hit?: number | null; token_cache_miss?: number | null;
    delegated_tokens?: number | null; cache_usage_events?: number; model_calls?: number; tool_calls?: number;
    usage_coverage?: { usage_events: number; input_token_events: number; output_token_events: number };
  };
  critical_path: string[]; tasks: ReportTask[];
  decisions: Array<{ approval_id: string; task_id: string; status: string; requested_at: string;
    resolved_at?: string; resolved_by?: string; reason?: string; waited_ms: number | null;
    evidence_event_ids: string[] }>;
  blocks: Array<{ scope: string; task_id: string | null; code: string; message: string;
    count: number; evidence_event_ids: string[] }>;
  event_range: { first_seq: number; last_seq: number; count: number };
  findings: Array<{ id?: string; kind?: string; title?: string; detail?: string; evidence_event_ids?: string[] }>;
  artifact_lineage: Array<{ artifact_id: string; producer_task_id: string; content_hash: string }>;
  link?: RunLink;
};

export type EvidenceTask = {
  task_id: string; name?: string; status: string; wait_ms: number | null;
  execution_ms: number | null; attempt_count: number; failed_attempts: number; retries: number;
  tokens: number | null;
};

export type RunEvidence = {
  schema_version: string; run_id: string; at_seq: number | null; generated_at: string;
  link: RunLink;
  evidence: {
    mode: string | null;
    summary: {
      events: number; unknown_event_types: number;
      tasks: { total: number; by_status: Record<string, number> };
      attempts: { total: number; failed: number };
      artifacts: { created: number; validated: number; validation_failures: number };
      approvals: { total: number; pending: number };
      replay_matches_snapshot: boolean | null;
    };
    bottlenecks: {
      longest_wait: { task_id: string; name: string; wait_ms: number } | null;
      longest_execution: { task_id: string; attempt_id: string; duration_ms: number } | null;
      most_retries: { task_id: string; name: string; retries: number } | null;
      highest_cost: { task_id: string; name: string; tokens: number } | null;
      longest_approval: { task_id: string; approval_id: string; waited_ms: number } | null;
      per_task: EvidenceTask[];
    };
    failure_tree: Array<{
      task_id: string; name: string; status: string; code: string | null; message: string | null;
      category: string; disposition: string; root_cause_attempt_id: string | null;
      root_cause_event_id: string | null; evidence_event_ids: string[];
    }>;
    artifact_lineage: Array<{
      artifact_id: string; deliverable_id: string; producer_task_id: string;
      producer_attempt_id: string; content_hash: string; validation_status: string;
      validation_event_ids: string[]; consumers: Array<{ task_id: string; status: string | null }>;
    }>;
  };
};

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
});

export function formatTime(value?: string | null) {
  if (!value) return '—';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '—' : timeFormat.format(parsed);
}

export function formatDuration(ms?: number | null) {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) return '未采集';
  if (ms < 1000) return `${Math.round(ms)} 毫秒`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} 秒`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return seconds ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
}

export function formatCount(value?: number | null) {
  return value == null ? '未采集' : value.toLocaleString('zh-CN');
}

export function wallClock(snapshot: RunSnapshot | null) {
  const start = snapshot?.run.started_at;
  const end = snapshot?.run.ended_at ?? (snapshot?.at_seq != null ? snapshot.as_of_time : undefined);
  if (!start) return null;
  const from = new Date(start).getTime();
  const to = end ? new Date(end).getTime() : Date.now();
  if (Number.isNaN(from) || Number.isNaN(to) || to < from) return null;
  return to - from;
}

const STATUS_LABELS: Record<string, string> = {
  CREATED: '已创建', QUEUED: '排队中', RUNNING: '执行中', PAUSED: '已暂停', PAUSING: '暂停中',
  CANCELING: '取消中', CANCELED: '已取消', INTERRUPTED: '已中断',
  PENDING: '待执行', READY: '就绪', WAITING_APPROVAL: '待审批', WAITING_USER: '待人工处理', DENIED: '已拒绝', SUCCEEDED: '成功',
  FAILED: '失败', BLOCKED: '阻塞', SKIPPED: '已跳过',
  STARTED: '进行中', REQUESTED: '已请求', PROPOSED: '待裁决', APPROVED: '已批准',
  REJECTED: '已驳回', EXPIRED: '已超时', PENDING_APPROVAL: '待审批',
  VALIDATED: '已校验',
};

export function statusLabel(status?: string | null) {
  if (!status) return '未采集';
  return STATUS_LABELS[status] ?? status;
}

export type Tone = 'ok' | 'busy' | 'warn' | 'bad' | 'idle';

export function statusTone(status?: string | null): Tone {
  switch (status) {
    case 'SUCCEEDED': case 'APPROVED': case 'VALIDATED': return 'ok';
    case 'RUNNING': case 'STARTED': case 'QUEUED': case 'READY': case 'PAUSING': case 'CANCELING': return 'busy';
    case 'WAITING_APPROVAL': case 'PENDING_APPROVAL': case 'PENDING': case 'PROPOSED': case 'REQUESTED': return 'warn';
    case 'FAILED': case 'BLOCKED': case 'REJECTED': case 'EXPIRED': return 'bad';
    default: return 'idle';
  }
}

export function completion(counters?: RunCounters | null) {
  if (!counters || !counters.total) return '不适用';
  return `${counters.completed} / ${counters.total}`;
}

export function runLabel(item: RunItem) {
  const stamp = item.started_at ?? item.created_at;
  const head = item.run_id.length > 16 ? item.run_id.slice(0, 16) : item.run_id;
  return `${head} · ${runSourceLabel(item)}${stamp ? ` · ${formatTime(stamp)}` : ''}`;
}

export function runSourceLabel(item: RunItem) {
  if (item.native) return item.profile_id === 'engineering.native.fixture/v1' ? '原生本机验证' : '原生执行';
  if (item.source === 'simulation') return '仿真演示';
  if (item.source === 'execution' && item.mode === 'MOCK') return '模拟执行';
  if (item.source === 'execution' && item.mode === 'REAL') return '真实执行';
  return '来源未确认';
}

export function runBindingLabel(item: RunItem) {
  return item.binding_status === 'mismatch' ? '计划绑定不匹配' : '等待校验计划绑定';
}

function path(projectId: string, runId?: string, suffix = '') {
  const base = '/projects/' + encodeURIComponent(projectId) + '/runs';
  return runId ? `${base}/${encodeURIComponent(runId)}${suffix}` : base;
}

export function loadRuns(projectId: string, signal: AbortSignal, after = 0) {
  return api<RunPage>(`${path(projectId)}?after=${after}&limit=50`, undefined, undefined, signal);
}

export function loadSnapshot(projectId: string, runId: string, atSeq: number | null, signal: AbortSignal) {
  return api<RunSnapshot>(path(projectId, runId) + (atSeq === null ? '' : `?at_seq=${atSeq}`),
    undefined, undefined, signal);
}

export function loadEvents(projectId: string, runId: string, after: number, signal: AbortSignal) {
  return api<RunEventPage>(path(projectId, runId, `/events?after_seq=${after}&limit=200`),
    undefined, undefined, signal);
}

export function loadReport(projectId: string, runId: string, signal: AbortSignal) {
  return api<RunReport>(path(projectId, runId, '/report'), undefined, undefined, signal);
}

export function loadEvidence(projectId: string, runId: string, signal: AbortSignal) {
  return api<RunEvidence>(path(projectId, runId, '/evidence'), undefined, undefined, signal);
}

/** 最长路径分层，用于只读拓扑的确定性布局。 */
export function taskLayers(tasks: RunTask[]) {
  const depth = new Map<string, number>();
  const byId = new Map(tasks.map(task => [task.task_id, task]));
  const visit = (taskId: string, seen: Set<string>): number => {
    const cached = depth.get(taskId);
    if (cached !== undefined) return cached;
    const task = byId.get(taskId);
    if (!task || seen.has(taskId)) return 0;
    seen.add(taskId);
    const value = task.dependencies.reduce((max, dependency) =>
      Math.max(max, byId.has(dependency) ? visit(dependency, seen) + 1 : 0), 0);
    seen.delete(taskId);
    depth.set(taskId, value);
    return value;
  };
  for (const task of tasks) visit(task.task_id, new Set());
  return depth;
}
