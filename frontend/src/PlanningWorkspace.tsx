import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './apiClient';
import { useProject } from './ProjectContext';
import { useTheme } from './ThemeProvider';
import { SpecEditor } from './planning/forms';
import './planning/se-workspace.css';
import './planning/review.css';
import { WorkflowReview, type OpenSpec, type Origin } from './planning/WorkflowReview';

type Mode = 'REAL' | 'TEST';
import { listSpecs, type Spec } from './planning/plan';
type Assumption = { id: string; text: string; impact: 'low' | 'critical' };
type Task = {
  task_id: string; name: string; description: string; assigned_role: string; priority: string;
  source_requirement_ids: string[]; dependencies: string[]; acceptance_criteria: string[];
  deliverables: { id: string; text: string }[]; assumptions: Assumption[];
};
type Run = {
  id: string; spec_revision_id: string; spec_hash: string; mode: Mode; fixture_id?: string; status: string;
  result?: {
    proposal?: { tasks: Task[]; blocking_questions: string[] };
    error?: { code: string; message: string }; elapsed_ms: number; uncovered_requirement_ids?: string[];
    attempts?: { index: number; elapsed_ms: number; error_code: string | null }[];
    validation_report?: { errors: { code: string; path: string; message: string }[] };
  } | null;
};
type Plan = { id: string; revision: number; run_id: string };
type Options = { fixtures: string[]; real_configured: boolean; model: string };

const labels: Record<string, string> = {
  QUEUED: '排队中', RUNNING: '规划中', SUCCEEDED: '待审核', NEEDS_INPUT: '待补充',
  FAILED: '失败', CANCELED: '已取消',
};
const modeLabels = { REAL: '真实模型', TEST: '固定样例' };
const active = (run: Run) => run.status === 'QUEUED' || run.status === 'RUNNING';

export function PlanningWorkspace({ openSpec, preferredDraft, active }: { openSpec: OpenSpec; preferredDraft: string | null; active: boolean }) {
  const { projectId } = useProject();
  const { theme } = useTheme();
  const [tab, setTab] = useState<'spec' | 'plan'>('plan');
  const [origin, setOrigin] = useState<Origin | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [versionSlot, attachVersions] = useState<HTMLDivElement | null>(null);
  const [spec, setSpec] = useState<Spec | undefined>();
  const [useLatest, setUseLatest] = useState(false);
  useEffect(() => { if (preferredDraft) { setTab('spec'); setUseLatest(false); } }, [preferredDraft]);
  return <div className="planning-workspace-root application" data-theme={theme}>
    <div className={'page project-page' + (tab === 'spec' ? ' spec-page' : '')}>
      <div className="project-columns" data-collapsed={collapsed}>
        <aside className="workspace-sidebar" aria-label="规划工作台">
          <div className="sidebar-heading">{!collapsed && <h2>项目工作台</h2>}
            <button className="sidebar-toggle" aria-label={collapsed ? '展开左栏' : '收起左栏'}
              aria-expanded={!collapsed} aria-controls="planning-sidebar-body" onClick={() => setCollapsed(!collapsed)}>{collapsed ? '›' : '‹'}</button></div>
          <div id="planning-sidebar-body" className="sidebar-body" hidden={collapsed}>
            <div ref={attachVersions} />
            <ProjectPlanning projectId={projectId} preferredDraft={useLatest ? null : preferredDraft} showSpec={setSpec} visible={active}
              onReview={runId => {
                if (document.querySelector('[data-unsaved-plan="true"]') && !window.confirm('打开候选并放弃未保存的修改？')) return;
                setOrigin({ run_id: runId }); setTab('plan');
              }} />
          </div>
        </aside>
        <div className="project-content">
          <nav className="tabs" aria-label="规划工作区">
            <button aria-current={tab === 'spec' ? 'page' : undefined} onClick={() => setTab('spec')}>设计规格</button>
            <button aria-current={tab === 'plan' ? 'page' : undefined} onClick={() => setTab('plan')}>任务规划</button>
          </nav>
          {tab === 'spec' && <>
            <header className="spec-heading"><div><h1>设计规格</h1>
              <p className="spec-status">{spec ? '签收规格 v' + spec.revision : '尚无已签收设计规格'}</p>
            </div>{spec && <div className="actions spec-actions"><button className="spec-quiet"
              onClick={() => openSpec(spec.session_id, spec.draft_id)}>打开讨论来源</button>
              <button className="primary" onClick={() => setTab('plan')}>进入任务规划</button></div>}</header>
            {spec ? <fieldset disabled className="signed-spec-fields"><SpecEditor spec={spec.content} issues={[]} setSpec={() => {}} /></fieldset>
              : <section className="empty"><p>请先在需求讨论工作区评审并签收规格。</p></section>}
          </>}
          <div hidden={tab !== 'plan'}>
            <WorkflowReview root={'/projects/' + projectId} origin={origin} openSpec={openSpec} versionSlot={versionSlot} active={active}
              openActivity={() => { setUseLatest(true); setCollapsed(false); setTab('spec'); }} />
          </div>
        </div>
      </div>
    </div>
  </div>;
}
function ProjectPlanning({ projectId, preferredDraft, onReview, showSpec, visible }: {
  projectId: string; preferredDraft: string | null; onReview: (runId: string) => void; showSpec: (spec: Spec | undefined) => void; visible: boolean;
}) {
  const root = `/projects/${encodeURIComponent(projectId)}`;
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [specId, selectSpec] = useState('');
  const [options, setOptions] = useState<Options | null>(null);
  const [handoff, setHandoff] = useState<{ id: string; ready: boolean; message?: string }>();
  useEffect(() => {
    if (!specId) return;
    const controller = new AbortController();
    void api(root + '/spec-revisions/' + specId + '/planning-input', undefined, undefined, controller.signal)
      .then(() => { if (!controller.signal.aborted) setHandoff({ id: specId, ready: true }); })
      .catch(cause => { if (!controller.signal.aborted) setHandoff({ id: specId, ready: false, message: cause.message }); });
    return () => controller.abort();
  }, [root, specId, visible, preferredDraft]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [plans, setPlans] = useState<Record<Mode, Plan[]>>({ REAL: [], TEST: [] });
  const [mode, setMode] = useState<Mode>('REAL');
  const [fixture, setFixture] = useState('');
  const [selected, selectRun] = useState('');
  const [constraints, setConstraints] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const writes = useRef(new Map<string, string>());
  const selectedRun = runs.find(run => run.id === selected);
  const selectedSpec = specs.find(spec => spec.id === selectedRun?.spec_revision_id);
  useEffect(() => { showSpec(specs.find(row => row.id === specId)); }, [specs, specId, showSpec]);
  const proposal = selectedRun?.result?.proposal;
  const applied = selectedRun && plans[selectedRun.mode].find(plan => plan.run_id === selectedRun.id);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const next = await api<Run[]>(root + '/planning-runs', undefined, undefined, signal);
    if (!signal?.aborted) setRuns(next);
  }, [root]);

  const load = useCallback(async (signal?: AbortSignal) => {
    const [settings, revisions, real, test] = await Promise.all([
      api<Options>(root + '/planning-options', undefined, undefined, signal),
      listSpecs(root, signal),
      api<Plan[]>(root + '/planning-plans?mode=REAL', undefined, undefined, signal),
      api<Plan[]>(root + '/planning-plans?mode=TEST', undefined, undefined, signal),
      refresh(signal),
    ]);
    if (signal?.aborted) return;
    setOptions(settings);
    setSpecs(revisions);
    selectSpec(current => revisions.find(item => item.draft_id === preferredDraft)?.id || (revisions.some(row => row.id === current) ? current : '') || revisions.at(-1)?.id || '');
    setPlans({ REAL: real, TEST: test });
  }, [root, refresh, preferredDraft]);

  useEffect(() => {
    const controller = new AbortController();
    if (!visible) return;
    void load(controller.signal).catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [load, visible]);

  const hasActive = runs.some(active);
  useEffect(() => {
    if (!hasActive) return;
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      void refresh(controller.signal).catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    }, 1000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [hasActive, refresh]);

  async function command<T>(suffix: string, body: object, action: (result: T) => void, reload = false) {
    setBusy(true);
    setError('');
    setNotice('');
    const intent = suffix + JSON.stringify(body);
    const key = writes.current.get(intent) ?? crypto.randomUUID();
    writes.current.set(intent, key);
    try {
      const value = await api<T>(root + suffix, body, key);
      writes.current.delete(intent);
      action(value);
      if (reload) await load(); else await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '请求失败');
    } finally {
      setBusy(false);
    }
  }

  function openRun(id: string) {
    selectRun(id);
    setNotice('');
  }

  return <section className="panel backend-panel" aria-label="项目规划服务"><h3>项目规划服务</h3>
    {error && <p role="alert">{error} <button onClick={() => { setError(''); void load().catch(cause => setError(cause.message)); }}>刷新</button></p>}
    {notice && <p role="status">{notice}</p>}
    {!!specs.length ? <form className="backend-section" onSubmit={event => {
      event.preventDefault();
      if (!specId || busy || handoff?.id !== specId || !handoff.ready) return;
      void command<Run>('/planning-runs', { spec_revision_id: specId, mode, planning_constraints: constraints.split('\n').map(value => value.trim()).filter(Boolean), ...(mode === 'TEST' ? { fixture_id: fixture } : {}) },
        run => openRun(run.id));
    }}>
      <label>签收规格<select value={specId} onChange={event => selectSpec(event.target.value)}>
        {specs.map(spec => <option key={spec.id} value={spec.id}>v{spec.revision} · {spec.content.product_name}</option>)}
      </select></label>
      <label>规划模式<select value={mode} onChange={event => setMode(event.target.value as Mode)}>
        <option value="REAL">真实模型</option><option value="TEST">固定样例</option>
      </select></label>
      {mode === 'REAL' && options && <p>{options.real_configured ? options.model : '后端未配置模型密钥。'}</p>}
      {mode === 'TEST' && <label>固定样例<select value={fixture} onChange={event => setFixture(event.target.value)} required>
        <option value="">选择样例</option>{options?.fixtures.map(item => <option key={item}>{item}</option>)}
      </select></label>}
      <label>补充规划要求<textarea rows={2} maxLength={2000} value={constraints}
        onChange={event => setConstraints(event.target.value)} /></label>
      <p>{handoff?.id !== specId ? '正在核对规格交接' : handoff.ready ? '规格已完成正式交接' : handoff.message}</p>
      <button type="submit" className="primary" disabled={busy || !options || handoff?.id !== specId || !handoff.ready || (mode === 'REAL' ? !options.real_configured : !fixture)}>发起规划</button>
    </form> : <p>暂无计划。请在讨论中签收并交接规格。</p>}
    {!!runs.length && <section aria-label="规划历史"><h2>规划历史</h2><ul className="planning-history">
      {runs.map(run => <li key={run.id}><button type="button" aria-pressed={selected === run.id} onClick={() => openRun(run.id)}>
        {specs.find(spec => spec.id === run.spec_revision_id)?.content.product_name ?? run.spec_revision_id} · {modeLabels[run.mode]} · {plans[run.mode].some(plan => plan.run_id === run.id) ? '已应用' : labels[run.status]}
      </button></li>)}
    </ul></section>}
    {selectedRun && <section aria-label="规划结果">
      <h2>{applied ? '已应用' : labels[selectedRun.status]} · {modeLabels[selectedRun.mode]}</h2>
      <p>输入规格 {selectedSpec ? `v${selectedSpec.revision} · ${selectedSpec.content.product_name}` : selectedRun.spec_revision_id}</p>
      {selectedRun.result?.error && <p>{selectedRun.result.error.code} · {selectedRun.result.error.message}</p>}
      {!!selectedRun.result?.uncovered_requirement_ids?.length && <p>未覆盖需求 {selectedRun.result.uncovered_requirement_ids.join('、')}</p>}
      {!!selectedRun.result?.attempts?.length && <details><summary>模型尝试 · {selectedRun.result.elapsed_ms} ms</summary>
        <ul>{selectedRun.result.attempts.map(attempt => <li key={attempt.index}>
          第 {attempt.index} 次 · {attempt.elapsed_ms} ms · {attempt.error_code ?? '完成'}
        </li>)}</ul>
      </details>}
      {!!selectedRun.result?.validation_report?.errors.length && <ul>{selectedRun.result.validation_report.errors.map((issue, index) =>
        <li key={index}>{issue.path} · {issue.message}</li>)}</ul>}
      {active(selectedRun) && <button disabled={busy} onClick={() => void command('/planning-runs/' + selectedRun.id + '/cancel', {}, () => {})}>取消规划</button>}
      {['FAILED', 'CANCELED'].includes(selectedRun.status) && <button disabled={busy}
        onClick={() => void command<Run>('/planning-runs/' + selectedRun.id + '/retry', {}, run => openRun(run.id))}>重试规划</button>}
      {!!proposal?.blocking_questions.length && <ul>{proposal.blocking_questions.map(question => <li key={question}>{question}</li>)}</ul>}
      {proposal && <>
        <p>{proposal.tasks.length} 个候选任务</p>
        <details><summary>候选 JSON、校验诊断与用量</summary>
          <pre>{JSON.stringify(selectedRun.result, null, 2)}</pre>
        </details>
        <button type="button" onClick={() => onReview(selectedRun.id)}>打开候选并审核</button>
      </>}
      {applied && <p>已冻结计划 v{applied.revision}</p>}
    </section>}
  </section>;
}
