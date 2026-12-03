export type ClarificationAnswer = { question: string; answer: string; options: string[] };
export type InitialQuestionDetail = { reason: string; affected_modules: string[] };

export type DirectedType = 'ask_agent' | 'focused_analysis' | 'compare_options' | 'request_second_opinion' | 'team_delegation';
export type UserInteractionType = 'question' | 'directed_analysis' | 'requirement_change' | DirectedType;
export type DirectedRole = { role: string; name: string; description: string; status: string };
export type DirectedTask = {
  interaction_id: string;
  task_id: string;
  interaction_type: DirectedType;
  target_role: string;
  focus_seq: number;
  topic_id?: string | null;
  draft_id?: string | null;
  base_revision?: number | null;
  draft_item_id?: string | null;
  issue_id?: string | null;
  input_version: number;
  execution_status: 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELED' | 'CANCELING' | 'STALE';
  result_message_seq: number | null;
  submitted_message_seq: number | null;
  can_retry: boolean;
  error_code: string | null;
};
export type ChangeScope = 'local' | 'global';
export type UserInteraction = {
  interaction_type: UserInteractionType;
  content: string;
  target_role?: string;
  target_topic_id?: string;
  target_message_seq?: number;
  target_draft_id?: string;
  base_revision?: number;
  issue_id?: string;
  draft_item_id?: string;
  options?: string[];
  expected_input_version: number;
  change_scope?: ChangeScope;
};

export type Message = {
  seq: number;
  role: string;
  kind: string;
  substantive?: boolean;
  interaction_type?: UserInteractionType | null;
  interaction_id?: string | null;
  change_scope?: ChangeScope | null;
  text: string;
  plain_summary?: string | null;
  clarification_questions?: string[];
  clarification_answers?: ClarificationAnswer[];
  replaces_answer_seq?: number | null;
  basis?: string | null;
  verification?: string | null;
  agreements?: string[];
  alternatives?: string[];
  disagreements?: string[];
  assumptions?: string[];
  risks?: string[];
  topic_id?: string | null;
  reply_to_seq: number | null;
  source_seqs: number[];
  item_refs: string[];
  issue_ids: string[];
  input_version?: number;
  round_no?: number;
  task_id?: string | null;
};

export type Requirement = {
  id: string;
  text: string;
  priority?: 'must' | 'should' | 'could';
  kind?: 'functional' | 'nonfunctional';
  covers?: string[];
  acceptance_criteria?: string[];
  source_seqs?: number[];
};

export type DraftVersion = {
  signed?: boolean;
  draft_id: string;
  version: number;
  input_version: number;
  open_issue_ids: string[];
};

export type DraftEntry = { id: string; text: string; status: 'confirmed' | 'proposed' | 'assumed' | 'open'; source_seqs: number[] };
export type WorkingDraftContent = {
  positioning: DraftEntry | null;
  goals: DraftEntry[];
  actors: DraftEntry[];
  scenarios: (DraftEntry & { trigger: string; outcome: string })[];
  modules: (DraftEntry & { name: string; parent_id: string | null; depends_on: string[] })[];
  business_flows: (DraftEntry & { steps: (DraftEntry & { module_id: string; actor_id: string; outcome: string })[] })[];
  scope_in: DraftEntry[];
  scope_out: DraftEntry[];
  boundaries: DraftEntry[];
  external_dependencies: DraftEntry[];
  constraints: { id: string; text: string; origin: 'user' | 'enterprise'; rule_ref: string | null; source_seqs: number[] }[];
  assumptions: DraftEntry[];
  risks: DraftEntry[];
  suggestions: DraftEntry[];
  open_questions: { question_id: string; question: string; category: 'blocking' | 'important' | 'deferred';
    reason: string; affected_modules: string[]; source_seqs: number[] }[];
  custom_sections: Record<string, string | string[]>;
};

export type WorkingDraftHistoryItem = {
  draft_id: string; input_version: number; revision: number; product_name: string; current: boolean;
};

export type InitialDraft = {
  draft_id: string;
  input_version: number;
  schema_version?: number;
  revision?: number;
  template_ref?: string | null;
  policy_ref?: string | null;
  quality_gate_result?: { findings: { rule_id: string; path: string; message: string }[] } | null;
  discussion_seq?: number | null;
  working_draft?: { created_at: string; content: WorkingDraftContent } | null;
  generation_strategy?: 'single' | 'staged' | 'incremental';
  professional_reviewed?: boolean;
  formal_review?: 'pending' | 'pass' | 'revise' | 'needs_input' | null;
  working_changes?: {
    base_revision: number;
    edits: {
      suggestion: { suggestion_id: string; proposed_change: string };
      message_seq: number;
      decision: 'accept' | 'reject' | 'defer';
      reason: string;
    }[];
  } | null;
  source_seqs: number[];
  content: {
    product_name: string;
    positioning: string;
    target_users: string[];
    core_modules: string[];
    business_flow: string[];
    system_boundary: string[];
    assumptions: string[];
    open_questions: string[];
    goals?: string[];
    scenarios?: string[];
    scope_in?: string[];
    scope_out?: string[];
    module_relations?: string[];
    external_dependencies?: string[];
    constraints?: string[];
    risks?: string[];
  };
};

export type Draft = DraftVersion & {
  review_verdict: string | null;
  delivery_status?: 'pending_review' | 'invalid' | 'blocked_review' | 'ready' | null;
  delivery_errors?: { path?: string; message?: string }[];
  content: { product_name?: string; requirements?: Requirement[]; [key: string]: unknown };
  agreements?: string[];
  alternatives?: string[];
  disagreements?: string[];
  assumptions?: string[];
  risks?: string[];
  scorecard_id?: string | null;
  parent_id?: string | null;
  based_on_working_draft_id?: string | null;
  patch_metadata?: { patch_id: string; content_hash: string } | null;
  scorecard?: Scorecard | null;
  chosen_option_id?: string | null;
};

export type ScoredOption = {
  option_id: string;
  title: string;
  scores: Record<string, number>;
  total: number;
  rank: number;
};

export type Scorecard = {
  scorecard_id: string;
  topic_id: string;
  input_version: number;
  chosen_option_id: string;
  rationale: string;
  weights: Record<string, number>;
  options: ScoredOption[];
  stances?: Record<string, { option_id: string; position: string; reason: string; source_seqs: number[] }[]>;
};

export type Finding = { code?: string; path?: string; message?: string; finding_id?: string;
  target_item?: string; summary?: string; severity?: string; close_condition?: string; responsible_role?: string; issue_id?: string; source_seqs?: number[] };

export type IssueDetail = {
  issue_id: string;
  summary: string;
  status: string;
  input_version: number;
  source_seqs: number[];
  closure_condition: string | null;
  response_seq: number | null;
  closed_by_seq: number | null;
  draft_refs?: string[];
};

export type LocalDiscussion = {
  id: string;
  project_id: string;
  title: string;
  status: string;
  round_no: number;
  updated_at: string;
};

export type LocalDiscussionPage = { items: LocalDiscussion[]; next_cursor: string | null };

export type ActivityAttempt = {
  id: number;
  logical_task_id: string;
  attempt_no: number;
  role: string;
  task_kind: string;
  input_version: number;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  elapsed_seconds: number | null;
  error_code: string | null;
};

export type ActivityPage = { items: ActivityAttempt[]; next_cursor: number | null };

export type WorkingDraftCheckpoint = { input_version: number; product_name: string; modules: string[] };

export type Session = {
  directed_tasks?: DirectedTask[];
  directed_roles?: DirectedRole[];
  export_url?: string | null;
  id: string;
  project_id: string;
  status: string;
  input_version: number;
  state_version: number;
  clarification?: { message_seq: number; questions: string[]; options?: Record<string, string[]>;
    details?: Record<string, InitialQuestionDetail> } | null;
  clarification_answers?: Record<string, ClarificationAnswer[]>;
  superseded_answer_seqs?: number[];
  round_no: number;
  round_kind: string | null;
  phase: string | null;
  topic_id: string | null;
  waiting_for: string;
  awaiting_draft_direction?: boolean;
  last_seq: number;
  participants: { role: string; status: string; attempt_no: number | null; error_code?: string | null; diagnostic?: string | null }[];
  pending_tasks?: Task[];
  agent_mode?: 'simulation' | 'real' | 'off';
  active_draft: Draft | null;
  initial_draft?: InitialDraft | null;
  working_draft_checkpoint?: WorkingDraftCheckpoint | null;
  adaptive_draft?: {
    status: 'running' | 'paused' | 'blocked' | 'complete';
    strategy: 'single' | 'continued' | 'staged' | 'incremental';
    calls: number;
    recoveries: number;
    usage: Record<string, number | undefined>;
    active_unit: string | null;
    error: string | null;
    completed: string[];
    total: number;
    elapsed_ms: number;
  } | null;
  has_working_draft_history?: boolean;
  scorecard?: Scorecard | null;
  drafts: (DraftVersion & { current: boolean })[];
  reviews: { review_id: string; draft_id: string; verdict: string; findings: Finding[]; verified_findings?: Finding[] }[];
  open_issues: (Omit<IssueDetail, 'input_version' | 'closure_condition' | 'response_seq' | 'closed_by_seq'> &
    Partial<Pick<IssueDetail, 'input_version' | 'closure_condition' | 'response_seq' | 'closed_by_seq'>> &
    { severity: string; kind?: string; topic_id?: string; assignee?: string | null })[];
};

export type Task = {
  task_id: string;
  session_id: string;
  role: string;
  kind: string;
  input_version: number;
  snapshot_ref: string;
  round_no: number;
  topic_id: string;
  phase?: string;
  message_seqs?: number[];
  issue_ids?: string[];
  focus_seq?: number | null;
};

export type Action = 'pause' | 'resume' | 'cancel' | 'retry' | 'run_agents' | 'abandon_task' | 'request_analysis' |
  'cancel_directed' | 'retry_directed' | 'submit_directed_to_host' |
  'require_changes' | 'submit_output' | 'submit_review' | 'submit_agenda' | 'propose';

export type Handoff = { draft_id: string; confirmed_at: string; content_hash: string | null; export_url: string | null };

export type Decision = {
  decision: { ok: boolean; code: string; message: string };
  session: Session | null;
  tasks?: Task[];
  handoff?: Handoff | null;
  result?: { findings?: Finding[] };
};

type MessagePage = { items: Message[]; has_more: boolean; next_cursor: string | null };

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) { super(message); }
}

export const discussionPath = (id: string) => `/discussions/${encodeURIComponent(id)}`;

export async function api<T>(path: string, body?: object, key?: string, signal?: AbortSignal, method?: 'DELETE', timeoutMs = 10000): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs);
  const response = await fetch(`/api/v1${path}`, {
    method: method ?? (body === undefined ? 'GET' : 'POST'),
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json', 'Idempotency-Key': key! },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  const result = response.headers.get('content-type')?.includes('application/json') ? await response.json() : null;
  if (!response.ok) {
    const details = result?.error?.issues ?? result?.detail;
    const issues = Array.isArray(details)
      ? details.map((issue) => `${issue.path ?? issue.loc?.join('.') ?? ''} ${issue.message ?? issue.msg ?? ''}`.trim()).filter(Boolean)
      : [];
    const message = result?.error?.message ?? (typeof result?.detail === 'string' ? result.detail : `请求失败（HTTP ${response.status}）`);
    throw new ApiError([message, ...issues].join('。'), response.status, result?.error?.code);
  }
  if (result === null) throw new Error('讨论服务返回了无效响应。');
  return result as T;
}

export function deleteDiscussion(id: string): Promise<{ deleted: boolean }> {
  return api(discussionPath(id), undefined, undefined, undefined, 'DELETE');
}

export async function readMessages(id: string, after: number, signal: AbortSignal): Promise<Message[]> {
  const messages: Message[] = [];
  let cursor = after;
  while (true) {
    const page = await api<MessagePage>(`${discussionPath(id)}/messages?after_seq=${cursor}&limit=100`, undefined, undefined, signal);
    messages.push(...page.items);
    if (!page.has_more) return messages;
    const next = Number(page.next_cursor);
    if (!Number.isInteger(next) || next <= cursor) throw new Error('讨论服务返回了无效消息游标。');
    cursor = next;
  }
}
