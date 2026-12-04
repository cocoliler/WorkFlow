import { useEffect, useRef, useState } from 'react';
import { ApiError, api, discussionPath } from './discussions';
import type { InitialDraft, WorkingDraftCheckpoint, WorkingDraftHistoryItem } from './discussions';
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
    if (itemRef.id && !expanded) {
      const details = container.querySelector('details');
      if (details) details.open = true;
      return;
    }
    const item = itemRef.id ? container.querySelector<HTMLElement>(
      `[data-working-draft-item="${CSS.escape(itemRef.id)}"]`) : null;
    handledRef.current = itemRef;
    const target = item ?? container;
    for (let ancestor = target.parentElement; ancestor && ancestor.id !== 'discussion-thread'; ancestor = ancestor.parentElement) {
      if (ancestor instanceof HTMLDetailsElement) ancestor.open = true;
    }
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
  if (open) return <section ref={card} id="working-draft-card" tabIndex={-1}
    className="workbench-artifact initial-outline room-surface" aria-label="工作草稿成果">
    <header className="room-surface-header">
      <div>
        <p className="room-meta">工作草稿{draft ? ` · v${draft.revision ?? 1}` : ` · ${status}`}</p>
        {draft && <h2 className="room-heading">{draft.content.product_name}</h2>}
        {!draft && checkpoint && <p>可查看上一版已校验草稿 · 输入 v{checkpoint.input_version}</p>}
      </div>
      <SidebarIcon kind="file" />
    </header>
    {draft && <>
      <p>{draft.content.positioning}</p>
      <dl className="working-draft-brief">
        <DraftBrief label="核心模块" items={content?.modules.map(item => item.name) ?? draft.content.core_modules} />
        <DraftBrief label="主要流程" items={content?.business_flows.flatMap(flow => flow.steps.map(step => step.text)) ?? draft.content.business_flow} />
        <DraftBrief label="约束" items={draft.content.constraints} />
        <DraftBrief label="待确认" items={draft.content.open_questions} />
      </dl>
    </>}
    {(draft || hasHistory) && <div className="action-row">
      {modify && <button type="button" onClick={modify}>修改初稿</button>}
      {enrich && <button type="button" className="primary" onClick={enrich}>开始完善</button>}
      <button type="button" onClick={open}>查看完整结构</button>
    </div>}
  </section>;
  return <div ref={card} id={inPanel ? "working-draft-preview" : "working-draft-card"} tabIndex={-1} className="workbench-artifact initial-outline" aria-label="工作草稿成果">
    {inPanel && draft && <div className="review-heading">
      <h3>{draft.content.product_name}</h3><p className="spec-meta">v{draft.revision ?? 1} · {status}</p>
      <p className="spec-meta">{draft.professional_reviewed ? '已完成专业审查' : '等待专业审查'}
        {draft.formal_review && ` · ${formalLabels[draft.formal_review]}`}</p>
    </div>}
    {draft ? <details open={inPanel || undefined} onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary>
        <strong>{draft.content.product_name}</strong>
        <span className="working-draft-meta">{draftLabel}
          {' · '}v{draft.revision ?? 1} · {status}</span>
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

function DraftBrief({ label, items }: { label: string; items?: string[] }) {
  if (!items?.length) return null;
  return <div><dt>{label}</dt><dd>{items.slice(0, 3).join('、')}{items.length > 3 && `等 ${items.length} 项`}</dd></div>;
}

function DraftDetails({ draft, locate, discussModule, editModule, busy }: {
  draft: InitialDraft; locate: (seq: number) => void; discussModule?: (id: string) => void;
  editModule?: (id: string, text: string) => void; busy?: boolean;
}) {
  return <div className="initial-outline-body">
      <p tabIndex={-1} data-working-draft-item={draft.working_draft?.content.positioning?.id}>{draft.content.positioning}</p>
      {!!draft.quality_gate_result?.findings.length && <details className="draft-view">
        <summary>结构检查提醒（{draft.quality_gate_result.findings.length}）</summary>
        <ul>{draft.quality_gate_result.findings.map((finding, index) =>
          <li key={`${finding.rule_id}:${finding.path}:${index}`}>{finding.message}</li>)}</ul>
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
      <div className="references">
        {draft.source_seqs.map((seq) => <button type="button" key={seq} onClick={() => locate(seq)}>来源 #{seq}</button>)}
      </div>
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
