import { useEffect, useId, useRef, type ReactNode } from 'react';

export function WorkspaceDialog({ title, open, close, children, className }: {
  className?: string; title: string; open: boolean; close(): void; children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);
  return <dialog ref={ref} className={'planning-dialog' + (className ? ' ' + className : '')} aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); close(); }}>
    <header><h2 id={heading}>{title}</h2><button type="button" className="planning-quiet"
      onClick={close} aria-label={'关闭' + title}>×</button></header>
    {open && <div className="planning-dialog-body">{children}</div>}
  </dialog>;
}
