import { useEffect, useState } from 'react';
import { api, discussionPath } from './discussions';
import type { Draft, Handoff, Message, Requirement, Session } from './discussions';
import { ComposerIcon, ComposerMenu } from './ComposerMenu';
import './specPanel.css';
import { SpecRequirements } from './SpecRequirements';
import { SpecOverview } from './SpecOverview';
import { ReviewFindings } from './ReviewFindings';

const verdictLabels: Record<string, string> = { pass: '通过', revise: '建议修订', needs_input: '需要补充' };

function requirements(draft?: Draft | null): Requirement[] {
  return Array.isArray(draft?.content.requirements) ? draft.content.requirements : [];
}

export function DiscussionSpec({ session, collapsed, onCollapse, handoff, locate, itemRef, busy, confirm, requestChanges, messages, roleLabels, historyErrorMessage, askItem, collectRevision, revisionLength }: {
  session: Session | null;
  collapsed: boolean;
  onCollapse: () => void;
  handoff: Handoff | null;
  locate: (seq: number) => void;
  itemRef: { value: string | null } | null;
  busy: boolean;
  confirm?: () => void;
  messages: Message[];
  roleLabels: Record<string, string>;
  historyErrorMessage: string;
  askItem?: (id: string) => void;
  collectRevision?: (comments: string) => void;
  revisionLength: number;
  requestChanges?: () => void;
}) {
  const [selection, select] = useState<string | null>(null);
  const [history, setHistory] = useState<Record<string, Draft>>({});
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyRetry, retryHistory] = useState(0);
  const [comparison, setComparison] = useState(false);
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const [view, setView] = useState<'overview' | 'requirements' | 'reviews'>('overview');
  const [listKey, resetList] = useState(0);
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    if (!focused) return;
    function exit(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector(':popover-open')) {
        setFocused(false);
      }
    }
    window.addEventListener('keydown', exit);
    return () => window.removeEventListener('keydown', exit);
  }, [focused]);

  function inDiscussion(action: () => void) {
    if (!focused) return action();
    setFocused(false);
    requestAnimationFrame(action);
  }

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState('');
  const drafts = session?.drafts ?? [];
  const active = session?.active_draft;
  const selected = drafts.find((draft) => draft.draft_id === selection) ?? active ?? drafts.at(-1);
  const draft = active?.draft_id === selected?.draft_id ? active : selected && history[selected.draft_id];
  const prior = selected && (draft?.parent_id
    ? drafts.find((item) => item.draft_id === draft.parent_id)
    : drafts.filter((item) => item.version < selected.version).at(-1));
  const priorDraft = prior && (active?.draft_id === prior.draft_id ? active : history[prior.draft_id]);
  const oldItems = requirements(priorDraft);
  const items = requirements(draft);
  const reviews = session?.reviews.filter((review) => review.draft_id === selected?.draft_id) ?? [];
  const latestReview = reviews.at(-1);
  const current = !!selected && selected.draft_id === active?.draft_id;
  const receipt = handoff?.draft_id === selected?.draft_id ? handoff : null;
  const signed = !!drafts.find(item => item.draft_id === selected?.draft_id)?.signed || !!receipt;
  const verdict = latestReview?.verdict ?? draft?.review_verdict;
  const deliveryLabels = {
    pending_review: '导入预检通过，待评审',
    blocked_review: '导入预检通过，评审阻断仍待处理',
    invalid: '导入预检未通过',
    ready: '已通过 FlowStudio 导入预检',
  };
  const deliveryLabel = draft?.delivery_status ? deliveryLabels[draft.delivery_status] : '等待导入预检';
  const canUseReviewReasons = verdict === 'revise';
  const comparing = comparison && !!priorDraft && !!draft;
  const scorecard = draft?.scorecard;
  const draftToLoad = !draft ? selected?.draft_id : view === 'requirements' && comparison && !priorDraft ? prior?.draft_id : undefined;
  const sessionId = session?.id;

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
    const path = itemRef.value && /^\/requirements\/(\d+)(?:\/|$)/.exec(itemRef.value);
    const id = path ? requirements(active)[Number(path[1])]?.id : itemRef.value;
    const targetId = id && requirements(active).some((item) => item.id === id) ? id : null;
    select(null);
    setView(targetId ? 'requirements' : 'overview');
    setComparison(false);
    resetList(key => key + 1);
    setHighlighted(targetId);
    const frame = requestAnimationFrame(() => {
      const target = document.getElementById(targetId ? `live-requirement-${targetId}` : 'live-spec-title');
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'nearest' });
    });
    return () => cancelAnimationFrame(frame);
  // A new reference requests navigation. Polls should not return focus to an old target.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [itemRef]);

  function showRequirement(requirementId: string) {
    setHighlighted(requirementId);
    setView('requirements');
    requestAnimationFrame(() => {
      const target = document.getElementById(`live-requirement-${requirementId}`);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'nearest' });
    });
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
      link.download = 'design-spec.json';
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    } catch (cause) {
      setExportError(cause instanceof Error ? cause.message : '导出失败。');
    } finally {
      setExporting(false);
    }
  }

  return <aside id="live-spec-panel" className="spec" data-focused={focused || undefined} aria-label="共识规格" hidden={collapsed}>
    <header className="review-toolbar">
      <h2 id="live-spec-title" tabIndex={-1}>共识规格</h2>
      {selected && <ComposerMenu label="选择规格版本" placement="auto" trigger={<>v{selected.version}<ComposerIcon kind="chevron" /></>}
        commands={[...drafts].reverse().map(item => ({
          id: item.draft_id, label: `v${item.version}${item.current ? ' · 当前' : ''}${item.signed ? ' · 已签收' : ''}`,
          selected: selected.draft_id === item.draft_id,
          run: () => { select(item.current ? null : item.draft_id); setComparison(false); setHighlighted(null); },
        }))} />}
      <div className="review-tools">
        {selected && <button type="button" aria-label={signed ? '导出签收 JSON' : '导出预览 JSON'}
          title={signed ? '导出签收 JSON' : '导出预览 JSON'} disabled={!draft || exporting || busy || draft.delivery_status === 'invalid'}
          onClick={() => void exportDraft()}><svg viewBox="0 0 24 24"><path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/></svg></button>}
        <button type="button" aria-label={focused ? '退出专注审阅' : '专注审阅'} title={focused ? '退出专注审阅（Esc）' : '专注审阅'}
          aria-pressed={focused} onClick={() => setFocused(!focused)}><svg viewBox="0 0 24 24"><path d={focused
            ? 'M3 8h5V3m13 13h-5v5' : 'M3 9V3h6m12 12v6h-6'}/></svg></button>
        <button type="button" aria-label="收起共识规格" title="收起共识规格" aria-controls="live-spec-panel" aria-expanded
          onClick={() => { setFocused(false); onCollapse(); }}><svg viewBox="0 0 24 24"><path d="M3 4h18v16H3zM15 4v16m-8-12 4 4-4 4"/></svg></button>
      </div>
    </header>
    {!selected ? <div className="spec-empty"><span aria-hidden="true">▤</span><h3>还没有规格草稿</h3><p>共识形成后，需求和验收条件会显示在这里。</p></div> : <>
    <div className="review-heading">
      {draft?.content.product_name && <h3 title={draft.content.product_name}>{draft.content.product_name}</h3>}
      <div className="spec-meta"><span>{signed ? '已正式签收' : '候选稿'}</span>
        {verdict && <span>独立评审 · {verdictLabels[verdict] ?? verdict}</span>}
        {!!selected.open_issue_ids.length && <span>{selected.open_issue_ids.length} 个待处理问题</span>}
      </div>
    </div>
    <div className="spec-navigation">
      <div className="spec-tabs" aria-label="规格视图">
        <button aria-pressed={view === 'overview'} onClick={() => setView('overview')}>总览</button>
        <button aria-pressed={view === 'requirements'} onClick={() => setView('requirements')}>需求 {draft && <span>{items.length}</span>}</button>
        <button aria-pressed={view === 'reviews'} onClick={() => setView('reviews')}>评审记录 <span>{reviews.length}</span></button>
      </div>
    </div>
    {exportError && <p className="review-export-error" role="alert">{exportError}</p>}
    <div className="spec-content">
      {receipt?.content_hash && <details className="draft-context"><summary>签收记录</summary><code>{receipt.content_hash}</code></details>}
      {view === 'reviews' && reviews.length === 0 && <p className="draft-context">此版本还没有评审记录。</p>}
      {view === 'reviews' && reviews.map((review) => <section key={review.review_id} className="requirement">
        <header><strong>{review.findings.length ? '评审 Agent 的建议' : '独立评审'}</strong><span>{verdictLabels[review.verdict] ?? review.verdict}</span></header>
        {!!review.findings.length && <ReviewFindings findings={review.findings} requirements={items} openRequirement={showRequirement} />}
      </section>)}
      {draftToLoad && (historyError === draftToLoad
        ? <p className="draft-context" role="alert">暂时无法读取历史版本。 <button type="button"
            onClick={() => retryHistory((attempt) => attempt + 1)}>重试</button></p>
        : <p className="draft-context" role="status">正在读取{draft ? '对比版本' : '历史规格'}…</p>)}
      {view === 'requirements' && draft && <>
      {prior && <button className="compare" aria-expanded={comparison} onClick={() => setComparison(!comparison)}>
        {comparison ? '收起版本差异' : `比较 v${prior.version} 与 v${draft.version}`}</button>}
      {!comparing && <SpecRequirements key={JSON.stringify([sessionId, selected.draft_id, selected.version, listKey])} items={items} highlighted={highlighted}
        scope={{ session_id: session!.id, draft_id: draft.draft_id, base_revision: draft.version }}
        current={current && draft.input_version === session!.input_version}
        messages={messages} roleLabels={roleLabels} readError={historyErrorMessage}
        ask={askItem && (id => inDiscussion(() => askItem(id)))}
        collect={!busy && collectRevision ? comments => inDiscussion(() => collectRevision(comments)) : undefined}
        revisionLength={revisionLength}
        findings={reviews.flatMap(review => review.findings)} locate={seq => inDiscussion(() => locate(seq))} />}
      {comparing && items.map((item) => {
        const old = oldItems.find((candidate) => candidate.id === item.id);
        const oldCriteria = old?.acceptance_criteria ?? [];
        const nextCriteria = item.acceptance_criteria ?? [];
        const changed = !!old && JSON.stringify(oldCriteria) !== JSON.stringify(nextCriteria);
        const changedText = !!old && old.text !== item.text;
        const changedPriority = !!old && old.priority !== item.priority;
        return <section key={item.id} id={`live-requirement-${item.id}`} tabIndex={-1}
          className={`requirement${highlighted === item.id ? ' highlight' : ''}`}>
          <header><strong>{item.id}</strong><span>{comparing && changedPriority && <><s>{old?.priority}</s> → </>}{item.priority}{comparing && (!old ? ' · 新增' : (changed || changedText || changedPriority) && ' · 已修改')}</span></header>
          {comparing && changedText && <p className="removed"><s>{old?.text}</s></p>}
          <h3>{item.text}</h3>
          {comparing && changed && <ul className="removed">{oldCriteria.map((criterion, index) => <li key={index}><s>{criterion}</s></li>)}</ul>}
          {nextCriteria.length > 0 && <><p className="section-label">验收条件</p><ul className={comparing && changed ? 'added' : ''}>
            {nextCriteria.map((criterion, index) => <li key={index}>{criterion}</li>)}
          </ul></>}
          {!!item.source_seqs?.length && <div className="references"><span>来源</span>{item.source_seqs.map((seq) =>
            <button key={seq} onClick={() => inDiscussion(() => locate(seq))} aria-label={`定位来源消息 ${seq}`}>#{seq}</button>)}</div>}
        </section>;
      })}
      {comparing && oldItems.filter((item) => !items.some((current) => current.id === item.id)).map((item) =>
        <section className="requirement" key={item.id}><header><strong>{item.id}</strong><span>已移除</span></header><p className="removed"><s>{item.text}</s></p></section>)}
      </>}
      {view === 'overview' && draft && <>
      <SpecOverview content={draft.content} />
      {scorecard && <section className="scorecard">
        <p className="section-label">方案评分（加权）</p>
        <ol>{scorecard.options.map((option) => <li key={option.option_id}
          className={option.option_id === scorecard.chosen_option_id ? 'chosen' : ''}>
          <strong>{option.option_id}</strong> {option.title} · {option.total.toFixed(2)} 分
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
      </section>}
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
        <span>{deliveryLabel}</span>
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
        {confirm && <button className="primary" disabled={busy} onClick={() => inDiscussion(confirm)}>
          {canUseReviewReasons ? '直接签收' : '签收'} v{selected.version}
        </button>}
        {requestChanges && <button type="button" disabled={busy} onClick={() => inDiscussion(requestChanges)}>在讨论中填写修订意见</button>}
      </div>
    </footer>}
    </>}
  </aside>;
}
