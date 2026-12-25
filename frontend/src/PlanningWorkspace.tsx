import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './apiClient';
import { useProject } from './ProjectContext';
import { useTheme } from './ThemeProvider';
import { ContextSidebar } from './ContextSidebar';
import { paneCss, usePaneSize } from './PaneResize';
import { useWorkspaceState } from './workspaceMemory';
import { SpecEditor } from './planning/forms';
import './planning/se-workspace.css';
import './planning/review.css';
import { WorkflowReview, type OpenSpec, type Origin } from './planning/WorkflowReview';
import { PlanningActivity } from './planning/PlanningActivity';
import { WorkspaceDialog } from './planning/WorkspaceDialog';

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
  planning_context?: { mode: 'DESIGN_PACKAGE' | 'SPEC_ONLY'; module_count: number } | null;
  strategy?: 'DIRECT' | 'STAGED';
  incremental?: { impact: { affected_task_ids: string[]; preserved_task_ids: string[] } };
  stage_progress?: {
    phase: string; completed_packages: string[]; active_units: string[]; attempts: number; accounted_tokens: number;
    blueprint: { packages: { id: string; name: string }[] } | null;
    failure?: { unit: string; message: string };
  };
  result?: {
    proposal?: { tasks: Task[]; blocking_questions: string[] };
    error?: { code: string; message: string }; elapsed_ms: number; uncovered_requirement_ids?: string[];
    attempts?: { index: number; elapsed_ms: number; error_code: string | null }[];
    validation_report?: { errors: { code: string; path: string; message: string }[] };
  } | null;
};
type Plan = { id: string; revision: number; run_id: string };
type Options = { fixtures: string[]; real_configured: boolean; model: string; offline_real_fixture?: string | null };
type SampleInstall = { sample: string; spec_revision: Spec; planning_context: { mode: string } };
type SampleList = { samples: string[] };
const sampleLabels: Record<string, string> = {
  campus: '跨园区会议室预约（8 需求 / 9 任务节点）',
  e2e: '离线待办清单（3 需求 / 2 任务节点）',
  ledger: '命令行记账本（4 需求 / 约 8 任务）',
  'spec-only': '纯规格样例（无设计包）',
};
const sampleFixture: Record<string, string> = { campus: 'campus', e2e: 'e2e-handoff' };

const labels: Record<string, string> = {
  QUEUED: '排队中', RUNNING: '规划中', SUCCEEDED: '待审核', NEEDS_INPUT: '待补充',
  FAILED: '失败', CANCELED: '已取消',
};
const modeLabels = { REAL: '真实模型', TEST: '固定样例' };
const active = (run: Run) => run.status === 'QUEUED' || run.status === 'RUNNING';

export function PlanningWorkspace({ openSpec, preferredDraft, clearPreferredDraft }: {
  openSpec: OpenSpec; preferredDraft: string | null; clearPreferredDraft: () => void;
}) {
  const { projectId } = useProject();
  const { theme } = useTheme();
  const [tab, setTab] = useWorkspaceState<'spec' | 'canvas'>('planning.tab', () => 'canvas');
  const [origin, setOrigin] = useWorkspaceState<Origin | null>('planning.origin', () => null);
  const [collapsed, setCollapsed] = useWorkspaceState('planning.collapsed', () => false);
  const [outlineSlot, attachOutline] = useState<HTMLDivElement | null>(null);
  const [queuedReplan, setQueuedReplan] = useState('');
  const [planningPanel, setPlanningPanel] = useState<'launch' | 'history' | null>(null);
  const [spec, setSpec] = useState<Spec | undefined>();
  const [trace, setTrace] = useState<{ spec: Spec; requirementId: string } | null>(null);
  const [wantedSpec, setWantedSpec] = useWorkspaceState<string | null>('planning.preferredSpec', () => null);
  const displayedSpec = trace?.spec ?? spec;
  const size = usePaneSize('workflow.width.planning', 298, 238, 386, 'right');
  useEffect(() => {
    if (preferredDraft) { setTrace(null); setTab('spec'); setWantedSpec(preferredDraft); clearPreferredDraft(); }
  }, [preferredDraft, clearPreferredDraft, setTab, setWantedSpec]);
  return <div className="planning-workspace-root application" data-theme={theme}
    style={paneCss('--planning-side-px', size.width)}>
    <div className={'page project-page' + (tab === 'spec' ? ' spec-page' : '')}>
      <div className="project-columns" data-collapsed={collapsed}>
        <ContextSidebar label="规划工作台" collapsed={collapsed} toggle={() => setCollapsed(!collapsed)}
          resize={size.handle('调整规划侧栏宽度')}>
          <nav className="planning-context-nav" aria-label="规划工作区">
            <button type="button" aria-current={tab !== 'spec' ? 'page' : undefined} onClick={() => setTab('canvas')}>工作台</button>
            <button type="button" aria-current={tab === 'spec' ? 'page' : undefined}
              onClick={() => { setTrace(null); setTab('spec'); }}>设计规格</button>
          </nav>
          <div ref={attachOutline} hidden={tab === 'spec'} />
        </ContextSidebar>
        <div className="project-content">
          {tab === 'spec' && <>
            <header className="spec-heading"><div><h1>设计规格</h1>
              <p className="spec-status">{displayedSpec ? '签收规格 v' + displayedSpec.revision : '尚无已签收设计规格'}</p>
            </div>{displayedSpec && <div className="actions spec-actions"><button className="spec-quiet"
              onClick={() => openSpec(displayedSpec.session_id, displayedSpec.draft_id, trace?.requirementId)}>打开讨论来源</button>
              <button className="primary" onClick={() => setTab('canvas')}>进入任务规划</button></div>}</header>
            {displayedSpec ? <fieldset disabled className="signed-spec-fields">
              <SpecEditor spec={displayedSpec.content} focusRequirementId={trace?.requirementId} issues={[]} setSpec={() => {}} />
            </fieldset>
              : <section className="empty"><p>请先在需求讨论工作区评审并签收规格。</p></section>}
          </>}
          <div className="planning-review-host" hidden={tab === 'spec'}>
            <WorkflowReview root={'/projects/' + projectId} origin={origin} onOpenOrigin={() => setOrigin(null)}
              openLaunch={() => setPlanningPanel('launch')} openHistory={() => setPlanningPanel('history')}
              traceRequirement={(source, requirementId) => { setTrace({ spec: source, requirementId }); setTab('spec'); }}
              outlineSlot={outlineSlot} onReplanQueued={id => { setQueuedReplan(id); setPlanningPanel('history'); }} openActivity={() => {
                setWantedSpec('latest'); setPlanningPanel('launch');
              }} />
          </div>
        </div>
      </div>
    </div>
    <ProjectPlanning projectId={projectId} preferredDraft={wantedSpec} showSpec={setSpec} queuedReplan={queuedReplan}
      panel={planningPanel} setPanel={setPlanningPanel}
      onSelectSpec={() => { setTrace(null); setWantedSpec(null); }} onReview={runId => {
        if (document.querySelector('[data-unsaved-plan="true"]') && !window.confirm('打开候选并放弃未保存的修改？')) return;
        setPlanningPanel(null); setOrigin({ run_id: runId }); setTab('canvas');
      }} />
  </div>;
}

function ProjectPlanning({ projectId, preferredDraft, onReview, showSpec, onSelectSpec, queuedReplan, panel, setPanel }: {
  projectId: string; preferredDraft: string | null; onReview: (runId: string) => void; showSpec: (spec: Spec | undefined) => void; onSelectSpec: () => void;
  queuedReplan: string;
  panel: 'launch' | 'history' | null; setPanel(panel: 'launch' | 'history' | null): void;
}) {
  const root = `/projects/${encodeURIComponent(projectId)}`;
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [specId, selectSpec] = useWorkspaceState('planning.specId', () => '');
  const [options, setOptions] = useState<Options | null>(null);
  const [handoff, setHandoff] = useState<{ id: string; ready: boolean; message?: string }>();
  useEffect(() => {
    if (!specId) return;
    const controller = new AbortController();
    void api(root + '/spec-revisions/' + specId + '/planning-input', undefined, undefined, controller.signal)
      .then(() => { if (!controller.signal.aborted) setHandoff({ id: specId, ready: true }); })
      .catch(cause => { if (!controller.signal.aborted) setHandoff({ id: specId, ready: false, message: cause.message }); });
    return () => controller.abort();
  }, [root, specId, preferredDraft]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [plans, setPlans] = useState<Record<Mode, Plan[]>>({ REAL: [], TEST: [] });
  const [mode, setMode] = useWorkspaceState<Mode>('planning.mode', () => 'REAL');
  const [strategy, setStrategy] = useWorkspaceState<'auto' | 'direct' | 'staged'>('planning.strategy', () => 'auto');
  const [fixture, setFixture] = useWorkspaceState('planning.fixture', () => '');
  const [selected, selectRun] = useWorkspaceState('planning.run', () => '');
  const [constraints, setConstraints] = useWorkspaceState('planning.constraints', () => '');
  const [busy, setBusy] = useState(false);
  const [samples, setSamples] = useState<string[]>(['e2e']);
  const [sample, setSample] = useState('e2e');
  const [error, setError] = useState('');
  const [loadError, setLoadError] = useState('');
  const [runError, setRunError] = useState('');
  const [notice, setNotice] = useState('');
  const writes = useRef(new Map<string, string>());
  const metadataRead = useRef<AbortController | null>(null);
  const runRead = useRef<AbortController | null>(null);
  const commandRequest = useRef<AbortController | null>(null);
  const selectedRun = runs.find(run => run.id === selected);
  useEffect(() => {
    if (panel === 'history' && !selected && runs[0]) selectRun(runs[0].id);
  }, [panel, runs, selected, selectRun]);
  const selectedSpec = specs.find(spec => spec.id === selectedRun?.spec_revision_id);
  useEffect(() => { showSpec(specs.find(row => row.id === specId)); }, [specs, specId, showSpec]);
  const proposal = selectedRun?.result?.proposal;
  const progress = selectedRun?.stage_progress;
  const applied = selectedRun && plans[selectedRun.mode].find(plan => plan.run_id === selectedRun.id);

  const refresh = useCallback(async (polling = false) => {
    if (polling && (runRead.current || commandRequest.current)) return;
    runRead.current?.abort();
    const controller = new AbortController();
    runRead.current = controller;
    try {
      const next = await api<Run[]>(root + '/planning-runs', undefined, undefined, controller.signal);
      if (controller.signal.aborted) return;
      setRuns(next);
      setRunError('');
      selectRun(current => current && !next.some(run => run.id === current) ? next[0]?.id ?? '' : current);
    } catch (cause) {
      if (!controller.signal.aborted) setRunError(cause instanceof Error ? cause.message : '无法读取规划运行');
    } finally {
      if (runRead.current === controller) runRead.current = null;
    }
  }, [root, selectRun]);

  const load = useCallback(async () => {
    metadataRead.current?.abort();
    const controller = new AbortController();
    metadataRead.current = controller;
    if (!commandRequest.current) void refresh();
    const signal = controller.signal;
    try {
      const [settings, revisions, real, test, sampleList] = await Promise.all([
        api<Options>(root + '/planning-options', undefined, undefined, signal),
        listSpecs(root, signal),
        api<Plan[]>(root + '/planning-plans?mode=REAL', undefined, undefined, signal),
        api<Plan[]>(root + '/planning-plans?mode=TEST', undefined, undefined, signal),
        api<SampleList>(root + '/planning-samples', undefined, undefined, signal),
      ]);
      if (signal.aborted) return;
      setOptions(settings);
      setSpecs(revisions);
      setSamples(sampleList.samples);
      setSample(current => sampleList.samples.includes(current) ? current : sampleList.samples[0] ?? 'e2e');
      selectSpec(current => preferredDraft === 'latest' ? revisions.at(-1)?.id ?? '' :
        revisions.find(item => item.draft_id === preferredDraft)?.id ||
        (revisions.some(row => row.id === current) ? current : '') || revisions.at(-1)?.id || '');
      setPlans({ REAL: real, TEST: test });
      setLoadError('');
    } catch (cause) {
      if (!signal.aborted) setLoadError(cause instanceof Error ? cause.message : '无法读取规划数据');
      controller.abort();
    } finally {
      if (metadataRead.current === controller) metadataRead.current = null;
    }
  }, [root, refresh, preferredDraft, selectSpec]);

  useEffect(() => {
    if (queuedReplan) selectRun(queuedReplan);
  }, [queuedReplan, selectRun]);
  useEffect(() => { void load(); }, [queuedReplan, load]);
  useEffect(() => () => {
    metadataRead.current?.abort();
    runRead.current?.abort();
    commandRequest.current?.abort();
  }, [root]);

  const hasActive = runs.some(active);
  useEffect(() => {
    if (!hasActive || busy) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      await refresh(true);
      if (!stopped) timer = window.setTimeout(poll, 1000);
    }
    timer = window.setTimeout(poll, 1000);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [hasActive, busy, refresh]);

  async function command(suffix: string, body: object, action: (run: Run) => void) {
    if (commandRequest.current) return;
    const controller = new AbortController();
    commandRequest.current = controller;
    runRead.current?.abort();
    setBusy(true);
    setError('');
    setNotice('');
    const intent = suffix + JSON.stringify(body);
    const key = writes.current.get(intent) ?? crypto.randomUUID();
    writes.current.set(intent, key);
    try {
      const value = await api<Run>(root + suffix, body, key, controller.signal);
      if (controller.signal.aborted) return;
      writes.current.delete(intent);
      setRuns(current => current.some(run => run.id === value.id)
        ? current.map(run => run.id === value.id ? value : run) : [value, ...current]);
      action(value);
      await refresh();
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '请求失败');
    } finally {
      if (commandRequest.current === controller) commandRequest.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function openRun(id: string) {
    selectRun(id);
    setNotice('');
  }

  const visibleError = error || loadError || runError;
  return <WorkspaceDialog title={panel === 'launch' ? '发起规划' : '规划历史'} open={panel !== null} close={() => setPanel(null)}>
    <div className="planning-run-panel">
    {visibleError && <p role="alert">{visibleError} <button onClick={() => { setError(''); void load(); }}>刷新</button></p>}
    {notice && <p role="status">{notice}</p>}
    {panel === 'launch' && <div className="planning-sample-install">
      <label>导入样例<select value={sample} disabled={busy} onChange={event => setSample(event.target.value)}>
        {samples.map(name => <option key={name} value={name}>{sampleLabels[name] ?? name}</option>)}
      </select></label>
      <button type="button" disabled={busy} onClick={() => {
        if (busy) return;
        const controller = new AbortController();
        commandRequest.current = controller;
        const chosen = sample;
        setBusy(true); setError(''); setNotice('');
        void api<SampleInstall>(root + '/planning-samples', { sample: chosen }, crypto.randomUUID(), controller.signal)
          .then(value => {
            const matchedFixture = sampleFixture[chosen] ?? chosen;
            const fixtureReady = !!options?.fixtures.includes(matchedFixture);
            if (fixtureReady) setFixture(matchedFixture);
            setNotice(`已导入测试样例「${sampleLabels[chosen] ?? chosen}」规格 v${value.spec_revision.revision}` +
              (fixtureReady ? `，固定样例可选 ${matchedFixture}` : '') + '，可直接发起规划');
            onSelectSpec();
            return load().then(() => selectSpec(value.spec_revision.id));
          })
          .catch(cause => { if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '导入测试样例失败'); })
          .finally(() => { if (commandRequest.current === controller) commandRequest.current = null; setBusy(false); });
      }}>导入测试样例（跳过讨论）</button>
      <small>写入一份已签收规格及交接回执，用于验证规划与执行流程。</small>
    </div>}
    {panel === 'launch' && (!!specs.length ? <form className="backend-section" onSubmit={event => {
      event.preventDefault();
      if (!specId || busy || handoff?.id !== specId || !handoff.ready) return;
      void command('/planning-runs', { spec_revision_id: specId, mode, planning_constraints: constraints.split('\n').map(value => value.trim()).filter(Boolean), ...(mode === 'TEST' ? { fixture_id: fixture } : { strategy }) },
        run => { openRun(run.id); setPanel('history'); });
    }}>
      <label>签收规格<select value={specId} onChange={event => { selectSpec(event.target.value); onSelectSpec(); }}>
        {specs.map(spec => <option key={spec.id} value={spec.id}>v{spec.revision} · {spec.content.product_name}</option>)}
      </select></label>
      <label>规划模式<select value={mode} onChange={event => setMode(event.target.value as Mode)}>
        <option value="REAL">真实模型</option><option value="TEST">固定样例</option>
      </select></label>
      {mode === 'REAL' && options && <p>{options.real_configured ? options.model : '后端未配置模型密钥。'}</p>}
      <details className="planning-advanced"><summary>高级选项{mode === 'REAL' && ' · ' + ({ auto: '自动选择', direct: '直接规划', staged: '渐进式规划' })[strategy]}</summary>
      {mode === 'REAL' && <label>规划路径<select value={strategy} onChange={event => setStrategy(event.target.value as typeof strategy)}>
        <option value="auto">自动选择</option><option value="direct">直接规划</option>
        <option value="staged">渐进式规划</option>
      </select></label>}
      <label>补充规划要求<textarea rows={3} maxLength={2000} value={constraints}
        onChange={event => setConstraints(event.target.value)} /></label></details>
      {mode === 'TEST' && <label>固定样例<select value={fixture} onChange={event => setFixture(event.target.value)} required>
        <option value="">选择样例</option>{options?.fixtures.map(item => <option key={item}>{item}</option>)}
      </select></label>}
      <p>{handoff?.id !== specId ? '正在核对规格交接' : handoff.ready ? '规格已完成正式交接' : handoff.message}</p>
      <button type="submit" className="primary" disabled={busy || !options || handoff?.id !== specId || !handoff.ready || (mode === 'REAL' ? !options.real_configured : !fixture)}>发起规划</button>
    </form> : <p>请先在需求讨论中签收并交接规格。</p>)}
    {panel === 'history' && <div className="planning-history-grid">
    {runs.length ? <section aria-label="运行列表"><ul className="planning-history">
      {runs.map(run => <li key={run.id}><button type="button" aria-pressed={selected === run.id} onClick={() => openRun(run.id)}>
        {specs.find(spec => spec.id === run.spec_revision_id)?.content.product_name ?? run.spec_revision_id} · {run.incremental ? '增量规划' : modeLabels[run.mode]} · {plans[run.mode].some(plan => plan.run_id === run.id) ? '已应用' : labels[run.status]}
      </button></li>)}
    </ul></section> : <p>暂无规划运行。</p>}
    {selectedRun && <section aria-label="规划结果">
      <h2>{applied ? '已应用' : labels[selectedRun.status]} · {selectedRun.incremental ? '增量规划' : modeLabels[selectedRun.mode]}</h2>
      <p>输入规格 {selectedSpec ? `v${selectedSpec.revision} · ${selectedSpec.content.product_name}` : selectedRun.spec_revision_id}</p>
      <p>{selectedRun.planning_context?.mode === 'DESIGN_PACKAGE'
        ? `设计包规划 · ${selectedRun.planning_context.module_count} 个模块` : '普通规格规划'}</p>
      {selectedRun.incremental && <p>{selectedRun.incremental.impact.affected_task_ids.length} 项受影响 ·
        保留 {selectedRun.incremental.impact.preserved_task_ids.length} 项任务</p>}
      <PlanningActivity key={root + '/' + selectedRun.id} root={root} runId={selectedRun.id} status={selectedRun.status}
        progress={progress} error={selectedRun.result?.error} questions={proposal?.blocking_questions}
        taskCount={proposal?.tasks.length} issues={selectedRun.result?.validation_report?.errors} />
      {!!progress?.attempts && <p>{progress.attempts} 次调用 · 已核算 {progress.accounted_tokens} Token</p>}
      {!!selectedRun.result?.uncovered_requirement_ids?.length && <p>未覆盖需求 {selectedRun.result.uncovered_requirement_ids.join('、')}</p>}
      {!!selectedRun.result?.attempts?.length && <details><summary>模型尝试 · {selectedRun.result.elapsed_ms} ms</summary>
        <ul>{selectedRun.result.attempts.map(attempt => <li key={attempt.index}>
          第 {attempt.index} 次 · {attempt.elapsed_ms} ms · {attempt.error_code ?? '完成'}
        </li>)}</ul>
      </details>}
      {active(selectedRun) && <button disabled={busy} onClick={() => void command('/planning-runs/' + selectedRun.id + '/cancel', {}, () => {})}>取消规划</button>}
      {['FAILED', 'CANCELED'].includes(selectedRun.status) && <button disabled={busy}
        onClick={() => void command('/planning-runs/' + selectedRun.id + '/retry', {}, run => openRun(run.id))}>
        {selectedRun.strategy === 'STAGED' ? '从检查点恢复' : '重试规划'}</button>}
      {proposal && <>
        <details><summary>候选 JSON、校验诊断与用量</summary>
          <pre>{JSON.stringify(selectedRun.result, null, 2)}</pre>
        </details>
        <button type="button" onClick={() => onReview(selectedRun.id)}>打开候选并审核</button>
      </>}
      {applied && <p>已冻结计划 v{applied.revision}</p>}
    </section>}
    </div>}
    </div>
  </WorkspaceDialog>;
}
