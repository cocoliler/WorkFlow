import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

export function classifySwipe(dx, dy) {
  const x = Number(dx) || 0;
  const y = Number(dy) || 0;
  const ax = Math.abs(x);
  const ay = Math.abs(y);
  if (ax + ay < SWIPE_MIN) return null;
  const major = Math.max(ax, ay);
  const minor = Math.min(ax, ay);
  if (major < SWIPE_RATIO * minor) return null;
  if (ax >= ay) return x > 0 ? "right" : "left";
  return y > 0 ? "down" : "up";
}

export function createTickScheduler(step, getInterval, raf, caf) {
  let id = null;
  let last = 0;
  let running = false;
  const nraf = raf || ((cb) => requestAnimationFrame(cb));
  const ncaf = caf || ((h) => cancelAnimationFrame(h));
  function loop(now) {
    if (!running) return;
    if (!last) last = now;
    const mu = Math.max(0, Math.min(now - last, 250));
    if (mu >= getInterval()) {
      last = now;
      step(mu);
    }
    if (running) id = nraf(loop);
  }
  return {
    start() {
      if (running) return;
      running = true;
      last = 0;
      id = nraf(loop);
    },
    stop() {
      running = false;
      if (id != null) ncaf(id);
      id = null;
      last = 0;
    },
    isRunning() {
      return running;
    }
  };
}

const KEY_DIR = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right"
};

const TOUCH_DIR = {
  up: "up", down: "down", left: "left", right: "right"
};

function polyfillSetPointerCapture(el, id) {
  try {
    if (el && el.setPointerCapture && id != null) el.setPointerCapture(id);
  } catch (_) {
    /* ignore */
  }
}

function polyfillReleasePointerCapture(el, id) {
  try {
    if (el && el.releasePointerCapture && id != null) el.releasePointerCapture(id);
  } catch (_) {
    /* ignore */
  }
}

export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : () => {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : () => {};

  let swipeActive = false;
  let swipeId = null;
  let swipeStartX = 0;
  let swipeStartY = 0;
  let swipeReported = false;

  function submitDirection(dir) {
    const res = queueDirection(game, dir);
    if (res && res.queued) {
      try { onChange(dir, res); } catch (_) { /* ignore */ }
    }
    return res;
  }

  function handleKey(event) {
    if (!event || event.repeat) return false;
    const key = typeof event.key === "string" ? event.key : "";
    if (KEY_DIR[key]) {
      if (typeof event.preventDefault === "function") event.preventDefault();
      submitDirection(KEY_DIR[key]);
      return true;
    }
    if (key === " " || key === "Spacebar" || key === "p" || key === "P") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      togglePause(game);
      try { onStatus(game.status); } catch (_) { /* ignore */ }
      return true;
    }
    if (key === "r" || key === "R") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      resetGame(game);
      try { onStatus(game.status); } catch (_) { /* ignore */ }
      return true;
    }
    return false;
  }

  function handleTouchButton(button) {
    if (!button) return null;
    const raw = button.getAttribute ? button.getAttribute("data-dir") : button.dataset ? button.dataset.dir : null;
    const dir = TOUCH_DIR[String(raw || "").toLowerCase()];
    if (!dir) return null;
    return submitDirection(dir);
  }

  function pointerDown(event) {
    if (!event) return;
    swipeActive = true;
    swipeReported = false;
    swipeId = event.pointerId != null ? event.pointerId : null;
    swipeStartX = Number(event.clientX) || 0;
    swipeStartY = Number(event.clientY) || 0;
    polyfillSetPointerCapture(event.currentTarget || root, swipeId);
  }

  function pointerMove(event) {
    if (!swipeActive || swipeReported || !event) return;
    if (swipeId != null && event.pointerId != null && event.pointerId !== swipeId) return;
    const dx = (Number(event.clientX) || 0) - swipeStartX;
    const dy = (Number(event.clientY) || 0) - swipeStartY;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    swipeReported = true;
    submitDirection(dir);
  }

  function pointerUp(event) {
    if (swipeId != null && event && event.pointerId != null && event.pointerId !== swipeId) return;
    polyfillReleasePointerCapture(event && event.currentTarget ? event.currentTarget : root, swipeId);
    swipeActive = false;
    swipeReported = false;
    swipeId = null;
  }

  const listeners = [];
  function on(el, type, fn, o) {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, fn, o);
    listeners.push([el, type, fn, o]);
  }

  if (target) {
    on(target, "keydown", handleKey, false);
  }

  if (root) {
    on(root, "pointerdown", pointerDown, false);
    on(root, "pointermove", pointerMove, false);
    on(root, "pointerup", pointerUp, false);
    on(root, "pointercancel", pointerUp, false);
  }

  const buttons = [];
  if (touchRoot) {
    if (typeof touchRoot.querySelectorAll === "function") {
      const found = touchRoot.querySelectorAll("[data-dir]");
      for (let i = 0; i < found.length; i++) buttons.push(found[i]);
    } else if (touchRoot.length && typeof touchRoot[0].getAttribute === "function") {
      for (let i = 0; i < touchRoot.length; i++) buttons.push(touchRoot[i]);
    } else if (touchRoot.getAttribute) {
      buttons.push(touchRoot);
    }
  }
  const buttonHandlers = [];
  for (let i = 0; i < buttons.length; i++) {
    const btn = buttons[i];
    const handler = (e) => {
      if (e && typeof e.preventDefault === "function") e.preventDefault();
      handleTouchButton(btn);
    };
    on(btn, "click", handler, false);
    buttonHandlers.push(handler);
  }

  function destroy() {
    for (let i = 0; i < listeners.length; i++) {
      const [el, type, fn, o] = listeners[i];
      try { el.removeEventListener(type, fn, o); } catch (_) { /* ignore */ }
    }
    listeners.length = 0;
    swipeActive = false;
    swipeReported = false;
    swipeId = null;
  }

  return {
    handleKey,
    handleTouchButton,
    pointerDown,
    pointerMove,
    pointerUp,
    destroy
  };
}
