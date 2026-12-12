import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { createPortal } from 'react-dom';
import { useTheme } from '../ThemeProvider';
import { InspectIssues, PackageDetails, PlanningInspector, RelationDetails, TaskDetails, type RelationInspection } from './PlanningInspector';
import { paneCss, usePaneSize } from '../PaneResize';
import { useProject } from '../ProjectContext';
import { useWorkspaceMemory, useWorkspaceState } from '../workspaceMemory';
import { Issues, Lines, TaskEditor } from './forms';
import { linkError, listSpecs, removeTask, workPackages, type Draft, type Frozen, type Impact, type Issue, type Layout, type Plan,
  type Spec, type Task, type VersionDiff } from './plan';
import { BatchPanel, TaskNavigator } from './workspace-panels';
import { ChangePanel } from './ChangePanel';
import { PlanningReviewCenter, useReviewValidation, type ReviewTab } from './PlanningReviewCenter';
import { freezeReasons, resolveCriticalAssumption, versionTitle } from './review-model';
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
  const { projectId, project } = useProject();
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
  const [reviewTab, setReviewTab] = useState<ReviewTab>('checks');
  const [compareId, setCompareId] = useState<string | null>(null);
  const [overlay, setOverlay] = useState<{ subject: string; changes: Record<string, 'added' | 'updated'>;
    deleted: { id: string; name: string }[] } | null>(null);
  const [diagnostic, setDiagnostic] = useState<{ taskId: string; issue: Issue } | null>(null);
  const [pendingVersion, setPendingVersion] = useState<string | null>(null);
  const [canvasTools, setCanvasTools] = useState<HTMLDivElement | null>(null);
  const [assumptions, setAssumptions] = useWorkspaceState<string[]>('plan.assumptions', () => []);
  const [impact, setImpact] = useState<Impact | null>(null);
  const [diff, setDiff] = useState<{ route: string; revision: number; value: VersionDiff } | null>(null);
  const [diffError, setDiffError] = useState('');
  const [reviewedHash, setReviewedHash] = useState<string | null>(null);
  const replanKeys = useRef(new Map<string, string>());
  const [busy, setBusy] = useState(false);
  const [applyingChange, setApplyingChange] = useState(false);
  const [relation, setRelation] = useState<RelationInspection | null>(null);
  const [relationClosed, setRelationClosed] = useState(0);
  const [inspection, setInspection] = useState<'overview' | 'issues' | null>(null);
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
  const stale = Boolean(item && latest && item.spec_revision_id !== latest.id);
  const { validation, validationError, recheck } = useReviewValidation(reviewOpen, reviewRoute, itemRevision, latest?.id ?? '', head);
  const visibleOverlay = overlay?.subject === current ? overlay : null;
  const diagnosticHighlight = diagnostic && diagnostic.taskId === selected ? diagnostic.issue : null;
  const editDirty = Boolean(editing && JSON.stringify(editing) !==
    JSON.stringify(item?.proposal.tasks.find(row => row.task_id === editing.task_id)));
  const dirty = Boolean(editDirty || layoutDirty || questions || workflowDirty || applyingChange);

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
      setRelation(null); setInspection(null); setImpact(null); setCompareId(null); setOverlay(null); setDiagnostic(null); setLayout(emptyLayout); setLayoutReady(false); setLayoutDirty(false);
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

  function acceptDraft(updated: Draft, nextSelection = selected, nextAccepted: string[] = []) {
    setDrafts(rows => rows.map(row => row.id === updated.id ? updated : row));
    const ids = new Set(updated.proposal.tasks.map(row => row.task_id));
    setLayout(previous => ({ ...previous, positions: Object.fromEntries(
      Object.entries(previous.positions).filter(([id]) => ids.has(id)),
    ) }));
    setEditing(null); setQuestions(null); setSelected(nextSelection && ids.has(nextSelection) ? nextSelection : null);
    setAssumptions(nextAccepted); setDiagnostic(null); setOverlay(null);
  }

  function saveProposal(proposal: Plan, nextSelection = selected, packageId?: string, nextAccepted: string[] = []) {
    if (!draft || applyingChange) return;
    void perform(async () => {
      const updated = await api<Draft>(root + '/planning-drafts/' + draft.id + '/tasks',
        { expected_revision: draft.revision, proposal, package_id: packageId });
      acceptDraft(updated, nextSelection, nextAccepted); setNotice('已更新任务与依赖。');
    });
  }

  function confirmCriticalAssumption(issue: Issue) {
    if (!draft || busy) return;
    const resolved = resolveCriticalAssumption(draft.proposal, issue);
    if (!resolved) return;
    if (!window.confirm(`确认关键假设“${resolved.assumption.text}”？\n\n只有在你已确认该业务事实时才应继续。确认后将转为一般假设并自动勾选。`)) return;
    const accepted = [...new Set([...assumptions, resolved.assumption.id])];
    saveProposal(resolved.proposal, selected, undefined, accepted);
  }

  function select(id: string | null) {
    if (applyingChange) return false;
    if (editDirty && id !== editing?.task_id && !window.confirm('放弃任务详情中的未保存修改？')) return false;
    setRelation(null);
    setInspection(null);
    if (editing && id !== editing.task_id) setEditing(null);
    setSelected(id);
    setOverviewPackage(null);
    if (id) {
      setScopePackage(packages.find(item => item.task_ids.includes(id))?.id ?? null);
      setInspecting(true);
    }
    return true;
  }

  function inspectRelation(value: RelationInspection | null) {
    if (applyingChange) return false;
    if (value && editDirty && !window.confirm('放弃任务详情中的未保存修改？')) return false;
    if (value) { if (editing) setEditing(null); setInspection(null); }
    const relationIssues = value ? [...report?.errors ?? [], ...report?.warnings ?? []].filter(issue =>
      issue.edges?.some(edge => edge.source === value.source.taskId && edge.target === value.target.taskId)) : [];
    setRelation(value ? { ...value, issues: [...value.issues ?? [], ...relationIssues] } : null);
    if (value) setInspecting(true);
    return true;
  }

  function closeInspector() {
    if (applyingChange) return;
    if (relation) { setRelation(null); setRelationClosed(count => count + 1); }
    setInspecting(false);
  }

  function choosePackage(id: string | null) {
    if (!select(null)) return;
    setScopePackage(id); setLocate(null); setInspecting(true);
    if (!id) setInspection('overview');
  }

  function switchView(next: typeof view) {
    if (applyingChange) return false;
    if (next !== view && view === 'workflow' && workflowDirty && !window.confirm('切换并放弃未保存的工作流布局？')) return false;
    setRelation(null);
    setPlacingNote(false);
    setView(next);
    return true;
  }

  function annotate() {
    if (applyingChange) return;
    if (workflowDirty && !window.confirm('切换并放弃未保存的工作流布局？')) return;
    setPlacingNote(true);
    setView('canvas');
  }

  function locateTask(id: string) {
    if (!select(id)) return false;
    if (view === 'workflow' && !report?.valid) switchView('canvas');
    setDiagnostic(null);
    setLocate({ id });
    return true;
  }

  function reviewAt(tab: ReviewTab) {
    setReviewTab(tab);
    setError('');
    setReviewOpen(true);
    recheck();
  }

  function selectVersion(id: string) {
    if (id === current || busy || applyingChange) return;
    if (dirty) setPendingVersion(id);
    else { setCurrent(id); if (!plans.some(plan => plan.id === id) && reviewTab === 'delivery') setReviewTab('checks'); }
  }

  function deriveVersion() {
    if (!frozen || stale || busy) return;
    if (dirty && !window.confirm('派生草稿并放弃未保存的布局？')) return;
    void perform(async () => {
      const row = await api<Draft>(root + '/planning-drafts', { parent_plan_id: frozen.id });
      await load();
      setCurrent(row.frozen_plan_id ?? row.id);
      setReviewTab('versions');
    });
  }

  function locateDiagnostic(id: string, issue: Issue) {
    if (!locateTask(id)) return;
    if (draft && report?.valid && view !== 'workflow') switchView('workflow');
    else if (view === 'table') switchView('canvas');
    setDiagnostic({ taskId: id, issue });
    setReviewOpen(false);
  }

  function connectTasks(source: string, target: string) {
    if (!draft || busy || applyingChange) return;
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
  const taskIssues = [...report?.errors ?? [], ...report?.warnings ?? []].filter(issue =>
    issue.path === taskPath || issue.path.startsWith(taskPath + '/') || (task && issue.task_ids?.includes(task.task_id)));
  if (diagnosticHighlight && !taskIssues.some(issue => issue.path === diagnosticHighlight.path && issue.code === diagnosticHighlight.code)) {
    taskIssues.push(diagnosticHighlight);
  }
  const availableTasks = item?.proposal.tasks.filter(row =>
    (!activePackage || activePackage.task_ids.includes(row.task_id)) &&
    [row.task_id, row.name, row.assigned_role].some(value => value.toLowerCase().includes(filter.trim().toLowerCase()))) ?? [];
  const focusIssue = (index: number, taskId?: string) => {
    const row = item?.proposal.tasks.find(task => task.task_id === taskId) ?? item?.proposal.tasks[index];
    if (row) { setReviewOpen(false); locateTask(row.task_id); }
  };
  const canInspectPlan = !(frozen && view === 'workflow') || inspection === 'issues';
  const showInspector = inspecting && canInspectPlan && Boolean(task || activePackage || relation || inspection);
  const owner = task && packages.find(pack => pack.task_ids.includes(task.task_id));
  const targetTasks = task ? [task] : item?.proposal.tasks.filter(row => activePackage?.task_ids.includes(row.task_id)) ?? [];
  const targetIds = new Set(targetTasks.map(row => row.task_id));
  const neighborIds = new Set(targetTasks.flatMap(row => row.dependencies));
  const neighbors = item?.proposal.tasks.filter(row => !targetIds.has(row.task_id) &&
    (neighborIds.has(row.task_id) || row.dependencies.some(id => targetIds.has(id)))) ?? [];
  const inspectionIssues = [...report?.errors ?? [], ...report?.warnings ?? []];
  const assistantIssues = [...new Set([...taskIssues, ...inspectionIssues.filter(issue =>
    issue.task_ids?.some(id => targetIds.has(id)) || (task && (issue.path === taskPath || issue.path.startsWith(taskPath + '/'))))])];
  const trace = (id: string) => { if (spec) traceRequirement(spec, id); };
  const inspectName = inspection === 'issues' ? '校验诊断' : relation ? relation.source.name + ' → ' + relation.target.name
    : task ? task.name || '新任务' : activePackage?.name ?? '实施骨架';
  const inspectKind = inspection === 'issues' ? '校验诊断' : relation ? relation.kind
    : task ? (editing ? '编辑工程任务' : '工程任务') : activePackage ? '工作包' : '规划概览';
  const target = task && taskIndex >= 0 ? { kind: 'task' as const, id: task.task_id, label: task.name }
    : !task && activePackage ? { kind: 'package' as const, id: activePackage.id, label: activePackage.name } : null;
  const allAssumptions = [...new Map(item?.proposal.tasks.flatMap(row => row.assumptions.map(value => [value.id, value] as const))).values()];
  const reasons = freezeReasons({ canFreeze: validation?.can_freeze, dirty, stale, valid: Boolean(report?.valid),
    questions: draft?.proposal.blocking_questions.length ?? 0, assumptions: allAssumptions, accepted: assumptions,
    incremental, reviewed: reviewedDiff });
  function freeze() {
    if (!draft || busy || reasons.length) return;
    void perform(async () => {
      try {
        const saved = await api<Frozen>(reviewRoute + '/freeze', {
          expected_draft_revision: draft.revision, expected_revision: head, confirmed_assumption_ids: allAssumptions
            .filter(row => row.impact === 'low' && assumptions.includes(row.id)).map(row => row.id),
          expected_diff_hash: draft.incremental ? visibleDiff?.diff_hash : undefined,
        });
        setPlans(list => [saved, ...list.filter(row => row.id !== saved.id)]);
        setDrafts(list => list.filter(row => row.id !== draft.id));
        setCurrent(saved.id); setReviewTab('delivery'); setNotice('已冻结计划 v' + saved.revision + '。');
      } catch (cause) {
        recheck();
        throw cause;
      }
    });
  }

  return <section className={'workflow-review' + (expanded && view !== 'table' ? ' is-expanded' : '')} data-unsaved-plan={dirty}>
    <header className="planning-command" aria-label="规划工作台">
      <div className="planning-command-main">
        <h1>规划工作台</h1>
        {item && <button type="button" className="plan-version-trigger" aria-label={'版本历史 · ' + versionTitle(item)}
          onClick={() => reviewAt('versions')} disabled={applyingChange}>{versionTitle(item)} ⌄</button>}
        {item && <div className="layer-switch" role="group" aria-label="规划视图">
          {([['canvas', '任务画布'], ['workflow', '节点工作流'], ['table', '任务表']] as const).map(([id, label]) =>
            <button key={id} type="button" aria-pressed={view === id} onClick={() => switchView(id)}>{label}</button>)}
        </div>}
      </div>
      <div className="planning-command-actions">
        <button type="button" className="planning-quiet" onClick={openHistory}>规划历史</button>
        {item && <button type="button" className="planning-quiet" onClick={() => reviewAt('checks')}>审核中心</button>}
        <button type="button" className="primary" onClick={openLaunch}>发起规划</button>
        {item && <details className="planning-more"><summary aria-label="更多操作" title="更多操作">···</summary>
          <div onClick={event => {
            if ((event.target as HTMLElement).closest('button')) event.currentTarget.parentElement?.removeAttribute('open');
          }}>
            <button onClick={() => downloadPlan(item.proposal)}>导出任务 JSON</button>

            {draft && <button disabled={busy || applyingChange} onClick={() => saveProposal(item.proposal)}>重新编排</button>}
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
        {canInspectPlan && <button type="button" disabled={applyingChange} aria-expanded={showInspector} onClick={() => {
          if (showInspector) closeInspector();
          else { if (!task && !activePackage && !relation) setInspection('overview'); setInspecting(true); }
        }}>{showInspector ? '收起检查器' : '展开检查器'}</button>}
      </div>
      {(visibleOverlay || diagnosticHighlight) && <div className="review-transition" role="status">
        {visibleOverlay && <><span>差异高亮 · {Object.values(visibleOverlay.changes).filter(kind => kind === 'added').length} 新增（虚线） ·
          {' '}{Object.values(visibleOverlay.changes).filter(kind => kind === 'updated').length} 修改</span>
          {!!visibleOverlay.deleted.length && <details><summary>{visibleOverlay.deleted.length} 项已删除</summary>
            <ul>{visibleOverlay.deleted.map(row => <li key={row.id}>{row.name} · <code>{row.id}</code></li>)}</ul></details>}
          <button onClick={() => setOverlay(null)}>关闭差异高亮</button></>}
        {diagnosticHighlight && <><span>诊断定位 · {diagnosticHighlight.message}</span><button onClick={() => setDiagnostic(null)}>清除诊断定位</button></>}
      </div>}
      <div className={'plan-grid' + (showInspector ? ' inspecting' : '')} style={paneCss('--task-inspector-px', inspectorSize.width)}>
        {view === 'workflow' ? <Suspense fallback={<p>正在加载工作流…</p>}>
          {draft ? <DraftNodeGraph key={draft.id} root={root} draft={draft} layout={layout} selected={selected}
            toolbarSlot={canvasTools} locateTask={locateTask} notice={setNotice} annotate={annotate}
            inspectRelation={inspectRelation} relationClosed={relationClosed}
            changeKinds={visibleOverlay?.changes} diagnostic={diagnosticHighlight ?? undefined}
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
            connect={!busy && !applyingChange ? connectTasks : undefined} switchToTasks={() => switchView('canvas')} />
            : frozen && <WorkflowDraftView key={frozen.id} root={root} planId={frozen.id}
              onError={setError} onNotice={setNotice} onDirty={setWorkflowDirty} locate={locate}
              changeKinds={visibleOverlay?.changes} diagnostic={diagnosticHighlight ?? undefined}
              toolbarSlot={canvasTools}
              packageId={scopePackage} setPackageId={setScopePackage} selectTask={select}
              selectedTask={selected} locateTask={locateTask} markOverviewPackage={setOverviewPackage}
              tasks={frozen.proposal.tasks} packages={packages} spec={spec} trace={trace} annotate={annotate}
              inspectorOpen={inspecting} setInspectorOpen={setInspecting} inspectorWidth={inspectorSize.width}
              inspectorResize={inspectorSize.handle('调整节点检查器宽度')} />}
        </Suspense> : view === 'canvas' ? <Suspense fallback={<p>正在加载画布…</p>}>
          {layoutReady && <WorkflowCanvas key={current} plan={item.proposal} layout={layout} selected={selected}
            toolbarSlot={canvasTools} startAnnotation={placingNote} consumeAnnotation={() => setPlacingNote(false)}
            readonly={!draft || busy || applyingChange} inspectRelation={inspectRelation}
            changeKinds={visibleOverlay?.changes} diagnostic={diagnosticHighlight ?? undefined} theme={theme} batches={derivation?.batches} locateRequest={locate}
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
        {showInspector && <PlanningInspector kind={inspectKind} title={inspectName}
          subtitle={task && <code>{task.task_id}</code>} close={closeInspector}
          resize={inspectorSize.handle('调整规划检查器宽度')}
          actions={draft && task && !editing && !relation && inspection !== 'issues' &&
            <button type="button" disabled={busy || applyingChange} onClick={() => setEditing(task)}>编辑</button>}>
          {inspection === 'issues' ? <>
            <InspectIssues issues={inspectionIssues} />
            <Issues issues={report.errors} focus={focusIssue} resolveCritical={confirmCriticalAssumption} />
            <Issues issues={report.warnings} focus={focusIssue} warning />
          </> : relation ? <RelationDetails relation={relation} tasks={item.proposal.tasks} locate={locateTask} />
            : task ? editing ? <TaskEditor key={task.task_id} task={task} tasks={item.proposal.tasks} readonly={!draft || busy} issues={[
              ...(!task.name.trim() ? [{ path: '/name', message: '请填写任务名称。' }] : []),
              ...(!task.description.trim() ? [{ path: '/description', message: '请填写任务目标与实施约束。' }] : []),
            ]}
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
            }} close={() => setEditing(null)}
            confirm={() => {
              if (!draft) return;
              const rows = draft.proposal.tasks;
              saveProposal({ ...draft.proposal, tasks: taskIndex < 0 ? [...rows, task] :
                rows.map(row => row.task_id === task.task_id ? task : row) },
                task.task_id, taskIndex < 0 ? activePackage?.id : undefined);
            }} /> : <TaskDetails key={task.task_id} task={task} tasks={item.proposal.tasks}
              owner={owner || activePackage} spec={spec} trace={trace} locate={locateTask} issues={taskIssues} />
            : activePackage ? <PackageDetails pack={activePackage} packages={packages} tasks={item.proposal.tasks}
              spec={spec} trace={trace} locate={locateTask} drill={activePackage.task_ids.length ? () => {
                choosePackage(activePackage.id);
                if (view !== 'workflow') switchView('workflow');
              } : undefined} /> : <>
                <dl className="inspection-properties"><dt>计划版本</dt><dd>{draft ? '草稿 r' + draft.revision : '冻结 v' + frozen?.revision}</dd>
                  <dt>工程任务</dt><dd>{item.proposal.tasks.length}</dd><dt>工作包</dt><dd>{packages.length}</dd>
                  <dt>校验</dt><dd>{report.valid ? '编排有效' : '存在校验问题'}</dd></dl>
                {!!packages.length && <ul>{packages.map(pack => <li key={pack.id}>
                  <button type="button" className="inspection-link" onClick={() => choosePackage(pack.id)}>{pack.name}</button>
                </li>)}</ul>}
              </>}
          {draft && target && !editing && !relation && inspection !== 'issues' &&
            <ChangePanel key={draft.id + ':' + target.kind + ':' + target.id} root={root} draft={draft}
              target={target} project={project.name} requirementIds={[...new Set([
                ...(target.kind === 'package' ? activePackage?.requirement_ids ?? [] : []), ...targetTasks.flatMap(row => row.source_requirement_ids),
              ])]} dependencyNames={neighbors.map(row => row.name)} diagnostics={assistantIssues} packages={packages}
              disabled={stale || Boolean(questions || busy)} onApplying={setApplyingChange}
              onReload={() => void perform(async () => {
                acceptDraft(await api<Draft>(root + '/planning-drafts/' + draft.id));
                setNotice('已重新读取当前草稿。');
              })}
              onApplied={updated => { acceptDraft(updated); setNotice('已应用并校验局部变更。'); }} />}
        </PlanningInspector>}
      </div>
      <footer className="planning-status">
        {inspectionIssues.length ? <button type="button" className="inspection-link" onClick={() => {
          if (applyingChange) return;
          if (frozen && view === 'workflow' && !switchView('canvas')) return;
          setInspection('issues'); setInspecting(true);
        }}>校验诊断 · {inspectionIssues.length}</button> : <span className="status-ok">编排有效</span>}
        <span>{item.proposal.tasks.length} 项任务</span>
        <span>需求覆盖 {report.coverage.covered_ids.length}/{spec?.content.requirements.length ?? report.coverage.covered_ids.length + report.coverage.uncovered_ids.length}</span>
        {spec && <span>签收规格 v{spec.revision}</span>}
        {stale && <span className="status-error">规格已更新</span>}
        {dirty && <span className="status-error">有未保存修改</span>}
      </footer>
      <PlanningReviewCenter open={reviewOpen} tab={reviewTab} setTab={setReviewTab} close={() => setReviewOpen(false)}
        item={item} draft={draft} frozen={frozen} spec={spec} specs={specs} latest={latest} packages={packages}
        route={reviewRoute} plans={plans} drafts={drafts} validation={validation} validationError={validationError} recheck={recheck}
        busy={busy || applyingChange} error={error} reasons={reasons} freeze={freeze}
        reloadVersion={() => void perform(async () => { await load(); recheck(); })}
        trace={id => { setReviewOpen(false); trace(id); }}
        locate={id => {
          if (!locateTask(id)) return;
          if (draft && report.valid && view !== 'workflow') switchView('workflow');
          else if (view === 'table') switchView('canvas');
          setReviewOpen(false);
        }}
        focus={locateDiagnostic} selectVersion={selectVersion} derive={deriveVersion} impact={impact}
        readImpact={() => void perform(async () => setImpact(await api<Impact>(reviewRoute + '/impact')))}
        queueReplan={queueReplan} diff={visibleDiff} diffError={diffError} acknowledged={reviewedDiff}
        confirm={draft ? checked => setReviewedHash(checked ? visibleDiff?.diff_hash ?? null : null) : undefined}
        compareId={compareId} setCompare={setCompareId}
        highlight={(subject, changes, deleted) => {
          if (view === 'table' && !switchView('canvas')) return;
          setOverlay({ subject, changes, deleted }); setReviewOpen(false);
        }}
        gates={<>
          {stale && <p><button onClick={() => { if (frozen) setReviewTab('changes'); else { setReviewOpen(false); openActivity(); } }}>
            {frozen ? '查看新版规格的影响' : '按新签收规格规划'}</button></p>}
          {!!draft?.proposal.blocking_questions.length && <section className="review-stack">
            <Lines label="待处理问题" value={questions ?? draft.proposal.blocking_questions} onChange={setQuestions} />
            <button disabled={!questions || busy} onClick={() => saveProposal({ ...draft.proposal,
              blocking_questions: questions?.map(value => value.trim()).filter(Boolean) ?? [] })}>保存问题处理结果</button>
          </section>}
          {!!allAssumptions.length && <section className="review-stack" aria-label="规划假设">
            <h3>规划假设</h3>{allAssumptions.map(row => <div key={row.id}>
              {draft && row.impact === 'low' ? <label><input type="checkbox" checked={assumptions.includes(row.id)}
                onChange={event => setAssumptions(event.target.checked ? [...assumptions, row.id] : assumptions.filter(id => id !== row.id))} />
                确认假设 · {row.text}</label> : <span>{row.impact === 'critical' ? '关键假设' : frozen?.confirmed_assumption_ids.includes(row.id) ? '已确认' : '未确认'} · {row.text}</span>}
            </div>)}
          </section>}
          {draft && incremental && <p><button onClick={() => { setCompareId(null); setReviewTab('changes'); }}>
            {reviewedDiff ? '已复核当前增量差异' : '复核增量差异'}</button></p>}
          {derivation && <BatchPanel result={derivation} tasks={item.proposal.tasks} select={id => { if (locateTask(id)) setReviewOpen(false); }} />}
        </>} />
    </>}
    <WorkspaceDialog title="切换规划版本" open={pendingVersion !== null} close={() => setPendingVersion(null)}>
      <p>当前有未保存的修改。切换版本会放弃这些修改。</p>
      <div className="actions"><button onClick={() => setPendingVersion(null)}>继续编辑</button>
        <button className="primary" onClick={() => {
          if (pendingVersion !== null) {
            setCurrent(pendingVersion);
            if (!plans.some(plan => plan.id === pendingVersion) && reviewTab === 'delivery') setReviewTab('checks');
          }
          setPendingVersion(null);
        }}>放弃修改并切换</button>
      </div>
    </WorkspaceDialog>
  </section>;
}
