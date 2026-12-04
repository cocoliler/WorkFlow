import { useEffect, useRef, useState, type CSSProperties } from 'react';

const viewport = () => window.innerWidth;
export function usePaneSize(key: string, initial: number, min: number, max: number, edge: 'left' | 'right') {
  const [windowWidth, setWindowWidth] = useState(viewport);
  const cap = Math.max(min, Math.min(max, Math.floor(windowWidth * 0.33)));
  const clamp = (value: number) => Math.round(Math.max(min, Math.min(cap, value)));
  const [stored, setStored] = useState(() => {
    try { return Number(localStorage.getItem(key)) || initial; } catch { return initial; }
  });
  const [preview, setPreview] = useState<number | null>(null);
  const drag = useRef<{ x: number; value: number } | null>(null);
  useEffect(() => {
    const resize = () => setWindowWidth(viewport());
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, []);
  function persist(value: number) {
    const next = clamp(value);
    setStored(next);
    try { localStorage.setItem(key, String(next)); } catch { /* Applies to this window. */ }
  }
  const width = clamp(preview ?? stored);
  const direction = edge === 'right' ? 1 : -1;
  function handle(label: string) {
    return <div role="separator" tabIndex={0} aria-label={label} aria-orientation="vertical"
      aria-valuemin={min} aria-valuemax={cap} aria-valuenow={width}
      className="pane-resize" data-edge={edge} title={label + '（可拖动、方向键调整，双击恢复默认）'}
      onPointerDown={event => {
        if (event.button !== 0) return;
        drag.current = { x: event.clientX, value: width };
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={event => {
        if (drag.current) setPreview(clamp(drag.current.value + direction * (event.clientX - drag.current.x)));
      }}
      onPointerUp={event => {
        if (drag.current) persist(drag.current.value + direction * (event.clientX - drag.current.x));
        drag.current = null; setPreview(null);
      }}
      onPointerCancel={() => { drag.current = null; setPreview(null); }}
      onDoubleClick={() => persist(initial)}
      onKeyDown={event => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        persist(event.key === 'Home' ? min : event.key === 'End' ? cap
          : width + direction * (event.key === 'ArrowRight' ? 16 : -16));
      }} />;
  }
  return { width, handle };
}

export const paneCss = (name: string, width: number) => ({ [name]: width + 'px' } as CSSProperties);
