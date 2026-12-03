import type { ComponentProps, ReactNode } from 'react';

export function ComposerEditor(props: ComponentProps<'textarea'>) {
  return <textarea rows={1} maxLength={8000} {...props} className="composer-text" />;
}

export function ComposerToolbar({ children, action }: { children: ReactNode; action: ReactNode }) {
  return <div className="composer-toolbar">
    <div className="composer-tools">{children}</div>
    {action}
  </div>;
}
