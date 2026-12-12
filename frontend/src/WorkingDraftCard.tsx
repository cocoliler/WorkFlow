import { useEffect, useRef, useState } from 'react';
import { ApiError, api, discussionPath } from './discussions';
import type { InitialDraft, WorkingDraftCheckpoint, WorkingDraftHistoryItem } from './discussions';
import { workingDraftPresentation } from './workingDraftPresentation';
import { SidebarIcon } from './SidebarIcon';
import { WorkingDraftStructure } from './WorkingDraftStructure';

const formalLabels = { pending: '候选稿待评审', pass: '关联候选稿评审通过', revise: '关联候选稿建议修订', needs_input: '关联候选稿待补充' };

export function WorkingDraftCard({ sessionId, draft, locate, modify, enrich, status, hasHistory, checkpoint, inputVersion, itemRef, open, inPanel, discussModule, editModule, busy }: {
  sessionId: string;
  draft?: InitialDraft | null;
  locate: (seq: number) => void;
  modify?: () => void;
  enrich?: () => void;
  status: string;
  hasHistory?: boolean;
  checkpoint?: WorkingDraftCheckpoint | null;
  inputVersion: number;
  open?: () => void;
  inPanel?: boolean;
  itemRef?: { id: string | null } | null;
  discussModule?: (id: string) => void;
  editModule?: (id: string, text: string) => void;
  busy?: boolean;
}) {
  const card = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(!!inPanel);
  const handledRef = useRef<{ id: string | null } | null>(null);
  useEffect(() => {
    if (!itemRef || itemRef === handledRef.current || !card.current) return;
    const container = card.current;
    const current = container.querySelector<HTMLDetailsElement>('.working-draft-current');
    if (itemRef.id && current && !expanded) {
      current.open = true;
      return;
    }
    const item = itemRef.id ? current?.querySelector<HTMLElement>(
      `[data-working-draft-item="${CSS.escape(itemRef.id)}"]`) : null;
    handledRef.current = itemRef;
    const target = item ?? container.querySelector<HTMLElement>('.review-heading h3') ?? container;
    for (let ancestor = target.parentElement; ancestor && ancestor.id !== 'discussion-thread'; ancestor = ancestor.parentElement) {
      if (ancestor instanceof HTMLDetailsElement) ancestor.open = true;
    }
    const moduleDetails = item?.querySelector<HTMLDetailsElement>(':scope > details');
    if (moduleDetails) moduleDetails.open = true;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: 'nearest' });
  }, [itemRef, expanded]);

  const draftId = draft?.draft_id;
  const schemaVersion = draft?.schema_version;
  useEffect(() => {
    if (inPanel || !card.current || !draftId || !schemaVersion || typeof IntersectionObserver === 'undefined') return;
    const subject = draftId;
    const controller = new AbortController();
    let intersecting = false;
    let inFlight = false;
    let complete = false;
    let attempts = 0;
    let retryTimer: number | undefined;
    function reportVisible() {
      if (controller.signal.aborted || complete || inFlight || retryTimer !== undefined ||
        attempts >= 3 || !intersecting || document.visibilityState !== 'visible') return;
      inFlight = true;
      attempts += 1;
      void api(`${discussionPath(sessionId)}/working-drafts/${encodeURIComponent(subject)}/visible`, {},
        subject, controller.signal).then(() => { complete = true; }).catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status < 500 && error.status !== 429) {
          complete = true;
        } else if (attempts < 3) {
          retryTimer = window.setTimeout(() => {
            retryTimer = undefined;
            reportVisible();
          }, 500 * attempts);
        }
      }).finally(() => { inFlight = false; });
    }
    const observer = new IntersectionObserver(([entry]) => {
      intersecting = entry.isIntersecting && entry.intersectionRatio > 0;
      reportVisible();
    });
    observer.observe(card.current);
    document.addEventListener('visibilitychange', reportVisible);
    return () => {
      controller.abort();
      window.clearTimeout(retryTimer);
      observer.disconnect();
      document.removeEventListener('visibilitychange', reportVisible);
    };
  }, [sessionId, draftId, schemaVersion, inPanel]);
  const content = draft?.working_draft?.content;
  const important = content?.open_questions.filter(({ category }) => category !== 'deferred').length;
  const draftLabel = draft?.generation_strategy === 'staged' && !draft.professional_reviewed ? '骨架已通过校验 · 等待专业补充'
    : draft?.generation_strategy === 'incremental' && (draft.revision ?? 1) === 1 ? '变更已合并并通过校验'
      : draft && (draft.revision ?? 1) > 1 ? '专业完善草稿' : '初始工作草稿';
  if (open && (draft || hasHistory)) return <section ref={card} id="working-draft-card" tabIndex={-1}
    className="discussion-artifact-line" aria-label="工作草稿成果">
    <SidebarIcon kind="file" />
    <span>工作草稿{draft ? ` · v${draft.revision ?? 1}` : ' · 可查看历史'}</span>
    <div className="action-row">
      {enrich && <button type="button" className="primary" onClick={enrich}>开始完善</button>}
      <button type="button" onClick={open}>查看完整结构</button>
      {modify && <button type="button" onClick={modify}>修改初稿</button>}
    </div>
  </section>;
  if (open) return null;
  return <div ref={card} id={inPanel ? "working-draft-preview" : "working-draft-card"} tabIndex={-1} className="workbench-artifact initial-outline" aria-label="工作草稿成果">
    {inPanel && draft && <div className="review-heading">
      <h3 tabIndex={-1}>{draft.content.product_name} · v{draft.revision ?? 1}</h3>
      <p className="spec-meta">{draft.professional_reviewed ? '已完成专业审查' : '等待专业审查'}
        {draft.formal_review && ` · ${formalLabels[draft.formal_review]}`}</p>
      {status && <p role="status">{status}</p>}
    </div>}
    {draft ? <details className="working-draft-current" open={inPanel || undefined} onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary>
        <strong>{draft.content.product_name}</strong>
        <span className="working-draft-meta">{draftLabel}
          {' · '}v{draft.revision ?? 1}{status && ` · ${status}`}</span>
        <span className="working-draft-meta">{content?.modules.length ?? draft.content.core_modules.length} 个核心模块
          {important !== undefined && ` · ${important} 项重要待确认`}
          {' · '}{draft.professional_reviewed ? '已完成一轮专业审查' : '尚无专业审查完成记录'}
          {' · '}{draft.formal_review ? formalLabels[draft.formal_review] : '尚无正式评审记录'}</span>
      </summary>
      {expanded && <DraftDetails key={draft.draft_id} draft={draft} locate={locate}
        discussModule={discussModule} editModule={editModule} busy={busy} />}
    </details> : <strong>工作草稿 · {status}</strong>}
    {!draft && checkpoint && <details className="draft-view">
      <summary>上一版已校验预览 · 输入 v{checkpoint.input_version}</summary>
      <p>{checkpoint.product_name}</p>
      <ul>{checkpoint.modules.map((name, index) => <li key={index}>{name}</li>)}</ul>
    </details>}
    {hasHistory && <DraftHistory key={`${sessionId}:${inputVersion}`} sessionId={sessionId} inputVersion={inputVersion}
      currentId={draftId} locate={locate} />}
  </div>;
}

function DraftDetails({ draft, locate, discussModule, editModule, busy }: {
  draft: InitialDraft; locate: (seq: number) => void; discussModule?: (id: string) => void;
  editModule?: (id: string, text: string) => void; busy?: boolean;
}) {
  const { positioning, assumption, questions, remaining, sources } = workingDraftPresentation(draft);
  const findings = draft.quality_gate_result?.findings ?? [];
  const blocked = findings.some(item => item.blocks_publication);
  return <div className="initial-outline-body">
      <p tabIndex={-1} data-working-draft-item={draft.working_draft?.content.positioning?.id}>{positioning}</p>
      {assumption && <p><strong>暂定假设</strong>　{assumption.text}</p>}
      {questions.map(item => <p key={item.question_id}>
        <strong>{item.category === 'blocking' ? '待确认（阻断）' : '待确认'}</strong>　{item.question}
      </p>)}
      {remaining > 0 && <small>另有 {remaining} 项重要问题，见「约束、风险与待确认事项」。</small>}
      {!!findings.length && <details className="draft-view" open={blocked || undefined}>
        <summary>结构检查提醒<span>（{findings.length}）</span></summary>
        <ul>{findings.map((finding, index) =>
          <li key={`${finding.rule_id}:${finding.path}:${index}`}>{finding.blocks_publication && <strong>阻断　</strong>}{finding.message}</li>)}</ul>
      </details>}
      <WorkingDraftStructure draft={draft} locate={locate} discussModule={discussModule} editModule={editModule} busy={busy} />
      {draft.working_changes && <details>
        <summary>查看本轮修订意见（基于 v{draft.working_changes.base_revision}）</summary>
        <ul>{draft.working_changes.edits.map(({ suggestion, decision, reason, message_seq }) =>
          <li key={suggestion.suggestion_id}>
            <strong>{{ accept: '采纳', reject: '未采纳', defer: '待处理' }[decision]}</strong> · {suggestion.proposed_change}
            <p>{reason}</p>
            <button type="button" onClick={() => locate(message_seq)}>查看发言 #{message_seq}</button>
          </li>)}</ul>
      </details>}
      {!!sources.length && <details>
        <summary>讨论来源<span>（{sources.length}）</span></summary>
        <div className="references">
          {sources.map(seq => <button type="button" key={seq} onClick={() => locate(seq)}>来源 #{seq}</button>)}
        </div>
      </details>}
  </div>;
}

function DraftHistory({ sessionId, inputVersion, currentId, locate }: {
  sessionId: string; inputVersion: number; currentId?: string; locate: (seq: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<WorkingDraftHistoryItem[] | null>(null);
  const [selected, setSelected] = useState('');
  const [snapshot, setSnapshot] = useState<InitialDraft | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const path = `${discussionPath(sessionId)}/working-drafts`;
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    void api<{ items: WorkingDraftHistoryItem[] }>(path, undefined, undefined, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setItems(result.items); })
      .catch(() => { if (!controller.signal.aborted) setError('暂时无法读取草稿历史。'); });
    return () => controller.abort();
  }, [open, path, currentId, retry]);
  useEffect(() => {
    if (!open || !selected) return;
    const controller = new AbortController();
    void api<InitialDraft>(`${path}/${encodeURIComponent(selected)}`, undefined, undefined, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setSnapshot(result); })
      .catch(() => { if (!controller.signal.aborted) setError('暂时无法读取所选版本。'); });
    return () => controller.abort();
  }, [path, selected, open, retry]);
  return <details className="draft-history" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>历史草稿</summary>
    {open && <>
      {items ? <label>查看版本 <select value={selected} onChange={(event) => {
        setError(''); setSelected(event.target.value);
      }}>
        <option value="">选择历史版本</option>
        {items.filter(({ current }) => !current).map((item) => <option key={item.draft_id} value={item.draft_id}>
          {item.product_name} · 需求 {item.input_version} / 草稿 v{item.revision}
          {item.input_version !== inputVersion ? '（旧需求，已失效）' : ''}
        </option>)}
      </select></label> : !error && <p role="status">正在读取版本…</p>}
      {error && <p role="alert">{error} <button type="button" onClick={() => { setError(''); setRetry(retry + 1); }}>重试</button></p>}
      {selected && (snapshot?.draft_id === selected ? <DraftDetails key={selected} draft={snapshot} locate={locate} />
        : !error && <p role="status">正在读取所选草稿…</p>)}
    </>}
  </details>;
}
