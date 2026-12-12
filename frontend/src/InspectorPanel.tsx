import { useId, type ComponentProps, type ReactNode } from 'react';
import { DiscussionSpec } from './DiscussionSpec';
import { SidebarIcon } from './SidebarIcon';

export function InspectorPanel({ title, onClose, children, resize }: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  resize?: ReactNode;
}) {
  const heading = useId();
  return <aside id="workspace-inspector" className="workspace-inspector" aria-labelledby={heading}>{resize}
    <header className="pane-title">
      <h2 id={heading}>{title}</h2>
      <button type="button" className="quiet-control" aria-label="关闭检查器" onClick={onClose}>
        <SidebarIcon kind="close" />
      </button>
    </header>
    <div className="workspace-inspector-body">{children}</div>
  </aside>;
}

export function DiscussionSpecInspector(props: ComponentProps<typeof DiscussionSpec>) {
  return <DiscussionSpec {...props} />;
}

type CloseProps = { onClose: () => void };
export function PlanningTaskInspector({ onClose, children }: CloseProps & { children?: ReactNode }) {
  return <InspectorPanel title="规划任务" onClose={onClose}>{children ?? <p>选择任务后可查看详情。</p>}</InspectorPanel>;
}
export function ExecutionInspector(props: CloseProps) {
  return <InspectorPanel title="执行详情" {...props}><p>选择运行后可查看详情。</p></InspectorPanel>;
}
export function DeliveryInspector(props: CloseProps) {
  return <InspectorPanel title="交付详情" {...props}><p>选择交付物后可查看详情。</p></InspectorPanel>;
}

export function InspectorRegion({ label, resize, children }: { label: string; resize?: ReactNode; children: ReactNode }) {
  return <div className="task-detail-column inspector-region" role="region" aria-label={label}>
    {resize}{children}
  </div>;
}
