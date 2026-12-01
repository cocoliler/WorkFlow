import { useRef, useState } from 'react';
import type { Requirement, Finding, Message } from './discussions';

import { ComposerMenu } from './ComposerMenu';
import { SidebarIcon } from './SidebarIcon';
import { ReviewFindings } from './ReviewFindings';
import { useRevisionNotes, type NoteScope } from './specRevisionNotes';

const priorities = { must: '必须', should: '建议', could: '可选' };
const kinds = { functional: '功能需求', nonfunctional: '非功能需求' };

export function SpecRequirements({ items, findings, highlighted, locate, scope, current, messages, roleLabels, readError, ask, collect, revisionLength }: {
  scope: NoteScope; current: boolean; messages: Message[]; roleLabels: Record<string, string>; readError: string;
  ask?: (id: string) => void; collect?: (comments: string) => void; revisionLength: number;
  items: Requirement[]; findings: Finding[]; highlighted: string | null; locate: (seq: number) => void;
}) {
  const [query, search] = useState('');
  const [priority, setPriority] = useState<keyof typeof priorities | ''>('');
  const [kind, setKind] = useState<keyof typeof kinds | ''>('');
  const searchField = useRef<HTMLInputElement>(null);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const { notes, update, clear, warning } = useRevisionNotes(scope);
  const [editing, setEditing] = useState<string | null>(null);
  const [comment, setComment] = useState('');
  const [copyStatus, setCopyStatus] = useState('');
  const summary = notes.map(n => n.requirement_id + ' · ' + n.comment).join('\n');
  const tooLong = summary.length + revisionLength + (revisionLength ? 2 : 0) > 8000;
  function startNote(id: string) {
    setEditing(id);
    setComment(notes.find(n => n.requirement_id === id)?.comment ?? '');
  }
  const needle = query.trim().toLowerCase();
  const activeFilters = Number(!!priority) + Number(!!kind);
  const narrowed = !!needle || activeFilters > 0;
  function clearSearch() {
    search('');
    searchField.current?.focus();
  }
  function resetSearch() {
    setPriority('');
    setKind('');
    clearSearch();
  }
  const visible = items.filter(item => (!priority || item.priority === priority) && (!kind || item.kind === kind)
    && (item.id.toLowerCase().includes(needle) || item.text.toLowerCase().includes(needle)));
  const expandable = visible.filter(item => item.acceptance_criteria?.length);
  const allOpen = expandable.length > 0 && expandable.every(item => expanded.has(item.id));
  function expand(ids: string[], open: boolean) {
    setExpanded(previous => {
      const next = new Set(previous);
      for (const id of ids) {
        if (open) next.add(id);
        else next.delete(id);
      }
      return next;
    });
  }
  return <div className="spec-req-list">
    {!current && <p className="spec-readonly">此版本只读。追问和正式修订需切换到当前有效版本。</p>}
    {warning && <p role="alert">{warning}</p>}
    {notes.length > 0 && <details className="spec-notes" open><summary>待提交修订意见 · {notes.length}</summary>
      <ul>{notes.map(note => <li key={note.requirement_id}><strong>{note.requirement_id}</strong> {note.comment}
        {current && <><button onClick={() => startNote(note.requirement_id)}>编辑</button>
          <button onClick={() => { update(note.requirement_id, ''); if (editing === note.requirement_id) setEditing(null); }}>移除</button></>}</li>)}</ul>
      <button disabled={!current || !collect || tooLong || !!editing} onClick={() => { collect?.(summary); clear(); }}>汇总到修订输入框</button>
      {tooLong && <small>合并后超过修订理由的 8000 字限制，请精简意见。</small>}
      {current && !collect && <small>当前暂不能提交正式修订。</small>}
    </details>}
    {current && editing && <form className="spec-note-editor" onSubmit={event => {
      event.preventDefault(); if (comment.trim()) { update(editing, comment); setEditing(null); }
    }}><label>{editing} · 修订意见<textarea autoFocus required maxLength={8000} value={comment} onChange={e => setComment(e.target.value)} /></label>
      <button disabled={!comment.trim()}>暂存意见</button><button type="button" onClick={() => setEditing(null)}>取消</button></form>}
    {copyStatus && <small role="status">{copyStatus}</small>}
    <div className="spec-search-tools" role="search" aria-label="查找当前规格的需求">
      <div className="spec-search-field">
        <SidebarIcon kind="search" />
        <input ref={searchField} type="search" aria-label="搜索需求 ID 或正文" placeholder="搜索需求…" value={query}
          onChange={event => search(event.target.value)}
          onKeyDown={event => {
            if (event.key !== 'Escape' || event.nativeEvent.isComposing || event.keyCode === 229 || !query) return;
            event.preventDefault();
            event.stopPropagation();
            clearSearch();
          }} />
        {query && <button type="button" aria-label="清除搜索" title="清除搜索" onClick={clearSearch}><SidebarIcon kind="close" /></button>}
      </div>
      <ComposerMenu label={activeFilters ? `筛选需求，已选 ${activeFilters} 项` : '筛选需求'} title="筛选需求"
        placement="auto" className="spec-filter-trigger" trigger={<><SidebarIcon kind="filter" />筛选{activeFilters > 0 && <span>{activeFilters}</span>}</>}
        commands={[
          { id: 'priority-all', group: '优先级', label: '全部优先级', selected: !priority, run: () => setPriority('') },
          ...(Object.keys(priorities) as (keyof typeof priorities)[]).map(value => ({
            id: value, group: '优先级', label: priorities[value], selected: priority === value, run: () => setPriority(value),
          })),
          { id: 'kind-all', group: '需求类型', label: '全部类型', selected: !kind, run: () => setKind('') },
          ...(Object.keys(kinds) as (keyof typeof kinds)[]).map(value => ({
            id: value, group: '需求类型', label: kinds[value], selected: kind === value, run: () => setKind(value),
          })),
        ]} />
    </div>
    {!!activeFilters && <div className="spec-active-filters" aria-label="已应用的筛选">
      {priority && <button type="button" onClick={() => { setPriority(''); searchField.current?.focus(); }}
        aria-label={`移除优先级筛选：${priorities[priority]}`}>{priorities[priority]} <SidebarIcon kind="close" /></button>}
      {kind && <button type="button" onClick={() => { setKind(''); searchField.current?.focus(); }}
        aria-label={`移除需求类型筛选：${kinds[kind]}`}>{kinds[kind]} <SidebarIcon kind="close" /></button>}
    </div>}
    <div className="spec-list-count"><span role="status">{narrowed ? `${visible.length} / ` : ''}{items.length} 项需求</span>
      {!!expandable.length && <button type="button" onClick={() => expand(expandable.map(item => item.id), !allOpen)}>
        {allOpen ? '全部折叠' : '全部展开'}</button>}</div>
    {!visible.length && <div className="spec-search-empty">
      <p>{items.length ? '没有匹配的需求' : '此版本没有需求条目'}</p>
      {narrowed && <button type="button" onClick={resetSearch}>重置搜索和筛选</button>}
    </div>}
    {visible.map(item => {
      const criteria = item.acceptance_criteria ?? [];
      const sources = item.source_seqs ?? [];
      const index = items.indexOf(item);
      const related = findings.filter(finding => finding.target_item === item.id ||
        [finding.target_item, finding.path].some(path => path?.split('/')[1] === 'requirements' && path.split('/')[2] === String(index)));
      return <section key={item.id} id={'live-requirement-' + item.id} tabIndex={-1} data-highlight={highlighted === item.id || undefined}>
        <header><strong>{item.id}</strong>{item.priority && <span>{priorities[item.priority] ?? item.priority}</span>}
          {item.kind && <span>{kinds[item.kind] ?? item.kind}</span>}
          <div className="spec-row-actions">
            <button disabled={!current || !ask} title={current && !ask ? '当前暂不能定向提问' : '在讨论输入框中选择专家'} onClick={() => ask?.(item.id)}>追问</button>
            <button disabled={!current} onClick={() => startNote(item.id)}>修订意见</button>
            <button onClick={async () => { try { await navigator.clipboard.writeText(item.id + ' · ' + item.text); setCopyStatus('已复制 ' + item.id); }
              catch { setCopyStatus('无法访问剪贴板，请选中正文复制。'); } }}>复制</button>
          </div></header>
        <p>{item.text}</p>
        <div className="spec-req-meta">
          {criteria.length ? <button aria-expanded={expanded.has(item.id)} onClick={() => expand([item.id], !expanded.has(item.id))}>
            {expanded.has(item.id) ? '▾' : '▸'} 验收条件 {criteria.length}</button> : <span>验收条件 0</span>}
          {related.length ? <details><summary>评审意见 {related.length}</summary><ReviewFindings findings={related} /></details> : <span>评审意见 0</span>}
        </div>
        {expanded.has(item.id) && <ul>{criteria.map((line, i) => <li key={i}>{line}</li>)}</ul>}
        {sources.length ? <details className="spec-row-sources"><summary>来源 {sources.length}</summary>
          {sources.map(seq => {
            const message = messages.find(m => m.seq === seq);
            if (!message) return <p key={seq} role="status">#{seq} · {readError || '当前消息记录中未找到该来源。'}</p>;
            return <div key={seq} className="spec-evidence"><button onClick={() => locate(seq)} aria-label={'定位来源消息 ' + seq}>
              #{seq} · {roleLabels[message.role] ?? message.role} ↗</button>
              <p>{message.text.slice(0, 160)}{message.text.length > 160 && '…'}</p>
              {message.text.length > 160 && <details><summary>完整消息</summary><p>{message.text}</p></details>}
            </div>;
          })}
        </details> : <small>来源 0</small>}
      </section>;
    })}
  </div>;
}
