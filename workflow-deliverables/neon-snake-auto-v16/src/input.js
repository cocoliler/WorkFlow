import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIR = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
  W: "up", S: "down", A: "left", D: "right"
};
const DIR_VALUES = { up: "up", down: "down", left: "left", right: "right" };

/**
 * Classify a swipe delta. Returns "left"|"right"|"up"|"down" or null.
 * ax=abs(dx), ay=abs(dy); null when ax+ay < SWIPE_MIN or
 * max(ax,ay) < SWIPE_RATIO * min(ax,ay); otherwise the dominant axis.
 */
export function classifySwipe(dx, dy) {
  const x = Number(dx) || 0;
  const y = Number(dy) || 0;
  const ax = Math.abs(x);
  const ay = Math.abs(y);
  const big = Math.max(ax, ay);
  const small = Math.min(ax, ay);
  if (ax + ay < SWIPE_MIN) return null;
  if (big < SWIPE_RATIO * small) return null;
  if (ax >= ay) return x > 0 ? "right" : "left";
  return y > 0 ? "down" : "up";
}

/**
 * Standalone tick scheduler built on requestAnimationFrame + game.intervalMs.
 * The controller (app.js) owns its own loop; this helper is exported for
 * headless use and guarantees at most one stepGame call per interval.
 */
export function createTickScheduler(options) {
  const opts = options || {};
  let rafId = null;
  let last = 0;
  let running = false;
  const raf = opts.requestAnimationFrame || (typeof requestAnimationFrame === "function" ? requestAnimationFrame : null);
  const caf = opts.cancelAnimationFrame || (typeof cancelAnimationFrame === "function" ? cancelAnimationFrame : null);

  function tick(ts) {
    if (!running) return;
    if (last === 0) last = ts;
    const dt = ts - last;
    const game = opts.game;
    if (game && dt >= game.intervalMs) {
      last = ts;
      if (typeof opts.step === "function") opts.step(game, game.intervalMs);
      if (typeof opts.onTick === "function") opts.onTick(game);
    }
    if (running && raf) rafId = raf(tick);
  }

  return {
    start() {
      if (running) return;
      running = true;
      last = 0;
      if (raf) rafId = raf(tick);
    },
    stop() {
      running = false;
      if (rafId !== null && caf) caf(rafId);
      rafId = null;
    },
    isRunning() { return running; }
  };
}

export function mountInput(game, opts) {
  const options = opts || {};
  const target = options.target || (typeof window !== "undefined" ? window : null);
  const root = options.root || null;
  const touchRoot = options.touchRoot || null;
  const onChange = typeof options.onChange === "function" ? options.onChange : () => {};
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : () => {};

  function reportDirection(dir) {
    if (!dir || !DIR_VALUES[dir]) return false;
    const result = queueDirection(game, dir);
    if (result === "queued" || result === "duplicate") {
      onChange(dir, result);
      return true;
    }
    return false;
  }

  function handleKey(event) {
    if (!event || event.repeat) return;
    const key = event.key;
    if (!key) return;
    const dir = KEY_DIR[key];
    if (dir) {
      if (event.preventDefault) event.preventDefault();
      if (game.status === "ready") game.status = "running";
      reportDirection(dir);
      return;
    }
    if (key === " " || key === "Spacebar" || key === "p" || key === "P") {
      if (event.preventDefault) event.preventDefault();
      if (togglePause(game)) onStatus(game.status);
      return;
    }
    if (key === "r" || key === "R") {
      if (event.preventDefault) event.preventDefault();
      resetGame(game);
      onStatus(game.status);
    }
  }

  if (target && typeof target.addEventListener === "function") {
    target.addEventListener("keydown", handleKey);
  }

  // Pointer swipe on root: one direction report per gesture.
  let activePointer = null;
  let startX = 0;
  let startY = 0;
  let reported = false;

  function onPointerDown(event) {
    const t = event.target;
    if (t && t.tagName === "BUTTON") return;
    activePointer = event.pointerId !== undefined ? event.pointerId : 0;
    startX = event.clientX || 0;
    startY = event.clientY || 0;
    reported = false;
  }

  function onPointerMove(event) {
    if (activePointer === null) return;
    const pid = event.pointerId !== undefined ? event.pointerId : 0;
    if (pid !== activePointer) return;
    if (reported) return;
    const dx = (event.clientX || 0) - startX;
    const dy = (event.clientY || 0) - startY;
    if (Math.abs(dx) + Math.abs(dy) < SWIPE_MIN) return;
    const dir = classifySwipe(dx, dy);
    if (dir) {
      reported = true;
      if (game.status === "ready") game.status = "running";
      reportDirection(dir);
    }
  }

  function onPointerUp(event) {
    if (activePointer === null) return;
    const pid = event.pointerId !== undefined ? event.pointerId : 0;
    if (event.pointerId !== undefined && pid !== activePointer) return;
    activePointer = null;
    reported = false;
  }

  if (root && typeof root.addEventListener === "function") {
    root.addEventListener("pointerdown", onPointerDown);
    root.addEventListener("pointermove", onPointerMove);
    root.addEventListener("pointerup", onPointerUp);
    root.addEventListener("pointercancel", onPointerUp);
  }

  const listeners = [];
  function bind(el, type, fn) {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, fn);
    listeners.push({el, type, fn});
  }

  // Every [data-dir] button inside touchRoot drives the same queueDirection.
  if (touchRoot && typeof touchRoot.addEventListener === "function") {
    const buttons = touchRoot.querySelectorAll ? touchRoot.querySelectorAll("[data-dir]") : [];
    for (let i = 0; i < buttons.length; i++) {
      (function (btn) {
        bind(btn, "click", function (event) {
          if (event.preventDefault) event.preventDefault();
          const raw = btn.getAttribute("data-dir");
          const dir = DIR_VALUES[String(raw || "").toLowerCase()];
          if (!dir) return;
          if (game.status === "ready") game.status = "running";
          reportDirection(dir);
        });
      })(buttons[i]);
    }
  }

  return {
    handleKey,
    reportDirection,
    destroy() {
      if (target && typeof target.removeEventListener === "function") {
        target.removeEventListener("keydown", handleKey);
      }
      if (root && typeof root.removeEventListener === "function") {
        root.removeEventListener("pointerdown", onPointerDown);
        root.removeEventListener("pointermove", onPointerMove);
        root.removeEventListener("pointerup", onPointerUp);
        root.removeEventListener("pointercancel", onPointerUp);
      }
      for (let i = 0; i < listeners.length; i++) {
        const l = listeners[i];
        if (l.el && l.el.removeEventListener) l.el.removeEventListener(l.type, l.fn);
      }
      listeners.length = 0;
    }
  };
}
