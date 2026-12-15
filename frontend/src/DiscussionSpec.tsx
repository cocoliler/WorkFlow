import { useEffect, useState, type ReactNode } from 'react';
import { api, discussionPath } from './discussions';
import type { Draft, Handoff, InitialDraft, Message, Requirement, Session } from './discussions';
import { ComposerIcon, ComposerMenu } from './ComposerMenu';
import './specPanel.css';
import { SpecRequirements } from './SpecRequirements';
import { SpecOverview } from './SpecOverview';
import { SpecChanges } from './SpecChanges';
import { requirementTarget } from './specDiff';
import { hasRevisionNotes, type RevisionNote } from './specRevisionNotes';
import { ReviewConclusion, ReviewFindings, verdictLabels } from './ReviewFindings';
import { EngineeringHandoff, type EngineeringStatus } from './EngineeringHandoff';
import { ProjectDesignPanel } from './ProjectDesignPanel';



function requirements(draft?: Draft | null): Requirement[] {
  return Array.isArray(draft?.content.requirements) ? draft.content.requirements : [];
}

export type SpecReference = { value: string | null; draftId?: string; view?: 'reviews'; unavailable?: boolean };

export function DiscussionSpec({ onHistory, inactive = false, gapStatus, engineering, confirmLabel, checkRevision, checkingGaps, session, collapsed, onCollapse, handoff, locate, itemRef, busy, confirm, requestChanges, messages, roleLabels, historyErrorMessage, askItem, collectRevision, revisionLength, workingView, showConsensus, preserveReading, workingDraft, onGapCheck, discussModule, editModule, resize }: {
  onHistory?: (history: boolean) => void;
  engineering?: EngineeringStatus; confirmLabel?: string; gapStatus?: string; checkRevision?: number; checkingGaps?: boolean;
  onGapCheck?: () => void;
  resize?: ReactNode;
  session: Session | null;
  collapsed: boolean;
  inactive?: boolean;
  onCollapse: () => void;
  handoff: Handoff | null;
  locate: (seq: number) => void;
  itemRef: SpecReference | null;
  workingView?: ReactNode;
  showConsensus: () => void;
  preserveReading: (action: () => void) => void;
  workingDraft?: Session['initial_draft'];
  busy: boolean;
  confirm?: () => void;
  messages: Message[];
  roleLabels: Record<string, string>;
  historyErrorMessage: string;
  askItem?: (id: string, mode?: 'ask_agent' | 'focused_analysis') => void;
  discussModule?: (id: string) => void;
  editModule?: (id: string, text: string) => void;
  collectRevision?: (notes: RevisionNote[]) => void;
  revisionLength: number;
  requestChanges?: () => void;
}) {
  const [designSelection, setDesignSelection] = useState<{ session: string; draft: string; id: string }>();
  const [selection, select] = useState<string | null>(null);
  const [history, setHistory] = useState<Record<string, Draft>>({});
  const [linkedWorking, setLinkedWorking] = useState<Record<string, InitialDraft>>({});
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyRetry, retryHistory] = useState(0);
  const [navigation, setNavigation] = useState<SpecReference | null>(null);
  const [navigationError, setNavigationError] = useState('');
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const defaultView = workingDraft?.generation_strategy === 'staged' ||
    (workingDraft?.working_draft?.content.modules.length ?? 0) >= 5 ? 'design' : 'overview';
  const [selectedView, setView] = useState<'overview' | 'design' | 'requirements' | 'changes' | 'reviews'>();
  const view = selectedView ?? defaultView;
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    if (!focused || inactive) return;
    function exit(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector(':popover-open')) {
        preserveReading(() => setFocused(false));
      }
    }
    window.addEventListener('keydown', exit);
    return () => window.removeEventListener('keydown', exit);
  }, [focused, inactive, preserveReading]);

  function inDiscussion(action: () => void) {
    if (!focused) return action();
    preserveReading(() => setFocused(false));
    requestAnimationFrame(action);
  }

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState('');
  const drafts = session?.drafts ?? [];
  const active = session?.active_draft;
  const selected = drafts.find((draft) => draft.draft_id === selection) ?? active ?? drafts.at(-1);
  const draft = active?.draft_id === selected?.draft_id ? active : selected && history[selected.draft_id];
  const priorId = draft?.parent_id;
  const priorDraft = priorId ? (active?.draft_id === priorId ? active : history[priorId]) : undefined;
  const items = requirements(draft);
  const reviews = session?.reviews.filter((review) => review.draft_id === selected?.draft_id) ?? [];
  const latestReview = reviews.at(-1);
  const current = !!selected && selected.draft_id === active?.draft_id;
  useEffect(() => {
    onHistory?.(!!selected && !current);
    return () => onHistory?.(false);
  }, [current, selected?.draft_id, onHistory]);
  const receipt = handoff?.draft_id === selected?.draft_id ? handoff : null;
  const signed = !!drafts.find(item => item.draft_id === selected?.draft_id)?.signed || !!receipt;
  const verdict = latestReview?.verdict ?? draft?.review_verdict;
  const deliveryLabels = {
    pending_review: '导入预检通过，待评审',
    blocked_review: '导入预检通过，当前版本尚未通过独立评审',
    invalid: '导入预检未通过',
    ready: '已通过 FlowStudio 导入预检',
  };
  const deliveryLabel = draft?.delivery_status ? deliveryLabels[draft.delivery_status] : '等待导入预检';

  const openIssues = selected?.open_issue_ids ?? [];
  const scorecard = draft?.scorecard;
  const draftToLoad = !draft ? selected?.draft_id : view === 'changes' && !priorDraft ? priorId : undefined;
  const sessionId = session?.id;
  const viewingWorking = !!workingView;
  const [requirementsOpened, setRequirementsOpened] = useState<string>();
  useEffect(() => {
    if (draft && view === 'requirements') setRequirementsOpened(draft.draft_id);
  }, [draft, view]);
  const oldNotes = !!(current && sessionId && drafts.some(item => item.draft_id !== selected?.draft_id &&
    hasRevisionNotes({ session_id: sessionId, draft_id: item.draft_id, base_revision: item.version })));
  const workingId = draft?.based_on_working_draft_id;
  const overviewWorking = workingId ? (workingId === workingDraft?.draft_id ? workingDraft : linkedWorking[workingId]) : undefined;

  useEffect(() => {
    if (collapsed || viewingWorking || view !== 'overview' || !sessionId || !workingId || overviewWorking) return;
    const controller = new AbortController();
    void api<InitialDraft>(`${discussionPath(sessionId)}/working-drafts/${encodeURIComponent(workingId)}`,
      undefined, undefined, controller.signal).then(result => {
        if (!controller.signal.aborted && result.draft_id === workingId) {
          setLinkedWorking(previous => ({ ...previous, [workingId]: result }));
        }
      }).catch(() => { /* Formal content is available even when historical working data is missing. */ });
    return () => controller.abort();
  }, [collapsed, viewingWorking, view, sessionId, workingId, overviewWorking]);

  useEffect(() => {
    if (!sessionId || !draftToLoad) return;
    const controller = new AbortController();
    setHistoryError(null);
    void api<Draft>(`${discussionPath(sessionId)}/drafts/${encodeURIComponent(draftToLoad)}`,
      undefined, undefined, controller.signal).then((result) => {
        if (!controller.signal.aborted) setHistory((current) => ({ ...current, [result.draft_id]: result }));
      }).catch(() => {
        if (!controller.signal.aborted) setHistoryError(draftToLoad);
      });
    return () => controller.abort();
  }, [sessionId, draftToLoad, historyRetry]);

  useEffect(() => {
    setExportError('');
  }, [selected?.draft_id]);

  useEffect(() => {
    if (!itemRef) return;
    setNavigationError(itemRef.unavailable ? '此发言未记录关联的规格版本，无法定位需求。' : '');
    setNavigation(itemRef.unavailable ? null : itemRef);
    setHighlighted(null);
    if (!itemRef.unavailable) {
      select(itemRef.draftId ?? null);
      setView(itemRef.view ?? (itemRef.value ? 'requirements' : defaultView));
    }
  }, [itemRef, defaultView]);

  useEffect(() => {
    if (!navigation || workingView) return;
    if (navigation.draftId && !drafts.some(item => item.draft_id === navigation.draftId)) {
      setNavigationError('引用的规格版本不可读取。');
      setNavigation(null);
      return;
    }
    if (navigation.value && (!draft || (navigation.draftId && navigation.draftId !== draft.draft_id))) return;
    const id = navigation.value && draft ? requirementTarget(navigation.value, items) : undefined;
    if (navigation.value && !id) setNavigationError('该版本没有此需求条目。');
    if (id) setHighlighted(id);
    setNavigation(null);
    requestAnimationFrame(() => {
      const target = document.getElementById(id ? `live-requirement-${id}` : 'live-spec-title');
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'nearest' });
    });
  }, [navigation, draft, drafts, items, workingView]);

  function showRequirement(value: string, draftId = selected?.draft_id) {
    setNavigationError('');
    setHighlighted(null);
    select(draftId ?? null);
    setView('requirements');
    setNavigation({ value, draftId });
  }

  async function exportDraft() {
    if (!session || !selected) return;
    setExporting(true);
    setExportError('');
    try {
      const url = `/api/v1${discussionPath(session.id)}/export?draft_id=${encodeURIComponent(selected.draft_id)}`;
      const response = await fetch(url);
      if (!response.ok) {
        const detail = await response.json().catch(() => null);
        const issue = detail?.error?.issues?.[0];
        throw new Error([detail?.error?.message ?? `导出失败（HTTP ${response.status}）`,
          issue && `${issue.path} ${issue.message}`].filter(Boolean).join('。'));
      }
      const blob = await response.blob();
      const href = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = href;
      link.download = `design-spec-v${selected.version}-${signed ? 'signed' : 'preview'}.json`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    } catch (cause) {
      setExportError(cause instanceof Error ? cause.message : '导出失败。');
    } finally {
      setExporting(false);
    }
  }

  return <aside id="live-spec-panel" className="spec" data-focused={focused && !inactive ? true : undefined} aria-label="共识规格" hidden={collapsed} inert={inactive}>{resize}
    <header className="review-toolbar">
      <h2 id="live-spec-title" tabIndex={-1}>{workingView ? '工作草稿' : '共识规格'}</h2>
      {workingView && selected && <button className="quiet-control" type="button" onClick={showConsensus}>查看共识规格</button>}
      {!workingView && selected && <ComposerMenu label="选择规格版本" placement="auto" trigger={<>v{selected.version}<ComposerIcon kind="chevron" /></>}
        commands={[...drafts].reverse().map(item => ({
          id: item.draft_id, label: `v${item.version}${item.current ? ' · 当前' : ''}${item.signed ? ' · 已签收' : ''}`,
          selected: selected.draft_id === item.draft_id,
          run: () => { select(item.current ? null : item.draft_id); setNavigation(null); setNavigationError(''); setHighlighted(null); },
        }))} />}
      <div className="review-tools">
        {!workingView && selected && <button type="button" aria-label={signed ? '导出签收 JSON' : '导出预览 JSON'}
          title={signed ? '导出签收 JSON' : '导出预览 JSON'} disabled={!draft || exporting || busy || draft.delivery_status === 'invalid'}
          onClick={() => void exportDraft()}><svg viewBox="0 0 24 24"><path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/></svg></button>}
        <button type="button" aria-label={focused ? '退出专注审阅' : '专注审阅'} title={focused ? '退出专注审阅（Esc）' : '专注审阅'}
          aria-pressed={focused} onClick={() => preserveReading(() => setFocused(!focused))}><svg viewBox="0 0 24 24"><path d={focused
            ? 'M3 8h5V3m13 13h-5v5' : 'M3 9V3h6m12 12v6h-6'}/></svg></button>
        <button type="button" aria-label="收起共识规格" title="收起共识规格" aria-controls="live-spec-panel" aria-expanded
          onClick={() => preserveReading(() => { setFocused(false); onCollapse(); })}><svg viewBox="0 0 24 24"><path d="M3 4h18v16H3zM15 4v16m-8-12 4 4-4 4"/></svg></button>
      </div>
    </header>
    {workingView ? <div className="spec-content spec-working-content">{workingView}</div> : !selected ? <div className="spec-empty"><span aria-hidden="true">▤</span><h3>还没有规格草稿</h3><p>共识形成后，需求和验收条件会显示在这里。</p></div> : <>
    <div className="review-heading">
      {draft?.content.product_name && <h3 title={draft.content.product_name}>{draft.content.product_name}</h3>}
      <div className="spec-meta"><span>{signed ? '已正式签收' : '候选稿'}</span>
        {!current && <span>历史版本 {active && <button type="button" onClick={() => {
          select(null); setNavigation(null); setHighlighted(null);
        }}>返回当前稿</button>}</span>}
        {verdict && <span>独立评审 · {verdictLabels[verdict] ?? verdict}</span>}
        {!!selected.open_issue_ids.length && <span>{selected.open_issue_ids.length} 个待处理问题</span>}
        {draft && <span>{deliveryLabel}</span>}
        {gapStatus && <span>{gapStatus}</span>}
      </div>
    </div>
    {oldNotes && <p className="draft-context spec-navigation-feedback">旧版本仍有暂存意见，可从版本菜单查看。</p>}
    <div className="spec-navigation">
      <div className="spec-tabs" aria-label="规格视图">
        <button aria-pressed={view === 'overview'} onClick={() => setView('overview')}>总览</button>
        <button aria-pressed={view === 'design'} onClick={() => setView('design')}>设计包</button>
        <button aria-pressed={view === 'requirements'} onClick={() => setView('requirements')}>需求 {draft && <span>{items.length}</span>}</button>
        <button aria-pressed={view === 'changes'} onClick={() => setView('changes')}>变更</button>
        <button aria-pressed={view === 'reviews'} onClick={() => setView('reviews')}>评审记录 <span>{reviews.length}</span></button>
      </div>
    </div>
    {navigationError && <p className="draft-context spec-navigation-feedback" role="status">{navigationError}</p>}
    {exportError && <p className="review-export-error" role="alert">{exportError}</p>}
    <div className="spec-content">
      {receipt?.content_hash && <details className="draft-context"><summary>签收记录</summary><code>{receipt.content_hash}</code></details>}
      {view === 'design' && draft && session && !collapsed && !inactive && <ProjectDesignPanel
        key={JSON.stringify([session.id, draft.draft_id])} sessionId={session.id} draftId={draft.draft_id}
        selectedModule={designSelection?.session === session.id && designSelection.draft === draft.draft_id ? designSelection.id : ''}
        selectModule={id => setDesignSelection({ session: session.id, draft: draft.draft_id, id })}
        refresh={`${latestReview?.review_id ?? ''}:${signed}`} busy={busy}
        approvalVersion={current && !signed && session.status === 'awaiting_confirmation' ? session.state_version : undefined}
        onApproved={() => select(null)}
        locate={seq => inDiscussion(() => locate(seq))} showRequirement={showRequirement}
        onDiscuss={current && discussModule ? id => inDiscussion(() => discussModule(id)) : undefined}
        onEdit={current && draft.based_on_working_draft_id === workingDraft?.draft_id && editModule
          ? (id, text) => inDiscussion(() => editModule(id, text)) : undefined} />}
      {view === 'reviews' && openIssues.length > 0 && <details className="draft-context">
        <summary>此版本待处理问题 · {openIssues.length}</summary>
        <ul>{openIssues.map(id => {
          const issue = session?.open_issues.find(issue => issue.issue_id === id && issue.input_version === selected.input_version);
          return <li key={id}><strong>{id}</strong>{issue && ` · ${issue.summary}`}</li>;
        })}</ul>
      </details>}
      {view === 'reviews' && reviews.length === 0 && <p className="draft-context">此版本还没有评审记录。</p>}
      {view === 'reviews' && reviews.map((review) => <section key={review.review_id} className="requirement">
        <ReviewConclusion review={review} version={selected?.version} />
        {!!review.findings.length && <ReviewFindings findings={review.findings} requirements={items} openRequirement={showRequirement} locate={seq => inDiscussion(() => locate(seq))} />}
        {!!review.verified_findings?.length && <details><summary>已核验意见 · {review.verified_findings.length}</summary>
          <ReviewFindings findings={review.verified_findings} requirements={items} openRequirement={showRequirement} locate={seq => inDiscussion(() => locate(seq))} /></details>}
      </section>)}
      {draftToLoad && (historyError === draftToLoad
        ? <p className="draft-context" role="alert">暂时无法读取历史版本。 <button type="button"
            onClick={() => retryHistory((attempt) => attempt + 1)}>重试</button></p>
        : <p className="draft-context" role="status">正在读取{draft ? '对比版本' : '历史规格'}…</p>)}
      {draft && (view === 'requirements' || draft.draft_id === requirementsOpened) && <div hidden={view !== 'requirements'}>
        <SpecRequirements key={draft.draft_id} items={items} highlighted={highlighted}
          scope={{ session_id: session!.id, draft_id: draft.draft_id, base_revision: draft.version }}
          current={current && draft.input_version === session!.input_version}
          messages={messages} roleLabels={roleLabels} readError={historyErrorMessage}
          ask={askItem && ((id, mode) => inDiscussion(() => askItem(id, mode)))}
          collect={!busy && collectRevision ? notes => inDiscussion(() => collectRevision(notes)) : undefined}
          revisionLength={revisionLength}
          findings={reviews.flatMap(review => review.findings)} locate={seq => inDiscussion(() => locate(seq))} />
      </div>}
      {view === 'changes' && draft && (priorDraft
        ? <SpecChanges previous={priorDraft} draft={draft} locate={seq => inDiscussion(() => locate(seq))} show={showRequirement} />
        : !priorId && <p className="draft-context">此版本未记录父版本，暂无可比较的差异。</p>)}
      {view === 'overview' && draft && <>
      {!collapsed && session && <EngineeringHandoff key={draft.draft_id} sessionId={session.id} draftId={draft.draft_id}
        shared={current ? { status: engineering } : undefined} checkRevision={checkRevision} stateVersion={session.state_version} busy={busy || !!checkingGaps} onRequirement={id => {
          const field = document.getElementById(`spec-field-${id}`);
          if (field) { field.focus({ preventScroll: true }); field.scrollIntoView({ block: 'nearest' }); }
          else if (id === 'requirements') setView('requirements');
          else showRequirement(id);
        }} onGapCheck={onGapCheck} />}
      <SpecOverview content={draft.content} working={overviewWorking?.working_draft?.content} />
      {scorecard && <details className="scorecard">
        <summary>方案评分（加权）</summary>
        <ol>{scorecard.options.map((option) => <li key={option.option_id}
          className={option.option_id === scorecard.chosen_option_id ? 'chosen' : ''}>
          <strong>{option.option_id}</strong> {option.title} · {option.total.toFixed(2)} 分
          {!!option.constraint_source_seqs?.length && <span className="tag">违反硬约束，已排除</span>}
          {option.option_id === scorecard.chosen_option_id && <span className="tag">已采纳</span>}
        </li>)}</ol>
        {scorecard.rationale && <p className="scorecard-note">{scorecard.rationale}</p>}
        {scorecard.stances && Object.keys(scorecard.stances).length > 0 && <details className="draft-context">
          <summary>查看各角色立场</summary>
          {Object.entries(scorecard.stances).map(([role, stances]) => <div key={role}>
            <strong>{{ product: '产品经理', research: '用户研究员', architect: '技术架构师',
              designer: '用户体验设计师', business: '商业分析' }[role] ?? role}</strong>
            <ul>{stances.map((stance) => <li key={stance.option_id}>
              {stance.option_id} · {{ support: '赞同', oppose: '反对', conditional: '有条件赞同' }[stance.position] ?? stance.position}
              {' · '}{stance.reason}
              {stance.source_seqs.length > 0 && <div className="references">
                {stance.source_seqs.map((seq) => <button key={seq} onClick={() => inDiscussion(() => locate(seq))}>#{seq}</button>)}
              </div>}
            </li>)}</ul>
          </div>)}
        </details>}
      </details>}
      {draft && ((draft.disagreements?.length ?? 0) > 0 || (draft.alternatives?.length ?? 0) > 0) &&
        <section className="divergence">
          {(draft.disagreements?.length ?? 0) > 0 && <>
            <p className="section-label">保留的分歧</p>
            <ul>{draft.disagreements!.map((item, index) => <li key={index}>{item}</li>)}</ul>
          </>}
          {(draft.alternatives?.length ?? 0) > 0 && <>
            <p className="section-label">备选方案</p>
            <ul>{draft.alternatives!.map((item, index) => <li key={index}>{item}</li>)}</ul>
          </>}
        </section>}
      {draft && [draft.agreements, draft.assumptions, draft.risks].some((items) => items?.length) &&
        <details className="draft-context">
          <summary>共识、假设与风险</summary>
          {([['共识', draft.agreements], ['待验证假设', draft.assumptions], ['风险', draft.risks]] as const)
            .filter(([, items]) => items?.length).map(([title, items]) => <div key={title}>
              <p className="section-label">{title}</p>
              <ul>{items!.map((item, index) => <li key={index}>{item}</li>)}</ul>
            </div>)}
        </details>}
      {draft && <div className="spec-export">
        {!!draft.delivery_errors?.length && <details className="draft-context">
          <summary>查看预检问题</summary>
          <ul>{draft.delivery_errors.map((issue, index) => <li key={index}>{issue.path} {issue.message}</li>)}</ul>
        </details>}
      </div>}
      {draft && <details className="draft-context"><summary>草稿正文 JSON</summary><pre>{JSON.stringify(draft.content, null, 2)}</pre></details>}
      </>}
    </div>
    {current && (confirm || requestChanges) && <footer className="spec-actions">
      <div className="action-row">
        {confirm && <button className="primary" disabled={busy || checkingGaps} onClick={() => inDiscussion(confirm)}>
          {confirmLabel ?? '签收'} v{selected.version}
        </button>}
        {requestChanges && <button type="button" disabled={busy} onClick={() => inDiscussion(requestChanges)}>在讨论中填写修订意见</button>}
      </div>
    </footer>}
    </>}
  </aside>;
}
