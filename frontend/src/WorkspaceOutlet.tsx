import { lazy, Suspense, useState } from 'react';
import { useTheme } from './ThemeProvider';
import { useProject } from './ProjectContext';
import { projectPath, workspaceLabels, type WorkspaceStage } from './WorkspaceHeader';
import { DiscussionWorkspace } from './Workbench';


const PlanningWorkspace = lazy(() => import('./PlanningWorkspace').then(module => ({ default: module.PlanningWorkspace })));
const ObservationWorkspace = lazy(() => import('./observation/ObservationWorkspace').then(module => ({ default: module.ObservationWorkspace })));
const ExecutionWorkspace = lazy(() => import('./execution/ExecutionWorkspace').then(module => ({ default: module.ExecutionWorkspace })));
const DeliveryWorkspace = lazy(() => import('./execution/DeliveryWorkspace').then(module => ({ default: module.DeliveryWorkspace })));
type Reference = { sid: string; draftId: string; requirementId?: string };

export function WorkspaceOutlet({ stage, navigate, openDemo }: {
  stage: WorkspaceStage; navigate: (path: string) => void; openDemo: () => void;
}) {
  const { theme } = useTheme();
  const { project } = useProject();
  const [reference, setReference] = useState<Reference | null>(null);
  const [preferredDraft, setPreferredDraft] = useState<string | null>(null);
  if (stage === 'discussion') return <div className="shell workbench-shell discussion-workspace-root" data-workbench-theme={theme}>
    <DiscussionWorkspace reference={reference} clearReference={() => setReference(null)}
      openDemo={openDemo} openPlanning={draft => { setPreferredDraft(draft); navigate(projectPath(project.id, 'planning')); }} />
  </div>;
  if (stage === 'planning') return <div className="project-view">
    <Suspense fallback={<p role="status">正在加载规划工作区…</p>}>
      <PlanningWorkspace preferredDraft={preferredDraft} clearPreferredDraft={() => setPreferredDraft(null)}
        openSpec={(sid, draftId, requirementId) => {
          setReference({ sid, draftId, requirementId }); navigate(projectPath(project.id, 'discussion'));
        }} />
    </Suspense>
  </div>;
  if (stage === 'execution') return <Suspense fallback={<p role="status">正在加载执行工作区…</p>}>
    <ExecutionWorkspace key={new URLSearchParams(location.search).get('plan') ?? ''} openPlanning={() => navigate(projectPath(project.id, 'planning'))} />
  </Suspense>;
  if (stage === 'observation') return <Suspense fallback={<p role="status">正在加载观测工作区…</p>}><ObservationWorkspace /></Suspense>;
  if (stage === 'overview') return <main className="project-overview">
    <h1>{project.name}</h1>{project.description && <p>{project.description}</p>}
    <p>当前阶段 · {workspaceLabels[project.stage]}</p>
    <button className="primary" onClick={() => navigate(projectPath(project.id, project.stage))}>继续开发</button>
  </main>;
  return <Suspense fallback={<p role="status">正在加载软件交付…</p>}>
    <DeliveryWorkspace key={project.id} openExecution={() => navigate(projectPath(project.id, 'execution'))} />
  </Suspense>;
}
