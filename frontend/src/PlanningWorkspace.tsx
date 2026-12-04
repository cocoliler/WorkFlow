import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './apiClient';
import { useProject } from './ProjectContext';

type Mode = 'REAL' | 'TEST';
type Spec = { id: string; revision: number; content: { product_name: string } };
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

export function PlanningWorkspace() {
  const { projectId } = useProject();
  if (!projectId) return <div className="stage-empty"><p>先在讨论中创建项目并交接签收规格。</p></div>;
  return <ProjectPlanning key={projectId} projectId={projectId} />;
}

function ProjectPlanning({ projectId }: { projectId: string }) {
  const root = `/projects/${encodeURIComponent(projectId)}`;
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [options, setOptions] = useState<Options | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [plans, setPlans] = useState<Record<Mode, Plan[]>>({ REAL: [], TEST: [] });
  const [specId, selectSpec] = useState('');
  const [mode, setMode] = useState<Mode>('REAL');
  const [fixture, setFixture] = useState('');
  const [selected, selectRun] = useState('');
  const [agreed, setAgreed] = useState<string[]>([]);
  const [applying, setApplying] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const writes = useRef(new Map<string, string>());
  const selectedRun = runs.find(run => run.id === selected);
  const selectedSpec = specs.find(spec => spec.id === selectedRun?.spec_revision_id);
  const proposal = selectedRun?.result?.proposal;
  const assumptions = new Map(proposal?.tasks.flatMap(task => task.assumptions.map(item => [item.id, item] as const)));
  const applied = selectedRun && plans[selectedRun.mode].find(plan => plan.run_id === selectedRun.id);
  const head = selectedRun ? plans[selectedRun.mode][0]?.revision ?? 0 : 0;

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const next = await api<Run[]>(root + '/planning-runs', undefined, undefined, signal);
    if (!signal?.aborted) setRuns(next);
  }, [root]);

  const load = useCallback(async (signal?: AbortSignal) => {
    const [settings, revisions, real, test] = await Promise.all([
      api<Options>(root + '/planning-options', undefined, undefined, signal),
      api<Spec[]>(root + '/spec-revisions?limit=100', undefined, undefined, signal),
      api<Plan[]>(root + '/planning-plans?mode=REAL', undefined, undefined, signal),
      api<Plan[]>(root + '/planning-plans?mode=TEST', undefined, undefined, signal),
      refresh(signal),
    ]);
    if (signal?.aborted) return;
    setOptions(settings);
    setSpecs(revisions);
    selectSpec(current => current || revisions.at(-1)?.id || '');
    setPlans({ REAL: real, TEST: test });
  }, [root, refresh]);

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
    setAgreed([]);
    setNotice('');
    setApplying(false);
  }

  return <div className="planning-workspace">
    {error && <p role="alert">{error} <button onClick={() => { setError(''); void load().catch(cause => setError(cause.message)); }}>刷新</button></p>}
    {notice && <p role="status">{notice}</p>}
    {!!specs.length ? <form className="live-form" onSubmit={event => {
      event.preventDefault();
      if (!specId || busy) return;
      void command<Run>('/planning-runs', { spec_revision_id: specId, mode, ...(mode === 'TEST' ? { fixture_id: fixture } : {}) },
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
      <p>规格需先在讨论中完成正式交接。</p>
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
      {proposal?.tasks.map(task => <details className="planning-task" key={task.task_id}>
        <summary>{task.task_id} · {task.name}</summary>
        <p>{task.description}</p><p>{task.assigned_role} · {task.priority}</p>
        <p>需求 {task.source_requirement_ids.join('、') || '无'} · 前置任务 {task.dependencies.join('、') || '无'}</p>
        <h3>预期产物</h3><ul>{task.deliverables.map(item => <li key={item.id}>{item.text}</li>)}</ul>
        <h3>验收条件</h3><ul>{task.acceptance_criteria.map((item, index) => <li key={index}>{item}</li>)}</ul>
        {task.assumptions.map(item => <p key={item.id}>假设 · {item.text}</p>)}
      </details>)}
      {applied && <p>已冻结计划 v{applied.revision}</p>}
      {selectedRun.status === 'SUCCEEDED' && !applied && <div className="planning-review">
        {Array.from(assumptions.values()).map(item => <label key={item.id}><input type="checkbox"
          checked={agreed.includes(item.id)} onChange={event => {
            const checked = event.target.checked;
            setAgreed(current => checked ? [...current, item.id] : current.filter(id => id !== item.id));
          }} />确认假设 · {item.text}</label>)}
        {!applying ? <button disabled={busy || agreed.length !== assumptions.size} onClick={() => setApplying(true)}>审核并应用</button> :
          <div className="action-row"><button type="button" className="primary" disabled={busy || agreed.length !== assumptions.size}
            onClick={() => void command<Plan>('/planning-runs/' + selectedRun.id + '/apply',
              { expected_revision: head, confirmed_assumption_ids: [...agreed].sort() },
              plan => { setNotice(`已冻结${modeLabels[selectedRun.mode]}计划 v${plan.revision}`); setApplying(false); }, true)}>
            确认冻结 v{head + 1}
          </button><button type="button" onClick={() => setApplying(false)}>返回审核</button></div>}
      </div>}
    </section>}
  </div>;
}
