import { useEffect, useRef, useState } from 'react';
import { api, discussionPath, type Session } from './discussions';
import type { ImpactProposal } from './ChangeImpactCard';
import './specGaps.css';

const depths = { outline: '概念草稿', structured: '结构化设计', detailed: '详细规格', handoff_ready: '交付就绪' } as const;
type Depth = keyof typeof depths;
type Kind = 'working_draft' | 'candidate';
const readiness = { discussion: '讨论中', review: '待评审或整改', decomposition_preview: '可预览任务分解', signoff_ready: '可签收' };
const progress = { target_reached: '已达到目标深度', waiting_user: '等待业务确认', blocked: '存在阻断问题',
  budget_exhausted: '专业检查预算已用完', ready: '有待完善项', paused: '已暂停完善' };
const priority = { REQUIRED: '必要', RECOMMENDED: '建议', OPTIONAL: '可选', OUT_OF_SCOPE: '超出范围', NEEDS_USER: '待确认' };
const dimensions: Record<string, string> = { goals: '产品目标', requirements: '核心需求', scenarios: '用户场景',
  flows: '业务流程', relations: '对象关系', constraints: '约束与边界', acceptance: '验收条件', traceability: '来源追溯',
  risks: '风险与未决问题', handoff: '交付条件' };
type Suggestion = { suggestion_id: string; related_gap_ids: string[]; target_object_refs: string[]; objective: string;
  required_roles: string[]; expected_improvement: string; priority: keyof typeof priority };
type Gap = { gap_id: string; rule_id: string; description: string; evidence_refs: number[]; severity: string; status: string };
type Report = { report_id: string; draft_id: string; base_revision: number; depth: Depth; stale: boolean;
  signed: boolean; paused: boolean; readiness: keyof typeof readiness; progress: keyof typeof progress; semantic_status: string;
  model_calls: number; prompt_tokens: number | null; completion_tokens: number | null; model_latency_ms: number | null;
  suggestions: Suggestion[]; gaps: Gap[]; questions: { question_id: string; question: string }[];
  quality: Record<string, { passed: number; failed: number; pending: number; not_applicable: number; basis: string[] }>;
  evaluated: number; reused: number };
type History = { items: Report[]; answers: Record<string, { text: string }>;
  linked_changes: { gap_ids: string[]; change_id: string; status: string; report_id: string; base_draft_id: string }[] };

export function SpecGapCard({ session, kind, draftId, busy, roleLabels, onSelected, onStatus, locate, externalRefresh }: {
  session: Session; kind: Kind; draftId: string; busy: boolean; roleLabels: Record<string, string>;
  externalRefresh?: number;
  onSelected: (proposal: ImpactProposal) => Promise<void>; onStatus: (value: string) => void; locate: (seq: number) => void;
}) {
  const path = discussionPath(session.id) + '/spec-gaps';
  const [history, setHistory] = useState<History>();
  const [depth, setDepth] = useState<Depth>(kind === 'candidate' ? 'structured' : 'outline');
  const [selection, setSelection] = useState<string[]>([]);
  const [answer, setAnswer] = useState<Record<string, string>>({});
  const [guidance, setGuidance] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const automatic = useRef(new Set<string>());
  const latestReviewId = kind === 'candidate' ? session.reviews.filter(item => item.draft_id === draftId).at(-1)?.review_id : undefined;
  const signature = `${draftId}:${latestReviewId ?? ''}:${session.status === 'completed'}`;
  const report = history?.items[0];
  const current = report && !report.stale && report.draft_id === draftId ? report : undefined;
  const status = current ? (current.signed ? '已签收' : readiness[current.readiness]) : '';
  const disabled = busy || pending;
  const readOnly = ['canceled', 'completed'].includes(session.status) || !!current?.signed;

  useEffect(() => {
    let ignore = false;
    api<History>(`${path}?kind=${kind}`).then(result => {
      if (ignore) return;
      setHistory(result);
      if (result.items[0]) setDepth(result.items[0].depth);
    }).catch(cause => { if (!ignore) setError(cause instanceof Error ? cause.message : '规格检查失败'); });
    return () => { ignore = true; };
  }, [path, kind, refresh, externalRefresh, session.state_version]);

  useEffect(() => {
    if (!history || disabled || readOnly || automatic.current.has(signature)) return;
    automatic.current.add(signature);
    const prior = history.items[0];
    if (!prior || prior.stale || prior.draft_id !== draftId || latestReviewId) {
      void submit(path, { kind, depth: prior?.depth ?? depth });
    }
  });

  useEffect(() => {
    onStatus(status);
    return () => onStatus('');
  }, [onStatus, status]);

  function isLinked(gapId: string, data: History | undefined = history) {
    return !!data?.linked_changes.some(link => link.status !== 'withdrawn' && link.base_draft_id === draftId
      && link.gap_ids.includes(gapId));
  }

  function canSelect(item: Suggestion, data: History | undefined = history) {
    const gapId = item.related_gap_ids[0];
    const activeReport = data?.items[0];
    return canRemediate(item) && !activeReport?.paused && item.target_object_refs.length > 0 && item.priority !== 'OUT_OF_SCOPE'
      && activeReport?.gaps.find(gap => gap.gap_id === gapId)?.status !== 'deferred'
      && (item.priority !== 'NEEDS_USER' || !!data?.answers[gapId])
      && !isLinked(gapId, data);
  }

  function canRemediate(item: Suggestion) {
    return !readOnly || session.status === 'completed' && item.related_gap_ids.every(id =>
      current?.gaps.some(gap => gap.gap_id === id && gap.rule_id.startsWith('engineering.')));
  }

  async function submit(endpoint: string, body: object, select = false) {
    if (disabled) return;
    setPending(true);
    setError('');
    try {
      if (select) {
        const proposal = await api<ImpactProposal>(endpoint, { ...body, expected_state_version: session.state_version }, crypto.randomUUID());
        setSelection([]);
        await onSelected(proposal);
      } else {
        const result = await api<Report>(endpoint, { ...body, expected_state_version: session.state_version }, crypto.randomUUID());
        setSelection([]);
        setHistory(old => ({ items: [result, ...(old?.items ?? [])], answers: old?.answers ?? {},
          linked_changes: old?.linked_changes ?? [] }));
      }
      setRefresh(value => value + 1);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '规格检查失败');
      setRefresh(value => value + 1);
    } finally {
      setPending(false);
    }
  }

  function action(value: 'select' | 'defer' | 'resume' | 'answer' | 'pause', ids: string[] = [], text?: string) {
    if (!current) return;
    void submit(`${path}/${current.report_id}/actions`, { action: value, suggestion_ids: ids,
      ...(text ? { answer: text } : {}), ...(value === 'select' && guidance.trim() ? { guidance: guidance.trim() } : {}) },
    value === 'select');
  }

  const selected = selection.filter(id => current?.suggestions.some(item => item.suggestion_id === id && canSelect(item)));
  function chooseAll(essentialOnly: boolean) {
    if (!current) return;
    setSelection(current.suggestions.filter(item => canSelect(item) && (!essentialOnly || item.priority === 'REQUIRED'))
      .slice(0, 12).map(item => item.suggestion_id));
  }

  function renderSuggestion(item: Suggestion) {
    const gapId = item.related_gap_ids[0];
    const gap = current?.gaps.find(entry => entry.gap_id === gapId);
    const deferred = gap?.status === 'deferred';
    const id = item.suggestion_id;
    const question = current?.questions.find(entry => entry.question_id === `gap-${gapId}`);
    const recorded = history?.answers[gapId]?.text;
    const text = answer[id] ?? recorded ?? '';
    return <li key={id}>
      <div className="gap-title">
        {canSelect(item) && <input type="checkbox" aria-label={item.objective} checked={selected.includes(id)}
          disabled={disabled || (!selected.includes(id) && selected.length >= 12)}
          onChange={event => setSelection(previous => event.target.checked ? [...previous, id] : previous.filter(key => key !== id))} />}
        <strong title={item.objective}>{item.objective}</strong><span className="room-badge"
          data-tone={!deferred && !isLinked(gapId) && ['REQUIRED', 'NEEDS_USER'].includes(item.priority) ? 'attention' : undefined}>
          {isLinked(gapId) ? '已创建变更' : deferred ? '已暂缓' : priority[item.priority]}</span>
      </div>
      <p>{item.expected_improvement}</p>
      <div className="gap-meta room-meta">
        <span>{item.required_roles.map(role => roleLabels[role] ?? role).join(' · ')}</span>
        {gap?.evidence_refs.map(seq => <button type="button" key={seq} onClick={() => locate(seq)}>消息 #{seq}</button>)}
        {gap?.severity !== 'blocking' && !readOnly && <button type="button" disabled={disabled}
          onClick={() => action(deferred ? 'resume' : 'defer', [id])}>{deferred ? '恢复' : '暂缓'}</button>}
      </div>
      {(question || recorded) && canRemediate(item) && !isLinked(gapId) && <div className="gap-answer">
        <label>{question?.question ?? '更新此前的回答'}
          <input value={text} maxLength={650} onChange={event => setAnswer(old => ({ ...old, [id]: event.target.value }))} />
        </label>
        <button type="button" disabled={disabled || !text.trim() || text.trim() === recorded}
          onClick={() => action('answer', [id], text.trim())}>保存回答</button>
      </div>}
    </li>;
  }

  return <section className="spec-gap-card room-surface" aria-label="设计完善建议">
    <header className="room-surface-header"><div><h2 className="room-heading">设计完善建议</h2><p className="room-meta">{kind === 'candidate' ? '候选规格' : '工作草稿'}
      {current ? ` v${current.base_revision} · ${progress[current.progress]}` : ''}</p></div>
      <label>目标深度<select value={depth} disabled={disabled} onChange={event => setDepth(event.target.value as Depth)}>
        {Object.entries(depths).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <button type="button" disabled={disabled} onClick={() => void submit(path, { kind, depth })}>
        {pending ? '处理中…' : current ? '重新检查' : '检查规格'}</button>
    </header>
    {error && <p role="alert">{error}</p>}
    {!current && report && <p>规格已更新，请检查当前版本。</p>}
    {current && <>
      {current.suggestions.length > 0 && <ul>{current.suggestions.slice(0, 4).map(renderSuggestion)}</ul>}
      {current.suggestions.length > 4 && <details><summary>其余 {current.suggestions.length - 4} 项建议</summary>
        <ul>{current.suggestions.slice(4).map(renderSuggestion)}</ul></details>}
      {!current.paused && current.suggestions.some(item => canSelect(item)) && <>
        <label>完善范围指导（可选）<input value={guidance} maxLength={650} onChange={event => setGuidance(event.target.value)}
          placeholder="例如：只完善异常处理" /></label>
        <div className="gap-actions"><button type="button" disabled={disabled}
          onClick={() => chooseAll(false)}>全选可完善项</button>
          {current.suggestions.some(item => item.priority === 'REQUIRED' && canSelect(item)) &&
            <button type="button" disabled={disabled} onClick={() => chooseAll(true)}>选择必要项</button>}
          <button type="button" className="primary" disabled={disabled || !selected.length}
            onClick={() => action('select', selected)}>完善所选{selected.length ? ` ${selected.length} 项` : ''}</button></div>
      </>}
      <details><summary>检查依据与历史</summary>
        <p>{status} · 本次检查 {current.evaluated} 项 · 复用 {current.reused} 项</p>
        <ul>{Object.entries(current.quality).filter(([, q]) => q.basis.length).map(([name, q]) =>
          <li key={name}><strong>{dimensions[name] ?? name}</strong> · 通过 {q.passed} · 未通过 {q.failed} · 待评估 {q.pending} · 不适用 {q.not_applicable}
            <p>{q.basis.join(' · ')}</p></li>)}</ul>
        {history?.items.slice(1, 9).map(item => <details key={item.report_id}>
          <summary>v{item.base_revision} · {depths[item.depth]} · {progress[item.progress]}</summary>
          <ul>{item.gaps.map(gap => <li key={gap.gap_id}>{gap.description} · {gap.status}</li>)}</ul>
        </details>)}
        {current.semantic_status !== 'disabled' && <p>专业检查 {current.semantic_status} · 模型调用 {current.model_calls}
          {current.prompt_tokens !== null && ` · 输入 Token ${current.prompt_tokens}`}
          {current.completion_tokens !== null && ` · 输出 Token ${current.completion_tokens}`}
          {current.model_latency_ms !== null && ` · ${current.model_latency_ms} ms`}</p>}
        <div className="gap-actions">
          {session.agent_mode === 'real' && <button type="button" disabled={disabled}
            onClick={() => void submit(path, { kind, depth, semantic: true })}>运行专业检查</button>}
          {!readOnly && <button type="button" disabled={disabled} onClick={() => action(current.paused ? 'resume' : 'pause')}>
            {current.paused ? '继续完善' : '暂停完善'}</button>}
        </div>
      </details>
    </>}
  </section>;
}
