import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, ReactNode, RefObject } from 'react';
import type { DirectedRole, Message, UserInteractionType } from './discussions';
import { composerMode, directedLabels, matchingRoles, mentionAt, nextOption } from './directedInteractions';

import { ComposerEditor, ComposerToolbar } from './ComposerParts';
import { ComposerIcon, ComposerMenu } from './ComposerMenu';

import { DiscussionAvatar } from './DiscussionAvatar';

type Props = {
  composer: RefObject<HTMLTextAreaElement | null>;
  text: string;
  setText: (text: string) => void;
  mode: UserInteractionType;
  setMode: (mode: UserInteractionType) => void;
  roles: DirectedRole[];
  selectedRole?: DirectedRole;
  selectRole: (role: string) => void;
  clearRole: () => void;
  reply: Message | undefined;
  clearReply: () => void;
  locate: (seq: number) => void;
  canSend: boolean;
  busy: boolean;
  analyzingChange?: boolean;
  helper?: string;
  fields?: ReactNode; chips?: ReactNode;
  controls: ReactNode;
  modeOptions?: ReactNode;
  describedBy?: string;
};

export function AgentComposer({
  composer, text, setText, mode, setMode, roles, selectedRole, selectRole, clearRole,
  reply, clearReply, locate, canSend, busy, analyzingChange, helper, fields, chips, controls, modeOptions, describedBy,
}: Props) {
  const [picker, setPicker] = useState<'mention' | 'search' | null>(null);
  const [search, setSearch] = useState('');
  const [caret, setCaret] = useState(0);
  const [active, setActive] = useState(0);
  const area = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const choices = useRef<HTMLUListElement>(null);
  const composing = useRef(false);
  const ids = useId();
  const mention = picker === 'mention' ? mentionAt(text, caret) : null;
  const roleMatches = matchingRoles(roles, mention?.query ?? search);
  const activeIndex = Math.min(active, roleMatches.length - 1);
  const isDirected = Object.hasOwn(directedLabels, mode);
  const isQuestion = mode === 'question' || mode === 'ask_agent';
  const changing = mode === 'requirement_change';
  const canPickRole = roles.length > 0 && !changing;
  const open = !!picker && canPickRole;
  const label = isQuestion ? '设计提问' : changing ? '需求变更' : '专项问题';
  const sendLabel = isQuestion ? '发送提问' : changing ? (analyzingChange ? '分析需求变更' : '提交需求变更') : '提交专项';
  const mainMode = composerMode(mode);
  const modeLabel = {question:'提问', analysis:'专业分析', change:'修改需求'}[mainMode];

  useLayoutEffect(() => {
    const popup = panel.current;
    const anchor = area.current;
    if (!open || !popup || !anchor) return;
    popup.showPopover();
    function place() {
      if (!popup || !anchor) return;
      const box = anchor.getBoundingClientRect();
      popup.style.width = `${Math.min(360, Math.max(1, box.width))}px`;
      const left = Math.min(box.left, window.innerWidth - popup.offsetWidth - 8);
      const above = box.top - popup.offsetHeight - 9;
      popup.style.left = `${Math.max(8, left)}px`;
      popup.style.top = `${above >= 8 ? above : Math.max(8, Math.min(box.bottom + 9, window.innerHeight - popup.offsetHeight - 8))}px`;
    }
    place();
    const bounds = new ResizeObserver(place);
    bounds.observe(popup);
    bounds.observe(anchor);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      bounds.disconnect();
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
      if (popup.matches(':popover-open')) popup.hidePopover();
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    if (picker === 'search') input.current?.focus();
    const dismiss = (event: Event) => {
      if (event.target instanceof Node && !area.current?.contains(event.target)) setPicker(null);
    };
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('focusin', dismiss);
    return () => {
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('focusin', dismiss);
    };
  }, [open, picker]);

  useEffect(() => {
    if (open) choices.current?.children[activeIndex]?.scrollIntoView({ block: 'nearest' });
  }, [open, activeIndex]);

  function updateText(value: string, position: number) {
    setText(value);
    setCaret(position);
    if (composing.current || !canPickRole) return;
    setPicker(mentionAt(value, position) ? 'mention' : null);
    setActive(0);
  }

  function searchRoles() {
    setSearch('');
    setActive(0);
    setPicker('search');
  }

  function choose(role: string) {
    setPicker(null);
    if (mention) {
      setText(text.slice(0, mention.start) + text.slice(mention.end));
      requestAnimationFrame(() => composer.current?.setSelectionRange(mention.start, mention.start));
    }
    selectRole(role);
    composer.current?.focus({ preventScroll: true });
  }

  function closePicker() {
    setPicker(null);
    if (picker === 'search') trigger.current?.focus();
    else composer.current?.focus({ preventScroll: true });
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement | HTMLInputElement>) {
    if (event.nativeEvent.isComposing || composing.current || event.keyCode === 229) return;
    if (open) {
      if (event.key === 'Escape') {
        event.preventDefault();
        closePicker();
      } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        setActive(nextOption(activeIndex, event.key === 'ArrowDown' ? 1 : -1, roleMatches.length));
      } else if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        if (roleMatches[activeIndex]) choose(roleMatches[activeIndex].role);
      }
    } else if (event.key === 'Enter' && !event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey) {
      event.preventDefault();
      if (canSend && text.trim() && !busy) event.currentTarget.form?.requestSubmit();
    }
  }

  const activeId = activeIndex >= 0 ? `${ids}-option-${activeIndex}` : undefined;
  return <div className="agent-composer" ref={area}>
    {(reply || selectedRole || chips) && <div className="composer-contextline">
      {selectedRole && <button className="composer-chip" type="button" title={`移除${selectedRole.name}`}
        aria-label={`移除目标 ${selectedRole.name}`} disabled={busy}
        onClick={() => { clearRole(); composer.current?.focus({ preventScroll: true }); }}>
        <DiscussionAvatar role={selectedRole.role} /><span>@{selectedRole.name}</span><span aria-hidden="true">×</span>
      </button>}
      {chips}
      {reply && <div className="composer-quote">
        <button className="quiet-control" type="button" onClick={() => locate(reply.seq)} title="定位原消息">
          <span>回复 #{reply.seq}</span><span>{reply.plain_summary || reply.text}</span>
        </button>
        <button className="quiet-control" type="button" aria-label="移除消息引用" title="移除消息引用"
          disabled={busy} onClick={() => { clearReply(); composer.current?.focus({ preventScroll: true }); }}>×</button>
      </div>}
    </div>}
    <ComposerEditor ref={composer} aria-label={label} aria-describedby={describedBy}
      aria-controls={open && picker === 'mention' ? `${ids}-roles` : undefined}
      aria-autocomplete={open && picker === 'mention' ? 'list' : undefined}
      aria-activedescendant={open && picker === 'mention' ? activeId : undefined}
      placeholder={changing ? '描述你希望修改的需求…' : isQuestion ? '提问或补充讨论…' : '说明希望分析的问题…'}
      value={text} required readOnly={busy} onKeyDown={onKeyDown}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={(event) => {
        composing.current = false;
        updateText(event.currentTarget.value, event.currentTarget.selectionStart);
      }}
      onChange={(event) => updateText(event.target.value, event.target.selectionStart)} />

    {fields}
    {helper && <p className="composer-impact">{helper}</p>}
    <ComposerToolbar action={<button className="primary composer-send" type="submit" aria-label={sendLabel} title={`${sendLabel}（Enter）`}
        disabled={busy || !text.trim() || !canSend || open}><span aria-hidden="true">↑</span></button>}>
      {controls}
      {!changing && <button type="button" ref={trigger} className="quiet-control composer-mention"
        aria-label="选择 Agent" title={canPickRole ? '选择 Agent' : '当前会话暂无可选 Agent'}
        aria-expanded={open} aria-controls={open ? `${ids}-roles` : undefined}
        aria-haspopup="listbox" disabled={busy || !canPickRole} onClick={() => open ? setPicker(null) : searchRoles()}>@</button>}
      <ComposerMenu label="交互模式" disabled={busy} trigger={<><ComposerIcon kind={mainMode} />{modeLabel}<ComposerIcon kind="chevron" /></>} commands={[
        { id: 'question', label: '提问', icon: 'question', note: '普通交流或向指定专家提问', selected: isQuestion, run: () => setMode('question') },
        { id: 'analysis', label: '专业分析', icon: 'analysis', note: '深入研究、比较与第二意见', selected: mainMode === 'analysis',
          run: () => setMode(selectedRole ? 'focused_analysis' : 'team_delegation') },
        { id: 'change', label: '修改需求', icon: 'change', note: '调整项目目标或范围', selected: changing, run: () => setMode('requirement_change') },
      ]} />
      {mainMode === 'analysis' && <ComposerMenu label="分析方式" disabled={busy}
        trigger={<>{mode === 'request_second_opinion' ? '第二意见' : mode === 'compare_options' ? '比较方案'
          : mode === 'team_delegation' ? '主持人分派' : '深入分析'}<ComposerIcon kind="chevron" /></>} commands={[
        {id:'deep', label:'深入分析', selected: mode === 'focused_analysis', run: () => setMode('focused_analysis')},
        {id:'compare', label:'比较方案', selected: mode === 'compare_options', run: () => setMode('compare_options')},
        {id:'other', label:'第二意见', note: '请另一位专家复核原发言', selected: mode === 'request_second_opinion', run: () => setMode('request_second_opinion')},
        {id:'delegate', label:'主持人分派', note: '由主持人为这项任务选择一位专家', selected: mode === 'team_delegation', run: () => setMode('team_delegation')},
      ]} />}
      {modeOptions}
    </ComposerToolbar>
    {open && <div className="agent-picker" popover="manual" ref={panel}>
      <div className="agent-picker-head">
        <span aria-hidden="true" className="agent-picker-search-icon">⌕</span>
        {picker === 'search' ? <input ref={input} role="combobox" aria-label="搜索 Agent" aria-expanded="true"
          aria-controls={`${ids}-roles`} aria-autocomplete="list" aria-activedescendant={activeId}
          placeholder="搜索 Agent…" value={search} onKeyDown={onKeyDown}
          onChange={(event) => { setSearch(event.target.value); setActive(0); }} />
          : <span className="agent-picker-query">{mention?.query ? `搜索「${mention.query}」` : '搜索 Agent'}</span>}
        <button type="button" className="quiet-control" aria-label="关闭角色选择" title="关闭角色选择"
          onClick={closePicker}>×</button>
      </div>
      <div className="agent-picker-section">{mode === 'request_second_opinion' ? '其他可调用专家' : '当前会话可联系的角色'}</div>
      <ul ref={choices} id={`${ids}-roles`} role="listbox" aria-label="可联系的 Agent">
        {roleMatches.map((role, index) => <li key={role.role} id={`${ids}-option-${index}`} role="option"
          aria-selected={index === activeIndex} onPointerMove={(event) => {
            if (event.pointerType === 'mouse') setActive(index);
          }} onMouseDown={(event) => event.preventDefault()} onClick={() => choose(role.role)}>
          <DiscussionAvatar role={role.role} />
          <span className="agent-picker-identity"><strong>{role.name}</strong><small>{role.description}</small></span>
          {role.status === 'running' && <small>执行中</small>}
        </li>)}
      </ul>
      {!roleMatches.length && <p role="status">没有匹配的角色</p>}
      <div className="agent-picker-hints"><span>↑ ↓ 选择</span><span>Enter 确认</span><span>Esc 关闭</span></div>
    </div>}
  </div>;
}
