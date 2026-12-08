import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { useProject } from '../ProjectContext';
import { useWorkspaceState } from '../workspaceMemory';
import { runStatus, type RunSummary } from './RunActivity';
import './execution.css';

type Artifact = { id: string; node_id: string; deliverable_id: string; sha256: string; size_bytes: number };
type Manifest = {
  build_profile: string; build_environment: string; generated_at: string; artifacts: Artifact[];
  checks: { case_id: string; status: string; node_id: string; evidence_id: string }[];
  coverage: { requirement_id: string; status: string; checks: string[] }[];
  reproduction_commands: string[];
};
type Delivery = {
  status: 'NOT_DELIVERED' | 'AWAITING_ACCEPTANCE' | 'ACCEPTED'; reason?: string | null;
  manifest: Manifest | null; manifest_hash: string | null; accepted_at: string | null;
};

export function DeliveryWorkspace({ openExecution }: { openExecution: () => void }) {
  const { projectId, project } = useProject();
  const base = '/projects/' + encodeURIComponent(projectId) + '/execution-runs';
  const [runId, setRunId] = useWorkspaceState('delivery.selectedRun', () => '');
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [delivery, setDelivery] = useState<{ runId: string; record: Delivery } | null>(null);
  const [error, setError] = useState('');
  const [viewRevision, setViewRevision] = useState(0);
  const [accepting, setAccepting] = useState(false);
  const acceptance = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    void api<{ items: RunSummary[] }>(base, undefined, undefined, controller.signal).then(page => {
      if (controller.signal.aborted) return;
      setRuns(page.items);
      setRunId(id => page.items.some(item => item.id === id) ? id : page.items[0]?.id ?? '');
    }).catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [base, viewRevision, setRunId]);

  useEffect(() => {
    if (!runId) return;
    const controller = new AbortController();
    setError('');
    void api<Delivery>(base + '/' + encodeURIComponent(runId) + '/delivery',
      undefined, undefined, controller.signal).then(record => {
      if (!controller.signal.aborted) setDelivery({ runId, record });
    }).catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => {
      controller.abort();
      acceptance.current?.abort(); acceptance.current = null;
    };
  }, [base, runId, viewRevision]);

  const record = delivery?.runId === runId ? delivery.record : null;
  const manifest = record?.manifest;
  const run = runs?.find(item => item.id === runId);
  const path = base + '/' + encodeURIComponent(runId);
  const canAccept = record?.status === 'AWAITING_ACCEPTANCE' && !project.archived_at;

  async function accept() {
    if (!canAccept || !record?.manifest_hash || acceptance.current) return;
    const controller = new AbortController();
    acceptance.current = controller;
    setAccepting(true); setError('');
    try {
      const result = await api<Delivery>(path + '/delivery/accept', { manifest_hash: record.manifest_hash },
        undefined, controller.signal);
      if (!controller.signal.aborted) setDelivery({ runId, record: result });
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '验收未完成');
    } finally {
      if (acceptance.current === controller) acceptance.current = null;
      if (!controller.signal.aborted) setAccepting(false);
    }
  }

  return <main className="execution-workspace" aria-labelledby="delivery-title">
    <header className="execution-row">
      <h1 id="delivery-title">软件交付</h1>
      <div className="execution-actions">
        <button type="button" onClick={() => { setViewRevision(value => value + 1); setAccepting(false); }}>刷新结果</button>
        <button type="button" onClick={openExecution}>查看工程执行</button>
      </div>
    </header>
    {error && <p role="alert">{error}</p>}
    {!runs && !error && <p role="status">正在读取运行记录…</p>}
    {runs?.length === 0 && <p>当前项目还没有工程运行。</p>}
    {!!runs?.length && <label className="execution-field">工程运行
      <select value={runId} onChange={event => { setRunId(event.target.value); setAccepting(false); }}>
        {runs.map(row => <option key={row.id} value={row.id}>{row.id.slice(0, 8)} · {runStatus(row.status)}</option>)}
      </select>
    </label>}
    {run && !record && !error && <p role="status">正在读取交付状态…</p>}
    {record?.status === 'NOT_DELIVERED' && <p role="status">本次运行未生成正式交付物。{record.reason && <> <code>{record.reason}</code></>}</p>}
    {!!manifest && <div className="execution-section">
      <p role="status">{record?.status === 'ACCEPTED' ? '已验收' : '构建通过，等待验收'}</p>
      <dl className="execution-meta">
        <dt>构建配置</dt><dd><code>{manifest.build_profile}</code> · {manifest.build_environment}</dd>
        <dt>清单 SHA-256</dt><dd><code>{record?.manifest_hash}</code></dd>
        {record?.accepted_at && <><dt>验收时间</dt><dd>{new Date(record.accepted_at).toLocaleString('zh-CN')}</dd></>}
      </dl>
      <h2>产物与测试</h2>
      <ul className="execution-list">{manifest.artifacts.map(artifact => <li key={artifact.id}>
        <a href={'/api/v1' + path + '/artifacts/' + encodeURIComponent(artifact.id) + '?download=true'}>
          {artifact.deliverable_id === 'package' ? '下载软件包' : '下载 ' + artifact.deliverable_id}
        </a>
        <small> · {artifact.size_bytes.toLocaleString('zh-CN')} B · <code>{artifact.sha256}</code></small>
      </li>)}</ul>
      <h2>需求验证</h2>
      <ul className="execution-list">{manifest.coverage.map(row => <li key={row.requirement_id}>
        <code>{row.requirement_id}</code> · {row.status === 'PASS' ? '用例通过' : '未验证'}
        {row.checks.length ? ' · ' + row.checks.join('、') : ''}
      </li>)}</ul>
      <details><summary>运行与复测命令</summary>
        {manifest.reproduction_commands.map(command => <pre key={command}><code>{command}</code></pre>)}
      </details>
      {canAccept && <button type="button" disabled={accepting} onClick={() => void accept()}>验收此版本产物</button>}
    </div>}
  </main>;
}
