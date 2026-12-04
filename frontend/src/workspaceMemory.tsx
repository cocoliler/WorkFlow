import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { useProject } from './ProjectContext';

type Memory = Map<string, unknown>;
const MemoryContext = createContext<Memory | null>(null);

export function WorkspaceMemoryProvider({ children }: { children: ReactNode }) {
  const memory = useRef<Memory>(new Map());
  return <MemoryContext.Provider value={memory.current}>{children}</MemoryContext.Provider>;
}
export function useWorkspaceMemory() {
  const memory = useContext(MemoryContext);
  if (!memory) throw new Error('WorkspaceMemoryProvider is required.');
  return memory;
}
export function useWorkspaceState<T>(key: string, initialize: () => T) {
  const { projectId } = useProject();
  const memory = useWorkspaceMemory();
  const slot = projectId + ':' + key;
  const [value, setValue] = useState<T>(() => memory.has(slot) ? memory.get(slot) as T : initialize());
  useLayoutEffect(() => { memory.set(slot, value); }, [slot, memory, value]);
  return [value, setValue] as const;
}
export function hasUnsavedPlan(memory: Memory, projectId?: string) {
  if (projectId) return memory.get(projectId + ':plan.dirty') === true;
  return [...memory].some(([key, value]) => key.endsWith(':plan.dirty') && value === true);
}
