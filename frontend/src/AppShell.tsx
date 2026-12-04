import { useLayoutEffect, useRef, useState } from 'react';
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
  const [preferredDraft, setPreferredDraft] = useState<string | null>(null);
  const shell = useRef<HTMLDivElement>(null);
  const position = useRef<{ thread: HTMLElement; sessionId: string | undefined; scrollTop: number } | null>(null);
  function navigate(next: WorkspaceStage) {
    if (stage === 'discussion' && next !== stage) {
      const thread = shell.current?.querySelector<HTMLElement>('#discussion-thread');
      if (thread) position.current = { thread, sessionId: thread.dataset.sessionId, scrollTop: thread.scrollTop };
    }
    setStage(next);
  }
  useLayoutEffect(() => {
    if (stage !== 'discussion' || !position.current) return;
    const { thread, sessionId, scrollTop } = position.current;
    position.current = null;
    if (thread.isConnected && thread.dataset.sessionId === sessionId) thread.scrollTop = scrollTop;
  }, [stage]);

  return <div ref={shell} className="shell workbench-shell flowstudio-shell" data-workbench-theme={theme}>
    <WorkspaceHeader stage={stage} onNavigate={next => { setPreferredDraft(null); navigate(next); }} />
    <DiscussionWorkspace stage={stage} openDiscussion={() => navigate('discussion')} openDemo={openDemo}
      preferredDraft={preferredDraft} openPlanning={draft => { setPreferredDraft(draft); navigate('planning'); }} />
  </div>;
}
