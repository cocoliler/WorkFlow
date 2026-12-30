import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIRS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", a: "left", s: "down", d: "right",
  W: "up", A: "left", S: "down", D: "right"
};
const DIR_SET = {up: true, down: true, left: true, right: true};
const PAUSE_KEYS = { " ": true, Spacebar: true, p: true, P: true };

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx), ay = Math.abs(dy);
  const sum = ax + ay;
  if (sum < SWIPE_MIN) return null;
  const mx = Math.max(ax, ay), mn = Math.min(ax, ay);
  if (mx < SWIPE_RATIO * mn) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : null;
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : null;

  const emitStatus = () => { if (onStatus) onStatus(game.status, game); };

  function queue(dir) {
    const res = queueDirection(game, dir);
    if (res === "queued" && onChange) onChange(dir, game);
    return res;
  }

  function handleKey(ev) {
    if (!ev || ev.repeat) return null;
    const key = ev.key;
    if (!key) return null;
    if (PAUSE_KEYS[key]) {
      if (ev.preventDefault) ev.preventDefault();
      togglePause(game);
      emitStatus();
      return "pause";
    }
    if (key === "r" || key === "R") {
      if (ev.preventDefault) ev.preventDefault();
      resetGame(game);
      emitStatus();
      return "reset";
    }
    const dir = KEY_DIRS[key];
    if (!dir) return null;
    if (ev.preventDefault) ev.preventDefault();
    return queue(dir);
  }

  function handleTouchButton(ev, explicitDir) {
    let dir = explicitDir;
    if (!dir) {
      const btn = ev && ev.currentTarget ? ev.currentTarget : null;
      const node = btn || (ev && ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null);
      dir = node && node.getAttribute ? node.getAttribute("data-dir") : null;
    }
    if (!DIR_SET[dir]) return null;
    return queue(dir);
  }

  const ptr = {id: null, startX: 0, startY: 0, fired: false};

  function resetPointer() {
    ptr.id = null;
    ptr.startX = 0;
    ptr.startY = 0;
    ptr.fired = false;
  }

  function pointerDown(ev) {
    if (!ev) return null;
    resetPointer();
    ptr.id = ev.pointerId === undefined ? 0 : ev.pointerId;
    ptr.startX = ev.clientX || 0;
    ptr.startY = ev.clientY || 0;
    ptr.fired = false;
    return null;
  }

  function pointerMove(ev) {
    if (!ev || ptr.id === null || ptr.fired) return null;
    const pid = ev.pointerId === undefined ? 0 : ev.pointerId;
    if (pid !== ptr.id) return null;
    const dx = (ev.clientX || 0) - ptr.startX;
    const dy = (ev.clientY || 0) - ptr.startY;
    const dir = classifySwipe(dx, dy);
    if (!dir) return null;
    ptr.fired = true;
    return queue(dir);
  }

  function pointerUp(ev) {
    if (!ev) return resetPointer();
    const pid = ev.pointerId === undefined ? 0 : ev.pointerId;
    if (ptr.id === null || pid === ptr.id) resetPointer();
    return null;
  }

  function pointerCancel(ev) { return pointerUp(ev); }

  const listeners = [];
  const buttons = [];
  const btnHandlers = [];

  if (target && target.addEventListener) {
    target.addEventListener("keydown", handleKey);
    listeners.push([target, "keydown", handleKey]);
  }
  if (root && root.addEventListener) {
    root.addEventListener("pointerdown", pointerDown);
    root.addEventListener("pointermove", pointerMove);
    root.addEventListener("pointerup", pointerUp);
    root.addEventListener("pointercancel", pointerCancel);
    listeners.push([root, "pointerdown", pointerDown], [root, "pointermove", pointerMove],
      [root, "pointerup", pointerUp], [root, "pointercancel", pointerCancel]);
  }
  if (touchRoot) {
    const nodes = typeof touchRoot.querySelectorAll === "function"
      ? Array.from(touchRoot.querySelectorAll("[data-dir]"))
      : (touchRoot.getAttribute && DIR_SET[touchRoot.getAttribute("data-dir")] ? [touchRoot] : []);
    for (const btn of nodes) {
      const handler = (ev) => handleTouchButton(ev);
      btn.addEventListener("click", handler);
      buttons.push(btn); btnHandlers.push(handler);
      listeners.push([btn, "click", handler]);
    }
  }

  function destroy() {
    for (const [node, type, fn] of listeners) {
      if (node && node.removeEventListener) node.removeEventListener(type, fn);
    }
    listeners.length = 0; buttons.length = 0; btnHandlers.length = 0;
    resetPointer();
  }

  return {handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp, destroy};
}
