import { queueDirection, togglePause, resetGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_MAP = {
  ArrowUp: "up",
  ArrowDown: "down",
  ArrowLeft: "left",
  ArrowRight: "right",
  w: "up",
  s: "down",
  a: "left",
  d: "right"
};

const DIR_SET = new Set(["up", "down", "left", "right"]);

export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  if (ax + ay < SWIPE_MIN) return null;
  const max = Math.max(ax, ay);
  const min = Math.min(ax, ay);
  if (max < SWIPE_RATIO * min) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler(getInterval, step, raf, caf) {
  const schedule = raf || ((fn) => setTimeout(() => fn(Date.now()), getInterval()));
  const cancel = caf || ((id) => clearTimeout(id));
  let handle = null;
  let last = 0;
  let running = false;

  function tick(now) {
    if (!running) return;
    const t = typeof now === "number" ? now : Date.now();
    if (t - last >= getInterval()) {
      last = t;
      if (step) step();
      if (!running) return;
    }
    handle = schedule(tick);
  }

  return {
    start() {
      if (running) return;
      running = true;
      last = Date.now();
      handle = schedule(tick);
    },
    stop() {
      running = false;
      if (handle !== null) {
        cancel(handle);
        handle = null;
      }
    },
    get running() {
      return running;
    }
  };
}

export function mountInput(game, options = {}) {
  const target = options.target || (typeof window !== "undefined" ? window : null);
  const root = options.root || null;
  const touchRoot = options.touchRoot || null;
  const onChange = typeof options.onChange === "function" ? options.onChange : () => {};
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : () => {};

  const listeners = [];

  function on(el, type, fn, opts) {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, fn, opts);
    listeners.push([el, type, fn, opts]);
  }

  function submit(dir) {
    if (!DIR_SET.has(dir)) return null;
    const result = queueDirection(game, dir);
    if (result === "queued") onChange(game, dir, result);
    return result;
  }

  function handleKey(event) {
    if (!event || event.repeat) return null;
    const key = event.key;
    const lower = typeof key === "string" ? key.toLowerCase() : "";
    const dir = KEY_MAP[key] || KEY_MAP[lower];
    if (dir) {
      if (typeof event.preventDefault === "function") event.preventDefault();
      return submit(dir);
    }
    if (key === " " || key === "Spacebar" || lower === "p") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      const res = togglePause(game);
      onStatus(game.status);
      return res;
    }
    if (lower === "r") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      const res = resetGame(game);
      onStatus(game.status);
      onChange(game, null, "reset");
      return res;
    }
    return null;
  }

  function handleTouchButton(dir) {
    const d = typeof dir === "string" ? dir.toLowerCase() : dir;
    if (!DIR_SET.has(d)) return null;
    return submit(d);
  }

  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let fired = false;
  let active = false;

  function pointerDown(event) {
    if (!event) return;
    if (typeof event.pointerId === "number" && pointerId !== null && event.pointerId !== pointerId) return;
    pointerId = event.pointerId ?? 0;
    startX = Number(event.clientX) || 0;
    startY = Number(event.clientY) || 0;
    fired = false;
    active = true;
  }

  function pointerMove(event) {
    if (!active || fired || !event) return;
    if (typeof event.pointerId === "number" && event.pointerId !== pointerId) return;
    const dx = (Number(event.clientX) || 0) - startX;
    const dy = (Number(event.clientY) || 0) - startY;
    const dir = classifySwipe(dx, dy);
    if (dir) {
      fired = true;
      submit(dir);
    }
  }

  function pointerUp(event) {
    if (event && typeof event.pointerId === "number" && pointerId !== null && event.pointerId !== pointerId) return;
    active = false;
    fired = false;
    pointerId = null;
  }

  on(target, "keydown", handleKey);

  if (root) {
    on(root, "pointerdown", pointerDown);
    on(root, "pointermove", pointerMove);
    on(root, "pointerup", pointerUp);
    on(root, "pointercancel", pointerUp);
    on(root, "pointerleave", pointerUp);
  }

  const buttons = touchRoot && typeof touchRoot.querySelectorAll === "function"
    ? Array.from(touchRoot.querySelectorAll("[data-dir]"))
    : [];
  const buttonHandlers = [];
  buttons.forEach((btn) => {
    const dir = (btn.getAttribute("data-dir") || btn.dataset?.dir || "").toLowerCase();
    const handler = (event) => {
      if (event && typeof event.preventDefault === "function") event.preventDefault();
      handleTouchButton(dir);
    };
    btn.addEventListener("click", handler);
    buttonHandlers.push([btn, handler]);
  });

  function destroy() {
    listeners.forEach(([el, type, fn, opts]) => {
      if (el && typeof el.removeEventListener === "function") el.removeEventListener(type, fn, opts);
    });
    listeners.length = 0;
    buttonHandlers.forEach(([btn, fn]) => btn.removeEventListener("click", fn));
    buttonHandlers.length = 0;
    active = false;
    fired = false;
    pointerId = null;
  }

  return { handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp, destroy };
}
