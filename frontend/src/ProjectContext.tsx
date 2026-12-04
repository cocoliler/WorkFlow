import { createContext, useContext, type ReactNode } from 'react';

export type Project = {
  id: string; name: string; description: string; created_at: string; updated_at: string;
  archived_at: string | null; stage: 'discussion' | 'planning' | 'execution' | 'delivery';
};

const ProjectContext = createContext<Project | null>(null);

export function ProjectProvider({ project, children }: { project: Project; children: ReactNode }) {
  return <ProjectContext.Provider value={project}>{children}</ProjectContext.Provider>;
}

export function useProject() {
  const project = useContext(ProjectContext);
  if (!project) throw new Error('ProjectProvider is required.');
  return { projectId: project.id, project };
}
