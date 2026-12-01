import { createContext, Fragment, memo, useContext, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import Markdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { messagePreview } from './messagePreview';

type OpenIssue = (id: string) => void;
export const IssueLinkContext = createContext<OpenIssue | null>(null);
export const MessageReferenceContext = createContext<{
  locate: (seq: number) => void;
  requirement: (id: string) => void;
  requirements: ReadonlySet<string>;
  messages: ReadonlySet<number>;
} | null>(null);

function References({ children }: { children: ReactNode }) {
  const issue = useContext(IssueLinkContext);
  const refs = useContext(MessageReferenceContext);
  const parts = Array.isArray(children) ? children : [children];
  return <>{parts.map((child, index) => <Fragment key={index}>{typeof child === 'string' ?
    child.split(/(?<![\w-])(I-\d+-\d+-\d+|#\d+|[A-Za-z][A-Za-z0-9]*-\d+)(?![\w-])/g).map((part, i) => {
      if (i % 2 === 0) return part;
      const seq = part.startsWith('#') ? Number(part.slice(1)) : NaN;
      const action = part.startsWith('I-') && issue ? () => issue(part)
        : refs?.messages.has(seq) ? () => refs.locate(seq)
          : refs && (refs.requirements.has(part) || /^(?:FR|NFR|REQ|R)-\d+$/i.test(part)) ? () => refs.requirement(part) : null;
      return action ? <button key={i} type="button" className="inline-issue-reference" onClick={action}>{part}</button> : part;
    }) : child}</Fragment>)}</>;
}

// Clarification form legends support inline emphasis without block markup.
export function formatInlineText(text: string) {
  return text.split(/\*\*([^*\n]+)\*\*/).map((part, index) =>
    index % 2 ? <strong key={index}>{part}</strong> : <Fragment key={index}>{part}</Fragment>);
}

function CodeBlock({ children, code }: { children: ReactNode; code: string }) {
  const [status, setStatus] = useState('');
  return <div className="message-code">
    <button type="button" onClick={async () => {
      try { await navigator.clipboard.writeText(code); setStatus('已复制'); }
      catch { setStatus('复制失败'); }
    }}>复制代码</button>
    <span role="status">{status}</span>
    <pre>{children}</pre>
  </div>;
}

const components: Components = {
  p: ({ children }) => <p><References>{children}</References></p>,
  li: ({ children }) => <li><References>{children}</References></li>,
  strong: ({ children }) => <strong><References>{children}</References></strong>,
  em: ({ children }) => <em><References>{children}</References></em>,
  td: ({ children }) => <td><References>{children}</References></td>,
  th: ({ children }) => <th><References>{children}</References></th>,
  table: ({ children }) => <div className="message-table" tabIndex={0} role="region" aria-label="消息表格"><table>{children}</table></div>,
  pre: ({ node, children }) => {
    const code = node?.children[0];
    const value = code?.type === 'element' && code.children[0]?.type === 'text' ? code.children[0].value : '';
    return <CodeBlock code={value}>{children}</CodeBlock>;
  },
  a: ({ href, children }) => href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
  img: ({ alt }) => <span>{alt}</span>,
};

export const DiscussionMessageText = memo(function DiscussionMessageText({ text }: { text: string; formatted?: boolean }) {
  return <div className="discussion-message-text message-markdown"><Markdown remarkPlugins={[remarkGfm]} components={components}
    urlTransform={url => /^(https?:\/\/|mailto:)/i.test(url) ? url : ''}>{text}</Markdown></div>;
});

export function AgentMessageText({ text, plainSummary, references, mode, important }: {
  text: string;
  plainSummary?: string | null;
  references?: ReactNode;
  mode: 'compact' | 'standard' | 'detailed';
  important: boolean;
}) {
  const [expanded, setExpanded] = useState<boolean>();
  const [sourcesOpen, setSourcesOpen] = useState<boolean>();
  const summary = plainSummary?.trim();
  const summaryPreview = useMemo(() => summary ? messagePreview(summary) : undefined, [summary]);
  const preview = useMemo(() => messagePreview(text), [text]);
  const shortened = important ? text : mode === 'compact' && summary && summary !== text.trim() ? summary : preview;
  const canExpand = shortened !== text;
  const open = mode === 'detailed' || expanded === true;
  return <>
    {mode !== 'compact' && summary && summary !== text.trim() && summary !== shortened?.trim()
      && (summary === summaryPreview ? <DiscussionMessageText text={summary} /> : <>
        <DiscussionMessageText text={summaryPreview ?? summary} />
        <details className="agent-message-details"><summary>完整发言摘要</summary><DiscussionMessageText text={summary} /></details>
      </>)}
    <DiscussionMessageText text={canExpand && !open ? shortened : text} />
    {canExpand && mode !== 'detailed' && <button type="button" className="message-read-more" aria-expanded={open}
      onClick={() => setExpanded(!open)}>{open ? '收起完整发言' : '展开完整发言'}</button>}
    {references && <details className="agent-message-details" open={mode === 'detailed' || sourcesOpen}
      onToggle={event => { if (mode !== 'detailed') setSourcesOpen(event.currentTarget.open); }}>
      <summary>查看引用与依据</summary>{references}
    </details>}
  </>;
}
