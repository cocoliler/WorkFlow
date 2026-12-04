import { createContext, useContext, type ReactNode } from 'react';
import type { Project } from './ProjectContext';
import { useProject } from './ProjectContext';

type Menu = { projects: Project[]; open: (project: Project) => void };
const Context = createContext<Menu | null>(null);

export function ContextSidebarProvider({ projects, open, children }: Menu & { children: ReactNode }) {
  return <Context.Provider value={{ projects, open }}>{children}</Context.Provider>;
}

export function ContextProjectPicker() {
  const { project } = useProject();
  const menu = useContext(Context);
  return <select className="context-project-picker" aria-label="切换项目" title={project.name} value={project.id}
    onChange={event => {
      const choice = menu?.projects.find(item => item.id === event.target.value);
      if (choice) menu?.open(choice);
      event.currentTarget.value = project.id;
    }}>
    {[project, ...((menu?.projects ?? []).filter(item => item.id !== project.id))].map(item =>
      <option key={item.id} value={item.id}>{item.name}</option>)}
  </select>;
}

export function ContextSidebar({ label, children, collapsed, toggle, resize }: {
  label: string; children: ReactNode; collapsed: boolean; toggle: () => void; resize?: ReactNode;
}) {
  return <aside className="context-sidebar workspace-sidebar" aria-label={label} data-collapsed={collapsed}>
    <div className="sidebar-heading">
      {!collapsed && <ContextProjectPicker />}
      <button type="button" className="sidebar-toggle" aria-label={collapsed ? '展开左栏' : '收起左栏'}
        aria-expanded={!collapsed} onClick={toggle}>{collapsed ? '›' : '‹'}</button>
    </div>
    <div className="sidebar-body context-sidebar-body" hidden={collapsed}>{children}</div>
    {!collapsed && resize}
  </aside>;
}
