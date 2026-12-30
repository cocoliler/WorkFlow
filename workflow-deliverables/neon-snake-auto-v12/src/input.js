import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const DIRS = {up: {x: 0, y: -1}, down: {x: 0, y: 1}, left: {x: -1, y: 0}, right: {x: 1, y: 0}};
const KEY_DIR = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right"
};
const PAUSE_KEYS = new Set([" ", "Spacebar", "p", "P"]);
const RESTART_KEYS = new Set(["r", "R"]);

const isDir = (d) => Object.prototype.hasOwnProperty.call(DIRS, d);
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const noop = () => {};

/** Axis-dominant swipe classification; null means "no direction intent". */
export function classifySwipe(dx, dy) {
  const ax = Math.abs(num(dx));
  const ay = Math.abs(num(dy));
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax >= ay) return num(dx) < 0 ? "left" : "right";
  return num(dy) < 0 ? "up" : "down";
}

export function createTickScheduler() {
  let handle = null;
  let running = false;
  let last = 0;
  let acc = 0;

  const now = () => {
    if (typeof performance !== "undefined" && typeof performance.now === "function") return performance.now();
    return Date.now();
  };
  const cancel = () => {
    if (handle === null) return;
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(handle);
    else if (typeof clearTimeout === "function") clearTimeout(handle);
    handle = null;
  };

  function start(onTick, intervalMs) {
    const tick = typeof onTick === "function" ? onTick : noop;
    const step = Math.max(1, num(intervalMs) || 160);
    if (running) return;
    running = true;
    last = now();
    acc = 0;
    const loop = () => {
      if (!running) return;
      handle = null;
      const t = now();
      if (t - last >= step) {
        last = t;
        acc += 1;
        if (acc > 8) acc = 8;
        tick(acc);
        acc = 0;
      }
      if (running) {
        if (typeof requestAnimationFrame === "function") handle = requestAnimationFrame(loop);
        else if (typeof setTimeout === "function") handle = setTimeout(loop, 16);
      }
    };
    if (typeof requestAnimationFrame === "function") handle = requestAnimationFrame(loop);
    else if (typeof setTimeout === "function") handle = setTimeout(loop, 16);
  }

  function stop() {
    running = false;
    cancel();
  }

  return {
    start,
    stop,
    isRunning: () => running,
    reset: () => {
      last = now();
      acc = 0;
    }
  };
}

export function mountInput(game, options = {}) {
  const target = options.target || (typeof window !== "undefined" ? window : null);
  const root = options.root || target;
  const touchRoot = options.touchRoot || null;
  const onChange = typeof options.onChange === "function" ? options.onChange : noop;
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : noop;

  const emitDir = (dir) => {
    if (!isDir(dir)) return null;
    const result = queueDirection(game, dir);
    onChange(dir, result, game);
    return result;
  };
  const onKeyDown = (e) => {
    if (!e || e.repeat) return;
    const key = e.key;
    if (KEY_DIR[key]) {
      if (typeof e.preventDefault === "function") e.preventDefault();
      emitDir(KEY_DIR[key]);
      return;
    }
    const code = typeof e.code === "string" ? e.code : "";
    if (/^(Key[A-Z]|Arrow)/.test(code)) {
      const mapped = KEY_DIR[code.replace(/^Key/, "").toLowerCase()];
      if (mapped) {
        if (typeof e.preventDefault === "function") e.preventDefault();
        emitDir(mapped);
        return;
      }
    }
    if (PAUSE_KEYS.has(key)) {
      if (typeof e.preventDefault === "function") e.preventDefault();
      const status = togglePause(game);
      onStatus(status, game);
      return;
    }
    if (RESTART_KEYS.has(key)) {
      if (typeof e.preventDefault === "function") e.preventDefault();
      const status = resetGame(game);
      onStatus(status, game);
    }
  };

  if (target && typeof target.addEventListener === "function") {
    target.addEventListener("keydown", onKeyDown);
  }

  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let swipeLocked = false;
  let dragging = false;

  const findButton = (node) => {
    let cur = node;
    let depth = 0;
    while (cur && depth < 5) {
      if (typeof cur.getAttribute === "function" && cur.getAttribute("data-dir")) return cur;
      if (typeof cur.closest === "function") {
        const found = cur.closest("[data-dir]");
        if (found) return found;
      }
      cur = cur.parentNode || cur.parentElement || null;
      depth += 1;
    }
    return null;
  };

  const onPointerDown = (e) => {
    if (pointerId !== null) return;
    if (findButton(e && e.target)) return;
    pointerId = e && e.pointerId !== undefined ? e.pointerId : 0;
    startX = num(e && e.clientX);
    startY = num(e && e.clientY);
    swipeLocked = false;
    dragging = true;
  };

  const onPointerMove = (e) => {
    if (!dragging || swipeLocked) return;
    const id = e && e.pointerId !== undefined ? e.pointerId : 0;
    if (id !== pointerId) return;
    const dir = classifySwipe(num(e.clientX) - startX, num(e.clientY) - startY);
    if (!dir) return;
    swipeLocked = true;
    emitDir(dir);
  };

  const endPointer = (e) => {
    if (!dragging) return;
    const id = e && e.pointerId !== undefined ? e.pointerId : 0;
    if (e && e.type !== "pointercancel" && id === pointerId && !swipeLocked) {
      const dir = classifySwipe(num(e.clientX) - startX, num(e.clientY) - startY);
      if (dir) {
        swipeLocked = true;
        emitDir(dir);
      }
    }
    dragging = false;
    swipeLocked = false;
    pointerId = null;
  };

  if (root && typeof root.addEventListener === "function") {
    root.addEventListener("pointerdown", onPointerDown);
    root.addEventListener("pointermove", onPointerMove);
    root.addEventListener("pointerup", endPointer);
    root.addEventListener("pointercancel", endPointer);
  }

  const onTouchClick = (e) => {
    const btn = findButton(e && e.target);
    if (!btn) return;
    const dir = btn.getAttribute("data-dir");
    if (!isDir(dir)) return;
    if (typeof e.preventDefault === "function") e.preventDefault();
    emitDir(dir);
  };

  if (touchRoot && typeof touchRoot.addEventListener === "function") {
    touchRoot.addEventListener("click", onTouchClick);
  }

  return {
    destroy() {
      if (target && typeof target.removeEventListener === "function") {
        target.removeEventListener("keydown", onKeyDown);
      }
      if (root && typeof root.removeEventListener === "function") {
        root.removeEventListener("pointerdown", onPointerDown);
        root.removeEventListener("pointermove", onPointerMove);
        root.removeEventListener("pointerup", endPointer);
        root.removeEventListener("pointercancel", endPointer);
      }
      if (touchRoot && typeof touchRoot.removeEventListener === "function") {
        touchRoot.removeEventListener("click", onTouchClick);
      }
      dragging = false;
      swipeLocked = false;
      pointerId = null;
    },
    handleKey(e) {
      onKeyDown(e);
    },
    handleSwipe(dx, dy) {
      const dir = classifySwipe(dx, dy);
      if (dir) emitDir(dir);
      return dir;
    },
    classifySwipe
  };
}

if (typeof window !== "undefined") {
  window.__NEON_INPUT__ = {SWIPE_MIN, SWIPE_RATIO, classifySwipe, createTickScheduler, mountInput};
}
