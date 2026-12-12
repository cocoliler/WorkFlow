import type { ComponentProps } from 'react';

const paths = {
  home: 'm3 10 9-7 9 7v10h-6v-6H9v6H3z',
  workflow: 'M3 9h6v6H3zm12-6h6v6h-6zm0 12h6v6h-6zM9 12h3V6h3m-3 6v6h3',
  terminal: 'M3 5h18v14H3zM7 9l3 3-3 3m6 0h4',
  pulse: 'M3 12h4l3-6 4 12 3-6h4',
  package: 'M3 7l9-4 9 4v10l-9 4-9-4zM3 7l9 4 9-4m-9 4v10m-5-12 9-4',
  brand: 'M4 4h16v16H4zM4 10h7V4m4 9h2v4h-4',
  'spec-panel': 'M3 5h18v14H3zM15 5v14',
  file: 'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6',
  panel: 'M3 5h18v14H3zM9 5v14',
  search: 'M15.5 15.5 21 21M17.5 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Z',
  filter: 'M4 6h16M7 12h10m-7 6h4',
  plus: 'M12 5v14M5 12h14',
  chat: 'M6 18l-4 2 1.2-4.3A8 8 0 1 1 6 18Z',
  team: 'M15 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m15-6a4 4 0 0 1 4 4v2M12.5 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Zm4-4a4 4 0 0 1 0 8',
  settings: 'm10 3-.6 2.3-2 .9-2.1-1-2 3.5 1.8 1.6v2.4L3.3 14l2 3.5 2.1-1 2 .9.6 2.6h4l.6-2.6 2-.9 2.1 1 2-3.5-1.8-1.3v-2.4l1.8-1.6-2-3.5-2.1 1-2-.9L14 3zM14.5 11.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Z',
  tools: 'M4 7h16M4 17h16M9 4v6m6 4v6',
  chevron: 'm9 6 6 6-6 6',
  more: 'M4 12h.01M12 12h.01M20 12h.01',
  close: 'm6 6 12 12M18 6 6 18',
  clock: 'M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  progress: 'M12 3v3m0 12v3M3 12h3m12 0h3M5.6 5.6l2.1 2.1m8.6 8.6 2.1 2.1M5.6 18.4l2.1-2.1m8.6-8.6 2.1-2.1',
  check: 'm5 12 5 5L20 7',
  alert: 'M12 7v5m0 4h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  minus: 'M8 12h8M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  pause: 'M9 9v6m6-6v6M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
} as const;

export function SidebarIcon({ kind, ...props }: { kind: keyof typeof paths } & ComponentProps<'svg'>) {
  return <svg viewBox="0 0 24 24" className={`sidebar-icon sidebar-icon-${kind}`} aria-hidden="true" focusable="false"
    fill="none" stroke="currentColor" strokeWidth={kind === 'more' ? 3 : 1.65} strokeLinecap="round" strokeLinejoin="round" {...props}>
    <path d={paths[kind]} />
  </svg>;
}
