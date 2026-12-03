import { createContext, useCallback, useContext, useState, type ReactNode } from 'react';

const projectKey = 'design-room.project';
const ProjectContext = createContext<{ projectId: string; setProjectId: (id: string, remember?: boolean) => void } | null>(null);

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projectId, setId] = useState(() => {
    try { return localStorage.getItem(projectKey) ?? crypto.randomUUID(); }
    catch { return crypto.randomUUID(); }
  });
  const setProjectId = useCallback((id: string, remember = true) => {
    setId(id);
    if (!remember) return;
    try { localStorage.setItem(projectKey, id); } catch { /* Keep the selection in this tab. */ }
  }, []);
  return <ProjectContext.Provider value={{ projectId, setProjectId }}>{children}</ProjectContext.Provider>;
}

export function useProject() {
  const project = useContext(ProjectContext);
  if (!project) throw new Error('ProjectProvider is required.');
  return project;
}
