import { queueDirection, togglePause, resetGame } from "./core.js";

const FALLBACK_MS = 1000 / 60;
const ARROWS = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right' };
const LETTERS = { w: 'up', a: 'left', s: 'down', d: 'right' };
const DIRS = ['up', 'down', 'left', 'right'];

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

export function classifySwipe(dx, dy) {
  const ax = Math.abs(Number(dx) || 0);
  const ay = Math.abs(Number(dy) || 0);
  if (ax + ay < SWIPE_MIN) return null;
  const lo = Math.min(ax, ay);
  if (lo > 0 && Math.max(ax, ay) < SWIPE_RATIO * lo) return null;
  if (ax >= ay) return dx > 0 ? 'right' : 'left';
  return dy > 0 ? 'down' : 'up';
}

function add(target, type, fn, opts) {
  if (target && typeof target.addEventListener === 'function') target.addEventListener(type, fn, opts);
}

function directionOf(event) {
  const code = event.code || '';
  if (ARROWS[code]) return ARROWS[code];
  const key = typeof event.key === 'string' ? event.key.toLowerCase() : '';
  if (ARROWS[event.key]) return ARROWS[event.key];
  if (LETTERS[key]) return LETTERS[key];
  if (LETTERS[String(code).toLowerCase()]) return LETTERS[String(code).toLowerCase()];
  return '';
}

export function mountInput(game, options = {}) {
  const target = options.target || (typeof window !== 'undefined' ? window : null);
  const root = options.root || target;
  const touchRoot = options.touchRoot || null;
  const emit = (fn, payload) => { if (typeof fn === 'function') fn(payload); };

  const report = (dir) => {
    if (DIRS.indexOf(dir) === -1) return 'invalid';
    const result = queueDirection(game, dir);
    if (result === 'queued') {
      emit(options.onChange, { dir: dir, result: result, queue: Array.isArray(game && game.queue) ? game.queue.slice() : [] });
    }
    return result;
  };

  const status = (result) => emit(options.onStatus, { result: result, status: game && game.status });

  const onKeyDown = (event) => {
    if (!event || event.repeat) return;
    const key = typeof event.key === 'string' ? event.key.toLowerCase() : '';
    const code = event.code || '';
    if (key === ' ' || key === 'spacebar' || code === 'Space') {
      if (typeof event.preventDefault === 'function') event.preventDefault();
      status(togglePause(game));
      return;
    }
    if (key === 'p' || code === 'KeyP') { status(togglePause(game)); return; }
    if (key === 'r' || code === 'KeyR') {
      resetGame(game);
      status('reset');
      return;
    }
    const dir = directionOf(event);
    if (!dir) return;
    if (typeof event.preventDefault === 'function') event.preventDefault();
    report(dir);
  };
  add(target, 'keydown', onKeyDown);

  const swipe = { active: false, fired: false, x: 0, y: 0, id: null };
  const reset = () => { swipe.active = false; swipe.fired = false; swipe.id = null; };
  const down = (e) => {
    swipe.active = true;
    swipe.fired = false;
    swipe.x = Number(e && e.clientX) || 0;
    swipe.y = Number(e && e.clientY) || 0;
    swipe.id = e && e.pointerId !== undefined ? e.pointerId : null;
  };
  const move = (e) => {
    if (!swipe.active || swipe.fired) return;
    if (swipe.id !== null && e && e.pointerId !== undefined && e.pointerId !== swipe.id) return;
    const dir = classifySwipe((Number(e && e.clientX) || 0) - swipe.x, (Number(e && e.clientY) || 0) - swipe.y);
    if (!dir) return;
    swipe.fired = true;
    report(dir);
  };
  add(root, 'pointerdown', down);
  add(root, 'pointermove', move);
  add(root, 'pointerup', reset);
  add(root, 'pointercancel', reset);
  add(root, 'pointerleave', reset);

  if (touchRoot && typeof touchRoot.querySelectorAll === 'function') {
    const buttons = touchRoot.querySelectorAll('[data-dir]');
    for (let i = 0; i < buttons.length; i++) {
      const btn = buttons[i];
      add(btn, 'click', (event) => {
        const dir = btn && typeof btn.getAttribute === 'function'
          ? String(btn.getAttribute('data-dir') || '').toLowerCase()
          : '';
        if (DIRS.indexOf(dir) === -1) return;
        if (typeof event.preventDefault === 'function') event.preventDefault();
        report(dir);
      });
    }
  }

  return { handleKeyDown: onKeyDown, report: report, classifySwipe: classifySwipe, dispose: reset };
}

export function createTickScheduler(game, options = {}) {
  const raf = options.requestAnimationFrame || (typeof requestAnimationFrame === 'function' ? requestAnimationFrame : null);
  const caf = options.cancelAnimationFrame || (typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame : null);
  const step = typeof options.step === 'function' ? options.step : null;
  const onStep = typeof options.onStep === 'function' ? options.onStep : null;
  let last = 0, id = null, running = false;
  const loop = (now) => {
    if (!running) return;
    const t = typeof now === 'number' ? now : 0;
    if (!last) last = t;
    const dt = t - last;
    const interval = game && game.intervalMs ? game.intervalMs : FALLBACK_MS;
    if (dt >= interval) {
      last = t;
      if (step) step(game, dt);
      if (onStep) onStep(game);
    }
    if (running && raf) id = raf(loop);
  };
  return {
    start() {
      if (running) return;
      running = true;
      last = 0;
      if (raf) id = raf(loop);
    },
    stop() {
      running = false;
      if (caf && id !== null) caf(id);
      id = null;
      last = 0;
    },
    isRunning() { return running; },
  };
}
