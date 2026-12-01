import { createContext, Fragment, memo, useContext, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import Markdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { Message } from './discussions';
import type { DisplayMode } from './discussionTimeline';
import { messagePreview } from './messagePreview';

type OpenIssue = (id: string) => void;
export const IssueLinkContext = createContext<OpenIssue | null>(null);
export const MessageReferenceContext = createContext<{
  locate: (seq: number) => void;
  requirement: (id: string) => void;
  requirements: ReadonlySet<string>;
  messages: ReadonlyMap<number, string>;
} | null>(null);

const AgentProse = createContext(false);
const fieldLabels = {
  initial_outline: '初始工作草稿',
  business_flow: '业务流程',
  core_modules: '核心模块',
  supplemental_text: '补充说明',
  acceptance_criteria: '验收条件',
  delivery_requirements: '交付要求',
  confirmed_assumptions: '确认与假设记录',
} as const;

const roleNames = {
  host: '主持人', architect: '技术架构师', product: '产品经理', designer: '用户体验设计师',
  critic: '质疑者', challenger: '质疑者', reviewer: '独立评审', scribe: '记录员',
  research: '用户研究员', business: '商业分析',
} as const;

const referencesPattern = /(?<![\w"'./-])(I-\d+-\d+-\d+|#\d+|seq[ \t]+\d+(?:[ \t]+(?:host|architect|product|designer|critic|challenger|reviewer|scribe|research|business)\b)?|[A-Za-z][A-Za-z0-9_]*-\d+|initial_outline|business_flow|core_modules|supplemental_text|acceptance_criteria|delivery_requirements|confirmed_assumptions|host|architect|product|designer|critic|challenger|reviewer|scribe|research|business)(?![\w"'/-])/g;

export function MessageLink({ seq, original }: { seq: number; original?: string }) {
  const refs = useContext(MessageReferenceContext);
  const role = refs?.messages.get(seq);
  return role && refs ? <button type="button" className="inline-issue-reference" title={original}
    onClick={() => refs.locate(seq)}>{role} #{seq}</button> : <>{original ?? `#${seq}`}</>;
}

function References({ children }: { children: ReactNode }) {
  const issue = useContext(IssueLinkContext);
  const refs = useContext(MessageReferenceContext);
  const agentProse = useContext(AgentProse);
  const parts = Array.isArray(children) ? children : [children];
  return <>{parts.map((child, index) => <Fragment key={index}>{typeof child === 'string' && !/^\s*[{\[]/.test(child) ?
    child.split(referencesPattern).map((part, i) => {
      if (i % 2 === 0) return part;
      const seq = part.startsWith('#') ? Number(part.slice(1)) : agentProse ? Number(/^seq[ \t]+(\d+)/.exec(part)?.[1]) : NaN;
      if (refs?.messages.has(seq)) return <MessageLink key={i} seq={seq} original={part} />;
      if (agentProse && Object.hasOwn(fieldLabels, part)) return <abbr key={i} title={part}>
        {fieldLabels[part as keyof typeof fieldLabels]}</abbr>;
      if (agentProse && /\p{Script=Han}/u.test(child) && Object.hasOwn(roleNames, part)) {
        return <abbr key={i} title={part}>{roleNames[part as keyof typeof roleNames]}</abbr>;
      }
      const action = part.startsWith('I-') && issue ? () => issue(part)
        : refs && (refs.requirements.has(part) || /^(?:FR|NFR|REQ|R)-\d+$/i.test(part)) ? () => refs.requirement(part) : null;
      return action ? <button key={i} type="button" className="inline-issue-reference" onClick={action}>
        {agentProse && part.startsWith('I-') ? `问题 ${part}` : part}
      </button> : part;
    }) : child}</Fragment>)}</>;
}

export function AgentInlineText({ text }: { text: string }) {
  return <AgentProse.Provider value><References>{text}</References></AgentProse.Provider>;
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

const heading = (Tag: 'h3' | 'h4' | 'h5' | 'h6') => ({ children }: { children?: ReactNode }) =>
  <Tag><References>{children}</References></Tag>;
const components: Components = {
  h1: heading('h3'), h2: heading('h4'), h3: heading('h5'),
  h4: heading('h6'), h5: heading('h6'), h6: heading('h6'),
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
  a: ({ href, children }) => <AgentProse.Provider value={false}><MessageReferenceContext.Provider value={null}>
    <IssueLinkContext.Provider value={null}>{href
      ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>}
    </IssueLinkContext.Provider></MessageReferenceContext.Provider></AgentProse.Provider>,
  img: ({ alt }) => <span>{alt}</span>,
};

const markdownPlugins = [remarkGfm];
export const DiscussionMessageText = memo(function DiscussionMessageText({ text, agentProse = false }: {
  text: string;
  agentProse?: boolean;
}) {
  return <div className="discussion-message-text message-markdown"><AgentProse.Provider value={agentProse}>
    <Markdown remarkPlugins={markdownPlugins} components={components}
      urlTransform={url => /^(https?:\/\/|mailto:)/i.test(url) ? url : ''}>{text}</Markdown>
  </AgentProse.Provider></div>;
});

export function MessageOriginal({ text, label = '展开完整发言', detailed = false }: {
  text: string;
  label?: string;
  detailed?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  return <details className="agent-message-details message-original" open={detailed || expanded}
    onToggle={event => { if (!detailed) setExpanded(event.currentTarget.open); }}>
    <summary>{label}</summary>
    {(detailed || expanded) && <DiscussionMessageText text={text} />}
  </details>;
}

function MessageNotes({ message, references, detailed }: { message: Message; references?: ReactNode; detailed: boolean }) {
  const sections = [
    ['归纳结果', message.agreements],
    ['暂定假设', message.assumptions],
    ['尚存分歧', message.disagreements],
    ['备选方案', message.alternatives],
    ['风险', message.risks],
  ] as const;
  const basis = { evidence: '已有证据', assumption: '假设', user_statement: '用户陈述', not_applicable: '不适用' };
  if (!references && !message.basis && !message.verification && !sections.some(([, values]) => values?.length)) return null;
  return <details className="agent-message-details" open={detailed || undefined}>
    <summary>查看引用与依据</summary>
    {references}
    {message.basis && <div className="reading-meta">判断依据：{basis[message.basis as keyof typeof basis] ?? message.basis}</div>}
    {sections.map(([label, values]) => values?.length ? <section className="agent-note" key={label}>
      <h4>{label}</h4>
      <ul>{values.map((value, index) => <li key={index}><DiscussionMessageText text={value} agentProse={!detailed} /></li>)}</ul>
    </section> : null)}
    {message.verification && <section className="agent-note"><h4>验证说明</h4>
      <DiscussionMessageText text={message.verification} agentProse={!detailed} />
    </section>}
  </details>;
}

export function AgentMessageText({ message, references, mode, important, structured = false }: {
  message: Message;
  references?: ReactNode;
  mode: DisplayMode;
  important: boolean;
  structured?: boolean;
}) {
  const detailed = mode === 'detailed';
  const summary = message.plain_summary?.trim();
  const distinctSummary = summary && summary !== message.text.trim() ? summary : undefined;
  const selected = useMemo(() => {
    if (detailed) return message.text;
    if (structured) return '';
    if (distinctSummary) return mode === 'compact' && !important ? messagePreview(distinctSummary, 240) : distinctSummary;
    return important ? message.text : messagePreview(message.text, mode === 'compact' ? 360 : 700);
  }, [detailed, distinctSummary, important, message.text, mode, structured]);
  const leadTitle = !detailed && distinctSummary && (
    message.kind === 'agenda' && message.role === 'host' ? '议题概览' :
    message.kind === 'statement' && message.role === 'product' ? '核心建议' :
    message.kind === 'statement' && message.role === 'architect' ? '架构建议' : undefined);
  return <>
    {selected && <div className="agent-reading-body" data-lead={!!distinctSummary && !detailed}>
      {leadTitle && <h3 className="agent-reading-title">{leadTitle}</h3>}
      <DiscussionMessageText text={selected} agentProse={!detailed} />
    </div>}
    {!detailed && distinctSummary && selected && selected !== distinctSummary &&
      <MessageOriginal text={distinctSummary} label="展开完整摘要" />}
    {!detailed && selected !== message.text &&
      <MessageOriginal text={message.text} label={structured ? '展开完整质疑发言' : undefined} />}
    {detailed && distinctSummary && <MessageOriginal text={distinctSummary} label="查看发言摘要" />}
    <MessageNotes message={message} references={references} detailed={detailed} />
  </>;
}
