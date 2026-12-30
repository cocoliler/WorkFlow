import { queueDirection, togglePause, resetGame, stepGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

export const KEY_DIRS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", a: "left", s: "down", d: "right"
};
const VALID_DIRS = ["up", "down", "left", "right"];

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx) || 0;
  const ay = Math.abs(dy) || 0;
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax === ay) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler(game, options) {
  const opts = options || {};
  const raf = opts.requestAnimationFrame || (typeof requestAnimationFrame === "function" ? requestAnimationFrame : function (cb) { return setTimeout(function () { cb(Date.now()); }, 16); });
  const caf = opts.cancelAnimationFrame || (typeof cancelAnimationFrame === "function" ? cancelAnimationFrame : clearTimeout);
  const onStep = typeof opts.onStep === "function" ? opts.onStep : function (result) { return result; };
  const now = typeof opts.now === "function" ? opts.now : function () { return (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()); };
  let handle = null, last = 0, running = false;

  function frame(t) {
    if (!running) return;
    const elapsed = t - last;
    if (elapsed >= game.intervalMs) {
      last = t;
      const result = stepGame(game, elapsed);
      if (result && result.moved) onStep(result);
    }
    handle = raf(frame);
  }

  return {
    start: function () {
      if (running) return;
      running = true;
      last = now();
      handle = raf(frame);
    },
    stop: function () {
      running = false;
      if (handle !== null) { caf(handle); handle = null; }
    },
    isRunning: function () { return running; }
  };
}

export function mountInput(game, options) {
  const opts = options || {};
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : function () {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : function () {};
  const removers = [];

  function on(el, type, fn, opt) {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, fn, opt);
    removers.push(function () { el.removeEventListener(type, fn, opt); });
  }

  function submit(dir) {
    if (VALID_DIRS.indexOf(dir) === -1) return null;
    const result = queueDirection(game, dir);
    onChange({ direction: dir, result: result });
    return result;
  }

  function handleKey(e) {
    if (e.repeat) return;
    const raw = e.key == null ? "" : String(e.key);
    const key = raw.length === 1 ? raw.toLowerCase() : raw;
    if (key === " " || key === "Spacebar" || key === "p") {
      if (typeof e.preventDefault === "function") e.preventDefault();
      const status = togglePause(game);
      onStatus(status, "pause");
      return;
    }
    if (key === "r") {
      if (typeof e.preventDefault === "function") e.preventDefault();
      resetGame(game);
      onStatus(game.status, "reset");
      return;
    }
    const dir = KEY_DIRS[key];
    if (!dir) return;
    if (typeof e.preventDefault === "function") e.preventDefault();
    submit(dir);
  }

  let pointerId = null;
  let startX = 0, startY = 0, fired = false;

  function onPointerDown(e) {
    if (e.pointerType === "mouse" && typeof e.button === "number" && e.button !== 0) return;
    pointerId = e.pointerId == null ? 0 : e.pointerId;
    startX = e.clientX || 0;
    startY = e.clientY || 0;
    fired = false;
  }

  function onPointerMove(e) {
    if (fired || pointerId === null) return;
    const pid = e.pointerId == null ? 0 : e.pointerId;
    if (pid !== pointerId) return;
    const dir = classifySwipe((e.clientX || 0) - startX, (e.clientY || 0) - startY);
    if (!dir) return;
    fired = true;
    submit(dir);
  }

  function onPointerUp(e) {
    const pid = e.pointerId == null ? 0 : e.pointerId;
    if (pointerId !== null && pid !== pointerId) return;
    pointerId = null;
    fired = false;
  }

  function onTouchButton(e) {
    const btn = e.currentTarget || e.target;
    const dir = btn && typeof btn.getAttribute === "function" ? btn.getAttribute("data-dir") : null;
    if (!dir || VALID_DIRS.indexOf(dir) === -1) return;
    if (typeof e.preventDefault === "function") e.preventDefault();
    submit(dir);
  }

  if (target) on(target, "keydown", handleKey);
  if (root) {
    on(root, "pointerdown", onPointerDown);
    on(root, "pointermove", onPointerMove);
    on(root, "pointerup", onPointerUp);
    on(root, "pointercancel", onPointerUp);
  }
  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    const buttons = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < buttons.length; i++) on(buttons[i], "click", onTouchButton);
  }

  return {
    dispose: function () { while (removers.length) removers.pop()(); }
  };
}

export default mountInput;
