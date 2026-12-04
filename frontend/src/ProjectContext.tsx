import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { ApiError, api } from './apiClient';

type Project = { id: string; name: string };
type ProjectSelection = {
  projectId: string;
  project: Project | null;
  setProjectId: (id: string) => void;
  ensureProject: (name: string) => Promise<string>;
};
const projectKey = 'design-room.project';
const ProjectContext = createContext<ProjectSelection | null>(null);

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projectId, setId] = useState(() => {
    try { return localStorage.getItem(projectKey) ?? ''; }
    catch { return ''; }
  });
  const [project, setProject] = useState<Project | null>(null);
  const pending = useRef<{ name: string; key: string } | null>(null);

  const setProjectId = useCallback((id: string) => {
    setId(id);
    try {
      if (id) localStorage.setItem(projectKey, id);
      else localStorage.removeItem(projectKey);
    } catch { /* Keep the selection in this tab. */ }
  }, []);

  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    void api<Project>(`/projects/${encodeURIComponent(projectId)}`, undefined, undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setProject(result); })
      .catch(error => {
        if (!controller.signal.aborted && error instanceof ApiError && error.status === 404) setProjectId('');
      });
    return () => controller.abort();
  }, [projectId, setProjectId]);

  async function ensureProject(name: string) {
    if (projectId) return projectId;
    const normalized = name.trim();
    if (pending.current?.name !== normalized) pending.current = { name: normalized, key: crypto.randomUUID() };
    const result = await api<Project>('/projects', { name: normalized }, pending.current.key);
    pending.current = null;
    setProject(result);
    setProjectId(result.id);
    return result.id;
  }

  return <ProjectContext.Provider value={{
    projectId, project: project?.id === projectId ? project : null, setProjectId, ensureProject,
  }}>{children}</ProjectContext.Provider>;
}

export function useProject() {
  const project = useContext(ProjectContext);
  if (!project) throw new Error('ProjectProvider is required.');
  return project;
}
