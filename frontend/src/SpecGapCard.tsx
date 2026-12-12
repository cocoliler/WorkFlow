import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, discussionPath, type Finding, type Session } from './discussions';
import type { ImpactProposal } from './ChangeImpactCard';
import { answerSelection, engineeringBlockers, needsAutomaticCheck, gapReviewItem, groupReviewItems, reviewOption, reviewQuestion, reviewSummary } from './designReview';
import { ReviewFindings, verdictLabels } from './ReviewFindings';
import './specGaps.css';

const depths = { outline: '概念草稿', structured: '结构化设计', detailed: '详细规格', handoff_ready: '交付就绪' } as const;
type Depth = keyof typeof depths;
type Kind = 'working_draft' | 'candidate';
const readiness = { discussion: '讨论中', review: '待评审或整改', decomposition_preview: '可预览任务分解', signoff_ready: '可签收' };
const progress = { target_reached: '已达到目标深度', waiting_user: '等待业务确认', blocked: '存在阻断问题',
  budget_exhausted: '专业检查预算已用完', ready: '有待完善项', paused: '已暂停完善' };
const dimensions: Record<string, string> = { goals: '产品目标', requirements: '核心需求', scenarios: '用户场景',
  flows: '业务流程', relations: '对象关系', constraints: '约束与边界', acceptance: '验收条件', traceability: '来源追溯',
  risks: '风险与未决问题', handoff: '交付条件' };
type Suggestion = { suggestion_id: string; related_gap_ids: string[]; target_object_refs: string[]; objective: string;
  required_roles: string[]; expected_improvement: string;
  priority: 'REQUIRED' | 'RECOMMENDED' | 'OPTIONAL' | 'OUT_OF_SCOPE' | 'NEEDS_USER' };
type Gap = { gap_id: string; rule_id: string; description: string; evidence_refs: number[]; severity: string; status: string;
  target_object_refs?: string[] };
type Report = { report_id: string; draft_id: string; base_revision: number; depth: Depth; stale: boolean;
  signed: boolean; paused: boolean; readiness: keyof typeof readiness; progress: keyof typeof progress; semantic_status: string;
  model_calls: number; prompt_tokens: number | null; completion_tokens: number | null; model_latency_ms: number | null;
  suggestions: Suggestion[]; gaps: Gap[]; questions: {
    question_id: string; question: string; reason?: string; suggested_options?: string[];
  }[];
  quality: Record<string, { passed: number; failed: number; pending: number; not_applicable: number; basis: string[] }>;
  evaluated: number; reused: number };
type History = { items: Report[]; answers: Record<string, { text: string }>; recommended_answers?: Record<string, string>;
  linked_changes: { gap_ids: string[]; change_id: string; status: string; report_id: string; base_draft_id: string }[] };

export function SpecGapCard({ session, kind, draftId, busy, roleLabels, onSelected, onStatus, locate, externalRefresh,
  onChecking, onChecked, version, confirmation, confirmationCount = 0, reviewText, onConfirm, onRevise }: {
  session: Session; kind: Kind; draftId: string; busy: boolean; roleLabels: Record<string, string>;
  onChecking: (pending: boolean) => void; onChecked: () => void;
  externalRefresh?: number; version?: number; confirmation?: ReactNode; confirmationCount?: number;
  reviewText?: ReadonlyMap<string, string>; onConfirm?: () => void; onRevise?: () => void;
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
  const automatic = useRef('');
  const [showHistory, setShowHistory] = useState(false);
  const [loaded, setLoaded] = useState('');
  const writing = useRef(false);
  const latestReviewId = kind === 'candidate' ? session.reviews.filter(item => item.draft_id === draftId).at(-1)?.review_id : undefined;
  const signature = `${draftId}:${latestReviewId ?? ''}:${session.state_version}:${externalRefresh}`;
  const report = history?.items[0];
  const current = report && !report.stale && report.draft_id === draftId ? report : undefined;
  const engineeringCount = current?.gaps.filter(gap => gap.rule_id.startsWith('engineering.')
    && gap.severity === 'blocking' && ['open', 'reopened', 'deferred'].includes(gap.status)).length ?? 0;
  const status = current ? (current.signed ? '已签收' : readiness[current.readiness]) : '';
  const disabled = busy || pending;
  const readOnly = ['canceled', 'completed'].includes(session.status) || !!current?.signed;
  const fixing = session.status === 'discussing' && session.round_kind === 'revision';

  useEffect(() => {
    let ignore = false;
    api<History>(`${path}?kind=${kind}&latest_only=${!showHistory}`).then(result => {
      if (ignore) return;
      setHistory(result);
      setLoaded(signature);
      if (result.items[0] && !showHistory) setDepth(result.items[0].depth);
    }).catch(cause => { if (!ignore) setError(cause instanceof Error ? cause.message : '规格检查失败'); });
    return () => { ignore = true; };
  }, [path, kind, refresh, signature, showHistory]);

  useEffect(() => {
    if (!history || loaded !== signature || disabled || readOnly || fixing || session.status === 'reviewing'
      || automatic.current === signature) return;
    automatic.current = signature;
    const prior = history.items[0];
    if (needsAutomaticCheck(prior, draftId)) {
      void submit(path, { kind, depth: prior?.depth ?? depth, automatic: true });
    }
  });

  useEffect(() => {
    onStatus(status);
    return () => onStatus('');
  }, [onStatus, status]);

  useEffect(() => {
    onChecking(pending);
    return () => onChecking(false);
  }, [pending, onChecking]);

  function isLinked(gapId: string, data: History | undefined = history) {
    return !!data?.linked_changes.some(link => link.status !== 'withdrawn' && link.base_draft_id === draftId
      && link.gap_ids.includes(gapId));
  }

  function canSelect(item: Suggestion, data: History | undefined = history) {
    const gapId = item.related_gap_ids[0];
    const activeReport = data?.items[0];
    return canRemediate(item) && !activeReport?.paused && item.target_object_refs.length > 0 && item.priority !== 'OUT_OF_SCOPE'
      && activeReport?.gaps.find(gap => gap.gap_id === gapId)?.status !== 'deferred'
      && !isLinked(gapId, data);
  }

  function canRemediate(item: Suggestion) {
    return !readOnly || session.status === 'completed' && item.related_gap_ids.every(id =>
      current?.gaps.some(gap => gap.gap_id === id && gap.rule_id.startsWith('engineering.')));
  }

  async function submit(endpoint: string, body: object, select = false) {
    if (disabled || writing.current) return;
    writing.current = true;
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
        if (result.depth === 'handoff_ready') onChecked();
        setHistory(old => ({ items: [result, ...(old?.items ?? []).filter(row => row.report_id !== result.report_id)],
          answers: old?.items[0]?.draft_id === draftId ? old.answers : {},
          linked_changes: old?.linked_changes ?? [] }));
      }
      setRefresh(value => value + 1);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '规格检查失败');
      setRefresh(value => value + 1);
    } finally {
      writing.current = false;
      setPending(false);
    }
  }

  function action(value: 'select' | 'defer' | 'resume' | 'pause', ids: string[] = [], answers?: Record<string, string>) {
    if (!current) return;
    void submit(`${path}/${current.report_id}/actions`, { action: value, suggestion_ids: ids,
      ...(answers ? { answers } : {}), ...(value === 'select' && guidance.trim() ? { guidance: guidance.trim() } : {}) },
    value === 'select');
  }

  function currentAnswer(item: Suggestion) {
    return (answer[item.suggestion_id] ?? history?.answers[item.related_gap_ids[0]]?.text ?? '').trim();
  }

  const selected = selection.filter(id => current?.suggestions.some(item => item.suggestion_id === id && canSelect(item)));
  const needsAnswer = current?.suggestions.filter(item => selected.includes(item.suggestion_id) && item.priority === 'NEEDS_USER') ?? [];
  const missingAnswer = needsAnswer.some(item => !currentAnswer(item));
  const review = kind === 'candidate' ? session.reviews.filter(item => item.draft_id === draftId).at(-1) : undefined;
  const blocked = review?.findings.some(item => item.severity === 'blocking') || current?.gaps.some(gap =>
    gap.severity === 'blocking' && !gap.rule_id.startsWith('engineering.') && ['open', 'reopened'].includes(gap.status));
  const groups = groupReviewItems<{ category: string; key: string; label: string; suggestion?: Suggestion; gap?: Gap; finding?: Finding }>([
    ...(current?.suggestions ?? []).flatMap(item => {
      const gap = current?.gaps.find(entry => entry.gap_id === item.related_gap_ids[0]);
      if (gap?.rule_id === 'risk.unresolved' && review?.findings.some(finding =>
        gap.target_object_refs?.includes(`@review:${finding.finding_id}`))) return [];
      if (!gap || gap.status === 'deferred' || gap.severity !== 'blocking' && isLinked(gap.gap_id)) return [];
      return [{ ...gapReviewItem(gap.rule_id, item.priority, gap.description, gap.gap_id,
        gap.target_object_refs ?? item.target_object_refs), suggestion: item, gap }];
    }),
    ...(review?.findings ?? []).map(finding => ({
      category: finding.severity === 'blocking' ? (review?.verdict === 'needs_input' ? 'confirm' : 'repair') : 'advice',
      key: finding.target_item && finding.close_condition?.trim()
        ? JSON.stringify([finding.target_item, finding.close_condition.trim(), finding.summary?.trim()])
        : finding.finding_id ?? JSON.stringify(finding),
      label: reviewSummary(finding.summary ?? finding.message ?? '', '查看审查事项'),
      finding,
    })),
  ]);
  const confirming = groups.filter(group => group.category === 'confirm'
    && group.items.some(item => item.suggestion));
  const reviewBlockers = groups.filter(group => group.category === 'confirm'
    && group.items.every(item => item.finding));
  const repairs = groups.filter(group => group.category === 'repair');
  const advice = groups.filter(group => group.category === 'advice');

  function selectionControl(item: Suggestion, label: string) {
    const id = item.suggestion_id;
    return <input type="checkbox" aria-label={label} checked={selected.includes(id)}
      disabled={disabled || (!selected.includes(id) && (selected.length >= 12 || item.priority === 'NEEDS_USER' && !currentAnswer(item)))}
      onChange={event => setSelection(previous => event.target.checked ? [...previous, id] : previous.filter(key => key !== id))} />;
  }

  function renderGroup(group: (typeof groups)[number]) {
    const item = group.items[0].suggestion;
    const gap = group.items[0].gap;
    const id = item?.suggestion_id;
    const selectable = !!item && group.items.length === 1 && canSelect(item);
    const recommended = gap && history?.recommended_answers?.[gap.gap_id];
    const question = current?.questions.find(entry => entry.question_id === `gap-${gap?.gap_id}`);
    const presentation = group.category === 'confirm' && question ? reviewQuestion(question.question) : undefined;
    const context = presentation?.context || (question?.reason ? reviewSummary(question.reason) : '');
    const choices = [...new Set([...(recommended ? [recommended] : []), ...(question?.suggested_options ?? [])])];
    const label = presentation?.title || presentation?.prompt || group.label;
    const isBlocking = group.items.some(item => item.gap?.severity === 'blocking' || item.finding?.severity === 'blocking');
    const hasLinkedRepair = group.items.some(item => item.gap && isLinked(item.gap.gap_id));
    return <li key={group.key}>
      <div className="gap-title">
        {selectable && selectionControl(item, label)}
        <span>{label}</span>
        {isBlocking && <small className="gap-blocking">阻断</small>}
        {hasLinkedRepair && <small className="room-meta">已关联修复</small>}
        {group.items.length > 1 && <small className="room-meta">{group.items.length} 处</small>}
      </div>
      {presentation?.title && presentation.prompt && <p className="review-question">{presentation.prompt}</p>}
      {context && <p className="review-context">{context}</p>}
      {selectable && group.category === 'confirm' && item && <div className="gap-answer">
        {choices.map((choice, index) => <label key={choice}><input type="radio" name={id} disabled={disabled || (selected.length >= 12 && !selected.includes(id!))}
          checked={currentAnswer(item) === choice && selected.includes(id!)}
          onChange={() => chooseAnswer(item, choice)} /> {reviewOption(choice) || `选项 ${index + 1}（见原文）`}
          {choice === recommended && <small>推荐</small>}</label>)}
        <details><summary>自定义回答</summary>
          <input aria-label={question?.question ?? group.label} disabled={disabled}
            value={answer[id!] ?? history?.answers[gap!.gap_id]?.text ?? ''} maxLength={650}
            onChange={event => chooseAnswer(item, event.target.value)} />
        </details>
      </div>}
      {presentation?.impact && <p className="review-context">{presentation.impact}</p>}
      <details className="review-original"><summary>审查依据与关联需求</summary>
        {question && <p>{question.question}</p>}
        {question?.reason && question.reason !== gap?.description && <p>{question.reason}</p>}
        {choices.some(choice => reviewOption(choice) !== choice) && <ol>{choices.map(choice => <li key={choice}>{choice}</li>)}</ol>}
        {group.items.map(({ gap, suggestion, finding }, index) => {
          const references = [finding?.target_item, finding?.path, finding?.code, finding?.issue_id,
            ...(gap?.target_object_refs ?? []), gap?.rule_id, suggestion?.priority].filter(Boolean);
          return <div key={gap?.gap_id ?? finding?.finding_id ?? index} className="gap-meta">
          {group.items.length > 1 && suggestion && canSelect(suggestion)
            && selectionControl(suggestion, gap?.description ?? suggestion.objective)}
          <span>{gap?.description ?? finding?.summary}</span>
          {finding?.message && finding.message !== finding.summary && <span>{finding.message}</span>}
          {!!references.length && <code>{references.join(' · ')}</code>}
          <span>{suggestion?.expected_improvement ?? finding?.close_condition}</span>
          <span>{gap?.gap_id ?? finding?.finding_id}</span>
          <span>{(suggestion?.required_roles ?? (finding?.responsible_role ? [finding.responsible_role] : []))
            .map(role => roleLabels[role] ?? role).join(' · ')}</span>
          {(gap?.evidence_refs ?? finding?.source_seqs ?? []).map(seq =>
            <button type="button" key={seq} onClick={() => locate(seq)}>消息 #{seq}</button>)}
          {gap && suggestion && gap.severity !== 'blocking' && !readOnly && <button type="button" disabled={disabled}
            onClick={() => action('defer', [suggestion.suggestion_id])}>暂缓</button>}
          </div>;
        })}
      </details>
    </li>;
  }

  function chooseAnswer(item: Suggestion, text: string) {
    setAnswer(old => ({ ...old, [item.suggestion_id]: text }));
    setSelection(previous => answerSelection(previous, item.suggestion_id, text));
  }

  const reviewStatus = readOnly && session.status === 'completed' ? '已签收' : session.status === 'canceled' ? '已取消'
    : session.status === 'paused' ? '已暂停' : fixing ? '修订中' : session.status === 'reviewing' ? '评审中'
    : confirmation ? '待确认' : blocked ? '存在未解决的阻断项' : onConfirm ? '待签收' : review ? '待处理评审问题'
    : current ? progress[current.progress] : '待检查';
  const confirmationTotal = confirming.length + (confirmation ? confirmationCount : reviewBlockers.length);
  const repairBlockers = repairs.filter(group =>
    group.items.some(item => item.gap?.severity === 'blocking' || item.finding?.severity === 'blocking')).length;
  return <section className="spec-gap-card" aria-label="规格审查">
    <header className="gap-header">
      <div className="gap-heading"><h2>规格审查</h2>
        {(current?.base_revision ?? version) != null && <span className="room-meta">v{current?.base_revision ?? version}</span>}
      </div>
      <span className="gap-status room-meta" data-attention={!!(blocked || confirmation) || undefined}
        role="status">{reviewStatus}{engineeringCount > 0 && ` · ${engineeringBlockers(engineeringCount)}`}</span>
      <div className="gap-counts room-meta">
        <span data-attention={confirmationTotal > 0 || undefined}>需要确认 {confirmationTotal}</span>
        <span>待处理 {repairs.length}</span><span>一般建议 {advice.length}</span>
      </div>
    </header>
    {error && <p role="alert">{error}</p>}
    {confirmationTotal > 0 && <section className="gap-confirmation" aria-label="需要你的决定">
      <h3>需要你的决定</h3>
      {confirmation}
      {(confirming.length > 0 || !confirmation && reviewBlockers.length > 0) && <ul className="gap-items">
        {[...confirming, ...(!confirmation ? reviewBlockers : [])].map(renderGroup)}
      </ul>}
      {!!confirmation && reviewBlockers.length > 0 && <details className="review-original">
        <summary>审查依据与关联需求</summary>
        <ReviewFindings findings={reviewBlockers.flatMap(group => group.items.flatMap(item => item.finding ? [item.finding] : []))}
          locate={locate} detailed />
      </details>}
    </section>}
    {repairs.length > 0 && <details className="gap-disclosure"><summary>待处理 <small>{repairs.length} 项</small>
      {repairBlockers > 0 && <small className="gap-blocking">{repairBlockers} 项阻断</small>}</summary>
      <ul className="gap-items">{repairs.map(renderGroup)}</ul></details>}
    {advice.length > 0 && <details className="gap-disclosure"><summary>一般建议 <small>{advice.length} 项 · 非阻断</small></summary>
      <ul className="gap-items">{advice.map(renderGroup)}</ul></details>}
    <details className="gap-disclosure" onToggle={event => setShowHistory(event.currentTarget.open)}><summary>审查记录与技术详情</summary>
      {kind === 'candidate' && session.reviews.slice().reverse().map(item => <details key={item.review_id}>
        <summary>v{session.drafts.find(draft => draft.draft_id === item.draft_id)?.version ?? '—'} · {verdictLabels[item.verdict]}</summary>
        <p className="room-meta">{item.review_id}</p>
        {reviewText?.get(item.review_id) && <p className="review-raw">{reviewText.get(item.review_id)}</p>}
        <ReviewFindings findings={item.findings} locate={locate} detailed />
        {!!item.verified_findings?.length && <details><summary>已复核关闭</summary>
          <ReviewFindings findings={item.verified_findings} locate={locate} detailed />
        </details>}
      </details>)}
      {history?.items.map(item => <details key={item.report_id}>
        <summary>v{item.base_revision} · {depths[item.depth]} · {progress[item.progress]}</summary>
        <p>检查 {item.evaluated} 项 · 复用 {item.reused} 项 · {item.report_id}</p>
        <ul>{Object.entries(item.quality).map(([name, q]) => <li key={name}>
          {dimensions[name] ?? name} · 通过 {q.passed} · 未通过 {q.failed} · 待评估 {q.pending} · {q.basis.join(' · ')}
        </li>)}</ul>
        {item.gaps.map(gap => <p key={gap.gap_id}>{gap.description} · {gap.status} · {gap.gap_id}</p>)}
        {item.semantic_status !== 'disabled' && <p>专业检查 {item.semantic_status} · 调用 {item.model_calls} 次
          {item.prompt_tokens !== null && ` · 输入 ${item.prompt_tokens} Token`}
          {item.completion_tokens !== null && ` · 输出 ${item.completion_tokens} Token`}
          {item.model_latency_ms !== null && ` · ${item.model_latency_ms} ms`}</p>}
      </details>)}
      {current?.suggestions.filter(item => current.gaps.some(gap => gap.gap_id === item.related_gap_ids[0]
        && gap.status === 'deferred')).map(item => <p key={item.suggestion_id}>{item.objective}
        {!readOnly && <button type="button" disabled={disabled} onClick={() => action('resume', [item.suggestion_id])}>恢复</button>}</p>)}
    </details>
    <footer className="gap-footer">
      <details className="review-original"><summary>审查设置</summary>
        <label>检查深度 <select value={depth} disabled={disabled} onChange={event => setDepth(event.target.value as Depth)}>
          {Object.entries(depths).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        {session.agent_mode === 'real' && <button type="button" disabled={disabled}
          onClick={() => void submit(path, { kind, depth, semantic: true })}>运行专业检查</button>}
        {current && !readOnly && <button type="button" disabled={disabled} onClick={() => action(current.paused ? 'resume' : 'pause')}>
          {current.paused ? '继续完善' : '暂停完善'}</button>}
        {!!selected.length && <label>完善范围指导（可选）<input value={guidance} maxLength={650}
          onChange={event => setGuidance(event.target.value)} /></label>}
      </details>
      <div className="gap-actions">
        <button type="button" disabled={disabled} onClick={() => void submit(path, { kind, depth })}>
          {pending ? '处理中…' : current ? '重新审查' : '检查规格'}</button>
        {onRevise && <button type="button" disabled={disabled} onClick={onRevise}>退回修订</button>}
        {!!selected.length && <button type="button" className="primary" disabled={disabled || missingAnswer}
          onClick={() => action('select', selected, Object.fromEntries(needsAnswer.map(item =>
            [item.suggestion_id, currentAnswer(item)])))}>应用所选 {selected.length} 项</button>}
        {onConfirm && <button type="button" className="primary" disabled={disabled} onClick={onConfirm}>确认并签收</button>}
      </div>
    </footer>
  </section>;
}
