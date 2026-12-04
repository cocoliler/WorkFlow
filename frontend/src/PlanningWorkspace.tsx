import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './apiClient';
import { useProject } from './ProjectContext';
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

type ShellProps = { inspector: HTMLDivElement | null; showInspector: () => void; openSpec: OpenSpec; preferredDraft: string | null };
export function PlanningWorkspace(props: ShellProps) {
  const { projectId } = useProject();
  if (!projectId) return <div className="stage-empty"><p>先在讨论中创建项目并交接签收规格。</p></div>;
  return <PlanningViews key={projectId} projectId={projectId} {...props} />;
}
function PlanningViews({ projectId, inspector, showInspector, openSpec, preferredDraft }: ShellProps & { projectId: string }) {
  const [view, setView] = useState<'activity' | 'canvas' | 'tasks'>('activity');
  const [origin, setOrigin] = useState<Origin | null>(null);
  const [useLatestSpec, setUseLatestSpec] = useState(false);
  const views = { activity: '规划活动', canvas: '工作流画布', tasks: '任务列表' } as const;
  return <>
    <nav className="planning-views" aria-label="规划视图">{(Object.keys(views) as (keyof typeof views)[]).map(key =>
      <button key={key} aria-pressed={view === key} onClick={() => { if (view === "activity") setOrigin(null); setView(key); }}>{views[key]}</button>)}</nav>
    {view === 'activity' ? <ProjectPlanning projectId={projectId} preferredDraft={useLatestSpec ? null : preferredDraft}
      onReview={runId => { setOrigin({ run_id: runId }); setView('tasks'); }} /> :
      <WorkflowReview root={'/projects/' + projectId} projectId={projectId} origin={origin}
        view={view} inspector={inspector} showInspector={showInspector} openSpec={openSpec}
        openActivity={() => { setUseLatestSpec(true); setOrigin(null); setView('activity'); }} />}
  </>;
}
function ProjectPlanning({ projectId, preferredDraft, onReview }: {
  projectId: string; preferredDraft: string | null; onReview: (runId: string) => void;
}) {
  const root = `/projects/${encodeURIComponent(projectId)}`;
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [options, setOptions] = useState<Options | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [plans, setPlans] = useState<Record<Mode, Plan[]>>({ REAL: [], TEST: [] });
  const [specId, selectSpec] = useState('');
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
    selectSpec(current => current || revisions.find(item => item.draft_id === preferredDraft)?.id || revisions.at(-1)?.id || '');
    setPlans({ REAL: real, TEST: test });
  }, [root, refresh, preferredDraft]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [load]);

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

  return <div className="planning-workspace">
    {error && <p role="alert">{error} <button onClick={() => { setError(''); void load().catch(cause => setError(cause.message)); }}>刷新</button></p>}
    {notice && <p role="status">{notice}</p>}
    {!!specs.length ? <form className="live-form" onSubmit={event => {
      event.preventDefault();
      if (!specId || busy) return;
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
      <p>规格需先在讨论中完成正式交接。每行输入一项补充要求。</p>
      <button type="submit" className="primary" disabled={busy || !options || (mode === 'REAL' ? !options.real_configured : !fixture)}>发起规划</button>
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
  </div>;
}
