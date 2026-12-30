import { queueDirection, togglePause, resetGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

export const KEY_MAP = {
  ArrowUp: "up",
  ArrowDown: "down",
  ArrowLeft: "left",
  ArrowRight: "right",
  KeyW: "up",
  KeyS: "down",
  KeyA: "left",
  KeyD: "right",
  w: "up",
  s: "down",
  a: "left",
  d: "right"
};

export function classifySwipe(dx, dy) {
  const x = Number(dx) || 0;
  const y = Number(dy) || 0;
  const ax = Math.abs(x);
  const ay = Math.abs(y);
  if (ax + ay < SWIPE_MIN) return null;
  const major = Math.max(ax, ay);
  const minor = Math.min(ax, ay);
  if (major < SWIPE_RATIO * minor) return null;
  if (ax > ay) return x > 0 ? "right" : "left";
  return y > 0 ? "down" : "up";
}

export function createTickScheduler(step, minInterval) {
  let handle = null;
  let last = 0;
  let running = false;
  function frame(now) {
    if (!running) return;
    const interval = Math.max(minInterval || 16, Number(step()) || 0);
    if (now - last >= interval) {
      last = now;
      step();
    }
    handle = requestAnimationFrame(frame);
  }
  return {
    start() {
      if (running) return;
      running = true;
      last = 0;
      handle = requestAnimationFrame(frame);
    },
    stop() {
      running = false;
      if (handle && typeof cancelAnimationFrame === "function") cancelAnimationFrame(handle);
      handle = null;
    },
    get running() {
      return running;
    }
  };
}

function readKeyDir(event) {
  if (typeof event.code === "string" && KEY_MAP[event.code]) return KEY_MAP[event.code];
  const key = typeof event.key === "string" ? event.key : "";
  if (key.length === 1) {
    const lower = key.toLowerCase();
    if (KEY_MAP[lower]) return KEY_MAP[lower];
  }
  if (KEY_MAP[key]) return KEY_MAP[key];
  return null;
}

export function mountInput(game, options = {}) {
  const target = options.target || (typeof window !== "undefined" ? window : null);
  const root = options.root || null;
  const touchRoot = options.touchRoot || null;
  const onChange = typeof options.onChange === "function" ? options.onChange : null;
  const onStatus = typeof options.onStatus === "function" ? options.onStatus : null;

  function emitChange(direction, result) {
    if (onChange) onChange(direction, result, game);
  }

  function emitStatus() {
    if (onStatus) onStatus(game.status, game);
  }

  function submitDir(dir, source) {
    if (!dir) return null;
    const result = queueDirection(game, dir);
    if (result === "queued") emitChange(dir, result);
    return result;
  }

  function handleKey(event) {
    if (!event) return;
    if (event.repeat) return;
    const dir = readKeyDir(event);
    if (dir) {
      if (typeof event.preventDefault === "function") event.preventDefault();
      submitDir(dir, "keyboard");
      return;
    }
    const key = typeof event.key === "string" ? event.key : "";
    const code = event.code;
    if (key === " " || code === "Space" || key === "Spacebar" || key === "p" || key === "P" || code === "KeyP") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      togglePause(game);
      emitStatus();
      return;
    }
    if (key === "r" || key === "R" || code === "KeyR") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      resetGame(game);
      emitStatus();
    }
  }

  function handleTouchButton(buttonOrDir) {
    let dir = null;
    if (typeof buttonOrDir === "string") {
      dir = buttonOrDir;
    } else if (buttonOrDir) {
      const raw = typeof buttonOrDir.getAttribute === "function"
        ? buttonOrDir.getAttribute("data-dir")
        : buttonOrDir.dataset && buttonOrDir.dataset.dir;
      dir = raw || buttonOrDir["data-dir"];
    }
    if (dir !== "up" && dir !== "down" && dir !== "left" && dir !== "right") return null;
    return submitDir(dir, "touch");
  }

  const pointer = { active: false, id: null, x: 0, y: 0, fired: false };

  function pointerDown(event) {
    if (!event) return;
    if (pointer.active) return;
    const x = typeof event.clientX === "number" ? event.clientX : event.x;
    const y = typeof event.clientY === "number" ? event.clientY : event.y;
    pointer.active = true;
    pointer.id = event.pointerId;
    pointer.x = Number(x) || 0;
    pointer.y = Number(y) || 0;
    pointer.fired = false;
  }

  function pointerMove(event) {
    if (!event || !pointer.active || pointer.fired) return;
    if (pointer.id != null && event.pointerId != null && event.pointerId !== pointer.id) return;
    const x = typeof event.clientX === "number" ? event.clientX : event.x;
    const y = typeof event.clientY === "number" ? event.clientY : event.y;
    const dir = classifySwipe((Number(x) || 0) - pointer.x, (Number(y) || 0) - pointer.y);
    if (!dir) return;
    pointer.fired = true;
    submitDir(dir, "swipe");
  }

  function pointerUp(event) {
    if (pointer.id != null && event && event.pointerId != null && event.pointerId !== pointer.id) return;
    pointer.active = false;
    pointer.id = null;
    pointer.fired = false;
  }

  const pointerCancel = pointerUp;

  const teardown = [];
  function listen(node, type, handler) {
    if (!node || typeof node.addEventListener !== "function") return;
    node.addEventListener(type, handler);
    teardown.push(() => {
      if (typeof node.removeEventListener === "function") node.removeEventListener(type, handler);
    });
  }

  listen(target, "keydown", handleKey);
  listen(root, "pointerdown", pointerDown);
  listen(root, "pointermove", pointerMove);
  listen(root, "pointerup", pointerUp);
  listen(root, "pointercancel", pointerCancel);

  let buttons = [];
  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    buttons = Array.prototype.slice.call(touchRoot.querySelectorAll("[data-dir]"));
    buttons.forEach((btn) => {
      listen(btn, "click", (event) => {
        if (event && typeof event.preventDefault === "function") event.preventDefault();
        handleTouchButton(btn);
      });
    });
  }

  function destroy() {
    while (teardown.length) {
      const off = teardown.pop();
      try { off(); } catch (err) { /* ignore */ }
    }
    pointer.active = false;
    pointer.fired = false;
    pointer.id = null;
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

export default mountInput;
