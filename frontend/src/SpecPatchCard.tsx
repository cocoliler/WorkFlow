import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, api, discussionPath } from './discussions';
import type { Decision } from './discussions';
import { ChangeExecutionPanel } from './ChangeExecutionPanel';

type Delta = {
  target_id: string; field_path: string; category: 'added' | 'modified' | 'removed';
  before: unknown; after: unknown; source_seqs: number[];
};
type Patch = {
  patch_id: string; base_revision: number; base_draft_id: string; status: 'previewed' | 'applied' | 'canceled';
  result_draft_id?: string;
  preview: {
    can_merge: boolean; changes: Delta[]; conflicts: { message: string; operation_id?: string }[];
    validation_errors: string[]; confirmation_items: string[]; patch_hash: string; preview_hash: string;
  };
};

function valueText(value: unknown) {
  if (value === null || value === undefined) return '无';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

export function SpecPatchCard({ sessionId, changeId, version, confirmed, busy, refresh, locate }: {
  sessionId: string; changeId: string; version: number; confirmed: boolean; busy: boolean;
  refresh: () => void; locate: (seq: number) => void;
}) {
  const path = discussionPath(sessionId) + `/changes/${changeId}/patches`;
  const [patch, setPatch] = useState<Patch>();
  const [pending, setPending] = useState<string>();
  const [error, setError] = useState('');
  const [executionStatus, setExecutionStatus] = useState<string>();
  const retries = useRef(new Map<string, string>());
  const load = useCallback(async (signal?: AbortSignal) => {
    const result = await api<{ items: Patch[] }>(path, undefined, undefined, signal);
    if (!signal?.aborted) setPatch(result.items[0]);
  }, [path]);
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '读取补丁失败');
    });
    return () => controller.abort();
  }, [load, version, executionStatus]);

  async function execute(action: 'generate' | 'apply' | 'cancel') {
    if (busy || pending || !confirmed) return;
    const base = { expected_state_version: version };
    const url = action === 'generate' ? path + '/generate' : path + `/${patch?.patch_id}/actions`;
    const body = action === 'generate' ? base : {
      ...base, action, patch_hash: patch?.preview.patch_hash, preview_hash: patch?.preview.preview_hash,
    };
    const signature = JSON.stringify([url, body]);
    const key = retries.current.get(signature) ?? crypto.randomUUID();
    retries.current.set(signature, key);
    setPending(action);
    setError('');
    try {
      const result = await api<Patch | Decision>(url, body, key);
      retries.current.delete(signature);
      if ('decision' in result && !result.decision.ok) throw new Error(result.decision.message || '补丁尚不能应用');
      if ('patch_id' in result) setPatch(result);
      else await load();
      refresh();
    } catch (cause) {
      if (cause instanceof ApiError && cause.status < 500) retries.current.delete(signature);
      setError(cause instanceof Error ? cause.message : '补丁操作失败');
      refresh();
    } finally {
      setPending(undefined);
    }
  }

  const progress = <ChangeExecutionPanel sessionId={sessionId} changeId={changeId} version={version}
    busy={busy || !!pending} refresh={() => { void load(); refresh(); }} onStatus={setExecutionStatus} />;
  if (!confirmed && !patch) return progress;
  const changes = patch?.preview.changes ?? [];
  const labels = { added: '新增', removed: '移除', modified: '修改' };
  const added = new Set(changes.filter(item => item.category === 'added').map(item => item.target_id)).size;
  const modified = new Set(changes.filter(item => item.category === 'modified').map(item => item.target_id)).size;
  const removed = new Set(changes.filter(item => item.category === 'removed').map(item => item.target_id)).size;
  const applyReady = confirmed && (!executionStatus || executionStatus === 'ready')
    && patch?.status === 'previewed' && patch.preview.can_merge;
  const outcome = !patch ? '' : patch.status === 'applied' ? '已应用' : patch.status === 'canceled' ? '已取消'
    : !confirmed ? '基线已过期' : patch.preview.can_merge ? '预合并通过' : '预合并未通过';
  const historical = patch && (!confirmed || patch.status !== 'previewed');
  return <section aria-label="规格补丁" className="spec-changes">
    {!historical && patch && <p className="impact-meta">规格补丁 · {outcome}</p>}
    {progress}
    {pending && <p role="status">{pending === 'generate' ? '正在生成规格补丁…' : '正在处理补丁…'}</p>}
    {error && <p role="alert">{error}</p>}
    {!historical && patch && !patch.preview.can_merge &&
      <p className="impact-notice">{patch.preview.conflicts[0]?.message ?? patch.preview.validation_errors[0]}</p>}
    {patch && <details><summary>{historical ? `规格补丁${outcome} · 查看差异` : '查看补丁差异和校验依据'}</summary>
      <p className="impact-meta">基线 v{patch.base_revision} · 新增 {added} · 修改 {modified} · 移除 {removed}</p>
      {[...patch.preview.conflicts.map(item => item.message), ...patch.preview.validation_errors].map((message, index) =>
        <p key={index} className="impact-notice">{message}</p>)}
      {changes.map((item, index) => <section key={index}>
        <header><strong>{item.target_id} · {item.field_path}</strong><span data-diff={item.category}>{labels[item.category]}</span></header>
        <p data-diff="removed">{valueText(item.before)}</p><p data-diff="added">{valueText(item.after)}</p>
        <div className="references">{item.source_seqs.map(seq => <button type="button" key={seq} onClick={() => locate(seq)}>#{seq}</button>)}</div>
      </section>)}
    </details>}
    {confirmed && <div className="action-row">
      {applyReady && <button type="button" className="primary" disabled={busy || !!pending} onClick={() => void execute('apply')}>应用补丁</button>}
      {patch?.status !== 'applied' && (!executionStatus || executionStatus === 'ready') &&
        <button type="button" disabled={busy || !!pending} onClick={() => void execute('generate')}>
        {patch ? '重新生成' : '生成补丁预览'}</button>}
      {patch?.status === 'previewed' && <button type="button" disabled={busy || !!pending} onClick={() => void execute('cancel')}>取消补丁</button>}
    </div>}
  </section>;
}
