import { queueDirection, togglePause, resetGame } from "./core.js";
import { stepGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax === ay) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

const KEY_DIRS = {
  arrowup: "up", arrowdown: "down", arrowleft: "left", arrowright: "right",
  w: "up", s: "down", a: "left", d: "right"
};
const DIRS = { up: 1, down: 1, left: 1, right: 1 };

export function createTickScheduler() {
  let raf = null;
  let last = 0;
  let acc = 0;

  function stop() {
    if (raf !== null && typeof cancelAnimationFrame === "function") cancelAnimationFrame(raf);
    raf = null;
    acc = 0;
    last = 0;
  }

  function frame(ts) {
    raf = null;
    if (!last) last = ts;
    let dt = ts - last;
    if (dt < 0) dt = 0;
    last = ts;
    acc += dt;
    const game = sched.game;
    if (game && game.status === "running") {
      const iv = Math.max(1, Number(game.intervalMs) || 160);
      if (acc >= iv) {
        acc = acc % iv;
        stepGame(game, iv);
      }
    } else if (game && game.status !== "paused") {
      acc = Math.min(acc, 160);
    }
    if (sched.game) raf = requestAnimationFrame(frame);
  }

  const sched = {
    game: null,
    start(game) {
      this.game = game;
      if (raf === null && typeof requestAnimationFrame === "function") raf = requestAnimationFrame(frame);
      return this;
    },
    attach(game) { this.game = game; return this; },
    stop,
    get running() { return raf !== null; },
    reset() { last = 0; acc = 0; }
  };
  return sched;
}

export function mountInput(game, opts = {}) {
  const o = opts || {};
  const target = o.target || (typeof window !== "undefined" ? window : null);
  const root = o.root || target;
  const touchRoot = o.touchRoot || null;
  const onChange = typeof o.onChange === "function" ? o.onChange : null;
  const onStatus = typeof o.onStatus === "function" ? o.onStatus : null;

  function think(dir) {
    if (!DIRS[dir] || !game) return false;
    const res = queueDirection(game, dir);
    if (res && res.queued) {
      if (onChange) onChange({ dir, result: res, game });
      return true;
    }
    return false;
  }

  function onKeyDown(e) {
    if (!e) return;
    if (e.repeat) { if (typeof e.preventDefault === "function") e.preventDefault(); return; }
    const raw = String(e.key || "").toLowerCase();
    if (KEY_DIRS[raw]) {
      if (typeof e.preventDefault === "function") e.preventDefault();
      think(KEY_DIRS[raw]);
      return;
    }
    if (raw === " " || raw === "spacebar" || raw === "p" || raw === "space") {
      if (typeof e.preventDefault === "function") e.preventDefault();
      const st = togglePause(game);
      if (onStatus) onStatus({ status: st, action: "pause", game });
      return;
    }
    if (raw === "r") {
      if (typeof e.preventDefault === "function") e.preventDefault();
      const st = resetGame(game);
      if (onStatus) onStatus({ status: st && st.status ? st.status : game.status, action: "reset", game });
    }
  }

  let activeId = null;
  let sx = 0, sy = 0, fired = false;

  function onPointerDown(e) {
    if (!e) return;
    activeId = e.pointerId === undefined ? null : e.pointerId;
    sx = e.clientX || 0;
    sy = e.clientY || 0;
    fired = false;
  }

  function onPointerMove(e) {
    if (!e || fired) return;
    if (activeId !== null && e.pointerId !== undefined && e.pointerId !== activeId) return;
    const dx = (e.clientX || 0) - sx;
    const dy = (e.clientY || 0) - sy;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    fired = true;
    think(dir);
  }

  function onPointerUp(e) {
    if (e && activeId !== null && e.pointerId !== undefined && e.pointerId !== activeId) return;
    activeId = null;
    fired = false;
  }

  function onTouchClick(e) {
    const el = e && e.currentTarget ? e.currentTarget : e && e.target && e.target.closest ? e.target.closest("[data-dir]") : null;
    if (!el) return;
    const dir = String(el.getAttribute ? el.getAttribute("data-dir") || "" : "").toLowerCase();
    if (!DIRS[dir]) return;
    if (typeof e.preventDefault === "function") e.preventDefault();
    think(dir);
  }

  const listeners = [];
  function add(node, type, fn, opts) {
    if (node && typeof node.addEventListener === "function") {
      node.addEventListener(type, fn, opts);
      listeners.push([node, type, fn, opts]);
    }
  }

  add(target, "keydown", onKeyDown);
  add(root, "pointerdown", onPointerDown);
  add(root, "pointermove", onPointerMove);
  add(root, "pointerup", onPointerUp);
  add(root, "pointercancel", onPointerUp);
  add(root, "touchstart", (e) => {
    const t = e && e.touches && e.touches[0];
    if (t) onPointerDown({ clientX: t.clientX, clientY: t.clientY });
  }, { passive: true });
  add(root, "touchmove", (e) => {
    const t = e && e.touches && e.touches[0];
    if (t) onPointerMove({ clientX: t.clientX, clientY: t.clientY });
  }, { passive: true });
  add(root, "touchend", () => onPointerUp(), { passive: true });

  const buttons = [];
  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    const found = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < found.length; i++) buttons.push(found[i]);
  }
  for (const b of buttons) add(b, "click", onTouchClick);

  return {
    buttons,
    handleDirection: think,
    handleTouchButton(el) {
      const dir = String(el && el.getAttribute ? el.getAttribute("data-dir") || "" : el || "").toLowerCase();
      return think(dir);
    },
    handleKey(e) { onKeyDown(e); },
    handleSwipe(dx, dy) { const d = classifySwipe(dx, dy); if (d) think(d); return d; },
    destroy() {
      for (const [node, type, fn, opts] of listeners) node.removeEventListener(type, fn, opts);
      listeners.length = 0;
      buttons.length = 0;
    }
  };
}
