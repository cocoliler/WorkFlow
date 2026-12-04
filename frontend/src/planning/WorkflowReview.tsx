import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../apiClient';
import { useTheme } from '../ThemeProvider';
import { linkError, listSpecs, removeTask, type Draft, type Frozen, type Layout, type Plan, type Spec, type Task } from './plan';
import './review.css';

const WorkflowCanvas = lazy(() => import('./canvas').then(module => ({ default: module.WorkflowCanvas })));

export type Origin = { run_id: string } | { parent_plan_id: string };
export type OpenSpec = (sessionId: string, draftId: string, requirementId?: string) => void;
type Preparation = { status: string; stale: boolean; superseded: boolean; plan_hash: string };
type Impact = { stale: boolean; global_change: boolean; current_spec_revision: number; changed_requirement_ids: string[]; affected_task_ids: string[] };
const emptyLayout = { revision: 0, positions: {}, notes: [], viewport: null };
const lines = (value: string) => value.split('\n').map(item => item.trim()).filter(Boolean);

function newTask(): Task {
  return {
    task_id: 'T_' + crypto.randomUUID().slice(0, 8), name: '', description: '', assigned_role: 'developer',
    priority: 'medium', category: 'development', stage: 'build', source_requirement_ids: [], dependencies: [],
    inputs: [], deliverables: [], acceptance_criteria: [], assumptions: [], rationale: '', estimated_effort: null,
  };
}

function TaskEditor({ task, tasks, save, cancel }: { task: Task; tasks: Task[]; save: (task: Task) => void; cancel: () => void }) {
  const [data, setData] = useState(task);
  const [references, setReferences] = useState(task.source_requirement_ids.join('\n'));
  const [criteria, setCriteria] = useState(task.acceptance_criteria.join('\n'));
  const [outputs, setOutputs] = useState(task.deliverables.map(item => item.id + ' | ' + item.text).join('\n'));
  const [advanced, setAdvanced] = useState(JSON.stringify({ inputs: task.inputs, assumptions: task.assumptions,
    estimated_effort: task.estimated_effort, rationale: task.rationale }, null, 2));
  const [error, setError] = useState('');
  return <form className="live-form" onSubmit={event => {
    event.preventDefault();
    try {
      const a = JSON.parse(advanced);
      if (!a || Object.keys(a).length !== 4 || !Array.isArray(a.inputs) || !Array.isArray(a.assumptions)
          || !Object.hasOwn(a, 'estimated_effort') || typeof a.rationale !== 'string') throw new Error('请保留四个高级字段。');
      const deliverables = lines(outputs).map(row => {
        const index = row.indexOf('|');
        if (index < 1) throw new Error('产物格式为 ID | 说明。');
        return { id: row.slice(0, index).trim(), text: row.slice(index + 1).trim() };
      });
      save({ ...data, inputs: a.inputs, assumptions: a.assumptions, estimated_effort: a.estimated_effort,
        rationale: a.rationale, deliverables, source_requirement_ids: lines(references), acceptance_criteria: lines(criteria) });
    } catch (cause) { setError(cause instanceof Error ? cause.message : '任务字段无效'); }
  }}>
    <h3>{task.name || '新增任务'}</h3>
    <label>任务名称<input required value={data.name} onChange={event => setData({ ...data, name: event.target.value })} /></label>
    <label>任务目标<textarea required value={data.description} onChange={event => setData({ ...data, description: event.target.value })} /></label>
    {(['assigned_role', 'category', 'stage'] as const).map((field, i) => <label key={field}>{['建议角色', '类别', '阶段'][i]}
      <input required value={data[field]} onChange={event => setData({ ...data, [field]: event.target.value })} />
    </label>)}
    <label>优先级<select value={data.priority} onChange={event => setData({ ...data, priority: event.target.value as Task['priority'] })}>
      <option value="high">高</option><option value="medium">中</option><option value="low">低</option>
    </select></label>
    <label>关联需求 ID（每行一项）<textarea value={references} onChange={event => setReferences(event.target.value)} /></label>
    <label>验收条件（每行一项）<textarea required value={criteria} onChange={event => setCriteria(event.target.value)} /></label>
    <label>预期产物（每行 ID | 说明）<textarea required value={outputs} onChange={event => setOutputs(event.target.value)} /></label>
    <fieldset><legend>前置依赖</legend>{tasks.filter(item => item.task_id !== data.task_id).map(item =>
      <label key={item.task_id}><input type="checkbox" checked={data.dependencies.includes(item.task_id)} onChange={event =>
        setData({ ...data, dependencies: event.target.checked ? [...data.dependencies, item.task_id] :
          data.dependencies.filter(id => id !== item.task_id) })} />{item.task_id} · {item.name}</label>)}</fieldset>
    <details><summary>输入绑定、假设、依据与工时</summary>
      <label>高级字段 JSON<textarea rows={8} value={advanced} onChange={event => setAdvanced(event.target.value)} /></label>
    </details>
    {error && <p role="alert">{error}</p>}
    <div className="action-row"><button type="submit" className="primary">保存并重新编排</button>
      <button type="button" onClick={cancel}>取消编辑</button></div>
  </form>;
}

export function WorkflowReview({ root, projectId, origin, view, inspector, showInspector, openSpec, openActivity }: {
  root: string; projectId: string; origin: Origin | null; view: 'canvas' | 'tasks'; inspector: HTMLDivElement | null;
  showInspector: () => void; openSpec: OpenSpec; openActivity: () => void;
}) {
  const { theme } = useTheme();
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [plans, setPlans] = useState<Frozen[]>([]);
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [current, setCurrent] = useState(() => sessionStorage.getItem('flowstudio.review.' + projectId) ?? '');
  const [selection, select] = useState<string | null>(null);
  const [locate, setLocate] = useState<{ id: string } | null>(null);
  const [editing, edit] = useState<Task | null>(null);
  const [filter, setFilter] = useState('');
  const [layout, setLayout] = useState<Layout>(emptyLayout);
  const [layoutDirty, setLayoutDirty] = useState(false);
  const [canvasFull, setCanvasFull] = useState(false);
  const [assumptions, setAssumptions] = useState<string[]>([]);
  const [impact, setImpact] = useState<Impact | null>(null);
  const [prepared, setPrepared] = useState<Preparation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const draft = drafts.find(row => row.id === current && !row.frozen_plan_id);
  const frozen = plans.find(row => row.id === current);
  const item = draft ?? frozen;
  const spec = specs.find(row => row.id === item?.spec_revision_id);
  const latest = specs.at(-1);
  const selected = item?.proposal.tasks.find(row => row.task_id === selection);
  const report = item?.derivation.validation_report;
  const selectedPath = item && selected ? '/tasks/' + item.proposal.tasks.indexOf(selected) : null;
  const taskIssues = [...(report?.errors ?? []), ...(report?.warnings ?? [])].filter(issue =>
    selectedPath && (issue.path === selectedPath || issue.path.startsWith(selectedPath + '/')));
  const head = item ? plans.find(row => row.mode === item.mode)?.revision ?? 0 : 0;
  const low = new Map(item?.proposal.tasks.flatMap(task => task.assumptions.filter(a => a.impact === 'low').map(a => [a.id, a] as const)));
  const stale = Boolean(item && latest && item.spec_revision_id !== latest.id);

  const load = useCallback(async (signal?: AbortSignal) => {
    const [d, a, b, s] = await Promise.all([
      api<Draft[]>(root + '/planning-drafts', undefined, undefined, signal),
      api<Frozen[]>(root + '/planning-plans?mode=REAL', undefined, undefined, signal),
      api<Frozen[]>(root + '/planning-plans?mode=TEST', undefined, undefined, signal),
      listSpecs(root, signal),
    ]);
    if (signal?.aborted) return;
    setDrafts(d); setPlans([...a, ...b]); setSpecs(s);
    setCurrent(id => d.some(row => row.id === id && !row.frozen_plan_id) || [...a, ...b].some(row => row.id === id)
      ? id : d.find(row => !row.frozen_plan_id)?.id ?? a[0]?.id ?? b[0]?.id ?? '');
  }, [root]);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    void load(signal).then(async () => {
      if (!origin || signal.aborted) return;
      const row = await api<Draft>(root + '/planning-drafts', origin, undefined, signal);
      if (signal.aborted) return;
      await load(signal);
      if (!signal.aborted) setCurrent(row.frozen_plan_id ?? row.id);
    }).catch(cause => { if (!signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [load, origin, root]);

  useEffect(() => {
    const controller = new AbortController();
    setImpact(null); setPrepared(null); setLayout(emptyLayout); setLayoutDirty(false);
    select(null); edit(null); setLocate(null); setAssumptions([]);
    if (current) {
      sessionStorage.setItem('flowstudio.review.' + projectId, current);
      void api<Layout>(root + '/planning-layouts/' + current, undefined, undefined, controller.signal)
        .then(value => { if (!controller.signal.aborted) setLayout(value); })
        .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    }
    return () => controller.abort();
  }, [current, projectId, root]);

  async function perform(operation: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(''); setNotice('');
    try { await operation(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '操作失败'); }
    finally { setBusy(false); }
  }

  function saveProposal(proposal: Plan, nextSelection: string | null = selection) {
    if (!draft) return;
    void perform(async () => {
      const updated = await api<Draft>(root + '/planning-drafts/' + draft.id + '/tasks',
        { expected_revision: draft.revision, proposal });
      setDrafts(current => current.map(row => row.id === updated.id ? updated : row));
      setLayout(current => ({ ...current, positions: Object.fromEntries(Object.entries(current.positions)
        .filter(([id]) => updated.proposal.tasks.some(task => task.task_id === id))) }));
      setAssumptions([]); edit(null); select(nextSelection); setNotice('已重新编排。');
    });
  }

  function selectTask(id: string | null) {
    select(id); edit(null);
    if (id && item?.proposal.tasks.some(task => task.task_id === id)) showInspector();
  }

  function startTask() { edit(newTask()); showInspector(); }

  const detail = editing && draft ? <TaskEditor key={editing.task_id} task={editing} tasks={draft.proposal.tasks}
    cancel={() => edit(null)} save={task => {
      const existing = draft.proposal.tasks.some(row => row.task_id === task.task_id);
      saveProposal({ ...draft.proposal, tasks: existing ? draft.proposal.tasks.map(row => row.task_id === task.task_id ? task : row) :
        [...draft.proposal.tasks, task] }, task.task_id);
    }} /> : selected ? <div className="workflow-details">
    <h3>{selected.name}</h3><p>{selected.description}</p><p>{selected.assigned_role} · {selected.priority}</p>
    <h4>关联需求</h4><ul>{selected.source_requirement_ids.map(id => <li key={id}>
      {spec ? <button onClick={() => openSpec(spec.session_id, spec.draft_id, id)}>{id}</button> : id}
      {' '}{spec?.content.requirements.find(row => row.id === id)?.text}</li>)}</ul>
    <h4>前置任务</h4><p>{selected.dependencies.join('、') || '无'}</p>
    <h4>输入</h4><ul>{selected.inputs.map((input, i) => <li key={i}>{input.kind === 'task' ?
      input.task_id + ' / ' + input.deliverable_id : input.requirement_id}</li>)}</ul>
    <h4>预期产物</h4><ul>{selected.deliverables.map(row => <li key={row.id}>{row.id} · {row.text}</li>)}</ul>
    <h4>验收条件</h4><ul>{selected.acceptance_criteria.map((text, i) => <li key={i}>{text}</li>)}</ul>
    {!!taskIssues.length && <><h4>编排诊断</h4><ul>
      {taskIssues.map((issue, index) => <li key={index}>{issue.message}</li>)}
    </ul></>}
    {selected.rationale && <p>{selected.rationale}</p>}
    {selected.assumptions.map(row => <p key={row.id}>{row.impact === 'critical' ? '阻断假设' : '待确认假设'} · {row.text}</p>)}
    {draft && <div className="action-row"><button onClick={() => edit(selected)}>编辑任务</button>
      <button disabled={draft.proposal.tasks.length === 1 && !draft.proposal.blocking_questions.length}
        title={draft.proposal.tasks.length === 1 ? '至少保留一个任务，或先添加替代任务' : undefined}
        onClick={() => { if (window.confirm('删除任务及其引用？')) {
        saveProposal(removeTask(draft.proposal, selected.task_id), null);
      } }}>删除任务</button></div>}
  </div> : item && report ? <div className="workflow-details">
    <p>{spec?.content.product_name} · 规格 v{spec?.revision}</p>
    <p>{item.proposal.tasks.length} 个任务 · {item.derivation.parallel_batches.length} 个依赖批次</p>
    <p>覆盖 {report.coverage.covered_ids.length} · 未覆盖 {report.coverage.uncovered_ids.length}</p>
    {!!report.errors.length && <details><summary>{report.errors.length} 项阻断</summary><ul>
      {report.errors.map((issue, index) => <li key={index}>{issue.message}</li>)}
    </ul></details>}
  </div> : <p>等待选择计划。</p>;

  return <section className={'planning-workspace workflow-review' + (canvasFull ? ' is-expanded' : '')}>
    <div className="action-row">
      <label>计划 <select aria-label="选择规划版本" value={current} onChange={event => setCurrent(event.target.value)}>
        <option value="">选择计划</option>
        {drafts.filter(row => !row.frozen_plan_id).map(row => <option key={row.id} value={row.id}>
          草稿 r{row.revision} · {row.mode}
        </option>)}
        {plans.map(row => <option key={row.id} value={row.id}>冻结 v{row.revision} · {row.mode}</option>)}
      </select></label>
      {draft && <button disabled={busy} onClick={startTask}>新增任务</button>}
      {frozen && <button disabled={busy || stale} onClick={() => void perform(async () => {
        const row = await api<Draft>(root + '/planning-drafts', { parent_plan_id: frozen.id });
        await load(); setCurrent(row.frozen_plan_id ?? row.id);
      })}>从此版本派生草稿</button>}
      {view === 'canvas' && item && <button aria-pressed={canvasFull} onClick={() => setCanvasFull(!canvasFull)}>
        {canvasFull ? '退出沉浸' : '沉浸画布'}</button>}
    </div>
    {error && <p role="alert">{error} <button onClick={() => void perform(async () => {
      await load(); if (current) setLayout(await api<Layout>(root + '/planning-layouts/' + current));
      setLayoutDirty(false);
    })}>重新读取</button></p>}
    {notice && <p role="status">{notice}</p>}
    {!item && <p>请从规划活动打开已生成的候选。</p>}
    {item && report && <>
      {stale && <p role="status">输入规格已有新签收版本。<button onClick={openActivity}>重新规划</button></p>}
      {frozen && head !== frozen.revision && <p>此冻结版已被 v{head} 替代。</p>}
      {frozen && <div className="action-row"><button onClick={() => void perform(async () =>
        setImpact(await api<Impact>(root + '/planning-plans/' + frozen.id + '/impact')))}>查看变更影响</button>
        <button onClick={() => void perform(async () =>
          setPrepared(await api<Preparation>(root + '/planning-plans/' + frozen.id + '/execution-preparation', {})))}>
          生成执行准备信息</button></div>}
      {impact && <p>最新规格 v{impact.current_spec_revision} · 变化需求 {impact.changed_requirement_ids.join('、') || '无'} ·
        可能影响 {impact.affected_task_ids.join('、') || '无'}{impact.global_change && '（全局约束或规格元信息有变化）'}</p>}
      {prepared && <p role="status">{prepared.status === 'AWAITING_EXECUTION_MODULE' ? '规划已冻结，等待执行模块接入。' :
        '执行准备仅供预览。'} · <a href={`/api/v1${root}/planning-plans/${frozen?.id}/execution-preparation`}>查看契约 JSON</a></p>}
      <details open={!report.valid || undefined} className="workflow-validation">
        <summary>{report.valid ? '编排通过' : '编排阻断'} · {report.errors.length} 项问题 · {report.warnings.length} 项警告</summary>
        {report.errors.map((issue, i) => <p role="alert" key={i}>{issue.path} · {issue.message}</p>)}
        {report.warnings.map((issue, i) => <p key={i}>{issue.path} · {issue.message}</p>)}
        {item.derivation.parallel_batches.map((batch, index) => <div className="action-row" key={index}>批次 {index + 1}
          {batch.map(id => <button key={id} onClick={() => { selectTask(id); setLocate({ id }); }}>{id}</button>)}
        </div>)}
        {!!item.derivation.parallel_batches.length && <p>批次仅表示依赖层面的并行机会。</p>}
      </details>
      {view === 'canvas' ? <><Suspense fallback={<p>加载画布…</p>}><WorkflowCanvas key={current} plan={item.proposal} layout={layout} selected={selection}
        readonly={!draft || busy} theme={theme} batches={item.derivation.parallel_batches} locateRequest={locate}
        select={selectTask} setLayout={update => { setLayout(update); setLayoutDirty(true); }} addTask={startTask}
        connect={(source, target) => {
          if (!draft || busy) return;
          const problem = linkError(draft.proposal, source, target);
          if (problem) { setError(problem); return; }
          saveProposal({ ...draft.proposal, tasks: draft.proposal.tasks.map(task =>
            task.task_id === target ? { ...task, dependencies: [...task.dependencies, source] } : task) });
        }} notice={setNotice} /></Suspense>
        <button disabled={busy || !layoutDirty} onClick={() => void perform(async () => {
          const { revision, ...content } = layout;
          setLayout(await api<Layout>(root + '/planning-layouts/' + current, { ...content, expected_revision: revision }));
          setLayoutDirty(false); setNotice('已保存视图布局。');
        })}>保存布局</button></> : <>
        <label>筛选任务 <input type="search" value={filter} onChange={event => setFilter(event.target.value)} /></label>
        <ul className="workflow-tasks">{item.proposal.tasks.filter(task =>
          `${task.task_id} ${task.name} ${task.assigned_role}`.toLowerCase().includes(filter.toLowerCase())).map(task => {
          const index = item.proposal.tasks.indexOf(task);
          const blocked = report.errors.some(issue => issue.path === `/tasks/${index}` || issue.path.startsWith(`/tasks/${index}/`));
          return <li key={task.task_id}><button aria-pressed={task.task_id === selection} onClick={() => {
            selectTask(task.task_id); setLocate({ id: task.task_id });
          }}><strong>{task.name}</strong><span>{task.assigned_role} · {task.priority} · 前置 {task.dependencies.join('、') || '无'} · {blocked ? '需修正' : '已检查'}</span></button></li>;
        })}</ul>
      </>}
      {draft && <section className="planning-review" aria-label="冻结确认">
        {!!draft.proposal.blocking_questions.length && <details><summary>待解决问题</summary>
          <ul>{draft.proposal.blocking_questions.map(question => <li key={question}>{question}</li>)}</ul>
          <button disabled={busy} onClick={() => { if (window.confirm('确认已解决全部列出的问题？')) {
            saveProposal({ ...draft.proposal, blocking_questions: [] });
          } }}>确认问题已解决</button></details>}
        {Array.from(low.values()).map(row => <label key={row.id}><input type="checkbox" checked={assumptions.includes(row.id)}
          onChange={event => setAssumptions(event.target.checked ? [...assumptions, row.id] : assumptions.filter(id => id !== row.id))} />
          确认假设 · {row.text}</label>)}
        <button className="primary" disabled={busy || stale || !report.valid || !!draft.proposal.blocking_questions.length ||
          assumptions.length !== low.size || draft.proposal.tasks.some(task => task.assumptions.some(row => row.impact === 'critical'))}
          onClick={() => { if (window.confirm(`冻结审核草稿 r${draft.revision} 为计划 v${head + 1}？`)) {
            void perform(async () => {
              const saved = await api<Frozen>(root + '/planning-drafts/' + draft.id + '/freeze', {
                expected_draft_revision: draft.revision, expected_revision: head, confirmed_assumption_ids: assumptions,
              });
              await load(); setCurrent(saved.id); setNotice(`已冻结计划 v${saved.revision}。`);
            });
          } }}>确认冻结 v{head + 1}</button>
      </section>}
    </>}
    {inspector ? createPortal(detail, inspector) : editing ? <div className="workflow-details">{detail}</div> : null}
  </section>;
}
