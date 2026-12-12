import { useRef, type KeyboardEvent } from 'react';
import { SidebarIcon } from './SidebarIcon';
import { projectPath, workspaceLabels, type WorkspaceStage } from './WorkspaceHeader';

const stages = [
  ['discussion', 'chat'], ['planning', 'workflow'], ['execution', 'terminal'],
  ['observation', 'pulse'], ['delivery', 'package'],
] as const;
type Active = WorkspaceStage | 'home' | 'settings';

export function GlobalNavigation({ projectId, active, expanded, toggle, navigate, chooseProject }: {
  projectId?: string; active: Active; expanded: boolean; toggle: () => void;
  navigate: (path: string) => void; chooseProject: (stage: WorkspaceStage) => void;
}) {
  const nav = useRef<HTMLElement>(null);
  function move(event: KeyboardEvent<HTMLElement>) {
    const commands = ['ArrowUp', 'ArrowDown', 'Home', 'End'];
    if (!commands.includes(event.key)) return;
    const items = Array.from(nav.current?.querySelectorAll<HTMLElement>('[data-nav-control]') ?? []);
    const index = items.indexOf(event.target as HTMLElement);
    if (index < 0 || !items.length) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 :
      (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
    items[next].focus();
  }
  function link(key: Active, label: string, icon: Parameters<typeof SidebarIcon>[0]['kind'], href: string) {
    return <a key={key} data-nav-control href={href} aria-current={active === key ? 'page' : undefined}
      aria-label={label} title={label} onClick={event => {
        if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        event.preventDefault();
        if (!projectId && key !== 'home' && key !== 'settings') chooseProject(key);
        else navigate(href);
      }}><SidebarIcon kind={icon} /><span>{label}</span></a>;
  }
  return <nav ref={nav} className="global-navigation" aria-label="全局功能" data-expanded={expanded} onKeyDown={move}>
    <div className="global-navigation-head"><SidebarIcon kind="brand" /><span>WorkFlow</span></div>
    <div className="global-navigation-main">
      {link('home', '项目首页', 'home', '/')}
      {stages.map(([key, icon]) => link(key, workspaceLabels[key], icon, projectId ? projectPath(projectId, key) : '/'))}
    </div>
    <div className="global-navigation-footer">
      <button type="button" data-nav-control aria-expanded={expanded} aria-label={expanded ? '收起功能栏' : '展开功能栏'}
        title={expanded ? '收起功能栏' : '展开功能栏'} onClick={toggle}>
        <SidebarIcon kind="panel" /><span>收起功能栏</span></button>
      {link('settings', '全局设置', 'settings', '/settings')}
    </div>
  </nav>;
}
