import {queueDirection, togglePause, resetGame, stepGame} from "./core.js";
export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEYMAP = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", a: "left", s: "down", d: "right"
};
const DIRS = ["up", "down", "left", "right"];

function keyToDir(event) {
  const key = event.key;
  if (typeof key === "string" && Object.prototype.hasOwnProperty.call(KEYMAP, key)) return KEYMAP[key];
  if (typeof key === "string" && Object.prototype.hasOwnProperty.call(KEYMAP, key.toLowerCase())) {
    return KEYMAP[key.toLowerCase()];
  }
  const code = event.code || "";
  if (code === "KeyW") return "up";
  if (code === "KeyA") return "left";
  if (code === "KeyS") return "down";
  if (code === "KeyD") return "right";
  return null;
}

export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : () => {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : () => {};
  const cleanups = [];

  function listen(node, type, handler, options) {
    if (!node || typeof node.addEventListener !== "function") return;
    node.addEventListener(type, handler, options);
    cleanups.push(() => node.removeEventListener(type, handler, options));
  }

  function pushDirection(dir) {
    const result = queueDirection(game, dir);
    onChange(game, dir, result);
    return result;
  }

  function applyStatusChange(fn) {
    const before = game.status;
    const result = fn();
    onStatus(game, game.status, { before, result });
    return result;
  }

  function onKeyDown(event) {
    if (!event || event.repeat) return;
    const dir = keyToDir(event);
    if (dir) {
      if (typeof event.preventDefault === "function") event.preventDefault();
      pushDirection(dir);
      return;
    }
    const key = event.key;
    const code = event.code || "";
    if (key === " " || key === "Spacebar" || code === "Space") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      applyStatusChange(() => togglePause(game));
      return;
    }
    if (key === "p" || key === "P" || code === "KeyP") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      applyStatusChange(() => togglePause(game));
      return;
    }
    if (key === "r" || key === "R" || code === "KeyR") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      applyStatusChange(() => resetGame(game));
    }
  }

  listen(target, "keydown", onKeyDown);

  let active = false;
  let startX = 0;
  let startY = 0;
  let reported = false;

  function gestureEnd() {
    active = false;
    reported = false;
  }

  function onPointerDown(event) {
    if (!event) return;
    if (event.pointerType === "mouse" && typeof event.button === "number" && event.button !== 0) return;
    active = true;
    reported = false;
    startX = event.clientX;
    startY = event.clientY;
    if (root && typeof root.setPointerCapture === "function" && event.pointerId != null) {
      try { root.setPointerCapture(event.pointerId); } catch (e) { /* ignore */ }
    }
  }

  function onPointerMove(event) {
    if (!active || reported || !event) return;
    const dir = classifySwipe(event.clientX - startX, event.clientY - startY);
    if (!dir) return;
    reported = true;
    active = false;
    pushDirection(dir);
  }

  listen(root, "pointerdown", onPointerDown);
  listen(root, "pointermove", onPointerMove);
  listen(root, "pointerup", gestureEnd);
  listen(root, "pointercancel", gestureEnd);

  function handlePadClick(event) {
    const el = event && event.target && typeof event.target.closest === "function"
      ? event.target.closest("[data-dir]")
      : (event && event.currentTarget) || null;
    if (!el) return;
    if (touchRoot && typeof touchRoot.contains === "function" && !touchRoot.contains(el)) return;
    const dir = (el.getAttribute ? el.getAttribute("data-dir") : el.dataset && el.dataset.dir) || "";
    if (DIRS.indexOf(dir) === -1) return;
    if (typeof event.preventDefault === "function") event.preventDefault();
    pushDirection(dir);
  }

  listen(touchRoot, "click", handlePadClick);

  return {
    classifySwipe,
    handlePadClick,
    handleKeyDown: onKeyDown,
    pushDirection,
    destroy() {
      while (cleanups.length) {
        const fn = cleanups.pop();
        try { fn(); } catch (e) { /* ignore */ }
      }
    }
  };
}

export function createTickScheduler(game, render, opts = {}) {
  const raf = opts.requestAnimationFrame || (typeof requestAnimationFrame === "function" ? (fn) => requestAnimationFrame(fn) : null);
  const now = opts.now || (() => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()));
  const onStep = typeof opts.onStep === "function" ? opts.onStep : () => {};
  let handle = null;
  let last = 0;
  let running = false;

  function frame(ts) {
    if (!running) return;
    const t = typeof ts === "number" ? ts : now();
    if (!last) last = t;
    const dt = t - last;
    const interval = game && Number.isFinite(game.intervalMs) ? game.intervalMs : 160;
    if (dt >= interval) {
      last = t - (dt % interval);
      const result = stepGame(game, interval);
      onStep(result);
    }
    if (typeof render === "function") render(game, t);
    if (running && raf) handle = raf(frame);
  }

  return {
    start() {
      if (running) return;
      running = true;
      last = 0;
      if (raf) handle = raf(frame);
    },
    stop() {
      running = false;
      handle = null;
    },
    isRunning() {
      return running;
    }
  };
}
