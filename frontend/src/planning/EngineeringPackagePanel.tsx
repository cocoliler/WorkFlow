import { useEffect, useState } from 'react';
import { api } from '../apiClient';
import { useProject } from '../ProjectContext';
import { projectPath } from '../WorkspaceHeader';

type HandoffStatus = 'AWAITING_EXECUTION_BINDING' | 'PREVIEW_ONLY' | 'BLOCKED';
type EngineeringPackage = {
  package_hash: string;
  content: {
    schema_version: string;
    source_spec: { revision: number };
    frozen_plan: { revision: number; revision_id: string };
    modules: unknown[];
    tasks: unknown[];
    runtime_workflows: { flow_id: string; status: 'PROJECTED' | 'UNDECLARED' | 'INVALID' }[];
    capability_requirements: { engineering: unknown[]; runtime: unknown[] };
  };
  handoff: { status: HandoffStatus; registered: boolean; reasons: string[]; execution_preparation_path: string };
};

const statusLabels: Record<HandoffStatus, string> = {
  AWAITING_EXECUTION_BINDING: '等待执行能力绑定',
  PREVIEW_ONLY: '仅供预览',
  BLOCKED: '交付校验存在阻断项',
};
const reasonLabels: Record<string, string> = {
  TEST_PLAN: '此计划来自模拟运行。',
  STALE_SPEC: '来源规格已有新签收版本。',
  SUPERSEDED_PLAN: '已有更新的冻结计划。',
  ARCHIVED_PROJECT: '项目已归档。',
  VALIDATION_BLOCKED: '请检查交付包中的校验结果。',
};

export function EngineeringPackagePanel({ route }: { route: string }) {
  const { projectId } = useProject();
  const [open, setOpen] = useState(false);
  const [snapshot, setSnapshot] = useState<EngineeringPackage | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const path = route + '/engineering-plan-package';
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setSnapshot(null);
    setError('');
    void api<EngineeringPackage>(path, undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setSnapshot(value); })
      .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [open, path, refresh]);

  async function register() {
    if (!snapshot || busy) return;
    setBusy(true); setError('');
    try {
      const value = await api<EngineeringPackage>(path, { expected_package_hash: snapshot.package_hash });
      setSnapshot(value);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '登记交付包失败');
    } finally {
      setBusy(false);
    }
  }

  const projected = snapshot?.content.runtime_workflows.filter(flow => flow.status === 'PROJECTED').length;
  return <details className="panel form-panel engineering-package" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>工程规划交付包</summary>
    {open && !snapshot && !error && <p role="status">正在生成交付包…</p>}
    {error && <p role="alert">{error} <button onClick={() => setRefresh(value => value + 1)}>重新读取</button></p>}
    {open && snapshot && <>
      <p role="status"><strong>{statusLabels[snapshot.handoff.status]}</strong>
        {snapshot.handoff.registered && ' · 已登记交接'}</p>
      {snapshot.handoff.reasons.length > 0 && <ul>{snapshot.handoff.reasons.map(reason =>
        <li key={reason}>{reasonLabels[reason] ?? reason}</li>)}</ul>}
      <dl>
        <dt>来源</dt><dd>签收规格 v{snapshot.content.source_spec.revision} · 冻结计划 v{snapshot.content.frozen_plan.revision}</dd>
        <dt>范围</dt><dd>{snapshot.content.tasks.length} 项任务 · {snapshot.content.modules.length} 个模块
          {projected ? ` · ${projected} 个运行期工作流` : ''}</dd>
        <dt>交付包摘要</dt><dd><code>{snapshot.package_hash}</code></dd>
      </dl>
      <div className="actions">
        {snapshot.handoff.status === 'AWAITING_EXECUTION_BINDING' && !snapshot.handoff.registered &&
          <button className="primary" disabled={busy || !!error} onClick={() => void register()}>登记执行交接</button>}
        <a href={'/api/v1' + path + '?download=true'} download>下载交付包 JSON</a>
        {snapshot.handoff.status === 'AWAITING_EXECUTION_BINDING' &&
          <a href={projectPath(projectId, 'execution') + '?plan=' + encodeURIComponent(snapshot.content.frozen_plan.revision_id)}>
            进入开发执行
          </a>}
        <a href={snapshot.handoff.execution_preparation_path}>查看执行准备 1.0</a>
      </div>
    </>}
  </details>;
}
