import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_MAP = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right"
};

// Classify a swipe vector. Returns a direction name or null.
export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx), ay = Math.abs(dy);
  if (ax + ay < SWIPE_MIN) return null;
  const max = Math.max(ax, ay), min = Math.min(ax, ay);
  if (max < SWIPE_RATIO * min) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler(step, intervalMs, raf) {
  let elapsed = 0, last = null, running = true;
  const request = raf || ((fn) => setTimeout(() => fn(Date.now()), intervalMs));
  const cancel = raf ? cancelAnimationFrame : clearTimeout;
  let id = null;
  function loop(now) {
    if (!running) return;
    if (last === null) last = now;
    elapsed += now - last;
    last = now;
    const iv = typeof intervalMs === "function" ? intervalMs() : intervalMs;
    while (elapsed >= iv) { elapsed -= iv; step(); }
    id = request(loop);
  }
  id = request(loop);
  return {
    stop() { running = false; if (id !== null) cancel(id); id = null; },
    reset() { elapsed = 0; last = null; }
  };
}

export function mountInput(game, opts = {}) {
  const target = opts.target || window;
  const root = opts.root || (target.document ? target : null);
  const touchRoot = opts.touchRoot || null;
  const onChange = opts.onChange || (() => {});
  const onStatus = opts.onStatus || (() => {});

  function emit(dir) {
    const r = queueDirection(game, dir);
    if (r === "queued") onChange(game);
    return r;
  }

  function handleKey(ev) {
    if (ev.repeat) return;
    const key = ev.key;
    if (key === " " || key === "Spacebar" || key === "p" || key === "P") {
      ev.preventDefault();
      togglePause(game);
      onStatus(game.status);
      return;
    }
    if (key === "r" || key === "R") {
      resetGame(game);
      onStatus(game.status);
      return;
    }
    const dir = KEY_MAP[key];
    if (dir) {
      ev.preventDefault();
      emit(dir);
    }
  }

  let pid = null, sx = 0, sy = 0, fired = false;
  function pointerDown(ev) {
    pid = ev.pointerId != null ? ev.pointerId : 0;
    sx = ev.clientX; sy = ev.clientY; fired = false;
  }
  function pointerMove(ev) {
    if (pid === null || fired) return;
    if (ev.pointerId != null && ev.pointerId !== pid) return;
    const dir = classifySwipe(ev.clientX - sx, ev.clientY - sy);
    if (dir) { fired = true; emit(dir); }
  }
  function pointerUp(ev) {
    if (pid !== null && ev && ev.pointerId != null && ev.pointerId !== pid) return;
    pid = null; fired = false;
  }

  function handleTouchButton(el) {
    const dir = el.getAttribute("data-dir");
    if (dir === "up" || dir === "down" || dir === "left" || dir === "right") emit(dir);
    else emit(dir === "w" ? "up" : dir === "s" ? "down" : dir === "a" ? "left" : dir === "d" ? "right" : "");
  }
  const btnHandlers = [];

  const keyHandler = (ev) => handleKey(ev);
  target.addEventListener("keydown", keyHandler);

  const pd = (ev) => pointerDown(ev), pm = (ev) => pointerMove(ev), pu = (ev) => pointerUp(ev);
  if (root && root.addEventListener) {
    root.addEventListener("pointerdown", pd);
    root.addEventListener("pointermove", pm);
    root.addEventListener("pointerup", pu);
    root.addEventListener("pointercancel", pu);
  }

  if (touchRoot && touchRoot.querySelectorAll) {
    touchRoot.querySelectorAll("[data-dir]").forEach((el) => {
      const h = (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); handleTouchButton(el); };
      el.addEventListener("click", h);
      btnHandlers.push([el, h]);
    });
  }

  return {
    handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp,
    destroy() {
      target.removeEventListener("keydown", keyHandler);
      if (root && root.removeEventListener) {
        root.removeEventListener("pointerdown", pd);
        root.removeEventListener("pointermove", pm);
        root.removeEventListener("pointerup", pu);
        root.removeEventListener("pointercancel", pu);
      }
      btnHandlers.forEach(([el, h]) => el.removeEventListener("click", h));
    }
  };
}

export default mountInput;
