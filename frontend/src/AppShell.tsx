import { useState } from 'react';
import { ProjectProvider } from './ProjectContext';
import { ThemeProvider, useTheme } from './ThemeProvider';
import { WorkspaceHeader, type WorkspaceStage } from './WorkspaceHeader';
import { DiscussionWorkspace } from './Workbench';
import './appShell.css';

export function AppShell({ openDemo }: { openDemo: () => void }) {
  return <ThemeProvider><ProjectProvider><Workspace openDemo={openDemo} /></ProjectProvider></ThemeProvider>;
}

function Workspace({ openDemo }: { openDemo: () => void }) {
  const { theme } = useTheme();
  const [stage, setStage] = useState<WorkspaceStage>('discussion');
  return <div className="shell workbench-shell flowstudio-shell" data-workbench-theme={theme}>
    <WorkspaceHeader stage={stage} onNavigate={setStage} />
    <DiscussionWorkspace stage={stage} openDiscussion={() => setStage('discussion')} openDemo={openDemo} />
  </div>;
}
