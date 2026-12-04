import type { ReactNode } from 'react';

export function WorkspaceContent({ specCollapsed, children }: { specCollapsed: boolean; children: ReactNode }) {
  return <div className={`workspace live-workspace${specCollapsed ? ' spec-collapsed' : ''}`} data-workspace="discussion">
    {children}
  </div>;
}
