import { useState, type ReactNode } from 'react';
import { MiniMap, useReactFlow, type Viewport } from '@xyflow/react';
import { SidebarIcon } from '../SidebarIcon';

export function CanvasNavigation({ hand, placing, select, pan, before, children, remember }: {
  hand: boolean; placing?: boolean; select(): void; pan(): void; before?: ReactNode; children?: ReactNode;
  remember?(viewport: Viewport): void;
}) {
  const flow = useReactFlow();
  async function adjust(action: () => Promise<boolean>) {
    if (await action()) remember?.(flow.getViewport());
  }
  return <>
    {before}
    <button type="button" aria-label="选择" title="选择" aria-pressed={!hand && !placing} onClick={select}>↖</button>
    <button type="button" aria-label="平移" title="平移" aria-pressed={hand} onClick={pan}>✋︎</button>
    <span className="canvas-navigation-divider" aria-hidden="true" />
    <button type="button" aria-label="缩小" title="缩小" onClick={() => void adjust(() => flow.zoomOut())}><SidebarIcon kind="minus" /></button>
    <button type="button" aria-label="放大" title="放大" onClick={() => void adjust(() => flow.zoomIn())}><SidebarIcon kind="plus" /></button>
    <button type="button" aria-label="适配画布" title="适配画布" onClick={() => void adjust(() => flow.fitView({ padding: .16, maxZoom: 1 }))}>
      <SidebarIcon kind="panel" /></button>
    {children}
  </>;
}

export function CanvasMap({ theme }: { theme: 'light' | 'dark' }) {
  return <MiniMap pannable zoomable ariaLabel="画布小地图" className="planning-minimap"
    style={{ width: 124, height: 78 }} nodeColor={theme === 'dark' ? '#718297' : '#879bb4'} />;
}

export function useMiniMap() {
  const [visible, setVisible] = useState(true);
  return { visible, toggle: <button type="button" aria-label="小地图" title="小地图"
    aria-pressed={visible} onClick={() => setVisible(value => !value)}><SidebarIcon kind="workflow" /></button> };
}

export function readCanvasViewport(key: string, scope: string): Viewport | null {
  try {
    const value = JSON.parse(localStorage.getItem('flowstudio:workflow-viewport:' + key + ':' + scope) ?? 'null');
    return value && [value.x, value.y, value.zoom].every(Number.isFinite) && value.zoom > 0 ? value : null;
  } catch { return null; }
}

export function writeCanvasViewport(key: string, scope: string, viewport: Viewport | null) {
  try {
    const name = 'flowstudio:workflow-viewport:' + key + ':' + scope;
    if (viewport) localStorage.setItem(name, JSON.stringify(viewport));
    else localStorage.removeItem(name);
  } catch { /* The current layout remains usable when storage is unavailable. */ }
}
