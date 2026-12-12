import type { CSSProperties, ReactNode } from 'react';

export function WorkspaceContent({ specCollapsed, children, style }: { specCollapsed: boolean; children: ReactNode; style?: CSSProperties }) {
  return <div className={`workspace live-workspace${specCollapsed ? ' spec-collapsed' : ''}`} data-workspace="discussion" style={style}>
    {children}
  </div>;
}
