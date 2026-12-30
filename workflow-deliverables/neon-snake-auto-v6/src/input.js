import { queueDirection, togglePause, resetGame, stepGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const DIRS = ["up", "down", "left", "right"];

function normDir(value) {
  if (typeof value !== "string") return null;
  const key = value.trim().toLowerCase();
  return DIRS.indexOf(key) === -1 ? null : key;
}

export function classifySwipe(dx, dy) {
  const x = Number(dx) || 0;
  const y = Number(dy) || 0;
  const ax = Math.abs(x);
  const ay = Math.abs(y);
  if (!(ax + ay >= SWIPE_MIN)) return null;
  const max = Math.max(ax, ay);
  const min = Math.min(ax, ay);
  if (max < SWIPE_RATIO * min) return null;
  if (ax > ay) return x > 0 ? "right" : "left";
  return y > 0 ? "down" : "up";
}

export function createTickScheduler(game, options = {}) {
  const opts = options || {};
  const raf =
    typeof opts.requestAnimationFrame === "function"
      ? opts.requestAnimationFrame
      : typeof requestAnimationFrame === "function"
        ? requestAnimationFrame.bind(globalThis)
        : (fn) => setTimeout(() => fn(Date.now()), 16);
  const caf =
    typeof opts.cancelAnimationFrame === "function"
      ? opts.cancelAnimationFrame
      : typeof cancelAnimationFrame === "function"
        ? cancelAnimationFrame.bind(globalThis)
        : clearTimeout;
  const now =
    typeof opts.now === "function"
      ? opts.now
      : () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now());
  const schedule = opts.schedule || raf;
  const cancel = opts.cancel || caf;
  const onTick = typeof opts.onTick === "function" ? opts.onTick : null;

  let handle = null;
  let running = false;
  let last = 0;
  let acc = 0;

  const interval = () => Number(game && game.intervalMs) || 160;

  function frame() {
    handle = null;
    if (!running) return;
    const t = now();
    let raw = t - last;
    last = t;
    const step = interval();
    if (raw > step) raw = step;
    if (raw < 0) raw = 0;
    acc += raw;
    const playing = !!game && game.status === "playing";
    if (playing) {
      if (acc >= step) {
        const dt = acc;
        acc = 0;
        const result = stepGame(game, dt);
        if (onTick) onTick(result, game);
      }
    } else if (acc > step) {
      acc = step;
    }
    handle = schedule(frame);
  }

  return {
    start() {
      if (running) return;
      running = true;
      last = now();
      acc = 0;
      handle = schedule(frame);
    },
    stop() {
      running = false;
      if (handle !== null) {
        cancel(handle);
        handle = null;
      }
      acc = 0;
    },
    reset() {
      acc = 0;
      last = now();
    },
    get running() {
      return running;
    },
  };
}

export function mountInput(game, options = {}) {
  const opts = options || {};
  const target = opts.target || opts.root || null;
  const root = opts.root || target;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : () => {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : () => {};

  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let spent = false;

  function intent(dir) {
    const d = normDir(dir);
    if (!d || !game) return false;
    const ok = queueDirection(game, d);
    if (ok) onChange(game);
    return ok;
  }

  function pause() {
    if (!game) return;
    const status = togglePause(game);
    onStatus(status, game);
    onChange(game);
  }

  function restart() {
    if (!game) return;
    resetGame(game);
    onStatus(game.status, game);
    onChange(game);
  }

  const KEY_DIRS = {
    ArrowUp: "up",
    ArrowDown: "down",
    ArrowLeft: "left",
    ArrowRight: "right",
    KeyW: "up",
    KeyS: "down",
    KeyA: "left",
    KeyD: "right",
  };

  function onKeyDown(event) {
    if (!event || event.repeat) return;
    const code = event.code || "";
    const key = event.key || "";
    const lower = key.length === 1 ? key.toLowerCase() : key;
    const dir = KEY_DIRS[code] || KEY_DIRS[lower] || normDir(lower);
    if (dir) {
      if (event.preventDefault) event.preventDefault();
      intent(dir);
      return;
    }
    if (lower === " " || code === "Space" || lower === "p") {
      if (event.preventDefault) event.preventDefault();
      pause();
      return;
    }
    if (lower === "r") {
      if (event.preventDefault) event.preventDefault();
      restart();
    }
  }

  function onTouchClick(event) {
    const node = event && event.target;
    const button = node && node.closest ? node.closest("[data-dir]") : null;
    if (!button) return;
    if (button.disabled) return;
    const dir = normDir(button.getAttribute("data-dir"));
    if (!dir) return;
    if (event.preventDefault) event.preventDefault();
    intent(dir);
  }

  function onPointerDown(event) {
    if (!event) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    pointerId = event.pointerId === undefined ? 0 : event.pointerId;
    startX = Number(event.clientX) || 0;
    startY = Number(event.clientY) || 0;
    spent = false;
  }

  function onPointerMove(event) {
    if (!event || spent || pointerId === null) return;
    if (event.pointerId !== undefined && event.pointerId !== pointerId) return;
    const dx = (Number(event.clientX) || 0) - startX;
    const dy = (Number(event.clientY) || 0) - startY;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    spent = true;
    intent(dir);
  }

  function onPointerEnd(event) {
    if (!event) return;
    if (event.pointerId !== undefined && pointerId !== null && event.pointerId !== pointerId) return;
    pointerId = null;
    spent = false;
  }

  if (target && target.addEventListener) target.addEventListener("keydown", onKeyDown);
  if (root && root.addEventListener) {
    root.addEventListener("pointerdown", onPointerDown);
    root.addEventListener("pointermove", onPointerMove);
    root.addEventListener("pointerup", onPointerEnd);
    root.addEventListener("pointercancel", onPointerEnd);
  }
  if (touchRoot && touchRoot.addEventListener) touchRoot.addEventListener("click", onTouchClick);

  return function unmount() {
    if (target && target.removeEventListener) target.removeEventListener("keydown", onKeyDown);
    if (root && root.removeEventListener) {
      root.removeEventListener("pointerdown", onPointerDown);
      root.removeEventListener("pointermove", onPointerMove);
      root.removeEventListener("pointerup", onPointerEnd);
      root.removeEventListener("pointercancel", onPointerEnd);
    }
    if (touchRoot && touchRoot.removeEventListener) touchRoot.removeEventListener("click", onTouchClick);
  };
}
