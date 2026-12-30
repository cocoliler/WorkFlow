import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIRS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right",
};

const DIRS = ["up", "down", "left", "right"];

/**
 * Classify a swipe gesture delta into a direction intent.
 * Returns null when the movement is too short or too diagonal.
 */
export function classifySwipe(dx, dy) {
  if (typeof dx !== "number" || typeof dy !== "number") return null;
  if (!Number.isFinite(dx) || !Number.isFinite(dy)) return null;
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  const big = Math.max(ax, ay);
  const small = Math.min(ax, ay);
  if (ax + ay < SWIPE_MIN) return null;
  if (big < SWIPE_RATIO * small) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

/**
 * Fixed-cadence tick scheduler used by the render loop.
 */
export function createTickScheduler(intervalMs = 160, now = () => Date.now()) {
  let last = now();
  let acc = 0;
  let interval = intervalMs;
  return {
    setInterval(ms) { interval = ms; },
    reset() { last = now(); acc = 0; },
    tick() {
      const t = now();
      let dt = t - last;
      last = t;
      if (dt < 0) dt = 0;
      acc += dt;
      let count = 0;
      const stepMs = Math.max(1, interval);
      while (acc >= stepMs) { acc -= stepMs; count += 1; }
      return count;
    },
  };
}

export function mountInput(game, opts = {}) {
  const {
    target = typeof window !== "undefined" ? window : null,
    root = null,
    touchRoot = null,
    onChange = null,
    onStatus = null,
  } = opts || {};

  const call = (fn) => (typeof fn === "function" ? fn : () => {});
  const notifyChange = call(onChange);
  const notifyStatus = call(onStatus);

  function submit(dir) {
    const res = queueDirection(game, dir);
    if (res === "queued" || (res && res.ok === true)) {
      notifyChange(game);
    }
    return res;
  }

  function emitStatus() {
    notifyStatus(game.status);
  }

  function handleKey(raw) {
    const isObj = raw && typeof raw === "object";
    const key = isObj ? raw.key : raw;
    const repeat = isObj ? !!raw.repeat : false;
    const allowRepeat = isObj ? !!raw.allowRepeat : true;
    if (typeof key !== "string") return false;

    if (key === " " || key === "Spacebar" || key === "Space") {
      if (repeat && !allowRepeat) return false;
      togglePause(game);
      emitStatus();
      return true;
    }
    if (key === "p" || key === "P") {
      if (repeat && !allowRepeat) return false;
      togglePause(game);
      emitStatus();
      return true;
    }
    if (key === "r" || key === "R") {
      if (repeat && !allowRepeat) return false;
      resetGame(game);
      emitStatus();
      return true;
    }
    const dir = KEY_DIRS[key];
    if (!dir) return false;
    if (repeat) return false;
    submit(dir);
    return true;
  }

  function handleTouchButton(dir) {
    const d = DIRS.includes(dir) ? dir : KEY_DIRS[dir];
    if (!d) return false;
    submit(d);
    return true;
  }

  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let fired = false;
  let active = false;

  function pointerDown(e) {
    if (!e) return;
    if (pointerId !== null && e.pointerId != null && e.pointerId !== pointerId) return;
    pointerId = e.pointerId != null ? e.pointerId : null;
    startX = typeof e.clientX === "number" ? e.clientX : 0;
    startY = typeof e.clientY === "number" ? e.clientY : 0;
    fired = false;
    active = true;
  }

  function pointerMove(e) {
    if (!active || fired) return;
    if (pointerId !== null && e && e.pointerId != null && e.pointerId !== pointerId) return;
    const x = typeof e.clientX === "number" ? e.clientX : 0;
    const y = typeof e.clientY === "number" ? e.clientY : 0;
    const dir = classifySwipe(x - startX, y - startY);
    if (!dir) return;
    fired = true;
    submit(dir);
  }

  function pointerUp(e) {
    if (e && pointerId !== null && e.pointerId != null && e.pointerId !== pointerId) return;
    active = false;
    fired = false;
    pointerId = null;
  }

  function pointerCancel(e) {
    pointerUp(e);
  }

  function onKeyDown(e) {
    if (!e) return;
    const handled = handleKey({ key: e.key, repeat: !!e.repeat });
    if (handled && e.preventDefault) e.preventDefault();
  }

  function onPointerDown(e) { pointerDown(e); }
  function onPointerMove(e) { pointerMove(e); }
  function onPointerUp(e) { pointerUp(e); }
  function onPointerCancel(e) { pointerCancel(e); }

  const bound = [];
  function add(el, type, fn, options) {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, fn, options);
    bound.push([el, type, fn, options]);
  }

  add(target, "keydown", onKeyDown, false);
  if (root) {
    add(root, "pointerdown", onPointerDown, false);
    add(root, "pointermove", onPointerMove, false);
    add(root, "pointerup", onPointerUp, false);
    add(root, "pointercancel", onPointerCancel, false);
  }

  function onClick(e) {
    const btn = e && e.currentTarget ? e.currentTarget : null;
    const dir = btn && btn.dataset ? btn.dataset.dir : null;
    if (!DIRS.includes(dir)) return;
    const state = game && game.status;
    if (state === "ready") resetGame(game);
    submit(dir);
    emitStatus();
  }

  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    const buttons = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const dir = btn && btn.dataset ? btn.dataset.dir : null;
      if (!DIRS.includes(dir)) continue;
      add(btn, "click", onClick, false);
    }
  }

  function destroy() {
    for (let i = 0; i < bound.length; i += 1) {
      const [el, type, fn, options] = bound[i];
      if (el && typeof el.removeEventListener === "function") {
        el.removeEventListener(type, fn, options);
      }
    }
    bound.length = 0;
    active = false;
    fired = false;
    pointerId = null;
  }

  return {
    handleKey,
    handleTouchButton,
    pointerDown,
    pointerMove,
    pointerUp,
    destroy,
  };
}

const input = {SWIPE_MIN, SWIPE_RATIO, classifySwipe, createTickScheduler, mountInput};
export default input;
