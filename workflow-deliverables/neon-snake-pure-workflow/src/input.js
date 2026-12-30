import { queueDirection, togglePause, resetGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIRS = {
  arrowup: "up",
  arrowdown: "down",
  arrowleft: "left",
  arrowright: "right",
  w: "up",
  s: "down",
  a: "left",
  d: "right"
};

const DIRS = { up: true, down: true, left: true, right: true };

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  const total = ax + ay;
  const major = Math.max(ax, ay);
  const minor = Math.min(ax, ay);
  if (!Number.isFinite(total) || total < SWIPE_MIN) return null;
  if (major < SWIPE_RATIO * minor) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler(stepFn, intervalFn) {
  let pending = false;
  let timing = 0;
  const nextInterval = () => {
    const i = intervalFn();
    return Number.isFinite(i) && i > 0 ? i : 160;
  };
  const tick = () => {
    pending = false;
    const started = Date.now();
    stepFn();
    const spent = Date.now() - started;
    timing = setTimeout(tick, Math.max(nextInterval() - spent, 0));
  };
  return {
    start() {
      if (pending) return;
      pending = true;
      timing = setTimeout(tick, nextInterval());
    },
    stop() {
      pending = false;
      clearTimeout(timing);
    },
    reset() {
      if (!pending) return;
      clearTimeout(timing);
      timing = setTimeout(tick, nextInterval());
    },
    get running() {
      return pending;
    }
  };
}

export function mountInput(game, opts = {}) {
  const {
    target = typeof window !== "undefined" ? window : null,
    root = null,
    touchRoot = null,
    onChange = null,
    onStatus = null
  } = opts;

  const notifyChange = (dir) => {
    if (typeof onChange === "function") onChange(dir);
  };
  const notifyStatus = () => {
    if (typeof onStatus === "function") onStatus(game.status);
  };

  const sendDirection = (dir, source) => {
    if (!DIRS[dir]) return false;
    const res = queueDirection(game, dir);
    const queued = res === "queued" || (res && res.reason === "queued");
    if (queued) notifyChange(dir, source);
    return queued;
  };

  const handleKey = (event) => {
    if (!event || event.repeat) return;
    const key = typeof event.key === "string" ? event.key.toLowerCase() : "";
    const dir = KEY_DIRS[key];
    if (dir) {
      if (event.preventDefault) event.preventDefault();
      sendDirection(dir, "key");
      return;
    }
    if (key === " " || key === "spacebar" || key === "p") {
      if (event.preventDefault) event.preventDefault();
      togglePause(game);
      notifyStatus();
      return;
    }
    if (key === "r") {
      if (event.preventDefault) event.preventDefault();
      resetGame(game);
      notifyStatus();
    }
  };

  const handleTouchButton = (event) => {
    const node = event && event.currentTarget ? event.currentTarget : event && event.target;
    if (!node || !node.getAttribute) return false;
    const raw = node.getAttribute("data-dir");
    const dir = typeof raw === "string" ? raw.trim().toLowerCase() : "";
    if (!DIRS[dir]) return false;
    if (event && event.preventDefault) event.preventDefault();
    return sendDirection(dir, "touch");
  };

  let swift = null;
  const pointerDown = (event) => {
    if (!event) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    swift = { id: event.pointerId, x: event.clientX || 0, y: event.clientY || 0, fired: false };
  };
  const pointerMove = (event) => {
    if (!swift || swift.fired) return;
    if (event && swift.id != null && event.pointerId != null && event.pointerId !== swift.id) return;
    const dx = (event.clientX || 0) - swift.x;
    const dy = (event.clientY || 0) - swift.y;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    swift.fired = true;
    sendDirection(dir, "swipe");
  };
  const pointerUp = () => {
    swift = null;
  };

  const listeners = [];
  const listen = (el, type, fn, options) => {
    if (!el || !el.addEventListener) return;
    el.addEventListener(type, fn, options);
    listeners.push([el, type, fn, options]);
  };

  listen(target, "keydown", handleKey);
  if (root) {
    listen(root, "pointerdown", pointerDown);
    listen(root, "pointermove", pointerMove);
    listen(root, "pointerup", pointerUp);
    listen(root, "pointercancel", pointerUp);
  }

  const buttons = [];
  if (touchRoot) {
    const all = touchRoot.querySelectorAll
      ? touchRoot.querySelectorAll("[data-dir]")
      : [touchRoot];
    for (let i = 0; i < all.length; i += 1) {
      const btn = all[i];
      buttons.push(btn);
      listen(btn, "click", handleTouchButton);
    }
  }

  const destroy = () => {
    while (listeners.length) {
      const [el, type, fn, options] = listeners.pop();
      if (el && el.removeEventListener) el.removeEventListener(type, fn, options);
    }
    buttons.length = 0;
    swift = null;
  };

  return { handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp, destroy };
}
