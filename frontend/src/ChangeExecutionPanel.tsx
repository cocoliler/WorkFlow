import { useEffect, useState } from 'react';
import { api, discussionPath } from './discussions';

type Job = {
  task_id: string; role: string; status: string; execution_attempt: number;
  dependency_task_ids: string[]; input_object_refs: string[]; reused_from?: string; error?: string;
  result?: { summary: string; questions: string[]; objections: string[] };
};
type View = {
  available_actions?: string[];
  retryable_task_ids?: string[];
  plan: null | { status: string; strategy: string; reason?: string; tasks: Job[]; calls: number; charged_tokens: number;
    budget: { max_model_calls: number; max_total_tokens: number; max_retries: number }; replan_attempts: number;
    ledger: { event: string; progress: boolean; next_action: string }[] };
  convergence: null | { converged: boolean; blocking_issue_ids: string[]; independent_review_passed: boolean; pending_questions?: string[] };
  alternatives?: { operation_id: string; reason: string; value: unknown }[];
};
const statuses: Record<string, string> = {
  queued: '已排队', running: '执行中', failed: '部分任务失败', paused: '已暂停', budget: '预算已用尽',
  waiting_user: '等待处理', ready: '补丁已验证', stale: '基线或执行配置已过期',
  succeeded: '完成', reused: '已验证复用', pending: '待处理', handed_off: '已进入完整讨论',
};
const roles: Record<string, string> = {
  rules: '规则校验', product: '产品经理', designer: '体验设计师', architect: '技术架构师', challenger: '质疑者',
};
const reasons: Record<string, string> = {
  no_effective_changes: '本轮没有有效补丁', competing_patches: '存在竞争性修改，请选择方案或定向重规划',
  needs_evidence: '需要补充证据', needs_user: '需要用户作出业务决定', task_failed: '可单独重试失败任务',
  budget_exhausted: '预算不足，已完成任务仍可复用', user_paused: '用户已暂停', preview_conflict: '补丁仍有校验问题',
  missing_coverage: '补丁尚未覆盖全部已确认意图',
  FULL_DISCUSSION: '该变更涉及产品整体，请确认是否进入完整讨论',
  HUMAN_DECISION: '请先确认关键业务选择',
};

export function ChangeExecutionPanel({ sessionId, changeId, version, busy, refresh, onStatus }: {
  sessionId: string; changeId: string; version: number; busy: boolean;
  refresh: () => void; onStatus: (status: string | undefined) => void;
}) {
  const [view, setView] = useState<View>();
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [reload, setReload] = useState(0);
  const [readError, setReadError] = useState('');
  const [reason, setReason] = useState('');
  const [choice, setChoice] = useState('');
  const [budget, setBudget] = useState('');
  const [calls, setCalls] = useState('');
  const path = discussionPath(sessionId) + `/changes/${changeId}/execution`;
  const status = view?.plan?.status;
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    async function read() {
      try {
        const result = await api<View>(path, undefined, undefined, controller.signal);
        if (active) { setReadError(''); setView(result); onStatus(result.plan?.status); }
      } catch (cause) {
        if (active) { onStatus('unavailable'); setReadError(cause instanceof Error ? cause.message : '读取变更进度失败'); }
      }
    }
    void read();
    const timer = busy || status === 'running' || status === 'queued' ? window.setInterval(() => void read(), 1200) : undefined;
    return () => { active = false; controller.abort(); if (timer !== undefined) window.clearInterval(timer); };
  }, [path, version, busy, status, onStatus, reload]);

  async function act(action: string, fields: object = {}) {
    if (pending) return;
    setPending(true);
    setError('');
    try {
      const result = await api<View>(path + '/actions', {
        action, expected_state_version: version, ...fields,
      }, crypto.randomUUID());
      if ('plan' in result) { setView(result); onStatus(result.plan?.status); }
      refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '执行操作失败');
      refresh();
    } finally { setPending(false); setReload(value => value + 1); }
  }

  const plan = view?.plan;
  if (readError) return <p role="alert">{readError} <button type="button" onClick={() => {
    setReload(value => value + 1); refresh();
  }}>重新读取进度</button></p>;
  if (!plan) return error ? <p role="alert">{error}</p> : null;
  const completed = plan.tasks.filter(task => ['succeeded', 'reused'].includes(task.status)).length;
  const reused = plan.tasks.filter(task => task.status === 'reused').length;
  const questions = view.convergence?.pending_questions ??
    [...new Set(plan.tasks.flatMap(task => [...(task.result?.questions ?? []), ...(task.result?.objections ?? [])]))];
  const actions = view.available_actions ?? [];
  const canReplan = actions.includes('replan') || actions.includes('decide');
  const full = actions.includes('start_full_discussion');
  const needsAttention = ['waiting_user', 'failed', 'paused', 'budget'].includes(plan.status);
  const running = plan.status === 'running';
  const activeRoles = [...new Set(plan.tasks.filter(task => task.status === 'running').map(task => roles[task.role] ?? task.role))];
  const statusText = view.convergence?.converged ? '独立评审已通过'
    : running && activeRoles.length ? `${activeRoles.join('、')}正在处理变更` : statuses[plan.status];
  return <section aria-label="变更执行进度" className="change-execution">
    {(plan.status !== 'ready' || view.convergence?.converged) &&
      <p className="impact-meta" role="status">{statusText}</p>}
    {plan.reason && !(plan.reason === 'task_failed' && !actions.includes('retry')) && <p>{reasons[plan.reason] ?? plan.reason}</p>}
    {needsAttention && !pending && view.available_actions && !actions.length &&
      <p className="impact-notice">当前计划无法继续，已保留执行记录。请调整要求后重新提案。</p>}
    {needsAttention && !!questions.length && <ul>{questions.map(question => <li key={question}>{question}</li>)}</ul>}
    {error && <p role="alert">{error}</p>}
    <details open={plan.status === 'failed'}><summary>{plan.status === 'failed' ? '失败任务与重试' : '任务、依赖及用量'}</summary>
      <p>{completed}/{plan.tasks.length} 项完成{reused > 0 && ` · ${reused} 项复用`}</p>
      <p>模型调用 {plan.calls}/{plan.budget.max_model_calls} · 计费或预估 {plan.charged_tokens}/{plan.budget.max_total_tokens} token</p>
      {!!view.convergence?.blocking_issue_ids.length && <p>阻断问题 {view.convergence.blocking_issue_ids.join('、')}</p>}
      {!needsAttention && !!questions.length && <ul>{questions.map(question => <li key={question}>{question}</li>)}</ul>}
      <ul>{plan.tasks.map(task => <li key={task.task_id}>
        <strong>{roles[task.role] ?? task.role}</strong> · {statuses[task.status]}{task.error && ` · ${task.error}`}
        {!!task.input_object_refs.length && <small>对象 {task.input_object_refs.join('、')}</small>}
        {!!task.dependency_task_ids.length && <small>依赖 {task.dependency_task_ids.map(key => {
          const role = plan.tasks.find(item => item.task_id === key)?.role ?? key;
          return roles[role] ?? role;
        }).join('、')}</small>}
        {view.retryable_task_ids?.includes(task.task_id) &&
          <button type="button" disabled={pending || busy}
            onClick={() => void act('retry', { task_id: task.task_id })}>重试该任务</button>}
      </li>)}</ul>
    </details>
    {(canReplan || full) && <div className="impact-edit">
      {actions.includes('decide') && !!view.alternatives?.length && <label>竞争方案<select value={choice} onChange={event => setChoice(event.target.value)}>
        <option value="">选择方案</option>
        {view.alternatives.map(item => <option key={item.operation_id} value={item.operation_id}>{item.reason}</option>)}
      </select></label>}
      <label>{full ? '确认理由' : '处理依据'}<textarea rows={2} value={reason} maxLength={4000}
        onChange={event => setReason(event.target.value)} /></label>
    </div>}
    {plan.status === 'budget' && <div className="impact-edit">
      <label>调整变更 Token 额度<input type="number" min={plan.budget.max_total_tokens}
        max={300000} value={budget} onChange={event => setBudget(event.target.value)} /></label>
      <label>调整模型调用额度<input type="number" min={plan.budget.max_model_calls} max={50}
        value={calls} onChange={event => setCalls(event.target.value)} /></label>
    </div>}
    <div className="action-row">
      {actions.includes('pause') && <button type="button" disabled={pending} onClick={() => void act('pause')}>暂停执行</button>}
      {actions.includes('resume') &&
        <button type="button" disabled={pending || busy} onClick={() => void act('resume', {
          ...(budget ? { max_total_tokens: Number(budget) } : {}), ...(calls ? { max_model_calls: Number(calls) } : {}),
        })}>继续执行</button>}
      {canReplan && <button type="button" disabled={pending || busy || !reason.trim() || (!choice && !actions.includes('replan'))}
        onClick={() => void act(choice ? 'decide' : 'replan', { reason, ...(choice ? { operation_id: choice } : {}) })}>
        {choice ? '确认方案' : '提交补充并继续'}</button>}
      {full && <button type="button" disabled={pending || busy || !reason.trim()}
        onClick={() => void act('start_full_discussion', { reason })}>进入完整讨论</button>}
    </div>
  </section>;
}
