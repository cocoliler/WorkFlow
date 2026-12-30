import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;
export const TICK_BASE_MS = 160;
export const TICK_MIN_MS = 70;

const DIRS = ["up", "down", "left", "right"];
const KEY_DIR = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", W: "up", s: "down", S: "down", a: "left", A: "left",
  d: "right", D: "right"
};

function normDir(d) {
  const s = String(d == null ? "" : d).trim().toLowerCase();
  if (s === "arrowup" || s === "arrowdown" || s === "arrowleft" || s === "arrowright") {
    return s.slice(5);
  }
  return DIRS.includes(s) ? s : null;
}

export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  const major = Math.max(ax, ay);
  const minor = Math.min(ax, ay);
  if (ax + ay < SWIPE_MIN) return null;
  if (major < SWIPE_RATIO * minor) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  if (ay > ax) return dy > 0 ? "down" : "up";
  return null;
}

export function createTickScheduler(step, getInterval) {
  let raf = 0, acc = 0, last = 0, running = false, timer = 0;
  const now = () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now());
  function frame(ts) {
    if (!running) return;
    const dt = Math.min(250, Math.max(0, ts - last));
    last = ts;
    acc += dt;
    let guard = 0;
    const interval = Math.max(TICK_MIN_MS, Number(getInterval && getInterval()) || TICK_BASE_MS);
    while (acc >= interval && guard++ < 4) { acc -= interval; step && step(); }
    if (typeof requestAnimationFrame === "function") raf = requestAnimationFrame(frame);
    else timer = setTimeout(() => frame(now()), interval);
  }
  return {
    start() {
      if (running) return;
      running = true; acc = 0; last = now();
      if (typeof requestAnimationFrame === "function") raf = requestAnimationFrame(frame);
      else timer = setTimeout(() => frame(now()), 16);
    },
    stop() {
      running = false;
      if (raf && typeof cancelAnimationFrame === "function") cancelAnimationFrame(raf);
      if (timer) clearTimeout(timer);
      raf = 0; timer = 0; acc = 0;
    },
    reset() { acc = 0; }
  };
}

export function mountInput(game, opts = {}) {
  const g = game || {};
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : function () {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : function () {};
  const cleanups = [];
  let swipe = null;

  function on(list, type, fn, o) {
    if (!list || !list.addEventListener) return;
    list.addEventListener(type, fn, o);
    cleanups.push(() => list.removeEventListener(type, fn, o));
  }

  function submit(dir) {
    const d = normDir(dir);
    if (!d) return {ok: false, reason: "invalid"};
    const r = queueDirection(g, d);
    if (r && r.queued) onChange(g, d, r);
    return r || {ok: false};
  }

  function handleTouchButton(dir) { return submit(dir); }

  function handleKey(e) {
    if (!e || e.repeat) return;
    const key = e.key;
    if (key === " " || key === "Spacebar" || key === "p" || key === "P") {
      togglePause(g);
      onStatus(g.status, g);
      if (e.preventDefault) e.preventDefault();
      return;
    }
    if (key === "r" || key === "R") {
      resetGame(g);
      onStatus(g.status, g);
      if (e.preventDefault) e.preventDefault();
      return;
    }
    const dir = KEY_DIR[key];
    if (dir) {
      if (e.preventDefault) e.preventDefault();
      submit(dir);
    }
  }

  function pt(e) {
    if (!e) return null;
    const t = e.changedTouches && e.changedTouches[0];
    const src = t || e;
    return {x: Number(src.clientX) || 0, y: Number(src.clientY) || 0};
  }

  function pointerDown(e) {
    const p = pt(e);
    if (!p) return;
    swipe = {x0: p.x, y0: p.y, fired: false, id: (e.pointerId != null ? e.pointerId : null)};
  }

  function pointerMove(e) {
    if (!swipe || swipe.fired) return;
    const p = pt(e);
    if (!p) return;
    const dir = classifySwipe(p.x - swipe.x0, p.y - swipe.y0);
    if (!dir) return;
    swipe.fired = true;
    submit(dir);
  }

  function pointerUp(e) {
    if (!swipe || !swipe.fired) {
      const p = pt(e);
      if (swipe && p) {
        const dir = classifySwipe(p.x - swipe.x0, p.y - swipe.y0);
        if (dir) { swipe.fired = true; submit(dir); }
      }
    }
    swipe = null;
  }

  function pointerCancel() { swipe = null; }

  on(target, "keydown", handleKey);
  on(root, "pointerdown", pointerDown);
  on(root, "pointermove", pointerMove);
  on(root, "pointerup", pointerUp);
  on(root, "pointercancel", pointerCancel);
  on(root, "touchstart", pointerDown);
  on(root, "touchmove", pointerMove);
  on(root, "touchend", pointerUp);
  on(root, "touchcancel", pointerCancel);

  if (touchRoot && touchRoot.querySelectorAll) {
    Array.prototype.forEach.call(touchRoot.querySelectorAll("[data-dir]"), function (btn) {
      const dir = normDir(btn.getAttribute("data-dir"));
      if (!dir) return;
      on(btn, "click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        submit(dir);
      });
    });
  } else if (touchRoot && touchRoot.addEventListener) {
    on(touchRoot, "click", function (e) {
      const btn = e && e.target && e.target.closest ? e.target.closest("[data-dir]") : null;
      if (btn) { if (e.preventDefault) e.preventDefault(); submit(btn.getAttribute("data-dir")); }
    });
  }

  function destroy() {
    while (cleanups.length) {
      try { cleanups.pop()(); } catch (err) { /* ignore */ }
    }
    swipe = null;
  }

  return {handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp, classifySwipe, submit, destroy};
}

export default {SWIPE_MIN, SWIPE_RATIO, classifySwipe, createTickScheduler, mountInput};
