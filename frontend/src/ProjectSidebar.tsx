import type { ComponentProps } from 'react';
import { DiscussionSidebar } from './DiscussionSidebar';
import { useProject } from './ProjectContext';

export function ProjectSidebar(props: Omit<ComponentProps<typeof DiscussionSidebar>, 'projectId'>) {
  const { projectId } = useProject();
  return <DiscussionSidebar {...props} projectId={projectId} />;
}
