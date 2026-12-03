import { useEffect, useId, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { LocalDiscussion, Session } from './discussions';
import { LocalDiscussionHistory } from './LocalDiscussionHistory';
import { SidebarIcon } from './SidebarIcon';
import { agentTeam, teamStatuses } from './sidebarModel';

const collapseKey = 'design-room.sidebar-collapsed';
const teamKey = 'design-room.team-collapsed';

function getPreference(key: string) {
  try { return localStorage.getItem(key) === 'true'; } catch { return false; }
}

function savePreference(key: string, value: boolean) {
  try { localStorage.setItem(key, String(value)); } catch { /* Applies for this tab. */ }
}

function visibleControl(control: HTMLElement) {
  if (!control.getClientRects().length) return false;
  for (let section = control.closest('details'); section; section = section.parentElement?.closest('details') ?? null) {
    if (!section.open && control !== section.querySelector(':scope > summary')) return false;
  }
  return true;
}

export function DiscussionSidebar({ projectId, activeId, activeDiscussion, draftName, session, roleLabels, statusLabels, busy,
  onOpen, onNew, onDelete, onAgent, settings, children }: {
  projectId: string;
  activeId: string | null;
  activeDiscussion?: LocalDiscussion;
  draftName?: string;
  session: Session | null;
  roleLabels: Record<string, string>;
  statusLabels: Record<string, string>;
  busy: boolean;
  onOpen: (discussion: LocalDiscussion) => void;
  onNew: () => void;
  onDelete: (discussion: LocalDiscussion) => Promise<void>;
  onAgent: (role: string) => void;
  settings: ReactNode;
  children?: ReactNode;
}) {
  const id = useId();
  const [collapsed, setCollapsed] = useState(() => getPreference(collapseKey));
  const [teamCollapsed, setTeamCollapsed] = useState(() => getPreference(teamKey));
  const [mobileOpen, setMobileOpen] = useState(false);
  const [searching, setSearching] = useState(false);
  const [query, setQuery] = useState('');
  const search = useRef<HTMLInputElement>(null);
  const searchButton = useRef<HTMLButtonElement>(null);
  const mobileToggle = useRef<HTMLButtonElement>(null);
  const mobileClose = useRef<HTMLButtonElement>(null);
  const members = session ? agentTeam(session) : [];
  const complete = members.filter(member => member.status === 'succeeded' || member.status === 'done').length;
  const showCount = members.length > 0 && members.every(member => Object.hasOwn(teamStatuses, member.status));

  function setDesktopCollapsed(value: boolean) {
    setCollapsed(value);
    savePreference(collapseKey, value);
  }

  function endSearch() {
    setSearching(false);
    setQuery('');
    searchButton.current?.focus();
  }

  function dismissMobile(restoreFocus = true) {
    setMobileOpen(false);
    if (restoreFocus) mobileToggle.current?.focus();
  }

  useEffect(() => {
    if (searching) search.current?.focus();
  }, [searching, collapsed]);

  useEffect(() => {
    if (mobileOpen) mobileClose.current?.focus();
  }, [mobileOpen]);

  return <div className="sidebar-slot" data-collapsed={collapsed} data-drawer-open={mobileOpen}
    onKeyDown={event => {
      if (event.defaultPrevented) return;
      if (event.key === 'Tab' && mobileOpen && mobileClose.current?.getClientRects().length) {
        const panel = mobileClose.current.closest('aside');
        const controls = [...(panel?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), summary, select:not(:disabled), textarea:not(:disabled)') ?? [])]
          .filter(visibleControl);
        const edge = event.shiftKey ? controls[0] : controls.at(-1);
        if (event.target === edge) {
          event.preventDefault();
          (event.shiftKey ? controls.at(-1) : controls[0])?.focus();
        }
      }
      if (event.key === 'Escape') {
        if (mobileOpen) dismissMobile();
        else if (searching) endSearch();
      }
    }}>
    <button ref={mobileToggle} type="button" className="quiet-control sidebar-mobile-trigger" title="会话与协作团队"
      aria-expanded={mobileOpen} aria-controls={id} onClick={() => setMobileOpen(!mobileOpen)}>
      <SidebarIcon kind="brand" />
    </button>
    {mobileOpen && <button className="sidebar-backdrop" type="button" aria-label="关闭会话侧栏" tabIndex={-1} onClick={() => dismissMobile()} />}
    <aside id={id} className="discussion-sidebar" aria-label="会话与协作团队">
      <header className="sidebar-header">
        <div className="sidebar-brand"><SidebarIcon kind="brand" /><span>FlowStudio</span></div>
        <div className="sidebar-header-actions">
          <button type="button" className="quiet-control sidebar-icon-button sidebar-desktop-toggle"
            title={collapsed ? '展开左侧栏' : '折叠左侧栏'} aria-label={collapsed ? '展开左侧栏' : '折叠左侧栏'}
            aria-expanded={!collapsed} aria-controls={`${id}-expanded`} onClick={() => setDesktopCollapsed(!collapsed)}>
            <SidebarIcon kind="panel" /><SidebarIcon kind="brand" />
          </button>
          <button ref={mobileClose} type="button" className="quiet-control sidebar-icon-button sidebar-close"
            title="收起会话侧栏" aria-label="收起会话侧栏" onClick={() => dismissMobile()}><SidebarIcon kind="close" /></button>
        </div>
      </header>
      <button type="button" className="sidebar-new" disabled={busy} aria-label="新建协作" title="新建协作" onClick={() => {
        if (mobileOpen) dismissMobile(false);
        onNew();
      }}><SidebarIcon kind="plus" /><span>新建协作</span></button>
      <button ref={searchButton} type="button" className="quiet-control sidebar-search-button" title="搜索会话"
        aria-label="搜索会话" aria-expanded={searching} aria-controls={`${id}-search`} onClick={() => {
          if (searching && (!collapsed || mobileOpen)) endSearch();
          else {
            setDesktopCollapsed(false);
            setSearching(true);
          }
        }}><SidebarIcon kind="search" /><span>搜索会话</span></button>
      <div className="sidebar-expanded" id={`${id}-expanded`}>
        <div className="sidebar-search" id={`${id}-search`} hidden={!searching}>
          <input ref={search} type="search" aria-label="搜索会话标题" placeholder="搜索会话…" value={query}
            onChange={event => setQuery(event.target.value)} onKeyDown={event => {
              if (event.key === 'Escape' && !event.nativeEvent.isComposing) { event.preventDefault(); endSearch(); }
            }} />
        </div>
        <LocalDiscussionHistory projectId={projectId} activeId={activeId} activeDiscussion={activeDiscussion} activeDraftName={draftName}
          labels={statusLabels} disabled={busy} query={query} onDelete={onDelete} onOpen={discussion => {
            onOpen(discussion);
            if (mobileOpen) dismissMobile();
          }} />
        <details className="sidebar-team" open={!teamCollapsed} onToggle={event => {
          const value = !event.currentTarget.open;
          setTeamCollapsed(value);
          savePreference(teamKey, value);
        }}>
          <summary><span><SidebarIcon kind="chevron" />协作团队</span>
            {showCount && <small title="本栏展示的当前角色任务，已完成或已发言计入完成">{complete}/{members.length} 已完成</small>}
          </summary>
          {session && ((session.status === 'clarifying' && session.waiting_for === 'user_input') || session.status === 'awaiting_confirmation')
            && <p className="sidebar-team-note"><SidebarIcon kind="pause" />{session.status === 'clarifying' ? '等待用户补充' : '等待用户审阅'}</p>}
          {members.length ? <ul aria-label="当前协作角色">{members.map(member => {
            const name = session?.directed_roles?.find(role => role.role === member.role)?.name ?? roleLabels[member.role] ?? member.role;
            const status = teamStatuses[member.status];
            return <li key={member.role}>
              <button type="button" className="sidebar-agent" aria-haspopup="dialog" aria-label={`查看${name}详情`} aria-description={status?.label} onClick={() => {
                if (mobileOpen) dismissMobile(false);
                onAgent(member.role);
              }}>
                <SidebarIcon kind="team" />
                <span className="sidebar-agent-name" title={name}>{name}</span>
                <span className="sidebar-agent-status" data-tone={status?.icon} title={status?.label}>
                  {status && <SidebarIcon kind={status.icon} />}{status?.label}
                </span>
              </button>
            </li>;
          })}</ul> : <p className="sidebar-team-note">{session ? '等待协作角色加入。' : '打开会话以查看协作团队。'}</p>}
        </details>
        {children && <details className="sidebar-settings">
          <summary><SidebarIcon kind="tools" />讨论工具</summary>{children}
        </details>}
      </div>
      <footer className="sidebar-footer">{settings}</footer>
    </aside>
  </div>;
}
