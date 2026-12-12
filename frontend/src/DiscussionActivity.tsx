import { useEffect, useMemo, useState } from 'react';
import { api, discussionPath } from './discussions';
import type { ActivityAttempt, ActivityPage, Session } from './discussions';
import { discussionBudgetError, type DiscussionEvent, type DisplayMode } from './discussionTimeline';

const attentionStates = new Set(['failed', 'timed_out', 'abandoned']);
const activeStates = new Set(['running', 'queued', 'pending']);
const liveActions: Record<string, string> = {
  statement: '正在讨论', challenge: '正在核对风险', response: '正在回应', stance: '正在比较方案',
  scoring: '正在比较方案', integration: '正在整合', draft: '正在成稿',
};
type RunLink = { workflow_run_id: string; artifact_id: string; relation: 'execution' | 'artifact_reference'; view_url?: string };
const attemptErrors: Record<string, string> = {
  draft_consistency: '章节一致性校验未通过',
  invalid_output: '输出未通过校验',
  output_truncated: '模型输出被截断',
  insufficient_balance: '模型账户余额不足',
  invalid_request: '模型服务拒绝请求参数',
  request_too_large: '模型请求过大',
  context_exhausted: '模型上下文超限',
  http_error: '模型服务返回 HTTP 错误',
};

const draftUnits: Record<string, string> = {
  whole: '初稿', plan: '内容规划', foundation: '目标与核心模块', flows: '业务流程与场景',
  scope: '范围与边界', verification: '风险与待确认事项', summary: '主持人概览',
  product_name: '产品名称', positioning: '定位', goals: '目标', actors: '用户角色', modules: '核心模块',
  business_flows: '业务流程', scenarios: '场景', scope_in: '纳入范围', scope_out: '暂缓范围',
  boundaries: '系统边界', external_dependencies: '外部依赖', constraints: '约束',
  suggestions: '建议', assumptions: '假设', risks: '风险', open_questions: '待确认问题', custom_sections: '扩展章节',
};

function draftUnitLabel(unit: string) {
  const [field, part] = unit.split('@', 2);
  const title = draftUnits[field] ?? field;
  return part === 'index' ? `${title}规划` : part ? `${title} · 第 ${part} 部分` : title;
}

function ToolCallRow({ event, labels, result, locate }: {
  event: Extract<DiscussionEvent, { type: 'ToolCall' }>;
  labels: { status: Record<string, string>; task: Record<string, string> };
  result?: number;
  locate: (seq: number) => void;
}) {
  const { attempt } = event;
  const status = attempt.status.toLowerCase();
  return <li className="activity-attempt">
    <span>{labels.task[attempt.task_kind] ?? attempt.task_kind} · 第 {attempt.attempt_no} 次执行</span>
    <strong data-activity-status={status}>{labels.status[status] ?? status}</strong>
    {attempt.elapsed_seconds !== null && <span>{attempt.elapsed_seconds.toFixed(1)} 秒</span>}
    {attempt.started_at && <time dateTime={attempt.started_at}>{new Date(attempt.started_at).toLocaleString()}</time>}
    {attempt.error_code && <code title={attempt.error_code}>{discussionBudgetError(attempt.error_code) ?? attemptErrors[attempt.error_code] ?? attempt.error_code}</code>}
    {status === 'succeeded' && result !== undefined && <button type="button" onClick={() => locate(result)}>查看结果 #{result}</button>}
  </li>;
}

function groupAttempts(attempts: ActivityAttempt[]) {
  const groups: ActivityAttempt[][] = [];
  for (const attempt of attempts) {
    const latest = groups.at(-1);
    if (latest?.[0].role === attempt.role) latest.push(attempt);
    else groups.push([attempt]);
  }
  return groups;
}

export function DiscussionActivity({ session, mode, revision, labels, openRole, results, locate }: {
  session: Session;
  mode: DisplayMode;
  revision: number;
  labels: { role: Record<string, string>; status: Record<string, string>; task: Record<string, string> };
  openRole: (role: string) => void;
  results: ReadonlyMap<string, number>;
  locate: (seq: number) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [latest, setLatest] = useState<ActivityPage | null>(null);
  const [older, setOlder] = useState<ActivityPage | null>(null);
  const [before, setBefore] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [historyError, setHistoryError] = useState(false);
  const [runLinks, setRunLinks] = useState<RunLink[]>([]);
  const readsActivity = expanded || mode === 'detailed';
  const current = session.participants.filter((person) => person.role !== 'user');
  const roles = current.filter((person) => activeStates.has(person.status) || attentionStates.has(person.status));
  const live = new Map<string, string>();
  if (['discussing', 'clarifying', 'reviewing', 'awaiting_confirmation'].includes(session.status)) {
    for (const person of current) {
      if (person.status !== 'running') continue;
      const task = session.pending_tasks?.find(item => item.role === person.role && item.input_version === session.input_version);
      live.set(person.role, task?.focus_seq != null ? '正在回应'
        : liveActions[task?.kind ?? ''] ?? (session.waiting_for === 'review' ? '正在评审'
          : session.waiting_for === 'host_agenda' ? '正在准备议题' : '正在处理'));
    }
    for (const task of session.directed_tasks ?? []) {
      if (task.input_version === session.input_version && task.execution_status === 'RUNNING') {
        live.set(task.target_role, task.interaction_type === 'ask_agent' ? '正在回应' : '正在分析');
      }
    }
  }
  const draft = session.adaptive_draft;
  const byAction = new Map<string, string[]>();
  for (const [role, action] of live) byAction.set(action, [...(byAction.get(action) ?? []), labels.role[role] ?? role]);
  const status = [...byAction].map(([action, names]) => `${names.join('、')}${action}`).join(' · ');
  const groups = useMemo(() => {
    const items = new Map((older?.items ?? []).map((attempt) => [attempt.id, attempt]));
    for (const attempt of latest?.items ?? []) items.set(attempt.id, attempt);
    return groupAttempts([...items.values()].sort((a, b) => b.id - a.id));
  }, [latest, older]);

  useEffect(() => {
    if (!readsActivity) return;
    const controller = new AbortController();
    void api<ActivityPage>(`${discussionPath(session.id)}/activity`, undefined, undefined, controller.signal)
      .then((page) => { if (!controller.signal.aborted) { setLatest(page); setError(''); } })
      .catch(() => { if (!controller.signal.aborted) setError('暂时无法读取执行记录。'); });
    return () => controller.abort();
  }, [readsActivity, revision, session.id, retry]);

  useEffect(() => {
    if (before === null) return;
    const controller = new AbortController();
    void api<ActivityPage>(`${discussionPath(session.id)}/activity?before=${before}`, undefined, undefined, controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        setOlder((previous) => ({ ...page, items: [...(previous?.items ?? []), ...page.items] }));
        setBefore(null);
      }).catch(() => { if (!controller.signal.aborted) { setHistoryError(true); setBefore(null); } });
    return () => controller.abort();
  }, [before, session.id]);

  useEffect(() => {
    if (!expanded) return;
    const controller = new AbortController();
    void api<{ items: RunLink[] }>(`${discussionPath(session.id)}/observability/links`, undefined, undefined, controller.signal)
      .then(({ items }) => { if (!controller.signal.aborted) setRunLinks(items); }).catch(() => {});
    return () => controller.abort();
  }, [expanded, session.id, revision]);

  const next = older ? older.next_cursor : latest?.next_cursor;
  return <section className="discussion-activity" aria-label="Agent 执行活动">
    <details open={mode === 'detailed' || undefined} onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary className="activity-heading">
        <span>活动记录</span>
        <span className="activity-status" role="status" title={status || undefined}>{status}</span>
      </summary>
      {session.agent_mode === 'simulation' && <p className="activity-mode">模拟模式</p>}
      {!!runLinks.length && <ul className="activity-roles" aria-label="全局运行关联">
        {runLinks.map(link => <li key={`${link.workflow_run_id}:${link.relation}:${link.artifact_id}`}>
          {link.view_url
            ? <a href={link.view_url} target="_blank" rel="noreferrer">查看全局运行 {link.workflow_run_id}</a>
            : <span>全局运行 {link.workflow_run_id}</span>}
          <small>{link.relation === 'execution' ? '讨论执行' : '复用签收规格'}</small>
        </li>)}
      </ul>}
      {draft && <div className="activity-draft">
        <p>主持人初稿 · {draft.total ? `已完成 ${draft.completed.length}/${draft.total}` : (draft.status === 'complete' ? '已完成' : '整稿生成')}
          {draft.active_unit && ` · ${draftUnitLabel(draft.active_unit)}`}
          {draft.status === 'running' && draft.recoveries > 0 && ' · 正在自动恢复'}</p>
        <p>{draft.calls} 次调用 · {draft.recoveries} 次恢复 · {(draft.elapsed_ms / 1000).toFixed(1)} 秒
          {Object.keys(draft.usage).length > 0 && ' · 已报告用量'}
          {['prompt_tokens', 'completion_tokens', 'reasoning_tokens'].map((key, index) =>
            draft.usage[key] !== undefined ? ` · ${['输入', '输出', '推理'][index]} ${draft.usage[key]?.toLocaleString()} token` : '')}</p>
        {!!draft.completed.length && <ul>{draft.completed.map(unit => <li key={unit}>{draftUnitLabel(unit)}</li>)}</ul>}
      </div>}
    {!!roles.length && <ul className="activity-roles">{roles.map((person) => <li key={person.role}>
      <button type="button" onClick={() => openRole(person.role)}>
        <span>{labels.role[person.role] ?? person.role}</span>
        <strong data-activity-status={person.status}>{labels.status[person.status] ?? person.status}</strong>
      </button>
    </li>)}</ul>}
      {error ? <p role="alert">{error} <button type="button" onClick={() => setRetry((value) => value + 1)}>重试</button></p>
        : !latest ? <p role="status">正在读取执行记录…</p>
          : !groups.length ? <p>还没有调用记录。</p>
            : <div className="activity-history">{groups.map((group) => <section key={group.at(-1)!.id}>
              <h3>{labels.role[group[0].role] ?? group[0].role}</h3>
              <ul>{group.map((attempt) => <ToolCallRow key={attempt.id} event={{ type: 'ToolCall', attempt }} labels={labels}
                result={results.get(attempt.logical_task_id)} locate={locate} />)}</ul>
            </section>)}</div>}
      {historyError && <p role="alert">暂时无法读取更早的记录。</p>}
      {next != null && <button type="button" disabled={before !== null} onClick={() => { setHistoryError(false); setBefore(next); }}>查看更早记录</button>}
    </details>
  </section>;
}
