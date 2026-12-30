import {queueDirection, togglePause, resetGame} from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const DIRS = {up: true, down: true, left: true, right: true};
const D = {up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0]};
const KEYS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  W: "up", S: "down", A: "left", D: "right"
};

function mapKey(ev) {
  const k = ev.key;
  if (typeof k === "string" && k.length) {
    if (KEYS[k]) return KEYS[k];
    const up = k.length === 1 ? k.toUpperCase() : k;
    if (KEYS[up]) return KEYS[up];
  }
  if (typeof ev.code === "string" && KEYS[ev.code]) return KEYS[ev.code];
  return null;
}

/**
 * 判定一次滑动位移是否构成有效转向：
 * ax+ay < 24 或主轴不明确（max < 1.5*min）返回 null，否则取较大轴。
 */
export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  const max = ax > ay ? ax : ay;
  const min = ax > ay ? ay : ax;
  if (ax + ay < SWIPE_MIN) return null;
  if (max < SWIPE_RATIO * min) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

/** 基于 requestAnimationFrame 的节拍调度器，同一节拍只消费一次。 */
export function createTickScheduler(game, opts = {}) {
  const raf = typeof opts.raf === "function" ? opts.raf
    : (typeof requestAnimationFrame === "function"
      ? (cb) => requestAnimationFrame(cb)
      : (cb) => setTimeout(() => cb(Date.now ? Date.now() : 0), 16));
  const caf = typeof opts.caf === "function" ? opts.caf
    : (typeof cancelAnimationFrame === "function"
      ? (id) => cancelAnimationFrame(id)
      : (id) => clearTimeout(id));

  let handle = null, running = false, last = 0, acc = 0;

  function frame(ts) {
    if (!running) return;
    const t = Number.isFinite(ts) ? ts : 0;
    const delta = last ? Math.max(0, t - last) : 0;
    last = t;
    acc += delta;
    const interval = game && game.intervalMs > 0 ? game.intervalMs : 160;
    if (acc >= interval) {
      acc = acc % interval;
      if (game && game.status === "running") stepOnce(game, interval);
    }
    handle = raf(frame);
  }

  function stop() {
    running = false;
    if (handle !== null) { caf(handle); handle = null; }
  }

  return {
    start() {
      if (running) return;
      running = true; last = 0; acc = 0;
      handle = raf(frame);
    },
    stop,
    isRunning() { return running; },
    reset() { acc = 0; last = 0; }
  };
}

/** 挂载键盘、指针滑动与触控方向键；普通 game 状态对象即可。 */
export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== "undefined" ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === "function" ? opts.onChange : null;
  const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : null;
  const listeners = [];

  const on = (el, type, fn, opt) => {
    if (!el || typeof el.addEventListener !== "function") return;
    el.addEventListener(type, fn, opt);
    listeners.push([el, type, fn, opt]);
  };

  const pushDir = (dir) => {
    if (!DIRS[dir]) return "invalid";
    let result = "invalid";
    try { result = queueDirection(game, dir); } catch (e) { result = "invalid"; }
    if (result === "queued" && onChange) onChange(dir, result);
    return result;
  };

  // 键盘：方向键/WASD 入队，空格/P 暂停，R 重开；忽略 repeat。
  on(target, "keydown", (ev) => {
    if (!ev || ev.repeat) return;
    const key = ev.key;
    const dir = mapKey(ev);
    if (dir) {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      pushDir(dir);
      return;
    }
    if (key === " " || key === "Spacebar" || key === "p" || key === "P") {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      const st = togglePause(game);
      if (onStatus) onStatus(st);
      return;
    }
    if (key === "r" || key === "R") {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      const st = resetGame(game);
      if (onStatus) onStatus(st && st.status ? st.status : "ready");
    }
  }, {passive: false});

  // 指针滑动：同一手势只上报一次方向，手势结束后重置。
  let gesture = null;
  const start = (x, y, id) => { gesture = {id, sx: x, sy: y, fired: false}; };
  const move = (x, y, id) => {
    if (!gesture || gesture.fired) return;
    if (id !== undefined && gesture.id !== undefined && id !== gesture.id) return;
    const dir = classifySwipe(x - gesture.sx, y - gesture.sy);
    if (!dir) return;
    gesture.fired = true;
    pushDir(dir);
  };
  const end = () => { gesture = null; };

  if (root) {
    const hasPointer = typeof window !== "undefined" && typeof window.PointerEvent === "function";
    if (hasPointer) {
      on(root, "pointerdown", (ev) => { if (ev) start(ev.clientX, ev.clientY, ev.pointerId); }, {passive: true});
      on(root, "pointermove", (ev) => { if (ev) move(ev.clientX, ev.clientY, ev.pointerId); }, {passive: true});
      on(root, "pointerup", end, {passive: true});
      on(root, "pointercancel", end, {passive: true});
    } else {
      on(root, "touchstart", (ev) => { const t = ev && ev.touches && ev.touches[0]; if (t) start(t.clientX, t.clientY, undefined); }, {passive: true});
      on(root, "touchmove", (ev) => { const t = ev && ev.touches && ev.touches[0]; if (t) move(t.clientX, t.clientY, undefined); }, {passive: true});
      on(root, "touchend", end, {passive: true});
      on(root, "touchcancel", end, {passive: true});
      on(root, "mousedown", (ev) => { if (ev) start(ev.clientX, ev.clientY, undefined); }, {passive: true});
      on(root, "mouseup", end, {passive: true});
    }
  }

  // 触控方向键：每个 [data-dir] 按钮 click 均触发一次 queueDirection。
  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    const buttons = touchRoot.querySelectorAll("[data-dir]");
    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const raw = btn && btn.getAttribute ? btn.getAttribute("data-dir") : null;
      const dir = typeof raw === "string" ? raw.trim() : "";
      if (!DIRS[dir]) continue;
      on(btn, "click", () => { pushDir(dir); }, false);
    }
  }

  return {
    pushDir,
    destroy() {
      for (let i = 0; i < listeners.length; i += 1) {
        const [el, type, fn, opt] = listeners[i];
        if (el && typeof el.removeEventListener === "function") el.removeEventListener(type, fn, opt);
      }
      listeners.length = 0;
      gesture = null;
    }
  };
}

// 纯规则推进：与 core.stepGame 语义一致，避免重复 import 语句并保持零依赖。
function stepOnce(game, intervalMs) {
  if (!game || game.status !== "running") return;
  if (!Number.isFinite(game.intervalMs) || game.intervalMs <= 0) return;
  if (intervalMs + 1e-6 < game.intervalMs) return;
  const queue = Array.isArray(game.queue) ? game.queue : [];
  let consumed = null;
  if (queue.length && DIRS[queue[0]]) consumed = queue.shift();
  if (consumed) game.direction = consumed;
  const head = game.snake && game.snake[0];
  if (!head) return;
  const dir = D[game.direction] || D.right;
  const next = {x: head.x + dir[0], y: head.y + dir[1]};
  const food = game.food;
  const eats = !!(food && food.x === next.x && food.y === next.y);
  const inside = next.x >= 0 && next.y >= 0 && next.x < game.gridSize && next.y < game.gridSize;
  const tail = game.snake[game.snake.length - 1];
  const self = game.snake.some((c, i) => i !== 0 && c.x === next.x && c.y === next.y && (eats || c !== tail));
  if (!inside || self) {
    game.queue = [];
    game.status = "over";
    return;
  }
  game.snake.unshift(next);
  if (!eats) game.snake.pop();
  game.length = game.snake.length;
  if (eats) {
    game.score = (game.score || 0) + 10;
    game.speedLevel = (game.speedLevel || 0) + 1;
    game.intervalMs = Math.max(70, 160 - game.speedLevel * 10);
    const used = {};
    for (let i = 0; i < game.snake.length; i += 1) used[game.snake[i].x + "," + game.snake[i].y] = true;
    const free = [];
    for (let y = 0; y < game.gridSize; y += 1) {
      for (let x = 0; x < game.gridSize; x += 1) {
        if (!used[x + "," + y]) free.push({x, y});
      }
    }
    if (!free.length) { game.food = null; game.status = "over"; return; }
    const rnd = typeof game.random === "function" ? Number(game.random()) : Math.random();
    const idx = Number.isFinite(rnd) && rnd >= 0 && rnd < 1 ? Math.min(free.length - 1, Math.floor(rnd * free.length)) : 0;
    game.food = {x: free[idx].x, y: free[idx].y};
  }
}
