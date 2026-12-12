import { useCallback } from 'react';
import { useProject } from '../ProjectContext';
import { useWorkspaceState } from '../workspaceMemory';

export function useRunSelection() {
  const { projectId } = useProject();
  const key = 'workflow:selected-run:' + projectId;
  const [runId, update] = useWorkspaceState('run.selectedId', () => {
    try { return sessionStorage.getItem(key) ?? ''; } catch { return ''; }
  });
  const setRunId = useCallback((id: string) => {
    update(id);
    try {
      if (id) sessionStorage.setItem(key, id);
      else sessionStorage.removeItem(key);
    } catch { /* The workspace retains selection in memory. */ }
  }, [key, update]);
  return [runId, setRunId] as const;
}
