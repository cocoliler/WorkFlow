import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx), ay = Math.abs(dy);
  if (!Number.isFinite(ax) || !Number.isFinite(ay)) return null;
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  return ax >= ay ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
}

const KEYS = {
  arrowup: "up", arrowdown: "down", arrowleft: "left", arrowright: "right",
  w: "up", s: "down", a: "left", d: "right",
};

const TOUCH_DIRS = ["up", "down", "left", "right"];

function keyOf(e) {
  const k = e.key;
  return typeof k === "string" ? k.toLowerCase() : "";
}

function touchButtons(touchRoot) {
  if (!touchRoot) return [];
  const found = touchRoot.querySelectorAll ? touchRoot.querySelectorAll("[data-dir]") : [];
  const out = [];
  for (let i = 0; i < found.length; i++) {
    const el = found[i];
    const raw = el.getAttribute("data-dir") || el.dataset?.dir || "";
    const dir = String(raw).toLowerCase();
    if (TOUCH_DIRS.includes(dir)) out.push({el, dir});
  }
  return out;
}

export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : () => {};
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : () => {};
  const cleanups = [];
  let gestureId = null, startX = 0, startY = 0, swiped = false;

  function bind(el, type, fn) {
    if (!el || !el.addEventListener) return;
    el.addEventListener(type, fn, {passive: type.startsWith("pointer") || type === "touchstart"});
    cleanups.push(() => el.removeEventListener(type, fn));
  }

  function submit(dir, source) {
    const res = queueDirection(game, dir);
    if (res === "queued") onChange(dir, game, {source});
    onStatus(game && game.status);
    return res;
  }

  function handleKey(e) {
    if (!e) return;
    const k = keyOf(e);
    const dir = KEYS[k];
    if (dir) {
      if (e.repeat) return "repeat";
      if (e.preventDefault) e.preventDefault();
      return submit(dir, "keyboard");
    }
    if (k === " " || k === "spacebar" || k === "p") {
      if (e.repeat) return "repeat";
      if (e.preventDefault) e.preventDefault();
      togglePause(game);
      onStatus(game && game.status);
      return "pause";
    }
    if (k === "r") {
      if (e.repeat) return "repeat";
      if (e.preventDefault) e.preventDefault();
      resetGame(game);
      onStatus(game && game.status);
      return "reset";
    }
    return "ignored";
  }

  function handleTouchButton(dir) {
    const d = String(dir || "").toLowerCase();
    if (!TOUCH_DIRS.includes(d)) return "ignored";
    return submit(d, "touch");
  }

  function pointerDown(e) {
    if (!e) return;
    gestureId = e.pointerId === undefined ? null : e.pointerId;
    startX = e.clientX; startY = e.clientY; swiped = false;
  }

  function pointerMove(e) {
    if (!e || swiped) return null;
    if (gestureId !== null && e.pointerId !== undefined && e.pointerId !== gestureId) return null;
    const dir = classifySwipe(e.clientX - startX, e.clientY - startY);
    if (!dir) return null;
    swiped = true;
    return submit(dir, "swipe");
  }

  function pointerUp() { gestureId = null; swiped = false; }

  if (target) bind(target, "keydown", handleKey);
  if (root) {
    bind(root, "pointerdown", pointerDown);
    bind(root, "pointermove", pointerMove);
    bind(root, "pointerup", pointerUp);
    bind(root, "pointercancel", pointerUp);
    bind(root, "pointerleave", pointerUp);
  }
  for (const {el, dir} of touchButtons(touchRoot)) {
    bind(el, "click", () => handleTouchButton(dir));
  }

  function destroy() {
    while (cleanups.length) { try { cleanups.pop()(); } catch (_) {} }
  }

  return {handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp, destroy};
}
