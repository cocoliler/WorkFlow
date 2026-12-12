import { useEffect, useState } from 'react';
import { api, discussionPath, type Session } from './discussions';
import './changeImpact.css';

const sources = { planning: '规划', development: '开发', integration: '集成', testing: '测试' };
const severity = { blocking: '阻断', major: '重要', minor: '一般' };
const statuses = { pending: '待审阅', deferred: '已暂缓', rejected: '已拒绝', linked: '已关联变更',
  stale: '原规格已更新', manual_review: '证据重复，待人工复核', routed_to_execution: '由执行侧处理',
  routed_to_planning: '由规划侧处理', resolved: '下游已验证通过' };
type Item = {
  feedback_id: string; source: keyof typeof sources; severity: keyof typeof severity; summary: string;
  status: keyof typeof statuses; revision: number; workflow_run_id: string; draft_id: string;
  source_spec_revision_id: string; affected_requirement_ids: string[]; affected_design_object_ids: string[];
  evidence_refs: { kind: string; ref_id: string; sha256: string }[]; suggested_action?: string;
  change_id: string | null; result_draft_id: string | null;
};
type Page = { items: Item[]; next_before: number | null };

export function ExecutionFeedback({ session, busy, onLinked, openDraft }: {
  session: Session; busy: boolean; onLinked: () => void; openDraft: (id: string) => void;
}) {
  const path = discussionPath(session.id) + '/execution-feedback';
  const [show, setShow] = useState(false);
  const [page, setPage] = useState<Page>();
  const [reload, setReload] = useState(0);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [analysis, setAnalysis] = useState<Record<string, string>>({});
  const [targets, setTargets] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!show) return;
    const controller = new AbortController();
    api<Page>(path, undefined, undefined, controller.signal)
      .then(result => { setPage(result); setError(''); })
      .catch(cause => { if (!controller.signal.aborted) setError(String(cause.message)); });
    return () => controller.abort();
  }, [path, show, reload, session.state_version]);

  async function act(item: Item, action: 'accept' | 'defer' | 'reject') {
    setPending(true);
    setError('');
    try {
      const target = targets[item.feedback_id]?.trim();
      const result = await api<Item>(`${path}/${item.feedback_id}/decision`, {
        action, expected_revision: item.revision, expected_state_version: session.state_version,
        ...(action === 'accept' && { analysis_request: analysis[item.feedback_id].trim(),
          ...(target && { target_id: target }) }),
      }, crypto.randomUUID());
      setPage(current => current && { ...current, items: current.items.map(row => row.feedback_id === item.feedback_id ? result : row) });
      if (result.change_id) onLinked();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '反馈处理失败');
    } finally {
      setPending(false);
    }
  }

  async function older(before: number) {
    setPending(true);
    try {
      const result = await api<Page>(`${path}?before=${before}`);
      setPage(current => current && { ...result, items: [...current.items, ...result.items] });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取历史反馈失败');
    } finally {
      setPending(false);
    }
  }

  return <details className="change-impact next-step" open={show} onToggle={event => setShow(event.currentTarget.open)}>
    <summary>下游执行反馈</summary>
    {show && <>
      <div className="action-row"><button type="button" disabled={pending}
        onClick={() => setReload(value => value + 1)}>刷新反馈</button></div>
      {error && <p role="alert">{error}</p>}
      {!error && !page && <p role="status">正在读取反馈…</p>}
      {!error && page?.items.length === 0 && <p>暂无下游反馈。</p>}
      {page?.items.map(item => {
        const refs = [...item.affected_requirement_ids, ...item.affected_design_object_ids];
        const proposal = analysis[item.feedback_id] ?? '';
        const canDecide = ['pending', 'deferred'].includes(item.status);
        return <section key={item.feedback_id} aria-label={item.summary} style={{ overflowWrap: 'anywhere' }}>
          <h4>{item.summary}</h4>
          <p className="impact-meta">{sources[item.source]} · {severity[item.severity]} · {statuses[item.status]}</p>
          <small>运行 {item.workflow_run_id}</small>
          <small>下游规格 {item.source_spec_revision_id}</small>
          <button type="button" onClick={() => openDraft(item.draft_id)}>查看原签收版本</button>
          {item.result_draft_id && <button type="button" onClick={() => openDraft(item.result_draft_id!)}>查看修订版本</button>}
          {!!refs.length && <p>涉及 {refs.join('、')}</p>}
          <details><summary>执行证据（{item.evidence_refs.length}）</summary>
            {item.suggested_action && <p>{item.suggested_action}</p>}
            <ul>{item.evidence_refs.map(entry => <li key={entry.ref_id + entry.sha256}>
              {entry.kind} · <code>{entry.ref_id}</code><small>SHA-256 {entry.sha256}</small>
            </li>)}</ul>
            {!item.evidence_refs.length && <p>此反馈缺少执行证据，仅供人工分析。</p>}
          </details>
          {item.status === 'linked' && <p>请在影响分析卡片审阅变更。下游验证通过后，反馈才会关闭。</p>}
          {canDecide && <>
            <label className="impact-edit">本次要分析的变更
              <textarea maxLength={2000} value={proposal} placeholder="写明要修改的行为、验收条件或对象"
                onChange={event => setAnalysis({ ...analysis, [item.feedback_id]: event.target.value })} />
            </label>
            {!refs.length && <label className="impact-edit">签收规格对象 ID
              <input maxLength={160} value={targets[item.feedback_id] ?? ''}
                onChange={event => setTargets({ ...targets, [item.feedback_id]: event.target.value })} />
            </label>}
            <div className="action-row">
              <button type="button" className="primary" disabled={busy || pending || !proposal.trim()
                || session.status !== 'completed' || (!refs.length && !targets[item.feedback_id]?.trim())}
                onClick={() => void act(item, 'accept')}>接受分析</button>
              {item.status !== 'deferred' && <button type="button" disabled={busy || pending}
                onClick={() => void act(item, 'defer')}>暂缓</button>}
              <button type="button" disabled={busy || pending} onClick={() => void act(item, 'reject')}>拒绝</button>
            </div>
          </>}
          {item.status === 'manual_review' && <div className="action-row"><button type="button"
            disabled={busy || pending} onClick={() => void act(item, 'reject')}>拒绝</button></div>}
        </section>;
      })}
      {page?.next_before && <button type="button" disabled={pending} onClick={() => void older(page.next_before!)}>
        加载更早的反馈
      </button>}
    </>}
  </details>;
}
