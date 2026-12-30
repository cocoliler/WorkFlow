import { queueDirection, togglePause, resetGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_TO_DIR = {
  ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
  KeyW: 'up', KeyS: 'down', KeyA: 'left', KeyD: 'right',
  w: 'up', s: 'down', a: 'left', d: 'right',
  W: 'up', S: 'down', A: 'left', D: 'right'
};

const VALID_DIRS = ['up', 'down', 'left', 'right'];

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx), ay = Math.abs(dy);
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax >= ay) return dx > 0 ? 'right' : 'left';
  return dy > 0 ? 'down' : 'up';
}

function dirFromKey(e) {
  if (e.code && Object.prototype.hasOwnProperty.call(KEY_TO_DIR, e.code)) return KEY_TO_DIR[e.code];
  if (e.key && Object.prototype.hasOwnProperty.call(KEY_TO_DIR, e.key)) return KEY_TO_DIR[e.key];
  return null;
}

function isSpace(e) {
  return e.code === 'Space' || e.key === ' ' || e.key === 'Spacebar';
}

function isP(e) {
  return e.code === 'KeyP' || e.key === 'p' || e.key === 'P';
}

function isR(e) {
  return e.code === 'KeyR' || e.key === 'r' || e.key === 'R';
}

function dirFromAttr(v) {
  const d = String(v || '').toLowerCase();
  return VALID_DIRS.indexOf(d) >= 0 ? d : null;
}

function collectButtons(touchRoot) {
  if (!touchRoot) return [];
  if (typeof touchRoot.querySelectorAll === 'function') {
    return Array.prototype.slice.call(touchRoot.querySelectorAll('[data-dir]'));
  }
  return [];
}

export function mountInput(game, opts = {}) {
  const target = opts.target || (typeof window !== 'undefined' ? window : null);
  const root = opts.root || null;
  const touchRoot = opts.touchRoot || null;
  const onChange = typeof opts.onChange === 'function' ? opts.onChange : null;
  const onStatus = typeof opts.onStatus === 'function' ? opts.onStatus : null;

  const emitChange = (info) => { if (onChange) onChange(info); };
  const emitStatus = (info) => { if (onStatus) onStatus(info); };

  const applyDirection = (dir, source) => {
    const result = queueDirection(game, dir);
    if (result === 'queued') emitChange({ direction: dir, source: source || 'unknown', result: result });
    return result;
  };

  function handleKeydown(e) {
    if (!e || e.repeat) return;
    const dir = dirFromKey(e);
    if (dir) {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      applyDirection(dir, 'keyboard');
      return;
    }
    if (isSpace(e) || isP(e)) {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      const status = togglePause(game);
      emitStatus({ status: status, action: 'togglePause', source: 'keyboard' });
      return;
    }
    if (isR(e)) {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      resetGame(game);
      emitStatus({ status: game.status, action: 'resetGame', source: 'keyboard' });
    }
  }

  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let swipeDone = false;

  function handlePointerDown(e) {
    if (!e) return;
    pointerId = typeof e.pointerId === 'number' ? e.pointerId : null;
    startX = e.clientX || 0;
    startY = e.clientY || 0;
    swipeDone = false;
    if (root && typeof root.setPointerCapture === 'function' && pointerId !== null) {
      try { root.setPointerCapture(pointerId); } catch (err) { /* ignore */ }
    }
  }

  function handlePointerMove(e) {
    if (!e || swipeDone) return;
    if (pointerId !== null && typeof e.pointerId === 'number' && e.pointerId !== pointerId) return;
    const dx = (e.clientX || 0) - startX;
    const dy = (e.clientY || 0) - startY;
    const dir = classifySwipe(dx, dy);
    if (!dir) return;
    swipeDone = true;
    applyDirection(dir, 'swipe');
  }

  function handlePointerUp(e) {
    if (!e) return;
    if (pointerId !== null && typeof e.pointerId === 'number' && e.pointerId !== pointerId) return;
    pointerId = null;
    swipeDone = false;
  }

  const onKey = (e) => handleKeydown(e);

  if (target && typeof target.addEventListener === 'function') {
    target.addEventListener('keydown', onKey);
  }

  if (root && typeof root.addEventListener === 'function') {
    root.addEventListener('pointerdown', handlePointerDown);
    root.addEventListener('pointermove', handlePointerMove);
    root.addEventListener('pointerup', handlePointerUp);
    root.addEventListener('pointercancel', handlePointerUp);
  }

  const buttons = collectButtons(touchRoot);
  for (let i = 0; i < buttons.length; i++) {
    const btn = buttons[i];
    const dir = dirFromAttr(btn && typeof btn.getAttribute === 'function' ? btn.getAttribute('data-dir') : (btn && btn.dataset ? btn.dataset.dir : null));
    if (!dir || typeof btn.addEventListener !== 'function') continue;
    btn.addEventListener('click', () => {
      applyDirection(dir, 'touch');
    });
  }

  return {
    handleKeydown: onKey,
    handlePointerDown: handlePointerDown,
    handlePointerMove: handlePointerMove,
    handlePointerUp: handlePointerUp,
    buttons: buttons,
    destroy: function destroy() {
      if (target && typeof target.removeEventListener === 'function') target.removeEventListener('keydown', onKey);
      if (root && typeof root.removeEventListener === 'function') {
        root.removeEventListener('pointerdown', handlePointerDown);
        root.removeEventListener('pointermove', handlePointerMove);
        root.removeEventListener('pointerup', handlePointerUp);
        root.removeEventListener('pointercancel', handlePointerUp);
      }
    }
  };
}

export function createTickScheduler() {
  const raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame : null;
  const caf = typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame : null;
  const now = () => (typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now());
  let running = false;
  let last = 0;
  let handle = null;
  let onTick = null;

  function frame(ts) {
    if (!running) return;
    const t = typeof ts === 'number' ? ts : now();
    const dt = last ? t - last : 0;
    last = t;
    if (onTick) onTick(dt);
    if (running && raf) handle = raf(frame);
  }

  return {
    start: function start(cb) {
      onTick = cb || null;
      if (running) return;
      running = true;
      last = now();
      if (raf) handle = raf(frame);
    },
    stop: function stop() {
      running = false;
      if (caf && handle !== null) caf(handle);
      handle = null;
    },
    isRunning: function isRunning() { return running; }
  };
}

export default { SWIPE_MIN, SWIPE_RATIO, classifySwipe, createTickScheduler, mountInput };
