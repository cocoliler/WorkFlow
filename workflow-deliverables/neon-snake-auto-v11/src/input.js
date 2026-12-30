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

const VALID_DIRS = { up: 1, down: 1, left: 1, right: 1 };

function isDir(d) {
  return typeof d === "string" && VALID_DIRS[d] === 1;
}

function normDir(d) {
  return typeof d === "string" ? d.trim().toLowerCase() : "";
}

/**
 * 判定一次滑动手势的意图方向。
 * 位移不足 24px，或主轴未达到次轴的 1.5 倍时返回 null。
 */
export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  const max = Math.max(ax, ay);
  const min = Math.min(ax, ay);
  if (ax + ay < SWIPE_MIN) return null;
  if (max < SWIPE_RATIO * min) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

/**
 * 键盘 / 滑动手势 / 触控方向键共用的方向意图入口，统一交给 core 的队列规则。
 */
function emit(game, dir, onChange) {
  if (!game || !isDir(dir)) return "invalid";
  const result = queueDirection(game, dir);
  if (result === "queued" && typeof onChange === "function") onChange(dir, game);
  return result;
}

export function mountInput(game, options) {
  const opts = options || {};
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || target;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : null;
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : null;

  const disposers = [];
  function on(el, type, handler, which) {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, handler, which);
    disposers.push(() => el.removeEventListener(type, handler, which));
  }

  // ---- 键盘：方向键 / WASD，空格与 P 暂停，R 重开 ----
  function handleKeydown(event) {
    if (!event) return;
    if (event.repeat) return;
    const key = normDir(event.key);
    if (key === " " || key === "spacebar" || key === "space") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      togglePause(game);
      if (onStatus) onStatus(game.status, game);
      return;
    }
    if (key === "p") {
      togglePause(game);
      if (onStatus) onStatus(game.status, game);
      return;
    }
    if (key === "r") {
      resetGame(game);
      if (onStatus) onStatus(game.status, game);
      return;
    }
    const dir = KEY_DIRS[key];
    if (!dir) return;
    if (typeof event.preventDefault === "function") event.preventDefault();
    emit(game, dir, onChange);
  }
  on(target, "keydown", handleKeydown, false);

  // ---- 指针滑动：同一手势内只上报一次方向，结束后重置 ----
  const pointer = { id: null, x: 0, y: 0, reported: false };
  function startGesture(id, x, y) {
    pointer.id = id;
    pointer.x = x;
    pointer.y = y;
    pointer.reported = false;
  }
  function moveGesture(x, y) {
    if (pointer.reported) return;
    const dir = classifySwipe(x - pointer.x, y - pointer.y);
    if (!dir) return;
    pointer.reported = true;
    pointer.x = x;
    pointer.y = y;
    emit(game, dir, onChange);
  }
  function endGesture() {
    pointer.id = null;
    pointer.reported = false;
  }

  on(
    root,
    "pointerdown",
    (event) => {
      if (!event) return;
      if (typeof event.button === "number" && event.button !== 0) return;
      startGesture(event.pointerId == null ? 0 : event.pointerId, event.clientX || 0, event.clientY || 0);
    },
    false
  );
  on(
    root,
    "pointermove",
    (event) => {
      if (!event) return;
      if (pointer.id === null) return;
      const id = event.pointerId == null ? 0 : event.pointerId;
      if (id !== pointer.id) return;
      moveGesture(event.clientX || 0, event.clientY || 0);
    },
    false
  );
  on(root, "pointerup", endGesture, false);
  on(root, "pointercancel", endGesture, false);

  // 无 PointerEvent 环境的触摸回退，判定规则与滑动完全一致
  const touch = { active: false, x: 0, y: 0, reported: false };
  on(
    root,
    "touchstart",
    (event) => {
      const t = event && event.touches && event.touches[0];
      if (!t) return;
      touch.active = true;
      touch.x = t.clientX || 0;
      touch.y = t.clientY || 0;
      touch.reported = false;
    },
    { passive: true }
  );
  on(
    root,
    "touchmove",
    (event) => {
      const t = event && event.touches && event.touches[0];
      if (!touch.active || !t || touch.reported) return;
      const dir = classifySwipe((t.clientX || 0) - touch.x, (t.clientY || 0) - touch.y);
      if (!dir) return;
      touch.reported = true;
      emit(game, dir, onChange);
    },
    { passive: true }
  );
  const touchEnd = () => {
    touch.active = false;
    touch.reported = false;
  };
  on(root, "touchend", touchEnd, { passive: true });
  on(root, "touchcancel", touchEnd, { passive: true });

  // ---- 触控方向键：touchRoot 内每个 [data-dir] 按钮一次 click 触发一次入队 ----
  function handleTouchClick(event) {
    const node = event && event.currentTarget ? event.currentTarget : null;
    const attr = node && typeof node.getAttribute === "function" ? node.getAttribute("data-dir") : "";
    const dir = normDir(attr);
    if (!isDir(dir)) return;
    if (typeof event.preventDefault === "function") event.preventDefault();
    emit(game, dir, onChange);
  }
  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    const buttons = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < buttons.length; i++) on(buttons[i], "click", handleTouchClick, false);
  } else if (touchRoot) {
    on(touchRoot, "click", handleTouchClick, false);
  }

  return {
    classifySwipe,
    handleTouchClick,
    handleKeydown,
    destroy() {
      while (disposers.length) {
        const off = disposers.pop();
        try {
          off();
        } catch (e) {
          /* 忽略卸载异常 */
        }
      }
    }
  };
}

export function createTickScheduler(game, options) {
  const opts = options || {};
  const step = typeof opts.step === "function" ? opts.step : null;
  const onTick = typeof opts.onTick === "function" ? opts.onTick : null;
  const nowFn = typeof opts.now === "function" ? opts.now : () => Date.now();
  const rafFn =
    typeof opts.raf === "function"
      ? opts.raf
      : typeof requestAnimationFrame === "function"
      ? requestAnimationFrame
      : (fn) => setTimeout(() => fn(nowFn()), 16);
  const cafFn =
    typeof opts.caf === "function"
      ? opts.caf
      : typeof cancelAnimationFrame === "function"
      ? cancelAnimationFrame
      : clearTimeout;

  let handle = null;
  let last = 0;
  let running = false;

  function loop() {
    if (!running) return;
    const now = nowFn();
    if (last === 0) last = now;
    const interval = game && game.intervalMs ? game.intervalMs : 160;
    if (now - last >= interval) {
      last = now;
      const result = step ? step(game) : null;
      if (onTick) onTick(game, result);
    }
    handle = rafFn(loop);
  }

  return {
    start() {
      if (running) return;
      running = true;
      last = 0;
      handle = rafFn(loop);
    },
    stop() {
      running = false;
      if (handle != null) cafFn(handle);
      handle = null;
    },
    isRunning() {
      return running;
    }
  };
}
