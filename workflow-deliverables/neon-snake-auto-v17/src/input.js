import { queueDirection, togglePause, resetGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIRS = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Up: "up", Down: "down", Left: "left", Right: "right", w: "up", a: "left", s: "down", d: "right", W: "up", A: "left", S: "down", D: "right" };
const DIRS = { up: 1, down: 1, left: 1, right: 1 };
const PAUSE_KEYS = { " ": 1, Spacebar: 1, p: 1, P: 1 };

function isDir(v) { return typeof v === "string" && DIRS[v] === 1; }

// ax = |dx|, ay = |dy|; needs >= 24px of travel and a dominant axis (1.5x).
// (24,0) (24,16) (30,20) -> right ; (24,17) (0,20) (30,21) -> null
export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0), ay = Math.abs(Number(dy) || 0);
  if (ax + ay < SWIPE_MIN) return null;
  const big = Math.max(ax, ay), small = Math.min(ax, ay);
  if (big === 0 || big < SWIPE_RATIO * small) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  if (ay > ax) return dy > 0 ? "down" : "up";
  return null;
}

function now() {
  if (typeof performance !== "undefined" && performance && typeof performance.now === "function") return performance.now();
  return Date.now();
}

// rAF scheduler: accumulates frame deltas and calls stepGame with the real
// elapsed time, so one movement beat consumes at most one queued direction.
export function createTickScheduler(game, options) {
  const opts = options || {};
  const raf = opts.raf || (typeof requestAnimationFrame === "function" ? requestAnimationFrame : null);
  const caf = opts.caf || (typeof cancelAnimationFrame === "function" ? cancelAnimationFrame : null);
  const step = typeof opts.step === "function" ? opts.step : function () {};
  const win = opts.window || (typeof globalThis !== "undefined" ? globalThis : null);
  let handle = null, running = false, last = 0, acc = 0;
  function interval() {
    const g = typeof game === "function" ? game() : game;
    const v = g && g.intervalMs;
    return typeof v === "number" && v > 0 ? v : 160;
  }
  function frame(t) {
    if (!running) return;
    const stamp = typeof t === "number" ? t : now();
    if (!last) last = stamp;
    acc += Math.max(0, stamp - last);
    last = stamp;
    let guard = 0;
    while (running && acc >= interval() && guard < 4) { acc -= interval(); guard++; step(interval()); }
    if (acc > 60000) acc = 0;
    if (running && raf) handle = raf(frame);
  }
  const api = {
    start: function () { if (running) return api; running = true; last = 0; acc = 0; if (raf) handle = raf(frame); return api; },
    stop: function () { if (!running) return api; running = false; if (caf && handle) caf(handle); handle = null; return api; },
    reset: function () { acc = 0; last = 0; return api; },
    isRunning: function () { return running; },
    interval: interval
  };
  if (win && typeof win.addEventListener === "function") {
    win.addEventListener("visibilitychange", function () { last = 0; acc = 0; });
  }
  return api;
}

function resolveRoot(root, fallback) {
  if (root && typeof root.addEventListener === "function") return root;
  if (fallback && typeof fallback.addEventListener === "function") return fallback;
  if (typeof document !== "undefined" && document && typeof document.addEventListener === "function") return document;
  return null;
}

// mountInput(game, { target, root, touchRoot, onChange, onStatus })
// `game` is the plain state object from core.js (no methods required); every
// direction intent - keyboard, swipe or touch button - goes through queueDirection.
export function mountInput(game, options) {
  const opts = options || {};
  const state = game || {};
  const root = resolveRoot(opts.root, opts.target);
  const target = opts.target || root;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : null;
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : null;
  const teardown = [];

  const emit = function (evt) { if (onChange) onChange(evt); return evt; };

  function applyDirection(dir) {
    const result = queueDirection(state, dir);
    return emit({ type: "direction", dir: dir, result: result });
  }
  function doPause() {
    const status = togglePause(state);
    emit({ type: "pause", status: status });
    if (onStatus) onStatus(status, { reason: "pause" });
    return status;
  }
  function doReset() {
    resetGame(state);
    emit({ type: "reset", status: state.status });
    if (onStatus) onStatus(state.status, { reason: "reset" });
    return state.status;
  }
  // Enter/Space on a start, pause or restart button starts a round when the
  // game is still idle (status "ready"). No direction is enqueued here.
  function maybeStart() {
    if (state.status === "ready") {
      state.status = "running";
      if (onStatus) onStatus(state.status, { reason: "start" });
      return true;
    }
    return false;
  }

  function onKeyDown(ev) {
    if (!ev || ev.repeat) return;
    const code = ev.code, key = ev.key;
    let dir = KEY_DIRS[key] || KEY_DIRS[code] || null;
    if (!dir && typeof code === "string" && code.indexOf("Key") === 0) dir = KEY_DIRS[code.slice(3).toLowerCase()] || null;
    if (dir) {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      applyDirection(dir);
      return;
    }
    if (key in PAUSE_KEYS || code === "Space" || code === "KeyP") {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      doPause();
      return;
    }
    if (key === "r" || key === "R" || key === "KeyR" || code === "KeyR") {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      doReset();
      return;
    }
    if ((key === "Enter" || key === "NumpadEnter" || code === "Enter" || code === "NumpadEnter" || key === " ") && maybeStart()) {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
    }
  }

  // Pointer swipe: at most one direction per gesture, latched until pointerup.
  let swipe = null;
  function samePointer(ev) {
    return !(ev && swipe && swipe.id !== undefined && ev.pointerId !== undefined && ev.pointerId !== swipe.id);
  }
  function onPointerDown(ev) {
    if (!ev) return;
    if (ev.pointerType === "mouse" && ev.button !== undefined && ev.button !== 0) return;
    swipe = { id: ev.pointerId, x: Number(ev.clientX) || 0, y: Number(ev.clientY) || 0, fired: false };
  }
  function onPointerMove(ev) {
    if (!swipe || swipe.fired || !samePointer(ev)) return;
    const dir = classifySwipe((Number(ev.clientX) || 0) - swipe.x, (Number(ev.clientY) || 0) - swipe.y);
    if (!dir) return;
    swipe.fired = true;
    applyDirection(dir);
  }
  function onPointerUp(ev) {
    if (!swipe || !samePointer(ev)) return;
    swipe = null;
  }

  // Touch pad: every [data-dir] button inside touchRoot fires exactly one intent.
  function onClick(ev) {
    let node = ev && ev.target;
    let guard = 0;
    while (node && node !== touchRoot && guard < 32) {
      guard++;
      if (node.getAttribute) {
        const dir = node.getAttribute("data-dir");
        if (isDir(dir)) {
          if (typeof ev.preventDefault === "function") ev.preventDefault();
          applyDirection(dir);
          return;
        }
        if (node.tagName === "BUTTON" && maybeStart()) return;
      }
      node = node.parentElement || null;
    }
  }

  if (root && typeof root.addEventListener === "function") {
    root.addEventListener("keydown", onKeyDown);
    teardown.push(function () { root.removeEventListener("keydown", onKeyDown); });
  }
  const swipeRoot = opts.root || target;
  if (swipeRoot && typeof swipeRoot.addEventListener === "function") {
    swipeRoot.addEventListener("pointerdown", onPointerDown);
    swipeRoot.addEventListener("pointermove", onPointerMove);
    swipeRoot.addEventListener("pointerup", onPointerUp);
    swipeRoot.addEventListener("pointercancel", onPointerUp);
    teardown.push(function () {
      swipeRoot.removeEventListener("pointerdown", onPointerDown);
      swipeRoot.removeEventListener("pointermove", onPointerMove);
      swipeRoot.removeEventListener("pointerup", onPointerUp);
      swipeRoot.removeEventListener("pointercancel", onPointerUp);
    });
  }
  if (touchRoot && typeof touchRoot.addEventListener === "function") {
    touchRoot.addEventListener("click", onClick);
    teardown.push(function () { touchRoot.removeEventListener("click", onClick); });
  }

  return {
    game: state,
    handleDirection: applyDirection,
    togglePause: doPause,
    reset: doReset,
    destroy: function () { while (teardown.length) { try { teardown.pop()(); } catch (e) {} } }
  };
}

export default { SWIPE_MIN: SWIPE_MIN, SWIPE_RATIO: SWIPE_RATIO, classifySwipe: classifySwipe, createTickScheduler: createTickScheduler, mountInput: mountInput };
