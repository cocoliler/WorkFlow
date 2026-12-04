import type { Project } from './ProjectContext';

export const workspaceLabels = {
  overview: '项目概览', discussion: '需求讨论', planning: '任务规划', execution: '开发执行',
  observation: '运行观测', delivery: '软件交付',
} as const;
export type WorkspaceStage = keyof typeof workspaceLabels;
export const projectPath = (id: string, stage: WorkspaceStage = 'overview') =>
  '/projects/' + encodeURIComponent(id) + (stage === 'overview' ? '' : '/' + stage);

export function WorkspaceHeader({ project, stage, projects, navigate, open }: {
  project: Project; stage: WorkspaceStage; projects: Project[];
  navigate: (path: string) => void; open: (project: Project) => void;
}) {
  return <header className="workspace-header">
    <button type="button" onClick={() => navigate('/')}>← 项目首页</button>
    <select aria-label="切换项目" value={project.id} onChange={event => {
      const next = projects.find(row => row.id === event.target.value);
      if (next) open(next);
    }}>
      {[project, ...projects.filter(row => row.id !== project.id)].map(row =>
        <option key={row.id} value={row.id}>{row.name}</option>)}
    </select>
    <nav aria-label="项目工作区">
      {(Object.entries(workspaceLabels) as [WorkspaceStage, string][]).map(([key, label]) =>
        <a key={key} href={projectPath(project.id, key)} aria-current={stage === key ? 'page' : undefined}
          onClick={event => { if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault(); navigate(projectPath(project.id, key)); }}>{label}</a>)}
    </nav>
  </header>;
}
