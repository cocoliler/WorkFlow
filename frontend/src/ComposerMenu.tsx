import { useEffect, useId, useRef, useState } from 'react';
import type { ReactNode } from 'react';

type Icon = 'question' | 'analysis' | 'change' | 'plus' | 'chevron';
const paths: Record<Icon, string> = {
  question: 'M6 18l-4 2 1.2-4.3A8 8 0 1 1 6 18Z',
  analysis: 'M8 2H4a2 2 0 0 0-2 2v4m14-6h4a2 2 0 0 1 2 2v4m0 8v4a2 2 0 0 1-2 2h-4M2 16v4a2 2 0 0 0 2 2h4m9-5-2.6-2.6M15 11a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  change: 'm4 16-1 5 5-1L20 8l-4-4ZM14 6l4 4m-2-6 1-1a2.8 2.8 0 0 1 4 4l-1 1',
  plus: 'M12 5v14M5 12h14',
  chevron: 'm6 9 6 6 6-6',
};
export function ComposerIcon({ kind }: { kind: Icon }) {
  return <svg viewBox="0 0 24 24" className="composer-icon" aria-hidden="true" focusable="false"
    fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={paths[kind]} /></svg>;
}

export type Command = { id: string; label: string; note?: string; group?: string; icon?: Icon; selected?: boolean; danger?: boolean; run: () => void };

export function ComposerMenu({ label, trigger, commands, disabled, searchable, categorized, triggerRef, placement = 'above', className, title, boundary }: {
  label: string; trigger: ReactNode; commands: Command[]; disabled?: boolean; searchable?: boolean; categorized?: boolean;
  triggerRef?: React.RefObject<HTMLButtonElement | null>; placement?: 'above' | 'auto'; boundary?: string; className?: string; title?: string;
}) {
  const id = useId();
  const panel = useRef<HTMLDivElement>(null);
  const localAnchor = useRef<HTMLButtonElement>(null);
  const anchor = triggerRef ?? localAnchor;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<string>();
  const groups = [...new Set(commands.flatMap(command => command.group ? [command.group] : []))];
  const topLevel = categorized && category === undefined;
  const showSearch = searchable && !topLevel;
  const visibleCommands = commands.filter(command => (!categorized || command.group === category)
    && (!showSearch || `${command.group ?? ''} ${command.label}`.toLowerCase().includes(query.trim().toLowerCase())));

  function enterCategory(value?: string) {
    setCategory(value);
    setQuery('');
    requestAnimationFrame(() => (panel.current?.querySelector<HTMLInputElement>('input') ??
      panel.current?.querySelector<HTMLButtonElement>('button'))?.focus());
  }

  function close() {
    panel.current?.hidePopover();
    anchor.current?.focus({ preventScroll: true });
  }

  function place() {
    const box = anchor.current?.getBoundingClientRect();
    const list = panel.current;
    if (!box || !list || !list.matches(':popover-open')) return;
    const bounds = boundary && anchor.current?.closest(boundary)?.getBoundingClientRect();
    if (bounds) {
      // A native popover escapes overflow clipping. Keep it inside its scroll pane.
      const top = Math.max(0, bounds.top);
      const bottom = Math.min(window.innerHeight, bounds.bottom);
      const left = Math.max(0, bounds.left) + 8;
      const right = Math.min(window.innerWidth, bounds.right) - 8;
      const below = bottom - box.bottom - 6;
      const above = box.top - top - 6;
      if (!box.height || box.top < top || box.bottom > bottom || box.right <= left ||
          box.left >= right || right <= left || Math.max(above, below) < 36) {
        list.hidePopover();
        return;
      }
      list.style.maxWidth = (right - left) + 'px';
      const down = below >= list.scrollHeight + 2 || below >= above;
      list.style.maxHeight = Math.min(380, down ? below : above) + 'px';
      list.style.left = Math.max(left, Math.min(box.right, right) - list.offsetWidth) + 'px';
      list.style.top = (down ? box.bottom + 6 : box.top - 6 - list.offsetHeight) + 'px';
      return;
    }
    const left = placement === 'auto' ? box.right - list.offsetWidth : box.left;
    const top = placement === 'auto' && box.bottom + list.offsetHeight + 8 <= window.innerHeight
      ? box.bottom + 6 : box.top - list.offsetHeight - 8;
    list.style.left = `${Math.max(8, Math.min(left, window.innerWidth - list.offsetWidth - 8))}px`;
    list.style.top = `${Math.max(8, Math.min(top, window.innerHeight - list.offsetHeight - 8))}px`;
  }

  useEffect(() => {
    if (!open) return;
    const observer = new ResizeObserver(place);
    if (panel.current) observer.observe(panel.current);
    const pane = boundary && anchor.current?.closest(boundary);
    if (pane && anchor.current) {
      observer.observe(pane);
      observer.observe(anchor.current);
    }
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, boundary]);

  function toggle() {
    const list = panel.current;
    if (!list) return;
    if (list.matches(':popover-open')) return close();
    list.showPopover();
    place();
    if (!list.matches(':popover-open')) return;
    (list.querySelector<HTMLInputElement>('input') ?? list.querySelector<HTMLButtonElement>('button[aria-checked=true]') ??
      list.querySelector<HTMLButtonElement>('button'))?.focus();
  }

  return <><button ref={anchor} type="button" className={`quiet-control composer-command ${className ?? ''}`} aria-label={label} disabled={disabled}
    title={title ?? label} aria-expanded={open} aria-controls={id} aria-haspopup="menu" onClick={toggle}>{trigger}</button>
    <div ref={panel} id={id} popover="auto" className={`composer-pop ${placement === 'auto' ? 'anchored-menu' : ''}`} role="menu" aria-label={label}
      onToggle={event => {
        const shown = event.currentTarget.matches(':popover-open');
        setOpen(shown);
        if (!shown) { setQuery(''); setCategory(undefined); }
      }}
      onBlur={event => {
        const target = event.relatedTarget;
        if (target && !event.currentTarget.contains(target) && target !== anchor.current) panel.current?.hidePopover();
      }}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === 'Escape') { event.preventDefault(); close(); return; }
        const searching = event.target instanceof HTMLInputElement;
        if (searching && event.key === 'Enter') {
          event.preventDefault();
          event.currentTarget.querySelector<HTMLButtonElement>('[data-command]')?.click();
          return;
        }
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
        if (searching && ['Home', 'End'].includes(event.key)) return;
        const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button')];
        if (!buttons.length) return;
        event.preventDefault();
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
          (index < 0 ? (event.key === 'ArrowDown' ? 0 : buttons.length - 1) :
            (index + buttons.length + (event.key === 'ArrowDown' ? 1 : -1)) % buttons.length);
        buttons[next].focus();
      }}>
      {topLevel && groups.map(group => <button key={group} type="button" role="menuitem" onClick={() => enterCategory(group)}>
        <span>{group}</span><span className="composer-check" aria-hidden="true">›</span></button>)}
      {categorized && category && <button type="button" role="menuitem" onClick={() => enterCategory()}>‹ {category}</button>}
      {showSearch && <input className="composer-search" aria-label={category ? `搜索${category}` : '搜索上下文'} placeholder={category ? `搜索${category}…` : '搜索议题、条目或消息…'}
        value={query} onChange={event => { setQuery(event.target.value); event.currentTarget.closest('.composer-pop')?.scrollTo(0, 0); }} />}
      {!(topLevel ? groups.length : visibleCommands.length) && <small className="composer-no-results" role="status">没有匹配的上下文</small>}
      {visibleCommands.map((command, index) => <div key={command.id} role="none">
        {!categorized && command.group && visibleCommands[index - 1]?.group !== command.group && <small>{command.group}</small>}
        <button type="button" data-command role={command.selected === undefined ? 'menuitem' : 'menuitemradio'} aria-checked={command.selected}
          title={command.label} data-danger={command.danger || undefined} onClick={() => { close(); command.run(); }}>
          {command.icon && <ComposerIcon kind={command.icon} />}
          <span>{command.label}{command.note && <small>{command.note}</small>}</span>
          {command.selected && <span className="composer-check" aria-hidden="true">✓</span>}
        </button>
      </div>)}
    </div></>;
}
