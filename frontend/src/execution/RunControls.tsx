import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import type { RunSnapshot } from './RunActivity';

const active = new Set(['QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'WAITING_USER']);
const decisionLabels: Record<string, string> = {
  PENDING: '待处理', APPROVED: '已批准', DENIED: '已拒绝', EXPIRED: '已过期', CANCELED: '已取消',
};

export function RunControls({ path, snapshot, refresh, update }: {
  path: string; snapshot: RunSnapshot; refresh: () => void; update: (run: RunSnapshot) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [note, setNote] = useState('');
  const [target, setTarget] = useState('');
  const [reconciled, setReconciled] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), [path]);

  async function submit<T>(operation: string, body: object, done: (result: T) => void) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true); setError(''); setFeedback('');
    try {
      const result = await api<T>(path + operation, body, undefined, controller.signal);
      if (!controller.signal.aborted) done(result);
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '操作失败');
    } finally {
      if (pending.current === controller) pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function command(action: 'pause' | 'resume' | 'retry') {
    void submit<RunSnapshot>('/commands', {
      command_id: crypto.randomUUID(), expected_revision: snapshot.control_revision, action,
      ...(action === 'retry' && reconciled ? { reconciled: true } : {}),
    }, run => {
      update(run);
      if (action === 'retry') refresh();
    });
  }

  const isActive = active.has(snapshot.status) && !snapshot.cancel_requested;
  const canPause = isActive && ['QUEUED', 'RUNNING', 'WAITING_USER'].includes(snapshot.status);
  const canRetry = snapshot.retry_available === true;
  const targetValid = !target || snapshot.nodes.some(node => node.node_id === target &&
    node.kind === 'agent' && ['PENDING', 'RUNNING'].includes(node.status));
  if (!isActive && !canRetry && !snapshot.approvals?.length) return null;
  return <section aria-label="运行控制" className="execution-controls">
    {(canPause || snapshot.status === 'PAUSED' || canRetry) && <div className="execution-actions">
      {canPause && <button type="button" disabled={busy} onClick={() => command('pause')}>暂停运行</button>}
      {isActive && snapshot.status === 'PAUSED' &&
        <button type="button" disabled={busy} onClick={() => command('resume')}>恢复运行</button>}
      {canRetry && snapshot.reconciliation_required && <label className="execution-check">
        <input type="checkbox" checked={reconciled} onChange={event => setReconciled(event.target.checked)} />
        已在工作区核对未确认的工具影响
      </label>}
      {canRetry && <button type="button" disabled={busy || !!snapshot.reconciliation_required && !reconciled}
        onClick={() => command('retry')}>重试未完成任务</button>}
    </div>}
    {!!snapshot.approvals?.length && <details className="execution-control-detail"
      open={snapshot.approvals.some(approval => approval.status === 'PENDING') || undefined}>
      <summary>人工审批</summary>
      <ul className="execution-list">
        {snapshot.approvals.map(approval => <li key={approval.id}>
          <strong>{approval.subject.title || approval.node_id}</strong> · {decisionLabels[approval.status] || approval.status}
          <details>
            <summary>查看操作、输入证据和摘要</summary>
            <p>{approval.subject.action} · <code>{approval.subject_hash}</code></p>
            <p>有效期至 <time dateTime={approval.expires_at}>{new Date(approval.expires_at).toLocaleString('zh-CN')}</time></p>
            <ul className="execution-list">{approval.subject.inputs.map(input => <li key={input.port}>
              <a href={'/api/v1' + path + '/artifacts/' + encodeURIComponent(input.id) + '?download=true'}>
                <code>{input.port}</code></a> · <code>{input.sha256}</code>
            </li>)}</ul>
          </details>
          {isActive && approval.status === 'PENDING' && <div className="execution-actions">
            {(['approve', 'deny'] as const).map(decision => <button type="button" disabled={busy} key={decision}
              onClick={() => void submit<RunSnapshot>('/approvals/' + encodeURIComponent(approval.id),
                { subject_hash: approval.subject_hash, decision }, update)}>
              {decision === 'approve' ? '批准此操作' : '拒绝此操作'}
            </button>)}
          </div>}
        </li>)}
      </ul>
    </details>}
    {isActive && snapshot.accepts_guidance && <details className="execution-control-detail">
      <summary>补充实现指导</summary><form onSubmit={event => {
      event.preventDefault();
      if (!note.trim() || !targetValid) return;
      void submit('/instructions', {
        instruction_id: crypto.randomUUID(), scope: target ? 'node' : 'run',
        ...(target ? { target_id: target } : {}), text: note.trim(),
      }, () => { setNote(''); setFeedback('指导已记录，Agent 会在下一次安全的模型调用前读取。'); });
    }}>
      <label className="execution-field">指导范围
        <select value={target} onChange={event => setTarget(event.target.value)}>
          <option value="">整个运行</option>
          {snapshot.nodes.filter(node => node.kind === 'agent' && ['PENDING', 'RUNNING'].includes(node.status))
            .map(node => <option value={node.node_id} key={node.node_id}>{node.title}</option>)}
        </select>
      </label>
      <label className="execution-field">补充实现指导
        <textarea rows={2} maxLength={1500} value={note} onChange={event => setNote(event.target.value)} />
      </label>
      <button type="submit" disabled={busy || !note.trim() || !targetValid}>发送指导</button>
    </form></details>}
    {feedback && <p role="status">{feedback}</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
