import { useCallback } from 'react';
import { useProject } from '../ProjectContext';
import { useWorkspaceState } from '../workspaceMemory';

export function useRunSelection() {
  const { projectId } = useProject();
  const key = 'workflow:selected-run:' + projectId;
  const [runId, update] = useWorkspaceState('run.selectedId', () => sessionStorage.getItem(key) ?? '');
  const setRunId = useCallback((id: string) => {
    if (id) sessionStorage.setItem(key, id);
    else sessionStorage.removeItem(key);
    update(id);
  }, [key, update]);
  return [runId, setRunId] as const;
}
