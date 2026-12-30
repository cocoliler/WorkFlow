import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const DIRS = ["up", "down", "left", "right"];
const KEYMAP = {
  ArrowUp: "up",
  ArrowDown: "down",
  ArrowLeft: "left",
  ArrowRight: "right",
  w: "up",
  a: "left",
  s: "down",
  d: "right"
};

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  if (ax + ay < SWIPE_MIN) return null;
  const major = Math.max(ax, ay);
  const minor = Math.min(ax, ay);
  if (major < SWIPE_RATIO * minor) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function mountInput(game, options = {}) {
  const target = options.target || (typeof window !== "undefined" ? window : null);
  const root = options.root || null;
  const touchRoot = options.touchRoot || null;
  const onChange = typeof options.onChange === "function" ? options.onChange : function () {};
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : function () {};

  function emitDirection(dir) {
    if (!dir) return false;
    const result = queueDirection(game, dir);
    if (result && result.queued) {
      onChange(dir, game);
      return true;
    }
    return false;
  }

  function handleKey(event) {
    const key = event && typeof event.key === "string" ? event.key : "";
    const lower = key.length === 1 ? key.toLowerCase() : key;
    const dir = KEYMAP[lower];
    if (dir) {
      if (event.repeat) return false;
      return emitDirection(dir);
    }
    if (lower === " " || lower === "Spacebar" || lower === "p" || lower === "P") {
      if (event.repeat) return false;
      togglePause(game);
      onStatus(game && game.status);
      return true;
    }
    if (lower === "r" || lower === "R") {
      if (event.repeat) return false;
      resetGame(game);
      onStatus(game && game.status);
      return true;
    }
    return false;
  }

  function handleTouchButton(button) {
    let dir = null;
    if (typeof button === "string") dir = button;
    else if (button && button.dataset && button.dataset.dir) dir = button.dataset.dir;
    else if (button && button.getAttribute) dir = button.getAttribute("data-dir");
    if (DIRS.indexOf(dir) === -1) return false;
    return emitDirection(dir);
  }

  let activePointer = null;
  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let fired = false;

  function pointerDown(event) {
    if (event && event.pointerId != null) {
      if (pointerId != null && pointerId !== event.pointerId) return;
      pointerId = event.pointerId;
    }
    activePointer = event || {};
    startX = (event && event.clientX) || 0;
    startY = (event && event.clientY) || 0;
    fired = false;
  }

  function pointerMove(event) {
    if (!activePointer || fired) return;
    const dx = ((event && event.clientX) || 0) - startX;
    const dy = ((event && event.clientY) || 0) - startY;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    fired = true;
    emitDirection(dir);
  }

  function pointerUp() {
    activePointer = null;
    pointerId = null;
    startX = 0;
    startY = 0;
    fired = false;
  }

  function onClick(event) {
    const el = event && event.currentTarget ? event.currentTarget : event && event.target;
    handleTouchButton(el);
  }

  function onKeyDown(event) {
    const handled = handleKey(event);
    if (handled && event && event.preventDefault) event.preventDefault();
  }

  if (target && target.addEventListener) target.addEventListener("keydown", onKeyDown);

  const buttons = [];
  if (touchRoot && touchRoot.querySelectorAll) {
    const nodes = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < nodes.length; i++) {
      const node = nodes[i];
      node.addEventListener("click", onClick);
      buttons.push(node);
    }
  }

  if (root && root.addEventListener) {
    root.addEventListener("pointerdown", pointerDown);
    root.addEventListener("pointermove", pointerMove);
    root.addEventListener("pointerup", pointerUp);
    root.addEventListener("pointercancel", pointerUp);
  }

  function destroy() {
    if (target && target.removeEventListener) target.removeEventListener("keydown", onKeyDown);
    for (let i = 0; i < buttons.length; i++) buttons[i].removeEventListener("click", onClick);
    buttons.length = 0;
    if (root && root.removeEventListener) {
      root.removeEventListener("pointerdown", pointerDown);
      root.removeEventListener("pointermove", pointerMove);
      root.removeEventListener("pointerup", pointerUp);
      root.removeEventListener("pointercancel", pointerUp);
    }
    activePointer = null;
    pointerId = null;
    fired = false;
  }

  return {
    handleKey: handleKey,
    handleTouchButton: handleTouchButton,
    pointerDown: pointerDown,
    pointerMove: pointerMove,
    pointerUp: pointerUp,
    destroy: destroy
  };
}
