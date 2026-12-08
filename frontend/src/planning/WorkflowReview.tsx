import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { createPortal } from 'react-dom';
import { useTheme } from '../ThemeProvider';
import { InspectorRegion } from '../InspectorPanel';
import { paneCss, usePaneSize } from '../PaneResize';
import { useProject } from '../ProjectContext';
import { useWorkspaceMemory, useWorkspaceState } from '../workspaceMemory';
import { Issues, Lines, TaskEditor } from './forms';
import { linkError, listSpecs, removeTask, workPackages, type Draft, type Frozen, type Impact, type Layout, type Plan,
  type Spec, type Task, type VersionDiff } from './plan';
import { BatchPanel, TaskNavigator } from './workspace-panels';
import { ChangePanel } from './ChangePanel';
import { LayeredChecks, ReplanImpact, VersionChanges } from './PlanReviewTools';
import { EngineeringPackagePanel } from './EngineeringPackagePanel';
import { WorkspaceDialog } from './WorkspaceDialog';

const WorkflowCanvas = lazy(() => import('./canvas').then(module => ({ default: module.WorkflowCanvas })));
const WorkflowDraftView = lazy(() => import('./WorkflowDraftView').then(module => ({ default: module.WorkflowDraftView })));
const DraftNodeGraph = lazy(() => import('./DraftNodeGraph').then(module => ({ default: module.DraftNodeGraph })));

export type Origin = { run_id: string } | { parent_plan_id: string };
export type OpenSpec = (sessionId: string, draftId: string, requirementId?: string) => void;
const emptyLayout: Layout = { revision: 0, positions: {}, notes: [], viewport: null };
const errorText = (cause: unknown) => cause instanceof Error ? cause.message : '操作失败';

function blankTask(): Task {
  return {
    task_id: 'T_' + crypto.randomUUID().slice(0, 8), name: '', description: '', assigned_role: 'developer',
    priority: 'medium', category: 'development', stage: 'build', source_requirement_ids: [], dependencies: [],
    inputs: [], deliverables: [], acceptance_criteria: [], assumptions: [], rationale: '', estimated_effort: null,
  };
}

function downloadPlan(plan: Plan) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(plan, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url; link.download = 'task-plan.json'; link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function WorkflowReview({ root, origin, onOpenOrigin, traceRequirement, openActivity, outlineSlot, onReplanQueued,
                                  openLaunch, openHistory }: {
  root: string; origin: Origin | null; traceRequirement(spec: Spec, requirementId: string): void; openActivity: () => void;
  outlineSlot: HTMLDivElement | null; onOpenOrigin: () => void; onReplanQueued(id: string): void;
  openLaunch(): void; openHistory(): void;
}) {
  const { theme } = useTheme();
  const storageKey = 'workflow.review.' + root;
  const memory = useWorkspaceMemory();
  const { projectId } = useProject();
  const inspectorSize = usePaneSize('workflow.width.task', 354, 280, 530, 'left');
  const [inspecting, setInspecting] = useWorkspaceState('plan.inspector', () => true);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [plans, setPlans] = useState<Frozen[]>([]);
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [current, setCurrent] = useWorkspaceState('plan.current', () => {
    try { return sessionStorage.getItem(storageKey) ?? ''; } catch { return ''; }
  });
  const [selected, setSelected] = useWorkspaceState<string | null>('plan.selected', () => null);
  const [overviewPackage, setOverviewPackage] = useState<string | null>(null);
  const [scopePackage, setScopePackage] = useWorkspaceState<string | null>('plan.package', () => null);
  const [locate, setLocate] = useState<{ id: string } | null>(null);
  const [editing, setEditing] = useWorkspaceState<Task | null>('plan.editing', () => null);
  const [layout, setLayout] = useWorkspaceState<Layout>('plan.layout', () => emptyLayout);
  const [layoutDirty, setLayoutDirty] = useWorkspaceState('plan.layoutDirty', () => false);
  const [layoutReady, setLayoutReady] = useWorkspaceState('plan.layoutReady', () => false);

  const [view, setView] = useWorkspaceState<'canvas' | 'workflow' | 'table'>('plan.view', () => 'canvas');
  const [workflowDirty, setWorkflowDirty] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [placingNote, setPlacingNote] = useState(false);
  const [reviewOpen, setReviewOpen] = useState(false);
  const [pendingVersion, setPendingVersion] = useState<string | null>(null);
  const [canvasTools, setCanvasTools] = useState<HTMLDivElement | null>(null);
  const [assumptions, setAssumptions] = useWorkspaceState<string[]>('plan.assumptions', () => []);
  const [impact, setImpact] = useState<Impact | null>(null);
  const [diff, setDiff] = useState<{ route: string; revision: number; value: VersionDiff } | null>(null);
  const [diffError, setDiffError] = useState('');
  const [reviewedHash, setReviewedHash] = useState<string | null>(null);
  const replanKeys = useRef(new Map<string, string>());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [filter, setFilter] = useState('');
  const [questions, setQuestions] = useWorkspaceState<string[] | null>('plan.questions', () => null);

  const draft = drafts.find(row => row.id === current && !row.frozen_plan_id);
  const frozen = plans.find(row => row.id === current);
  const item = draft ?? frozen;
  const reviewRoute = item ? root + (draft ? '/planning-drafts/' : '/planning-plans/') + item.id : '';
  const itemRevision = item?.revision ?? 0;
  const incremental = Boolean(draft?.incremental || frozen?.incremental_review);
  const visibleDiff = diff && diff.route === reviewRoute && diff.revision === itemRevision ? diff.value : null;
  const reviewedDiff = Boolean(visibleDiff && reviewedHash === visibleDiff.diff_hash);
  const packages = workPackages(draft, frozen);
  const activePackage = packages.find(row => row.id === (view === 'workflow' ? overviewPackage ?? scopePackage : scopePackage));
  const spec = specs.find(row => row.id === item?.spec_revision_id);
  const latest = specs.at(-1);
  const task = editing ?? item?.proposal.tasks.find(row => row.task_id === selected);
  const report = item?.derivation.validation_report;
  const head = item ? plans.find(row => row.mode === item.mode)?.revision ?? 0 : 0;
  const low = new Map(item?.proposal.tasks.flatMap(row => row.assumptions.filter(a => a.impact === 'low').map(a => [a.id, a] as const)));
  const stale = Boolean(item && latest && item.spec_revision_id !== latest.id);
  const dirty = Boolean(editing || layoutDirty || questions || workflowDirty);

  useLayoutEffect(() => { memory.set(projectId + ':plan.dirty', dirty); }, [memory, projectId, dirty]);

  const load = useCallback(async (signal?: AbortSignal) => {
    const [nextDrafts, real, test, nextSpecs] = await Promise.all([
      api<Draft[]>(root + '/planning-drafts', undefined, undefined, signal),
      api<Frozen[]>(root + '/planning-plans?mode=REAL', undefined, undefined, signal),
      api<Frozen[]>(root + '/planning-plans?mode=TEST', undefined, undefined, signal),
      listSpecs(root, signal),
    ]);
    if (signal?.aborted) return;
    const combined = [...real, ...test];
    setDrafts(nextDrafts); setPlans(combined); setSpecs(nextSpecs);
    setCurrent(id => nextDrafts.some(row => row.id === id && !row.frozen_plan_id) || combined.some(row => row.id === id)
      ? id : nextDrafts.find(row => !row.frozen_plan_id)?.id ?? combined[0]?.id ?? '');
  }, [root]);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    void load(signal).then(async () => {
      if (!origin || signal.aborted) return;
      const row = await api<Draft>(root + '/planning-drafts', origin, undefined, signal);
      if (!signal.aborted) {
        await load(signal);
        if (!signal.aborted) { setCurrent(row.frozen_plan_id ?? row.id); onOpenOrigin(); }
      }
    }).catch(cause => { if (!signal.aborted) setError(errorText(cause)); });
    return () => controller.abort();
  }, [load, origin, root]);


  const readLayout = useCallback(async (id: string, signal?: AbortSignal) => {
    const value = await api<Layout>(root + '/planning-layouts/' + id, undefined, undefined, signal);
    if (!signal?.aborted) { setLayout(value); setLayoutDirty(false); setLayoutReady(true); }
  }, [root]);

  const observed = useRef(current);
  useEffect(() => {
    const controller = new AbortController();
    const changed = observed.current !== current;
    observed.current = current;
    if (changed) {
      setImpact(null); setLayout(emptyLayout); setLayoutReady(false); setLayoutDirty(false);
      setSelected(null); setScopePackage(null); setOverviewPackage(null); setEditing(null); setQuestions(null); setLocate(null); setAssumptions([]);
    }
    if (current && (changed || !layoutDirty)) {
      try { sessionStorage.setItem(storageKey, current); } catch { /* Selection stays in this tab. */ }
      void readLayout(current, controller.signal).catch(cause => {
        if (!controller.signal.aborted) setError(errorText(cause));
      });
    }
    return () => controller.abort();
  }, [current, readLayout, storageKey]);

  useEffect(() => {
    setReviewedHash(null); setDiffError('');
    if (!incremental) return;
    const abort = new AbortController();
    void api<VersionDiff>(reviewRoute + '/version-diff', undefined, undefined, abort.signal)
      .then(value => { if (!abort.signal.aborted) setDiff({ route: reviewRoute, revision: itemRevision, value }); })
      .catch(cause => { if (!abort.signal.aborted) setDiffError(errorText(cause)); });
    return () => abort.abort();
  }, [reviewRoute, itemRevision, incremental]);

  async function perform(operation: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(''); setNotice('');
    try { await operation(); } catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  }

  function acceptDraft(updated: Draft, nextSelection = selected) {
    setDrafts(rows => rows.map(row => row.id === updated.id ? updated : row));
    const ids = new Set(updated.proposal.tasks.map(row => row.task_id));
    setLayout(previous => ({ ...previous, positions: Object.fromEntries(
      Object.entries(previous.positions).filter(([id]) => ids.has(id)),
    ) }));
    setEditing(null); setQuestions(null); setSelected(nextSelection && ids.has(nextSelection) ? nextSelection : null);
    setAssumptions([]);
  }

  function saveProposal(proposal: Plan, nextSelection = selected, packageId?: string) {
    if (!draft) return;
    void perform(async () => {
      const updated = await api<Draft>(root + '/planning-drafts/' + draft.id + '/tasks',
        { expected_revision: draft.revision, proposal, package_id: packageId });
      acceptDraft(updated, nextSelection); setNotice('已更新任务与依赖。');
    });
  }

  function select(id: string | null) {
    if (editing && id !== editing.task_id && !window.confirm('放弃任务详情中的未保存修改？')) return false;
    if (editing && id !== editing.task_id) setEditing(null);
    setSelected(id);
    setOverviewPackage(null);
    if (id) {
      setScopePackage(packages.find(item => item.task_ids.includes(id))?.id ?? null);
      setInspecting(true);
    }
    return true;
  }

  function choosePackage(id: string | null) {
    if (!select(null)) return;
    setScopePackage(id); setLocate(null); setInspecting(Boolean(id));
  }

  function switchView(next: typeof view) {
    if (view === 'workflow' && workflowDirty && !window.confirm('切换并放弃未保存的工作流布局？')) return;
    setPlacingNote(false);
    setView(next);
  }

  function annotate() {
    if (workflowDirty && !window.confirm('切换并放弃未保存的工作流布局？')) return;
    setPlacingNote(true);
    setView('canvas');
  }

  function locateTask(id: string) {
    if (!select(id)) return;
    if (view === 'workflow' && !report?.valid) switchView('canvas');
    setLocate({ id });
  }

  function connectTasks(source: string, target: string) {
    if (!draft || busy) return;
    const problem = linkError(draft.proposal, source, target);
    if (problem) { setError(problem); return; }
    if (editing && !window.confirm('保存连线并放弃任务详情中的未保存修改？')) return;
    saveProposal({ ...draft.proposal, tasks: draft.proposal.tasks.map(row =>
      row.task_id === target ? { ...row, dependencies: [...row.dependencies, source] } : row) });
  }
  function saveLayout() {
    if (!layoutDirty || !layoutReady) return;
    void perform(async () => {
      const { revision, ...content } = layout;
      setLayout(await api<Layout>(root + '/planning-layouts/' + current, { expected_revision: revision, ...content }));
      setLayoutDirty(false); setNotice('已保存画布布局。');
    });
  }

  function queueReplan() {
    if (!frozen || !impact?.replan_available) return;
    const intent = frozen.id + ':' + impact.current_spec_revision_id;
    const key = replanKeys.current.get(intent) ?? crypto.randomUUID();
    replanKeys.current.set(intent, key);
    void perform(async () => {
      const run = await api<{ id: string }>(reviewRoute + '/incremental-replans',
        { spec_revision_id: impact.current_spec_revision_id }, key);
      replanKeys.current.delete(intent);
      setReviewOpen(false); onReplanQueued(run.id); setNotice('增量规划已排队');
    });
  }

  const derivation = item ? { batches: item.derivation.parallel_batches, edges: item.derivation.edges ?? [] } : undefined;
  const taskIndex = item?.proposal.tasks.findIndex(row => row.task_id === task?.task_id) ?? -1;
  const taskPath = '/tasks/' + taskIndex;
  const taskIssues = report?.errors.filter(issue => issue.path === taskPath || issue.path.startsWith(taskPath + '/')) ?? [];
  const availableTasks = item?.proposal.tasks.filter(row =>
    (!activePackage || activePackage.task_ids.includes(row.task_id)) &&
    [row.task_id, row.name, row.assigned_role].some(value => value.toLowerCase().includes(filter.trim().toLowerCase()))) ?? [];
  const focusIssue = (index: number, taskId?: string) => {
    const row = item?.proposal.tasks.find(task => task.task_id === taskId) ?? item?.proposal.tasks[index];
    if (row) { setReviewOpen(false); locateTask(row.task_id); }
  };
  const canInspectPlan = Boolean(task || activePackage) && !(frozen && view === 'workflow');
  const showInspector = inspecting && canInspectPlan;
  const target = task && taskIndex >= 0 ? { kind: 'task' as const, id: task.task_id, label: task.name }
    : !task && activePackage ? { kind: 'package' as const, id: activePackage.id, label: activePackage.name } : null;
  return <section className={'workflow-review' + (expanded && view !== 'table' ? ' is-expanded' : '')} data-unsaved-plan={dirty}>
    <header className="planning-command" aria-label="规划工作台">
      <div className="planning-command-main">
        <h1>规划工作台</h1>
        <select aria-label="选择规划版本" value={current} onChange={event => {
        if (dirty) setPendingVersion(event.target.value);
        else setCurrent(event.target.value);
      }}>
        <option value="">选择计划</option>
        {drafts.filter(row => !row.frozen_plan_id).map(row => <option key={row.id} value={row.id}>{row.incremental ? '增量草稿' : '审核草稿'} r{row.revision} · {row.mode}</option>)}
        {plans.map(row => <option key={row.id} value={row.id}>冻结 v{row.revision} · {row.mode}</option>)}
      </select>
        {item && <div className="layer-switch" role="group" aria-label="规划视图">
          {([['canvas', '任务画布'], ['workflow', '节点工作流'], ['table', '任务表']] as const).map(([id, label]) =>
            <button key={id} type="button" aria-pressed={view === id} onClick={() => switchView(id)}>{label}</button>)}
        </div>}
      </div>
      <div className="planning-command-actions">
        <button type="button" className="planning-quiet" onClick={openHistory}>规划历史</button>
        {item && <button type="button" className="planning-quiet" onClick={() => setReviewOpen(true)}>
          {frozen ? '审核与交付' : '审核计划'}</button>}
        <button type="button" className="primary" onClick={openLaunch}>发起规划</button>
        {item && <details className="planning-more"><summary aria-label="更多操作" title="更多操作">···</summary>
          <div onClick={event => {
            if ((event.target as HTMLElement).closest('button')) event.currentTarget.parentElement?.removeAttribute('open');
          }}>
            <button onClick={() => downloadPlan(item.proposal)}>导出任务 JSON</button>
            {frozen && <button disabled={stale || busy} onClick={() => {
        if (dirty && !window.confirm('派生草稿并放弃未保存的布局？')) return;
        void perform(async () => {
          const row = await api<Draft>(root + '/planning-drafts', { parent_plan_id: frozen.id });
          await load(); setCurrent(row.frozen_plan_id ?? row.id);
        });
      }}>从此版本派生草稿</button>}
            {draft && <button disabled={busy} onClick={() => saveProposal(item.proposal)}>重新编排</button>}
            {draft && view !== 'canvas' && <button disabled={busy || draft.proposal.tasks.length >= 100}
              onClick={() => { if (select(null)) { setEditing(blankTask()); setInspecting(true); } }}>手动创建任务</button>}
          </div>
        </details>}
      </div>
    </header>
    {outlineSlot && item && createPortal(<TaskNavigator tasks={item.proposal.tasks} packages={packages} selected={selected}
      activePackage={overviewPackage ?? scopePackage} locate={locateTask} selectPackage={choosePackage} />, outlineSlot)}
    {error && <p role="alert" className="spec-error">{error} <button onClick={() => void perform(async () => {
      if (dirty && !window.confirm('重新读取并放弃未保存的修改？')) return;
      await load(); if (current) await readLayout(current);
      setEditing(null); setQuestions(null);
    })}>重新读取</button></p>}
    {notice && <p role="status">{notice}</p>}
    {!item && <section className="planning-empty"><h2>暂无任务规划</h2><p>使用已签收规格发起规划，或从规划历史打开候选。</p></section>}
    {item && report && <>
      <div className="planning-view-tools">
        <div className="planning-canvas-tools" ref={setCanvasTools} />
        {(!frozen || view !== 'workflow') && <button disabled={!layoutDirty || busy || !layoutReady} onClick={saveLayout}>保存布局</button>}
        {view !== 'table' && <button type="button" aria-pressed={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? '退出沉浸' : '沉浸画布'}</button>}
        {canInspectPlan && <button type="button" aria-expanded={inspecting} onClick={() => setInspecting(!inspecting)}>
          {inspecting ? '收起检查器' : '展开检查器'}</button>}
      </div>
      <div className={'plan-grid' + (showInspector ? ' inspecting' : '')} style={paneCss('--task-inspector-px', inspectorSize.width)}>
        {view === 'workflow' ? <Suspense fallback={<p>正在加载工作流…</p>}>
          {draft ? <DraftNodeGraph key={draft.id} root={root} draft={draft} layout={layout} selected={selected}
            toolbarSlot={canvasTools} locateTask={locateTask} notice={setNotice} annotate={annotate}
            addTask={() => { if (select(null)) { setEditing(blankTask()); setInspecting(true); } }}
            showPackage={id => { if (!select(null)) return false; setOverviewPackage(id); setInspecting(true); return true; }}
            packageId={scopePackage} locate={locate} select={select} selectPackage={choosePackage}
            move={(id, point) => { setLayout(value => ({ ...value, positions: { ...value.positions, [id]: point } })); setLayoutDirty(true); }}
            restorePositions={positions => {
              setLayout(value => ({ ...value, positions: { ...value.positions, ...positions } }));
              setLayoutDirty(true);
            }}
            resetPositions={ids => {
              const reset = new Set(ids);
              if (!ids.some(id => id in layout.positions)) return;
              setLayout(value => ({ ...value, positions: Object.fromEntries(Object.entries(value.positions)
                .filter(([id]) => !reset.has(id))) }));
              setLayoutDirty(true);
            }}
            connect={!busy ? connectTasks : undefined} switchToTasks={() => switchView('canvas')} />
            : frozen && <WorkflowDraftView key={frozen.id} root={root} planId={frozen.id}
              onError={setError} onNotice={setNotice} onDirty={setWorkflowDirty} locate={locate}
              toolbarSlot={canvasTools}
              packageId={scopePackage} setPackageId={setScopePackage} selectTask={select}
              selectedTask={selected} locateTask={locateTask} markOverviewPackage={setOverviewPackage}
              tasks={frozen.proposal.tasks} annotate={annotate}
              inspectorOpen={inspecting} setInspectorOpen={setInspecting} inspectorWidth={inspectorSize.width}
              inspectorResize={inspectorSize.handle('调整节点检查器宽度')} />}
        </Suspense> : view === 'canvas' ? <Suspense fallback={<p>正在加载画布…</p>}>
          {layoutReady && <WorkflowCanvas key={current} plan={item.proposal} layout={layout} selected={selected}
            toolbarSlot={canvasTools} startAnnotation={placingNote} consumeAnnotation={() => setPlacingNote(false)}
            readonly={!draft || busy} theme={theme} batches={derivation?.batches} locateRequest={locate}
            select={select} setLayout={update => { setLayout(update); setLayoutDirty(true); }}
            addTask={() => { if (select(null)) { setEditing(blankTask()); setInspecting(true); } }}
            connect={connectTasks} notice={setNotice} />}
        </Suspense> : <section className="panel task-table" aria-label="任务列表">
          <label>筛选任务<input type="search" value={filter} onChange={event => setFilter(event.target.value)} /></label>
          <table><thead><tr><th>任务</th><th>阶段</th><th>建议角色</th><th>上游</th></tr></thead>
            <tbody>{availableTasks.map(row => <tr key={row.task_id} className={row.task_id === selected ? 'selected' : ''}>
              <td><button className="link" aria-pressed={row.task_id === selected} onClick={() => locateTask(row.task_id)}>{row.name}</button><code>{row.task_id}</code></td>
              <td>{row.stage}</td><td>{row.assigned_role}</td><td>{row.dependencies.length}</td>
            </tr>)}</tbody></table>
        </section>}
        {showInspector && <InspectorRegion label="规划检查器"
          resize={inspectorSize.handle('调整任务检查器宽度')}>
          {task && <>
          <TaskEditor key={task.task_id} task={task} tasks={item.proposal.tasks} readonly={!draft || busy} issues={[]}
            patch={fields => setEditing({ ...task, ...fields })}
            connect={source => {
              if (!item.proposal.tasks.some(row => row.task_id === task.task_id) && source !== task.task_id) {
                setEditing({ ...task, dependencies: [...task.dependencies, source] }); return;
              }
              const problem = linkError({ ...item.proposal, tasks: item.proposal.tasks.map(row => row.task_id === task.task_id ? task : row) }, source, task.task_id);
              if (problem) { setError(problem); return; }
              setEditing({ ...task, dependencies: [...task.dependencies, source] });
            }}
            disconnect={id => setEditing({ ...task, dependencies: task.dependencies.filter(row => row !== id),
              inputs: task.inputs.filter(input => input.kind !== 'task' || input.task_id !== id) })}
            remove={() => {
              if (!draft) return;
              if (!draft.proposal.tasks.some(row => row.task_id === task.task_id)) { setEditing(null); return; }
              if (draft.proposal.tasks.length < 2) { setError('请先添加替代任务，再删除最后一项任务。'); return; }
              if (window.confirm('删除任务及其依赖和输入引用？')) saveProposal(removeTask(draft.proposal, task.task_id), null);
            }} close={() => setInspecting(false)}
            confirm={() => {
              if (!draft) return;
              const rows = draft.proposal.tasks;
              saveProposal({ ...draft.proposal, tasks: taskIndex < 0 ? [...rows, task] :
                rows.map(row => row.task_id === task.task_id ? task : row) },
                task.task_id, taskIndex < 0 ? activePackage?.id : undefined);
            }} />
          {!!taskIssues.length && <Issues issues={taskIssues} />}
          {spec && <section className="panel form-panel"><h3>需求来源</h3>{task.source_requirement_ids.map(id => {
            const requirement = spec.content.requirements.find(row => row.id === id);
            return requirement
              ? <button key={id} onClick={() => traceRequirement(spec, id)}>{id} · {requirement.text}</button>
              : <p key={id}>{id} · 签收规格中无此需求</p>;
          })}</section>}
          </>}
          {!task && activePackage && <section className="panel form-panel">
            <h3>{activePackage.name}</h3><p>{activePackage.objective}</p>
            <ul>{activePackage.task_ids.map((id) => <li key={id}><button className="link" onClick={() => locateTask(id)}>
              {item.proposal.tasks.find(row => row.task_id === id)?.name ?? id}</button></li>)}</ul>
          </section>}
          {draft && target && <ChangePanel key={draft.id + ':' + target.kind + ':' + target.id} root={root} draft={draft}
            target={target} disabled={stale || Boolean(editing || questions || busy)}
            onApplied={(updated) => { acceptDraft(updated); setNotice('已应用并校验局部变更。'); }} />}
        </InspectorRegion>}
      </div>
      <footer className="planning-status">
        <span className={report.valid ? 'status-ok' : 'status-error'}>{report.valid ? '编排有效' : '存在校验问题'}</span>
        <span>{item.proposal.tasks.length} 项任务</span>
        <span>需求覆盖 {report.coverage.covered_ids.length}/{spec?.content.requirements.length ?? report.coverage.covered_ids.length + report.coverage.uncovered_ids.length}</span>
        {spec && <span>签收规格 v{spec.revision}</span>}
        {stale && <span className="status-error">规格已更新</span>}
        {dirty && <span className="status-error">有未保存修改</span>}
      </footer>
      <WorkspaceDialog title={frozen ? '审核与交付' : '审核计划'} open={reviewOpen} close={() => setReviewOpen(false)}>
      {stale && <p role="status">输入规格已有新签收版本。<button onClick={() => { setReviewOpen(false); openActivity(); }}>重新规划</button></p>}
      {frozen && head !== frozen.revision && <p>该版本已被 v{head} 替代。</p>}
      {frozen && <><button onClick={() => void perform(async () =>
        setImpact(await api<Impact>(root + '/planning-plans/' + current + '/impact')))}>查看变更影响</button>
        <EngineeringPackagePanel key={frozen.id} route={reviewRoute} /></>}
      {impact && <ReplanImpact impact={impact} busy={busy} start={queueReplan} />}
      {incremental && (visibleDiff
        ? <VersionChanges key={visibleDiff.diff_hash} diff={visibleDiff} acknowledged={reviewedDiff}
          confirm={draft ? checked => setReviewedHash(checked ? visibleDiff.diff_hash : null) : undefined} />
        : <p role={diffError ? 'alert' : 'status'}>{diffError || '正在读取增量差异…'}</p>)}
      <LayeredChecks key={reviewRoute} route={reviewRoute} revision={itemRevision} focus={focusIssue} />
      {!!(report.errors.length || report.warnings.length) && <details className="plan-diagnostics">
        <summary>校验诊断 · {report.errors.length + report.warnings.length} 项</summary>
        <Issues issues={report.errors} focus={focusIssue} />
        <Issues issues={report.warnings} focus={focusIssue} warning />
      </details>}
      {!!draft?.proposal.blocking_questions.length && <section className="panel form-panel">
        <Lines label="待处理问题" value={questions ?? draft.proposal.blocking_questions} onChange={setQuestions} />
        <button disabled={!questions || busy} onClick={() => saveProposal({ ...draft.proposal,
          blocking_questions: questions?.map(text => text.trim()).filter(Boolean) ?? [] })}>保存问题处理结果</button>
      </section>}
      {derivation && <BatchPanel result={derivation} tasks={item.proposal.tasks} select={id => { setReviewOpen(false); locateTask(id); }} />}
      {draft && <section className="panel form-panel" aria-label="冻结确认">
        {Array.from(low.values()).map(row => <label key={row.id}><input type="checkbox" checked={assumptions.includes(row.id)}
          onChange={event => setAssumptions(event.target.checked ? [...assumptions, row.id] : assumptions.filter(id => id !== row.id))} /> 确认假设 · {row.text}</label>)}
        <button className="primary" disabled={busy || stale || dirty || !report.valid || !!draft.proposal.blocking_questions.length ||
          (incremental && !reviewedDiff) ||
          assumptions.length !== low.size || draft.proposal.tasks.some(row => row.assumptions.some(assumption => assumption.impact === 'critical'))}
          onClick={() => { if (window.confirm('冻结审核草稿 r' + draft.revision + ' 为计划 v' + (head + 1) + '？')) {
            void perform(async () => {
              const saved = await api<Frozen>(root + '/planning-drafts/' + draft.id + '/freeze', {
                expected_draft_revision: draft.revision, expected_revision: head, confirmed_assumption_ids: assumptions,
                expected_diff_hash: draft.incremental ? visibleDiff?.diff_hash : undefined,
              });
              await load(); setReviewOpen(false); setCurrent(saved.id); setNotice('已冻结计划 v' + saved.revision + '。');
            });
          } }}>确认冻结 v{head + 1}</button>
      </section>}
      </WorkspaceDialog>
    </>}
    <WorkspaceDialog title="切换规划版本" open={pendingVersion !== null} close={() => setPendingVersion(null)}>
      <p>当前有未保存的修改。切换版本会放弃这些修改。</p>
      <div className="actions"><button onClick={() => setPendingVersion(null)}>继续编辑</button>
        <button className="primary" onClick={() => {
          if (pendingVersion !== null) setCurrent(pendingVersion);
          setPendingVersion(null);
        }}>放弃修改并切换</button>
      </div>
    </WorkspaceDialog>
  </section>;
}
