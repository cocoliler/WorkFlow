import { lazy, Suspense, useState } from 'react';
import { ContextSidebar } from './ContextSidebar';
import { paneCss, usePaneSize } from './PaneResize';
import { useTheme } from './ThemeProvider';
import { useProject } from './ProjectContext';
import { projectPath, workspaceLabels, type WorkspaceStage } from './WorkspaceHeader';
import { DiscussionWorkspace } from './Workbench';
import { useWorkspaceState } from './workspaceMemory';
import { ObservationWorkspace } from './observation/ObservationWorkspace';

const PlanningWorkspace = lazy(() => import('./PlanningWorkspace').then(module => ({ default: module.PlanningWorkspace })));
const ExecutionWorkspace = lazy(() => import('./execution/ExecutionWorkspace').then(module => ({ default: module.ExecutionWorkspace })));
type Reference = { sid: string; draftId: string; requirementId?: string };

const sections = {
  delivery: [
    ['构建历史', '暂无实际构建记录。'],
    ['交付物', '可验收的产物将在这里显示。'],
    ['验收结果', '完成执行并生成验收证据后，将在这里查看结果。'],
  ],
} as const;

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
    <ExecutionWorkspace key={project.id} openPlanning={() => navigate(projectPath(project.id, 'planning'))} />
  </Suspense>;
  if (stage === 'observation') return <ObservationWorkspace />;
  if (stage === 'overview') return <main className="project-overview">
    <h1>{project.name}</h1>{project.description && <p>{project.description}</p>}
    <p>当前阶段 · {workspaceLabels[project.stage]}</p>
    <button className="primary" onClick={() => navigate(projectPath(project.id, project.stage))}>继续开发</button>
  </main>;
  return <DeferredWorkspace key={stage} stage={stage} />;
}

function DeferredWorkspace({ stage }: { stage: keyof typeof sections }) {
  const [choice, choose] = useWorkspaceState('context.section.' + stage, () => 0);
  const [collapsed, setCollapsed] = useWorkspaceState('context.collapsed.' + stage, () => false);
  const size = usePaneSize('workflow.width.' + stage, 258, 220, 390, 'right');
  const [title, text] = sections[stage][choice] ?? sections[stage][0];
  return <div className={stage + '-workspace-root deferred-workspace'} data-collapsed={collapsed}
    style={paneCss('--context-width', size.width)}>
    <ContextSidebar label={workspaceLabels[stage] + '导航'} collapsed={collapsed} toggle={() => setCollapsed(!collapsed)}
      resize={size.handle('调整上下文侧栏宽度')}>
      <nav aria-label={workspaceLabels[stage] + '栏目'}>{sections[stage].map(([name], i) =>
        <button key={name} type="button" aria-current={choice === i ? 'page' : undefined} onClick={() => choose(i)}>{name}</button>)}</nav>
    </ContextSidebar>
    <main className="deferred-empty"><h1>{title}</h1><p>{text}</p></main>
  </div>;
}
