import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIRS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right",
  " ": "pause", Spacebar: "pause", p: "pause", P: "pause",
  r: "reset", R: "reset"
};

const DIRS = new Set(["up", "down", "left", "right"]);

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  if (ax + ay < SWIPE_MIN) return null;
  const max = Math.max(ax, ay);
  const min = Math.min(ax, ay);
  if (max < SWIPE_RATIO * min) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler(step, interval, now = () => Date.now()) {
  let last = now();
  let timer = null;
  let running = false;
  function loop() {
    const t = now();
    const gap = typeof interval === "function" ? interval() : interval;
    if (t - last >= gap) { last = t; step(); }
    if (running) timer = setTimeout(loop, 16);
  }
  return {
    start() { if (running) return; running = true; last = now(); loop(); },
    stop() { running = false; if (timer) { clearTimeout(timer); timer = null; } },
    isRunning() { return running; }
  };
}

export function mountInput(game, options = {}) {
  const target = options.target || (typeof window !== "undefined" ? window : null);
  const root = options.root || target;
  const touchRoot = options.touchRoot || root;
  const onChange = typeof options.onChange === "function" ? options.onChange : () => {};
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : () => {};

  function emitStatus() { onStatus(game.status); }

  function submit(dir) {
    if (!DIRS.has(dir)) return false;
    const res = queueDirection(game, dir);
    if (res === "queued") onChange(dir, game);
    return res === "queued";
  }

  function handleKey(event) {
    if (event.repeat) return;
    const mapped = KEY_DIRS[event.key];
    if (!mapped) return;
    if (mapped === "pause") {
      if (event.preventDefault) event.preventDefault();
      togglePause(game);
      emitStatus();
      return;
    }
    if (mapped === "reset") {
      if (event.preventDefault) event.preventDefault();
      resetGame(game);
      emitStatus();
      return;
    }
    if (event.preventDefault) event.preventDefault();
    submit(mapped);
  }

  function handleTouchButton(dir) {
    if (dir && typeof dir === "object") dir = dir.currentTarget && dir.currentTarget.dataset ? dir.currentTarget.dataset.dir : dir.getAttribute ? dir.getAttribute("data-dir") : dir;
    if (typeof dir === "string") dir = dir.toLowerCase();
    if (!DIRS.has(dir)) return false;
    return submit(dir);
  }

  let pointerId = null;
  let start = null;
  let fired = false;

  function pointerDown(event) {
    if (event && event.button !== undefined && event.button !== 0 && event.pointerType === "mouse") return;
    pointerId = event && event.pointerId !== undefined ? event.pointerId : null;
    start = { x: (event && event.clientX) || 0, y: (event && event.clientY) || 0 };
    fired = false;
  }

  function pointerMove(event) {
    if (!start || fired) return;
    if (pointerId !== null && event && event.pointerId !== undefined && event.pointerId !== pointerId) return;
    const x = event && event.clientX !== undefined ? event.clientX : start.x;
    const y = event && event.clientY !== undefined ? event.clientY : start.y;
    const dir = classifySwipe(x - start.x, y - start.y);
    if (!dir) return;
    fired = true;
    submit(dir);
  }

  function pointerUp() {
    start = null;
    pointerId = null;
    fired = false;
  }

  const keyOpts = { passive: false };
  if (target && target.addEventListener) {
    target.addEventListener("keydown", handleKey, keyOpts);
    if (root && root !== target && root.addEventListener) {
      root.addEventListener("pointerdown", pointerDown);
      root.addEventListener("pointermove", pointerMove);
      root.addEventListener("pointerup", pointerUp);
      root.addEventListener("pointercancel", pointerUp);
      root.addEventListener("pointerleave", pointerUp);
    } else if (root && root.addEventListener) {
      root.addEventListener("pointerdown", pointerDown);
      root.addEventListener("pointermove", pointerMove);
      root.addEventListener("pointerup", pointerUp);
      root.addEventListener("pointercancel", pointerUp);
      root.addEventListener("pointerleave", pointerUp);
    }
  }

  const buttonEls = [];
  if (touchRoot && touchRoot.querySelectorAll) {
    const nodes = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < nodes.length; i++) {
      const el = nodes[i];
      const listener = (event) => {
        if (event && event.preventDefault) event.preventDefault();
        handleTouchButton(el.getAttribute("data-dir") || (el.dataset && el.dataset.dir));
      };
      el.addEventListener("click", listener);
      buttonEls.push({ el, listener });
    }
  }

  return {
    SWIPE_MIN,
    SWIPE_RATIO,
    handleKey,
    handleTouchButton,
    pointerDown,
    pointerMove,
    pointerUp,
    destroy() {
      if (target && target.removeEventListener) target.removeEventListener("keydown", handleKey, keyOpts);
      if (root && root.removeEventListener) {
        root.removeEventListener("pointerdown", pointerDown);
        root.removeEventListener("pointermove", pointerMove);
        root.removeEventListener("pointerup", pointerUp);
        root.removeEventListener("pointercancel", pointerUp);
        root.removeEventListener("pointerleave", pointerUp);
      }
      for (const { el, listener } of buttonEls) el.removeEventListener("click", listener);
      buttonEls.length = 0;
      pointerId = null;
      start = null;
      fired = false;
    }
  };
}
