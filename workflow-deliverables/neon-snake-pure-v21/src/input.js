import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIRS = {
  ArrowUp: "up", arrowup: "up", w: "up", W: "up",
  ArrowDown: "down", arrowdown: "down", s: "down", S: "down",
  ArrowLeft: "left", arrowleft: "left", a: "left", A: "left",
  ArrowRight: "right", arrowright: "right", d: "right", D: "right"
};

const DATA_DIRS = {up: "up", down: "down", left: "left", right: "right"};

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx), ay = Math.abs(dy);
  const max = Math.max(ax, ay), min = Math.min(ax, ay);
  if (ax + ay < SWIPE_MIN) return null;
  if (max < SWIPE_RATIO * min) return null;
  if (ax > ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler(run, intervalFn) {
  let id = null, running = false;
  const tick = () => { id = null; if (!running) return; run(); if (running) id = setTimeout(tick, intervalFn()); };
  return {
    start() { if (running) return; running = true; id = setTimeout(tick, intervalFn()); },
    stop() { running = false; if (id !== null) { clearTimeout(id); id = null; } },
    get running() { return running; }
  };
}

export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : () => {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : () => {};
  const cleanups = [];
  const bind = (el, type, fn, o) => { el.addEventListener(type, fn, o); cleanups.push(() => el.removeEventListener(type, fn, o)); };
  let gesture = null;
  let last = null;

  const fire = (dir) => {
    if (!dir) return;
    const res = queueDirection(game, dir);
    last = res;
    if (res === "queued") onChange(game, dir);
    return res;
  };

  const handleKey = (ev) => {
    if (!ev || ev.repeat) return;
    const k = ev.key;
    if (KEY_DIRS[k]) {
      if (ev.preventDefault) ev.preventDefault();
      fire(KEY_DIRS[k]);
      return;
    }
    if (k === " " || k === "Spacebar" || k === "p" || k === "P") {
      if (ev.preventDefault) ev.preventDefault();
      togglePause(game);
      onStatus(game.status);
      return;
    }
    if (k === "r" || k === "R") {
      if (ev.preventDefault) ev.preventDefault();
      resetGame(game);
      onStatus(game.status);
    }
  };

  const handleTouchButton = (btn) => {
    const raw = btn && btn.getAttribute ? btn.getAttribute("data-dir") : (btn && btn.dir);
    const dir = DATA_DIRS[String(raw || "").toLowerCase()];
    if (!dir) return;
    fire(dir);
  };

  if (target && target.addEventListener) bind(target, "keydown", handleKey);

  const pointerDown = (ev) => {
    if (!ev) return;
    const id = ev.pointerId === undefined ? 0 : ev.pointerId;
    gesture = {id, x0: ev.clientX, y0: ev.clientY, done: false};
  };

  const pointerMove = (ev) => {
    if (!gesture || gesture.done || !ev) return;
    const id = ev.pointerId === undefined ? 0 : ev.pointerId;
    if (id !== gesture.id) return;
    const dx = (ev.clientX || 0) - gesture.x0;
    const dy = (ev.clientY || 0) - gesture.y0;
    if (Math.abs(dx) + Math.abs(dy) < SWIPE_MIN) return;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    gesture.done = true;
    gesture.dir = dir;
    fire(dir);
  };

  const pointerUp = (ev) => {
    if (!gesture || !ev) { gesture = null; return; }
    const id = ev.pointerId === undefined ? 0 : ev.pointerId;
    if (id === gesture.id && !gesture.done) pointerMove(ev);
    gesture = null;
  };

  const pointerCancel = () => { gesture = null; };

  if (root && root.addEventListener) {
    bind(root, "pointerdown", pointerDown);
    bind(root, "pointermove", pointerMove);
    bind(root, "pointerup", pointerUp);
    bind(root, "pointercancel", pointerCancel);
    bind(root, "pointerleave", pointerCancel);
  }

  if (touchRoot && touchRoot.querySelectorAll) {
    const buttons = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < buttons.length; i++) {
      const btn = buttons[i];
      if (!btn || !btn.addEventListener) continue;
      bind(btn, "click", () => handleTouchButton(btn));
    }
  }

  return {
    handleKey,
    handleTouchButton,
    pointerDown,
    pointerMove,
    pointerUp,
    pointerCancel,
    get last() { return last; },
    destroy() { while (cleanups.length) { const fn = cleanups.pop(); try { fn(); } catch (e) {} } gesture = null; }
  };
}

export default {SWIPE_MIN, SWIPE_RATIO, classifySwipe, createTickScheduler, mountInput};
