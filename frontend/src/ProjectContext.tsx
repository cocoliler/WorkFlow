import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { ApiError, api } from './apiClient';

type Project = { id: string; name: string };
type ProjectSelection = {
  projectId: string;
  project: Project | null;
  setProjectId: (id: string) => void;
  projectUnavailable: boolean;
  forgetProject: (id: string) => boolean;
  ensureProject: (name: string) => Promise<string | null>;
};
const projectKey = 'design-room.project';
const ProjectContext = createContext<ProjectSelection | null>(null);

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projectId, setId] = useState(() => {
    try { return localStorage.getItem(projectKey) ?? ''; }
    catch { return ''; }
  });
  const [project, setProject] = useState<Project | null>(null);
  const [projectUnavailable, setProjectUnavailable] = useState(false);
  const selectedId = useRef(projectId);
  const pending = useRef<{ name: string; key: string } | null>(null);

  const setProjectId = useCallback((id: string) => {
    if (selectedId.current === id) return;
    selectedId.current = id;
    setId(id);
    setProjectUnavailable(false);
    try {
      if (id) localStorage.setItem(projectKey, id);
      else localStorage.removeItem(projectKey);
    } catch { /* Keep the selection in this tab. */ }
  }, []);

  const forgetProject = useCallback((id: string) => {
    if (selectedId.current !== id) return false;
    setProjectId('');
    setProject(null);
    setProjectUnavailable(true);
    return true;
  }, [setProjectId]);

  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    void api<Project>(`/projects/${encodeURIComponent(projectId)}`, undefined, undefined, controller.signal)
      .then(result => {
        if (!controller.signal.aborted && selectedId.current === projectId) setProject(result);
      })
      .catch(error => {
        if (!controller.signal.aborted && error instanceof ApiError && error.status === 404) forgetProject(projectId);
      });
    return () => controller.abort();
  }, [projectId, forgetProject]);

  async function ensureProject(name: string) {
    const id = selectedId.current;
    if (id) {
      try {
        const current = await api<Project>(`/projects/${encodeURIComponent(id)}`);
        if (selectedId.current !== id) return null;
        setProject(current);
        return current.id;
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) throw error;
        forgetProject(id);
        return null;
      }
    }
    const normalized = name.trim();
    if (!normalized) return null;
    if (pending.current?.name !== normalized) pending.current = { name: normalized, key: crypto.randomUUID() };
    const result = await api<Project>('/projects', { name: normalized }, pending.current.key);
    pending.current = null;
    setProject(result);
    setProjectId(result.id);
    return result.id;
  }

  return <ProjectContext.Provider value={{
    projectId, project: project?.id === projectId ? project : null, setProjectId, projectUnavailable,
    forgetProject, ensureProject,
  }}>{children}</ProjectContext.Provider>;
}

export function useProject() {
  const project = useContext(ProjectContext);
  if (!project) throw new Error('ProjectProvider is required.');
  return project;
}
