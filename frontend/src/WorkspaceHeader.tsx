import type { Project } from './ProjectContext';

export const workspaceLabels = {
  overview: '项目概览', discussion: '需求讨论', planning: '任务规划', execution: '开发执行',
  observation: '运行观测', delivery: '软件交付',
} as const;
export type WorkspaceStage = keyof typeof workspaceLabels;
export const projectPath = (id: string, stage: WorkspaceStage = 'overview') =>
  '/projects/' + encodeURIComponent(id) + (stage === 'overview' ? '' : '/' + stage);

export function WorkspaceHeader({ project, stage, overview }: { project: Project; stage: WorkspaceStage; overview: () => void }) {
  return <header className="workspace-header">
    <span className="workspace-header-project">{project.name}</span>
    <span aria-hidden="true">/</span><strong>{workspaceLabels[stage]}</strong>
    {stage !== 'overview' && <button type="button" onClick={overview}>项目概览</button>}
  </header>;
}
