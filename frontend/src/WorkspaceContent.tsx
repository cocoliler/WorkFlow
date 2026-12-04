import { useRef, useState, type ReactNode } from 'react';
import { DeliveryInspector, ExecutionInspector, PlanningTaskInspector } from './InspectorPanel';
import { PlanningWorkspace } from './PlanningWorkspace';
import { SidebarIcon } from './SidebarIcon';
import { workspaceLabels, type WorkspaceStage } from './WorkspaceHeader';

const stages = {
  planning: { empty: '暂无计划。', Inspector: PlanningTaskInspector },
  execution: { empty: '暂无运行记录。', Inspector: ExecutionInspector },
  delivery: { empty: '暂无交付物。', Inspector: DeliveryInspector },
};

export function WorkspaceContent({ stage, specCollapsed, children }: {
  stage: WorkspaceStage;
  specCollapsed: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState<Partial<Record<WorkspaceStage, boolean>>>({});
  return <div className={`workspace live-workspace${specCollapsed ? ' spec-collapsed' : ''}`} data-workspace={stage}>
    {children}
    {stage !== 'discussion' && <StageContent key={stage} stage={stage} showInspector={!!open[stage]}
      setShowInspector={value => setOpen(current => ({ ...current, [stage]: value }))} />}
  </div>;
}

function StageContent({ stage, showInspector, setShowInspector }: {
  stage: Exclude<WorkspaceStage, 'discussion'>;
  showInspector: boolean;
  setShowInspector: (value: boolean) => void;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const { empty, Inspector } = stages[stage];
  return <div className="stage-workspace" data-inspector-open={showInspector}>
    <main className="stage-main">
      <header className="pane-title">
        <h1>{workspaceLabels[stage]}</h1>
        <button type="button" ref={trigger} className="quiet-control"
          aria-controls={showInspector ? 'workspace-inspector' : undefined}
          aria-expanded={showInspector} aria-label={showInspector ? '收起检查器' : '展开检查器'}
          onClick={() => setShowInspector(!showInspector)}><SidebarIcon kind="spec-panel" /></button>
      </header>
      {stage === 'planning' ? <PlanningWorkspace /> : <div className="stage-empty"><p>{empty}</p></div>}
    </main>
    {showInspector && <Inspector onClose={() => {
      setShowInspector(false);
      requestAnimationFrame(() => trigger.current?.focus());
    }} />}
  </div>;
}
