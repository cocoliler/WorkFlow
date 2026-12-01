import { SidebarIcon } from './SidebarIcon';
import { memo, useState } from 'react';
import type { ReactNode } from 'react';
import type { Message } from './discussions';
import { discussionPath } from './discussions';
import type { DiscussionEvent, SpeechEvent } from './discussionTimeline';

type SpeechCardProps = { id: string; highlight: boolean; children: ReactNode; kind: string; directedResult?: boolean };

function MessageCard({ id, highlight, children, directedResult, kind }: SpeechCardProps) {
  return <article id={id} tabIndex={-1} data-kind={kind}
    className={`message agent-card${directedResult ? ' directed-result' : ''}${highlight ? ' highlight' : ''}`}>{children}</article>;
}

function DecisionCard({ id, highlight, children, kind }: SpeechCardProps) {
  return <article id={id} tabIndex={-1} data-kind={kind} className={`message decision-card${highlight ? ' highlight' : ''}`}>{children}</article>;
}

function SummaryCard({ id, highlight, children, kind }: SpeechCardProps) {
  return <article id={id} tabIndex={-1} data-kind={kind} className={`message summary-card${highlight ? ' highlight' : ''}`}>{children}</article>;
}

const speechCards = { Message: MessageCard, Decision: DecisionCard, Summary: SummaryCard };

export function SpeechCard({ type, ...props }: SpeechCardProps & { type: SpeechEvent['type'] }) {
  const Card = speechCards[type];
  return <Card {...props} />;
}

export const ProgressEvents = memo(function ProgressEvents({ event, author, highlight, renderActions, detailed }: {
  event: Extract<DiscussionEvent, { type: 'Progress' }>;
  author: string;
  highlight: number | null;
  detailed: boolean;
  renderActions: (message: Message) => ReactNode;
}) {
  const [expanded, setExpanded] = useState<boolean>();
  return <details className="progress-events" aria-label={`${author}的执行事件`} open={detailed || expanded}
    onToggle={event => { if (!detailed) setExpanded(event.currentTarget.open); }}>
    <summary>{author} · {event.messages.length} 条执行记录</summary>
    {event.messages.map((message) => <div key={message.seq} id={`message-${message.seq}`} tabIndex={-1}
      className={message.seq === highlight ? 'highlight' : undefined}>
      <span>#{message.seq}</span><div><p>{message.text}</p>{renderActions(message)}</div>
    </div>)}
  </details>;
});

export function ArtifactCard({ event, sessionId, open }: {
  event: Extract<DiscussionEvent, { type: 'Artifact' }>;
  sessionId: string;
  open: () => void;
}) {
  const { draft, signed } = event;
  const requirementCount = Array.isArray(draft.content.requirements) ? draft.content.requirements.length : undefined;
  return <section className="workbench-artifact" aria-label="规格成果">
    <SidebarIcon kind="file" />
    <div className="artifact-heading"><span>冻结评审候选稿 · v{draft.version} · {signed ? '已正式签收' : draft.review_verdict === 'revise' ? '评审建议修订' : draft.review_verdict === 'pass' ? '正式评审通过，待签收' : draft.review_verdict === 'needs_input' ? '评审待补充' : '待独立评审'}
      {signed && requirementCount !== undefined && ` · ${requirementCount} 项需求`}</span>
      <strong>{draft.content.product_name || '共识规格'}</strong></div>
    <div className="action-row">
      <button type="button" onClick={open}>查看规格</button>
      {signed && <a href={`/api/v1${discussionPath(sessionId)}/export?draft_id=${encodeURIComponent(draft.draft_id)}`}>下载规格 JSON</a>}
    </div>
  </section>;
}
