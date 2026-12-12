import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, discussionPath } from './discussions';
import type { DraftEntry, Requirement, WorkingDraftContent } from './discussions';

type ModuleIndex = { id: string; name: string; parent_id: string | null; child_ids: string[];
  depends_on: string[]; interacts_with: string[] };
type Decision = { id: string; topic: string; conclusion: string; rationale: string; status: string;
  alternatives: string[]; tradeoffs: string[]; source_seqs: number[]; reconsiderable?: boolean };
type Approval = 'accept' | 'reject' | 'defer';
type DesignSummary = {
  status: 'candidate' | 'signed';
  source: { draft_version: number; working_draft_id: string | null };
  modules: ModuleIndex[];
  review: { status: string } | null;
  requirement_counts: { functional: number; nonfunctional: number };
  flow_index: { id: string; text: string; module_ids: string[] }[];
  design: Pick<WorkingDraftContent, 'scope_in' | 'scope_out' | 'risks' | 'assumptions' | 'boundaries'
    | 'constraints' | 'open_questions' | 'external_dependencies'>;
  decisions: Decision[];
};
type ModuleDetail = {
  module: ModuleIndex & DraftEntry & { objective: string | null; non_responsibilities: string[];
    interfaces: string[]; local_constraints: string[]; acceptance_criteria: string[] };
  requirements: Requirement[];
  risks: DraftEntry[];
  boundaries: DraftEntry[];
  external_dependencies: DraftEntry[];
  scenarios: WorkingDraftContent['scenarios'];
  flows: WorkingDraftContent['business_flows'];
  open_questions: WorkingDraftContent['open_questions'];
  decisions: Decision[];
  review_findings: { finding_id: string; summary: string; close_condition: string; source_seqs: number[] }[];
  module_review?: { verdict: 'PASS' | 'REVISE' | 'NEEDS_INPUT'; finding_ids: string[]; source_seqs: number[] } | null;
  module_topic?: { text: string; source_seqs: number[] } | null;
  change?: { status: 'added' | 'modified'; fields: Record<string, { before: unknown; after: unknown }>; source_seqs: number[] } | null;
};

const reviewLabels: Record<string, string> = {
  PASS: '评审通过', PASS_WITH_WARNINGS: '评审通过，附建议', REVISE_REQUIRED: '需要整改', NEEDS_INPUT: '等待补充',
};
const decisionLabels: Record<string, string> = {
  proposed: '建议', accepted: '已采纳', rejected: '已否决', superseded: '已替代', deferred: '已延后',
};
const moduleFields: Record<string, string> = {
  name: '名称', text: '职责', objective: '目标', status: '状态', parent_id: '父模块', depends_on: '依赖',
  interacts_with: '业务交互', acceptance_criteria: '验收', non_responsibilities: '非职责', interfaces: '接口',
  local_constraints: '局部约束', scenario_ids: '场景', boundary_ids: '边界', external_dependency_ids: '外部依赖', risk_ids: '风险',
};

function Sources({ seqs, locate }: { seqs?: number[]; locate: (seq: number) => void }) {
  return <>{seqs?.map(seq => <button className="quiet-control" type="button" key={seq}
    aria-label={`查看来源消息 ${seq}`} onClick={() => locate(seq)}>#{seq}</button>)}</>;
}

function Lines({ title, items }: { title: string; items?: string[] }) {
  if (!items?.length) return null;
  return <section><h4>{title}</h4><ul>{items.map((item, index) => <li key={index}>{item}</li>)}</ul></section>;
}

function Decisions({ items, locate, approve }: {
  items: Decision[]; locate: (seq: number) => void;
  approve?: (id: string, action: Approval, reason: string) => Promise<void>;
}) {
  return <>{items.map(item => <details className="draft-context" key={item.id}>
    <summary>{item.topic} · {decisionLabels[item.status] ?? item.status}</summary>
    <p>{item.conclusion}</p><p>{item.rationale}</p>
    <Lines title="备选方案" items={item.alternatives} /><Lines title="取舍与风险" items={item.tradeoffs} />
    <Sources seqs={item.source_seqs} locate={locate} />
    {approve && !item.id.startsWith('@') && item.status !== 'superseded'
      && (item.status === 'proposed' || item.reconsiderable !== false)
      && <DecisionControls item={item} approve={approve} />}
  </details>)}</>;
}

function DecisionControls({ item, approve }: {
  item: Decision; approve: (id: string, action: Approval, reason: string) => Promise<void>;
}) {
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  async function submit(action: Approval) {
    setPending(true);
    setError('');
    try {
      await approve(item.id, action, reason.trim());
      setReason('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '暂时无法保存审批');
    } finally {
      setPending(false);
    }
  }
  return <section aria-label="架构决策审批">
    <label>审批理由<textarea rows={2} maxLength={800} value={reason} disabled={pending}
      onChange={event => setReason(event.target.value)} /></label>
    <div className="action-row">
      {([['accept', 'accepted', '采纳'], ['reject', 'rejected', '否决'], ['defer', 'deferred', '延后']] as const)
        .filter(([, status]) => status !== item.status).map(([action, , label]) => <button type="button" key={action}
          disabled={pending || !reason.trim()} onClick={() => void submit(action)}>{label}</button>)}
    </div>
    <p className="room-meta">保存后生成新候选版本并送审。</p>
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function ModuleActions({ name, onDiscuss, onEdit, busy }: {
  name: string; onDiscuss?: () => void; onEdit?: (text: string) => void; busy?: boolean;
}) {
  const [change, setChange] = useState('');
  const [editing, setEditing] = useState(false);
  if (!onDiscuss && !onEdit) return null;
  return <>
    <div className="action-row">
      {onDiscuss && <button type="button" disabled={busy} onClick={onDiscuss}>发起专题讨论</button>}
      {onEdit && <button type="button" disabled={busy} aria-expanded={editing} onClick={() => setEditing(!editing)}>提出模块修改</button>}
    </div>
    {editing && onEdit && <form className="live-form design-module-change" onSubmit={event => {
      event.preventDefault();
      if (!busy && change.trim()) { onEdit(change.trim()); setEditing(false); }
    }}>
      <label>修改{name}<textarea rows={3} maxLength={8000} value={change}
        onChange={event => setChange(event.target.value)} /></label>
      <button type="submit" disabled={busy || !change.trim()}>分析变更影响</button>
    </form>}
  </>;
}

export function ProjectDesignPanel({ sessionId, draftId, selectedModule, selectModule, refresh, locate, showRequirement, onDiscuss, onEdit, busy, approvalVersion, onApproved }: {
  selectedModule: string; selectModule: (id: string) => void;
  sessionId: string; draftId: string; refresh?: string; locate: (seq: number) => void;
  showRequirement: (id: string) => void; onDiscuss?: (moduleId: string) => void;
  onEdit?: (moduleId: string, text: string) => void; busy: boolean; approvalVersion?: number;
  onApproved?: () => void;
}) {
  const path = `${discussionPath(sessionId)}/drafts/${encodeURIComponent(draftId)}/design-package`;
  const approve = approvalVersion === undefined || busy ? undefined : async (id: string, action: Approval, reason: string) => {
    const result = await api<{ decision: { ok: boolean; message?: string } }>(`${path}/decisions/${encodeURIComponent(id)}`,
      { action, reason, expected_state_version: approvalVersion }, crypto.randomUUID());
    if (!result.decision.ok) throw new Error(result.decision.message || '当前状态无法审批此决策');
    onApproved?.();
  };
  const [summary, setSummary] = useState<DesignSummary | { status: 'legacy' }>();
  const id = summary && summary.status !== 'legacy' && summary.modules.some(item => item.id === selectedModule)
    ? selectedModule : '';
  const heading = useRef<HTMLHeadingElement>(null);
  const index = useRef<HTMLDetailsElement>(null);
  const [moduleRetry, retryModule] = useState(0);
  const [detail, setDetail] = useState<ModuleDetail>();
  const [error, setError] = useState('');
  const [moduleError, setModuleError] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    void api<DesignSummary | { status: 'legacy' }>(path, undefined, undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setSummary(data); })
      .catch(() => { if (!controller.signal.aborted) setError('无法读取此版本的项目设计包。'); });
    return () => controller.abort();
  }, [path, refresh, retry]);
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setModuleError(false);
    void api<ModuleDetail>(`${path}/modules/${encodeURIComponent(id)}`, undefined, undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setDetail(data); })
      .catch(() => { if (!controller.signal.aborted) setModuleError(true); });
    return () => controller.abort();
  }, [path, id, refresh, moduleRetry]);
  const module = detail?.module.id === id ? detail : undefined;

  function revealModule() {
    const title = heading.current;
    const pane = title?.closest('.spec-content');
    if (!title || !pane) return;
    const bounds = pane.getBoundingClientRect();
    const rect = title.getBoundingClientRect();
    if (rect.top < bounds.top || rect.bottom + 100 > bounds.bottom) {
      pane.scrollTop += rect.top - bounds.top - 12;
    }
  }
  useEffect(revealModule, [module?.module.id]);
  function select(key: string) {
    if (key === id) return revealModule();
    setDetail(undefined);
    setModuleError(false);
    selectModule(key);
  }
  if (error) return <p className="draft-context" role="alert">{error} <button type="button" onClick={() => setRetry(retry + 1)}>重试</button></p>;
  if (!summary) return <p className="draft-context" role="status">正在读取项目设计包…</p>;
  if (summary.status === 'legacy') return <p className="draft-context">此版本保留签收 JSON，可在工具栏下载。</p>;
  const names = new Map(summary.modules.map(item => [item.id, item.name]));
  function fieldValue(value: unknown) {
    if (typeof value === 'string') return names.get(value) ?? value;
    if (Array.isArray(value)) return value.length ? value.map(item => names.get(item) ?? item).join('、') : '空';
    return value == null ? '空' : String(value);
  }
  const navigateModule = (key: string) => <button type="button" key={key} className="quiet-control"
    onClick={() => select(key)}>{names.get(key) ?? key}</button>;
  function moduleTree(parent: string | null): ReactNode {
    const entries = summary?.status !== 'legacy' && summary?.modules.filter(item => item.parent_id === parent);
    return entries && entries.length > 0 ? <ul>{entries.map(item => <li key={item.id}>
      <button type="button" aria-pressed={id === item.id} onClick={() => select(item.id)}>{item.name}</button>
      {moduleTree(item.id)}
    </li>)}</ul> : null;
  }
  return <div className="design-package">
    <div className="draft-context">
      <p>设计包 v{summary.source.draft_version} · {summary.status === 'signed' ? '已签收' : '候选'}
        {summary.review && ` · ${reviewLabels[summary.review.status] ?? summary.review.status}`}</p>
      <p>{summary.modules.length} 个模块 · {summary.requirement_counts.functional} 项功能需求 · {summary.requirement_counts.nonfunctional} 项非功能需求</p>
      {summary.status === 'signed' && <a href={`/api/v1${path}/archive`} download>导出设计包 ZIP</a>}
    </div>
    {!!summary.modules.length && <details ref={index} className="draft-context design-module-index" open>
      <summary>模块索引</summary>{moduleTree(null)}
    </details>}
    {id && !module && <p role={moduleError ? 'alert' : 'status'} className="draft-context">
      {moduleError ? <>暂时无法读取模块。 <button type="button" onClick={() => retryModule(value => value + 1)}>重试</button></>
        : '正在读取模块…'}
    </p>}
    {module && <section className="draft-context" key={module.module.id}>
      <div className="design-module-heading">
        <h3 ref={heading}>{module.module.name}</h3>
        <button type="button" className="quiet-control" onClick={() => {
          if (!index.current) return;
          index.current.open = true;
          const active = index.current.querySelector<HTMLButtonElement>('button[aria-pressed=true]');
          active?.focus({ preventScroll: true });
          active?.scrollIntoView({ block: 'nearest' });
        }}>返回索引</button>
      </div>
      {module.module.text !== module.module.name && <p>{module.module.text}</p>}
      {module.module.objective && <p>{module.module.objective}</p>}
      <Sources seqs={module.module.source_seqs} locate={locate} />
      {module.change && <details><summary>{module.change.status === 'added' ? '本版新增模块' : '查看模块变更'}</summary>
        <ul>{Object.entries(module.change.fields).map(([key, values]) => <li key={key}>
          {moduleFields[key] ?? key} · {fieldValue(values.before)} → {fieldValue(values.after)}
        </li>)}</ul>
        <Sources seqs={module.change.source_seqs} locate={locate} />
      </details>}
      <Lines title="非职责" items={module.module.non_responsibilities} />
      <Lines title="接口与数据边界" items={module.module.interfaces} />
      <Lines title="局部约束" items={module.module.local_constraints} />
      <Lines title="模块验收" items={module.module.acceptance_criteria} />
      <Lines title="系统边界" items={module.boundaries.map(item => item.text)} />
      <Lines title="外部依赖" items={module.external_dependencies.map(item => item.text)} />
      <Lines title="场景" items={module.scenarios.map(item => `${item.trigger} → ${item.outcome}`)} />
      {module.module.depends_on.length > 0 && <p>依赖 {module.module.depends_on.map(navigateModule)}</p>}
      {module.module.interacts_with.length > 0 && <p>业务交互 {module.module.interacts_with.map(navigateModule)}</p>}
      {!!module.requirements.length && <details className="design-requirements">
        <summary>关联需求与验收（{module.requirements.length}）</summary>
        {module.requirements.map(item => <section key={item.id}>
          <p>{item.text}</p>
          {!!item.acceptance_criteria?.length && <details>
            <summary>验收条件（{item.acceptance_criteria.length}）</summary>
            <ul>{item.acceptance_criteria.map((check, i) => <li key={i}>{check}</li>)}</ul>
          </details>}
          <button type="button" className="quiet-control" onClick={() => showRequirement(item.id)}>查看需求 {item.id}</button>
        </section>)}
      </details>}
      {module.flows.map(flow => <section key={flow.id}><h4>{flow.text}</h4>
        <ol>{flow.steps.map(step => <li key={step.id}>{names.get(step.module_id)} · {step.text} → {step.outcome}</li>)}</ol>
      </section>)}
      <Decisions items={module.decisions} locate={locate} approve={approve} />
      <Lines title="风险" items={module.risks.map(item => item.text)} />
      <Lines title="待确认" items={module.open_questions.map(item => item.question)} />
      {module.module_topic && <details><summary>自动专题建议</summary>
        <p>{module.module_topic.text}</p>
        <Sources seqs={module.module_topic.source_seqs} locate={locate} />
      </details>}
      {module.module_review && <p>
        模块独立评审 · {reviewLabels[module.module_review.verdict === 'REVISE' ? 'REVISE_REQUIRED' : module.module_review.verdict]}
        <Sources seqs={module.module_review.source_seqs} locate={locate} />
      </p>}
      {!!module.review_findings.length && <section><h4>模块评审</h4><ul>{module.review_findings.map(item =>
        <li key={item.finding_id}>{item.summary} · {item.close_condition} <Sources seqs={item.source_seqs} locate={locate} /></li>)}</ul></section>}
      <ModuleActions name={module.module.name} busy={busy}
        onDiscuss={onDiscuss && (() => onDiscuss(id))} onEdit={onEdit && (text => onEdit(id, text))} />
    </section>}
    {(summary.design.scope_in.length + summary.design.scope_out.length + summary.design.boundaries.length + summary.design.external_dependencies.length > 0) &&
      <details className="draft-context"><summary>范围与架构边界</summary>
        <Lines title="首版范围" items={summary.design.scope_in.map(item => item.text)} />
        <Lines title="范围外" items={summary.design.scope_out.map(item => item.text)} />
        <Lines title="系统边界" items={summary.design.boundaries.map(item => item.text)} />
        <Lines title="外部依赖" items={summary.design.external_dependencies.map(item => item.text)} />
      </details>}
    {!!summary.flow_index.length && <details className="draft-context"><summary>业务流程</summary>
      <ul>{summary.flow_index.map(flow => <li key={flow.id}>{flow.text} {flow.module_ids.map(navigateModule)}</li>)}</ul>
    </details>}
    {!!summary.decisions.length && <details className="draft-context"><summary>设计决策</summary>
      <Decisions items={summary.decisions} locate={locate} approve={approve} />
    </details>}
    {(summary.design.risks.length + summary.design.constraints.length + summary.design.assumptions.length + summary.design.open_questions.length > 0) &&
      <details className="draft-context"><summary>风险、约束与待确认事项</summary>
        <Lines title="已记录风险" items={summary.design.risks.map(item => item.text)} />
        <Lines title="硬性约束" items={summary.design.constraints.map(item => item.text)} />
        <Lines title="暂定假设" items={summary.design.assumptions.map(item => item.text)} />
        <Lines title="待确认" items={summary.design.open_questions.map(item => item.question)} />
      </details>}
  </div>;
}
