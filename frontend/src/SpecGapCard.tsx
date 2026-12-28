import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, discussionPath, type Finding, type Session } from './discussions';
import type { ImpactProposal } from './ChangeImpactCard';
import { answerSelection, reviewTitle, semanticSummary, automaticDepth, type ReviewGate, needsAutomaticCheck, gapReviewItem, groupReviewItems, reviewOption, reviewQuestion, reviewSummary } from './designReview';
import { ReviewFindings, verdictLabels } from './ReviewFindings';
import './specGaps.css';

const depths = { outline: '概念草稿', structured: '结构化设计', detailed: '详细规格', handoff_ready: '工程交接检查' } as const;
type Depth = keyof typeof depths;
type Kind = 'working_draft' | 'candidate';
const progress = { target_reached: '已达到目标深度', waiting_user: '等待业务确认', blocked: '存在阻断问题',
  budget_exhausted: '专业检查预算已用完', ready: '有待完善项', paused: '已暂停完善' };
const gapStates: Record<string, string> = {open: '待处理', stale: '待复核', reopened: '再次出现', deferred: '已暂缓', closed: '已解决'};
const dimensions: Record<string, string> = { goals: '产品目标', requirements: '核心需求', scenarios: '用户场景',
  flows: '业务流程', relations: '对象关系', constraints: '约束与边界', acceptance: '验收条件', traceability: '来源追溯',
  risks: '风险与未决问题', handoff: '交付条件' };
type Suggestion = { suggestion_id: string; related_gap_ids: string[]; target_object_refs: string[]; objective: string;
  required_roles: string[]; expected_improvement: string;
  priority: 'REQUIRED' | 'RECOMMENDED' | 'OPTIONAL' | 'OUT_OF_SCOPE' | 'NEEDS_USER' };
type Gap = { gap_id: string; rule_id: string; description: string; evidence_refs: number[]; severity: string; status: string;
  target_object_refs?: string[] };
type Report = { report_id: string; draft_id: string; base_revision: number; depth: Depth; stale: boolean;
  signed: boolean; paused: boolean; progress: keyof typeof progress; semantic_status: string;
  semantic_total?: number | null; semantic_error?: string | null;
  observations?: {scope: string; outcome: string; targets: string[]; rule: {detection_method: string}}[];
  semantic_reused?: number; model_calls: number; prompt_tokens: number | null; completion_tokens: number | null; model_latency_ms: number | null;
  suggestions: Suggestion[]; gaps: Gap[]; questions: {
    question_id: string; question: string; reason?: string; suggested_options?: string[];
  }[];
  quality: Record<string, { passed: number; failed: number; pending: number; not_applicable: number; basis: string[] }>;
  evaluated: number; reused: number };
type History = { items: Report[]; answers: Record<string, { text: string }>; recommended_answers?: Record<string, string>;
  linked_changes: { gap_ids: string[]; change_id: string; status: string; report_id: string; base_draft_id: string }[] };

export function SpecGapCard({ session, kind, draftId, busy, roleLabels, onSelected, onStatus, locate, externalRefresh,
  onChecking, onChecked, gate, dirtyReview, retryCheck, version, confirmation, confirmationCount = 0, reviewText, onConfirm, onRevise }: {
  session: Session; kind: Kind; draftId: string; busy: boolean; roleLabels: Record<string, string>;
  dirtyReview: { current: {session: string; draft: string} | null };
  gate?: ReviewGate; retryCheck: () => void;
  onChecking: (pending: boolean) => void; onChecked: () => void;
  externalRefresh?: number; version?: number; confirmation?: ReactNode; confirmationCount?: number;
  reviewText?: ReadonlyMap<string, string>; onConfirm?: () => void; onRevise?: () => void;
  onSelected: (proposal: ImpactProposal) => Promise<void>; onStatus: (value: string) => void; locate: (seq: number) => void;
}) {
  const path = discussionPath(session.id) + '/spec-gaps';
  const [history, setHistory] = useState<History>();
  const [depth, setDepth] = useState<Depth | 'auto'>('auto');
  const scope = depth === 'auto' ? automaticDepth(kind) : depth;
  const [selection, setSelection] = useState<string[]>([]);
  const [answer, setAnswer] = useState<Record<string, string>>({});
  const [guidance, setGuidance] = useState('');
  const [operation, setOperation] = useState('');
  const pending = !!operation;
  const [versionNotice] = useState(() => dirtyReview.current?.session === session.id && dirtyReview.current.draft !== draftId);
  const [expanded, setExpanded] = useState(false);
  useEffect(() => {
    dirtyReview.current = selection.length || Object.values(answer).some(Boolean) || guidance.trim()
      ? {session: session.id, draft: draftId} : null;
  }, [selection, answer, guidance, session.id, draftId, dirtyReview]);
  const [error, setError] = useState('');
  const [submitted, setSubmitted] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const automatic = useRef('');
  const [showHistory, setShowHistory] = useState(false);
  const [loaded, setLoaded] = useState('');
  const writing = useRef(false);
  const latestReviewId = kind === 'candidate' ? session.reviews.filter(item => item.draft_id === draftId).at(-1)?.review_id : undefined;
  const signature = `${draftId}:${latestReviewId ?? ''}:${session.state_version}:${externalRefresh}`;
  const report = history?.items[0];
  const current = report && !report.stale && report.draft_id === draftId ? report : undefined;
  const conflict = gate?.blockers[0];
  const handoffIds = new Set(gate?.blockers.map(item => item.gap_id));
  const delivery = String(session.active_draft?.content.delivery_requirements ?? '');
  const conflictText = conflict?.rule_id === 'engineering.compatibility' && /Windows/i.test(delivery) && /APK/i.test(delivery)
    ? 'Windows 桌面端无法直接使用 APK，请确认平台或交付形式。' : conflict?.description;
  const disabled = busy || pending || session.status === 'canceled' || session.status === 'paused' || session.status === 'reviewing' || (session.status === 'discussing' && session.round_kind === 'revision');
  const readOnly = ['canceled', 'completed'].includes(session.status) || !!current?.signed;
  const fixing = session.status === 'discussing' && session.round_kind === 'revision';

  useEffect(() => {
    let ignore = false;
    api<History>(`${path}?kind=${kind}&latest_only=${!showHistory}`).then(result => {
      if (ignore) return;
      setHistory(result);
      setLoaded(signature);

    }).catch(cause => { if (!ignore) setError(cause instanceof Error ? cause.message : '规格检查失败'); });
    return () => { ignore = true; };
  }, [path, kind, refresh, signature, showHistory]);

  useEffect(() => {
    if (!history || loaded !== signature || disabled || readOnly || fixing || session.status === 'reviewing'
      || automatic.current === signature) return;
    automatic.current = signature;
    const prior = history.items[0];
    if (needsAutomaticCheck(prior, draftId)) {
      const recheck = kind === 'candidate' && prior?.draft_id === draftId && prior.depth === 'handoff_ready';
      void submit(path, { kind, depth: recheck ? 'handoff_ready' : automaticDepth(kind), automatic: true, semantic: false });
    }
  });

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
    setSubmitted(false);
    setOperation(select ? '正在创建修订建议' : 'semantic' in body && body.semantic ? 'AI 风险复核中'
      : endpoint === path ? '正在检查规则' : '正在更新建议状态');
    setError('');
    try {
      if (select) {
        const proposal = await api<ImpactProposal>(endpoint, { ...body, expected_state_version: session.state_version }, crypto.randomUUID());
        setSelection([]); setAnswer({}); setGuidance('');
        setOperation('正在分析修订影响');
        await onSelected(proposal);
        setSubmitted(true);
      } else {
        const result = await api<Report>(endpoint, { ...body, expected_state_version: session.state_version }, crypto.randomUUID());
        if (endpoint === path) setDepth('auto');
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
      setOperation('');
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
    const engineering = !!gap && handoffIds.has(gap.gap_id);
    const label = engineering && gap.gap_id === conflict?.gap_id ? conflictText! : presentation?.title || presentation?.prompt || group.label;
    const isBlocking = group.items.some(item => item.gap?.severity === 'blocking' || item.finding?.severity === 'blocking');
    const hasLinkedRepair = group.items.some(item => item.gap && isLinked(item.gap.gap_id));
    const placeholder = gap?.rule_id === 'engineering.artifact' ? '填写交付形式，如源代码或 Web 应用'
      : gap?.rule_id === 'engineering.platform' ? '填写目标平台，如 Web'
      : gap?.rule_id === 'engineering.compatibility' ? '例如 目标平台：Web；交付形式：Web 应用' : '填写回答';
    const input = selectable && group.category === 'confirm' && <input aria-label={label} placeholder={placeholder}
      disabled={disabled || (selected.length >= 12 && !selected.includes(id!))}
      value={answer[id!] ?? history?.answers[gap!.gap_id]?.text ?? ''} maxLength={650}
      onChange={event => chooseAnswer(item, event.target.value)} />;
    return <li key={group.key}>
      <div className="gap-title">
        {selectable && selectionControl(item, label)}
        <span>{label}</span>
        {isBlocking && !engineering && <small className="gap-blocking">{group.items.some(entry => entry.finding) ? '影响签收' : '必须处理'}</small>}
        {hasLinkedRepair && <small className="room-meta">已关联修复</small>}
        {group.items.length > 1 && <small className="room-meta">{group.items.length} 处</small>}
      </div>
      {!engineering && presentation?.title && presentation.prompt && <p className="review-question">{presentation.prompt}</p>}
      {!engineering && context && <p className="review-context">{context}</p>}
      {selectable && group.category === 'confirm' && item && <div className="gap-answer">
        {choices.map((choice, index) => <label key={choice}><input type="radio" name={id} disabled={disabled || (selected.length >= 12 && !selected.includes(id!))}
          checked={currentAnswer(item) === choice && selected.includes(id!)}
          onChange={() => chooseAnswer(item, choice)} /> {reviewOption(choice) || `选项 ${index + 1}（见原文）`}
          {choice === recommended && <small>推荐</small>}</label>)}
        {choices.length ? <details><summary>自定义回答</summary>{input}</details> : input}
      </div>}
      {presentation?.impact && <p className="review-context">{presentation.impact}</p>}
      <details className="review-original"><summary>依据与来源</summary>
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
    setError('');
    setSubmitted(false);
    setAnswer(old => ({ ...old, [item.suggestion_id]: text }));
    setSelection(previous => answerSelection(previous, item.suggestion_id, text));
  }

  const reviewStatus = readOnly && session.status === 'completed' ? '已签收' : session.status === 'canceled' ? '已取消'
    : session.status === 'paused' ? '已暂停' : fixing ? '修订中' : session.status === 'reviewing' ? '评审中'
    : confirmation ? '待确认' : blocked ? '存在未解决的阻断项' : onConfirm ? '待签收' : review ? '待处理评审问题'
    : current ? progress[current.progress] : '待检查';
  const confirmationTotal = confirming.length + (confirmation ? confirmationCount : reviewBlockers.length);
  const primary = conflict ? groups.find(group => group.items.some(item => item.gap?.gap_id === conflict.gap_id))
    : confirmation ? undefined : reviewBlockers[0] ?? confirming[0] ?? repairs[0];
  const handoffGroups = gate?.recovery === 'revise'
    ? groups.filter(group => group.items.some(entry => entry.gap && handoffIds.has(entry.gap.gap_id))) : [];
  const visible = handoffGroups.length ? handoffGroups : primary ? [primary] : [];
  const others = [...confirming, ...(!confirmation ? reviewBlockers : []), ...repairs, ...advice].filter(group => !visible.includes(group));
  const missing = gate?.blockers.filter(blocker => !groups.some(group => group.items.some(
    entry => entry.gap && entry.gap.gap_id === blocker.gap_id))) ?? [];
  const revise = !!onRevise && (!!conflict || gate?.recovery === 'revise' || !onConfirm && !readOnly);
  const title = reviewTitle(gate, reviewStatus);
  useEffect(() => {
    onStatus(title);
    return () => onStatus('');
  }, [onStatus, title]);
  const detached = current && selection.some(id => !current.suggestions.some(item => item.suggestion_id === id));
  return <section className="spec-gap-card" aria-label="规格审查" aria-busy={pending}>
    <header className="gap-header">
      <h2>规格审查{version != null && ` · v${version}`}</h2>
      <span className="gap-status" data-attention={!!(conflict || blocked || confirmation) || undefined}
        role="status">{operation || title}</span>
    </header>
    <div className="gap-counts room-meta">
      {repairs.length > 0 && <span>必须修复 {repairs.length}</span>}
      {confirmationTotal + missing.length > visible.length && <span>需要确认 {confirmationTotal + missing.length}</span>}
      {current?.paused && <span>已暂停应用建议 {!readOnly && <button disabled={disabled} onClick={() => action('resume')}>恢复应用</button>}</span>}
    </div>
    {(versionNotice || detached) && <p role="status">版本或检查范围已变更，请重新核对未提交的回答和选择。</p>}
    {gate?.recovery === 'revise' && <p className="room-meta">请补齐交接要求或创建修订，重新评审并签收新版本。原签收稿保留。</p>}
    {confirmation}
    {!!missing.length && <ul className="gap-items">{missing.map(item => <li key={item.gap_id ?? item.description}>
      <small className="gap-blocking">影响交接 · </small>{item === conflict ? conflictText : item.description}
      {!!item.evidence_refs?.length && <button onClick={() => locate(item.evidence_refs![0])}>定位来源</button>}
    </li>)}</ul>}
    {!!visible.length && <ul className="gap-items gap-lead">{visible.map(renderGroup)}</ul>}
    {confirmation && !!reviewBlockers.length && <details className="review-original">
      <summary>审查依据与关联需求</summary>
      <ReviewFindings findings={reviewBlockers.flatMap(group => group.items.flatMap(item => item.finding ? [item.finding] : []))}
        locate={locate} detailed />
    </details>}
    {expanded && !!others.length && <ul className="gap-items">{others.map(renderGroup)}</ul>}
    {current && current.semantic_status !== 'disabled' && <p className="room-meta" role="status">{semanticSummary(current)}</p>}
    {error && <p className="gap-blocking" role="alert">{error}</p>}
    {submitted && <p className="room-meta" role="status">已创建修订建议，请在下方查看分析结果并确认修订。</p>}
    <footer className="gap-footer">
      <div className="gap-actions">
        {selected.length > 0 ? <button type="button" className="primary" disabled={disabled || missingAnswer || detached}
          onClick={() => action('select', selected, Object.fromEntries(needsAnswer.map(item =>
            [item.suggestion_id, currentAnswer(item)])))}>生成修订建议{selected.length > 1 && `（${selected.length}）`}</button>
          : gate?.recovery === 'check' ? <button className="primary" disabled={disabled}
            onClick={() => void submit(path, { kind, depth: 'handoff_ready', automatic: true, semantic: false })}>检查工程交接</button>
          : gate?.failed && session.status === 'completed' ? <button disabled={disabled} onClick={retryCheck}>重试读取交接状态</button>
          : gate?.failed && onConfirm ? <button className="primary" disabled={disabled} onClick={retryCheck}>重试工程预检</button>
          : revise ? <button className="primary" disabled={disabled} onClick={onRevise}>{readOnly ? '创建修订' : '退回修订'}</button>
          : onConfirm && <button className="primary" disabled={disabled} onClick={onConfirm}>{gate?.label}</button>}
        {onConfirm && gate?.only && !selected.length && <button disabled={disabled} onClick={onConfirm}>仅签收规格</button>}
        {!!others.length && <button className="gap-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? '收起建议' : `查看建议（${others.length}）`}</button>}
      </div>
      <details className="gap-more"><summary>更多</summary>
        <div className="gap-settings">
          {onRevise && !revise && <button disabled={disabled} onClick={onRevise}>{readOnly ? '创建修订' : '退回修订'}</button>}
          <p>当前范围 · {current ? depths[current.depth] : '待检查'}</p>
          <label>本次检查范围 <select value={depth} disabled={disabled} onChange={event => setDepth(event.target.value as Depth | 'auto')}>
            <option value="auto">自动</option>
            {Object.entries(depths).filter(([value]) => kind === 'candidate' || value !== 'handoff_ready').map(([value, label]) =>
              <option key={value} value={value}>{label}</option>)}
          </select></label>
          <button disabled={disabled} onClick={() => void submit(path, {kind, depth: scope, semantic: false})}>重新检查（仅规则）</button>
          {(!current || current.semantic_status === 'disabled') && <p>{semanticSummary(current)}</p>}
          {session.agent_mode === 'real' && <button disabled={disabled} onClick={() => void submit(path,
            {kind, depth: scope, semantic: true})}>AI 风险复核（可能消耗模型额度）</button>}
          {current && !readOnly && !current.paused && <div>
            <button disabled={disabled} onClick={() => action('pause')}>暂停应用建议</button>
            <p className="room-meta">不影响讨论、检查和签收。</p>
          </div>}
          {!!selected.length && <label>完善范围指导（可选）<input value={guidance} maxLength={650}
            onChange={event => setGuidance(event.target.value)} /></label>}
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
              {item.gaps.map(gap => <p key={gap.gap_id}>{gap.description} · {gapStates[gap.status] ?? '待复核'} · {gap.gap_id}</p>)}
              {item.semantic_status !== 'disabled' && <p>{semanticSummary(item)} · 调用 {item.model_calls} 次
                {item.prompt_tokens !== null && ` · 输入 ${item.prompt_tokens} Token`}
                {item.completion_tokens !== null && ` · 输出 ${item.completion_tokens} Token`}
                {item.model_latency_ms !== null && ` · ${item.model_latency_ms} ms`}</p>}
            </details>)}
            {current?.suggestions.filter(item => current.gaps.some(gap => gap.gap_id === item.related_gap_ids[0]
              && gap.status === 'deferred')).map(item => <p key={item.suggestion_id}>{item.objective}
              {!readOnly && <button type="button" disabled={disabled} onClick={() => action('resume', [item.suggestion_id])}>恢复此建议</button>}</p>)}
          </details>
        </div>
      </details>
    </footer>
  </section>;
}
