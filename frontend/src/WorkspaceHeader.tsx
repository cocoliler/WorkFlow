export const workspaceLabels = {
  discussion: '讨论',
  planning: '规划',
  execution: '执行',
  delivery: '交付',
} as const;
export type WorkspaceStage = keyof typeof workspaceLabels;

export function WorkspaceHeader({ stage, onNavigate }: {
  stage: WorkspaceStage;
  onNavigate: (stage: WorkspaceStage) => void;
}) {
  return <header className="workspace-header">
    <nav aria-label="项目阶段">{(Object.keys(workspaceLabels) as WorkspaceStage[]).map(value =>
      <button key={value} type="button" aria-current={value === stage ? 'page' : undefined}
        onClick={() => onNavigate(value)}>{workspaceLabels[value]}</button>
    )}</nav>
  </header>;
}
