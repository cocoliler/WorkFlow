import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const DIRS = ["up", "down", "left", "right"];
const KEY_MAP = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right",
};

const hasWindow = () => typeof window !== "undefined";

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx), ay = Math.abs(dy);
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  if (ay > ax) return dy > 0 ? "down" : "up";
  return null;
}

export function createTickScheduler(cb, intervalMs) {
  let h = null, ms = intervalMs;
  const raf = hasWindow() && typeof window.requestAnimationFrame === "function"
    ? (fn) => window.requestAnimationFrame(fn)
    : (fn) => setTimeout(() => fn(Date.now()), Math.max(0, ms));
  const caf = hasWindow() && typeof window.cancelAnimationFrame === "function"
    ? (id) => window.cancelAnimationFrame(id)
    : (id) => clearTimeout(id);
  const loop = (t) => { cb(ms); h = raf(loop); };
  return {
    start() { if (h == null) h = raf(loop); },
    stop() { if (h != null) { caf(h); h = null; } },
    setInterval(n) { ms = n; },
  };
}

export function mountInput(game, {target = hasWindow() ? window : null, root = null, touchRoot = null, onChange = () => {}, onStatus = () => {}} = {}) {
  const pushDir = (dir) => {
    if (!DIRS.includes(dir)) return false;
    const r = queueDirection(game, dir);
    if (r === "queued") { onChange(game); return true; }
    return false;
  };

  const handleKey = (ev) => {
    if (!ev) return;
    if (ev.repeat === true) return;
    const key = typeof ev.key === "string" ? ev.key : "";
    const dir = KEY_MAP[key] || KEY_MAP[(ev.code || "").replace(/^Key/, "")] || null;
    if (dir) { if (ev.preventDefault) ev.preventDefault(); pushDir(dir); return; }
    if (key === " " || key === "Spacebar" || key === "p" || key === "P" || ev.code === "Space" || ev.code === "KeyP") {
      if (ev.preventDefault) ev.preventDefault();
      const before = game.status;
      togglePause(game);
      if (game.status !== before) onStatus(game.status);
      return;
    }
    if (key === "r" || key === "R" || ev.code === "KeyR") {
      if (ev.preventDefault) ev.preventDefault();
      const before = game.status;
      resetGame(game);
      if (game.status !== before) onStatus(game.status);
    }
  };

  let pid = null, sx = 0, sy = 0, fired = false;
  const pointerDown = (ev) => {
    if (!ev || (ev.pointerType === "mouse" && ev.button !== 0 && ev.button != null)) return;
    pid = ev.pointerId != null ? ev.pointerId : null;
    sx = ev.clientX != null ? ev.clientX : 0;
    sy = ev.clientY != null ? ev.clientY : 0;
    fired = false;
  };
  const pointerMove = (ev) => {
    if (fired || !ev) return;
    if (pid != null && ev.pointerId != null && ev.pointerId !== pid) return;
    const dir = classifySwipe((ev.clientX ?? 0) - sx, (ev.clientY ?? 0) - sy);
    if (dir) { fired = true; pushDir(dir); }
  };
  const pointerUp = (ev) => {
    if (ev && pid != null && ev.pointerId != null && ev.pointerId !== pid) return;
    pid = null; fired = false; sx = 0; sy = 0;
  };

  const handleTouchButton = (evOrDir) => {
    if (typeof evOrDir === "string") return pushDir(evOrDir);
    const el = evOrDir && evOrDir.currentTarget ? evOrDir.currentTarget : evOrDir;
    const raw = el && el.getAttribute ? el.getAttribute("data-dir") : el && el.dataset ? el.dataset.dir : null;
    const dir = String(raw || "").toLowerCase();
    if (evOrDir && evOrDir.preventDefault && !DIRS.includes(dir)) return false;
    if (evOrDir && evOrDir.stopPropagation) evOrDir.stopPropagation();
    return pushDir(dir);
  };

  const offs = [];
  const on = (el, type, fn, opts) => { if (el && el.addEventListener) { el.addEventListener(type, fn, opts); offs.push([el, type, fn, opts]); } };

  on(target, "keydown", handleKey);
  if (root) {
    on(root, "pointerdown", pointerDown);
    on(root, "pointermove", pointerMove);
    on(root, "pointerup", pointerUp);
    on(root, "pointercancel", pointerUp);
  }
  if (touchRoot && touchRoot.querySelectorAll) {
    touchRoot.querySelectorAll("[data-dir]").forEach((btn) => on(btn, "click", handleTouchButton));
  }

  return {
    handleKey,
    handleTouchButton,
    pointerDown,
    pointerMove,
    pointerUp,
    pointerCancel: pointerUp,
    destroy() {
      while (offs.length) { const [el, type, fn, opts] = offs.pop(); if (el && el.removeEventListener) el.removeEventListener(type, fn, opts); }
    },
  };
}
