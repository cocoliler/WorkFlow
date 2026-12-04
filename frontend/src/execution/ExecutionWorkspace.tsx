import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { ContextSidebar } from '../ContextSidebar';
import { paneCss, usePaneSize } from '../PaneResize';
import { useProject } from '../ProjectContext';
import { useWorkspaceState } from '../workspaceMemory';
import { RunActivity, runStatus, type RunSnapshot, type RunSummary } from './RunActivity';
import './execution.css';

type Plan = { id: string; revision: number; plan_hash: string };
type RunList = { enabled: boolean; items: RunSummary[] };
const views = [['launch', '新建运行'], ['history', '运行历史']] as const;

export function ExecutionWorkspace({ openPlanning }: { openPlanning: () => void }) {
  const { project, projectId } = useProject();
  const root = '/projects/' + encodeURIComponent(projectId);
  const [view, setView] = useWorkspaceState<'launch' | 'history'>('execution.view', () => 'launch');
  const [runId, setRunId] = useWorkspaceState('execution.selectedRun', () => '');
  const [collapsed, setCollapsed] = useWorkspaceState('execution.context.collapsed', () => false);
  const size = usePaneSize('workflow.width.execution', 258, 210, 390, 'right');

  const [runs, setRuns] = useState<RunList | null>(null);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [planId, setPlanId] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [startError, setStartError] = useState('');
  const launch = useRef<AbortController | null>(null);
  const runKeys = useRef(new Map<string, string>());

  useEffect(() => () => launch.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    setLoading(true);
    void Promise.all([
      api<RunList>(root + '/execution-runs', undefined, undefined, controller.signal),
      api<Plan[]>(root + '/planning-plans?mode=REAL', undefined, undefined, controller.signal),
    ]).then(([list, versions]) => {
      if (controller.signal.aborted) return;
      setRuns(list);
      setPlans(versions);
      setPlanId(selected => versions.some(plan => plan.id === selected) ? selected : versions[0]?.id ?? '');
      setLoading(false);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : '读取执行工作区失败。');
      setLoading(false);
    });
    return () => controller.abort();
  }, [refresh, root]);

  const plan = plans.find(item => item.id === planId);

  async function start() {
    if (!plan || !runs?.enabled || project.archived_at || launch.current) return;
    const controller = new AbortController();
    launch.current = controller;
    setBusy(true); setStartError('');
    try {
      const binding = await api<{ id: string }>(root + '/execution-bindings',
        { plan_revision_id: plan.id, executor: 'engineering.native' }, undefined, controller.signal);
      const key = runKeys.current.get(binding.id) ?? crypto.randomUUID();
      runKeys.current.set(binding.id, key);
      const run = await api<RunSnapshot>(root + '/execution-runs', { binding_id: binding.id }, key, controller.signal);
      if (controller.signal.aborted) return;
      runKeys.current.delete(binding.id);
      setRuns(current => current && {
        ...current,
        items: [run, ...current.items.filter(item => item.id !== run.id)],
      });
      setRunId(run.id);
      setView('history');
    } catch (cause) {
      if (!controller.signal.aborted) setStartError(cause instanceof Error ? cause.message : '启动验证运行失败。');
    } finally {
      launch.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const selected = runs?.items.find(run => run.id === runId) ?? runs?.items[0];
  return <div className="execution-workspace-root deferred-workspace" data-collapsed={collapsed}
    style={paneCss('--context-width', size.width)}>
    <ContextSidebar label="开发执行导航" collapsed={collapsed} toggle={() => setCollapsed(!collapsed)}
      resize={size.handle('调整执行侧栏宽度')}>
      <nav aria-label="执行视图">{views.map(([key, label]) =>
        <button type="button" key={key} aria-current={key === view ? 'page' : undefined}
          onClick={() => {
            setView(key);
            if (key === 'history' && view !== key) setRefresh(value => value + 1);
          }}>{label}</button>)}</nav>
    </ContextSidebar>
    <main className="execution-workspace">
      <header className="execution-row">
        <h1>{view === 'launch' ? '新建验证运行' : '运行历史'}</h1>
        <button type="button" disabled={loading || busy} onClick={() => setRefresh(value => value + 1)}>刷新列表</button>
      </header>
      {loading && <p role="status">正在读取冻结计划和运行历史…</p>}
      {error && <p role="alert">{error}</p>}
      {view === 'launch' && runs && <>
        <p>验证模式通过本地测试模型驱动原生工具读写文件，并独立检查验证产物。</p>
        {!runs.enabled && <p>当前服务未开启本地文件验证。</p>}
        {project.archived_at && <p>项目已归档，仍可查看运行历史。</p>}
        {plans.length ? <section className="execution-section">
          <label className="execution-field">冻结计划
            <select disabled={busy} value={planId} onChange={event => { setPlanId(event.target.value); setStartError(''); }}>
              {plans.map(item => <option key={item.id} value={item.id}>版本 {item.revision} · {item.id.slice(0, 8)}</option>)}
            </select>
          </label>
          {plan && <p>计划摘要 <code>{plan.plan_hash}</code></p>}
          <button type="button" className="primary" disabled={!runs.enabled || !!project.archived_at || loading || busy || !plan || !!error}
            onClick={() => void start()}>{busy ? '正在绑定并启动…' : '开始验证运行'}</button>
        </section> : <p>暂无正式冻结计划。<button type="button" onClick={openPlanning}>前往任务规划</button></p>}
      </>}
      {startError && <p role="alert">{startError}</p>}
      {view === 'history' && runs && (selected ? <>
        <label className="execution-field">运行
          <select value={selected.id} onChange={event => setRunId(event.target.value)}>
            {runs.items.map(run => <option key={run.id} value={run.id}>
              {new Date(run.created_at).toLocaleString('zh-CN', { hour12: false })} · {run.id.slice(0, 8)}
            </option>)}
          </select>
        </label>
        <RunActivity key={selected.id} root={root} projectId={projectId} runId={selected.id} />
      </> : <p>暂无验证运行。</p>)}
    </main>
  </div>;
}
