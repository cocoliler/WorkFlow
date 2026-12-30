export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const KEY_DIR = {
  arrowup: 'up', arrowdown: 'down', arrowleft: 'left', arrowright: 'right',
  w: 'up', s: 'down', a: 'left', d: 'right'
};

function normDir(v) {
  const s = String(v == null ? '' : v).trim().toLowerCase();
  return s === 'up' || s === 'down' || s === 'left' || s === 'right' ? s : null;
}

function dirFromKey(e) {
  const code = String(e && e.code ? e.code : '');
  const arrow = code.match(/^Arrow(Up|Down|Left|Right)$/);
  if (arrow) return arrow[1].toLowerCase();
  const key = String(e && e.key ? e.key : 'Arrow'.replace('Arrow', ''));
  const k = key.trim().toLowerCase();
  const km = k.match(/^arrow(up|down|left|right)$/);
  if (km) return km[1];
  return KEY_DIR[k] || null;
}

export function classifySwipe(dx, dy) {
  const x = Number(dx) || 0;
  const y = Number(dy) || 0;
  const ax = Math.abs(x);
  const ay = Math.abs(y);
  if (ax + ay < SWIPE_MIN) return null;
  const mx = Math.max(ax, ay);
  const mn = Math.min(ax, ay);
  if (mx < SWIPE_RATIO * mn) return null;
  if (ax >= ay) return x > 0 ? 'right' : 'left';
  return y > 0 ? 'down' : 'up';
}

export function createTickScheduler({ onTick, now, setTimer, clearTimer, frameMs = 16 } = {}) {
  const clock = typeof now === 'function' ? now : () => Date.now();
  const setT = typeof setTimer === 'function'
    ? setTimer
    : (fn, ms) => (typeof setInterval === 'function' ? setInterval(fn, ms) : 0);
  const clearT = typeof clearTimer === 'function'
    ? clearTimer
    : (h) => { if (handle !== null && handle !== undefined && typeof clearInterval === 'function') clearInterval(h); };
  const tick = typeof onTick === 'function' ? onTick : () => {};
  const step = Number(frameMs) > 0 ? Number(frameMs) : 16;
  let handle = null;
  let lastTick = 0;
  let running = false;

  function loop() {
    if (!running) return;
    const t = Number(clock()) || 0;
    if (t - lastTick >= step) {
      lastTick = t;
      tick();
    }
  }

  return {
    start() {
      if (running) return;
      running = true;
      lastTick = Number(clock()) || 0;
      handle = setT(loop, step);
    },
    pause() {
      if (handle !== null && handle !== undefined) { clearT(handle); handle = null; }
      if (!running) return;
      running = false;
    },
    stop() {
      if (handle !== null && handle !== undefined) { clearT(handle); handle = null; }
      running = false;
    },
    isRunning() { return running; }
  };
}

export function mountInput(game, { target, root, touchRoot, onChange, onStatus } = {}) {
  const g = game || {};
  const doc = typeof document !== 'undefined' ? document : null;
  const win = typeof window !== 'undefined' ? window : null;
  const keyTarget = target || win || doc;
  const boardRoot = root || (typeof doc !== 'undefined' && doc ? doc.querySelector('#board') : null) || touchRoot || keyTarget;
  const padRoot = touchRoot || boardRoot;
  const emit = (type, payload) => {
    if (type === 'status') { if (typeof onStatus === 'function') onStatus(payload); }
    else if (typeof onChange === 'function') onChange(payload);
  };
  const dirFromTouchBtn = (btn) => {
    if (!btn) return null;
    const attr = typeof btn.getAttribute === 'function' ? btn.getAttribute('data-dir') : btn.dataset && btn.dataset.dir;
    return normDir(attr);
  };

  function intent(direction, source) {
    const dir = normDir(direction);
    if (!dir) return { accepted: false, reason: 'invalid', direction: null, source: source || 'unknown' };
    let res = null;
    if (typeof g.queueDirection === 'function') res = g.queueDirection(g, dir) || null;
    emit('dir', { direction: dir, source: source || 'unknown', result: res });
    return Object.assign({ direction: dir, source: source || 'unknown' }, res && typeof res === 'object' ? res : {});
  }

  function handleKey(e) {
    if (!e) return null;
    if (e.repeat) return null;
    const key = String(e.key == null ? '' : e.key);
    const k = key.trim().toLowerCase();
    if (k === ' ' || key === 'Spacebar' || k === 'space' || e.code === 'Space') {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      if (typeof g.togglePause === 'function') g.togglePause(g);
      emit('status', { action: 'togglePause', source: 'key' });
      return { action: 'togglePause' };
    }
    if (k === 'p') {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      if (typeof g.togglePause === 'function') g.togglePause(g);
      emit('status', { action: 'togglePause', source: 'key' });
      return { action: 'togglePause' };
    }
    if (k === 'r') {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      if (typeof g.resetGame === 'function') g.resetGame(g);
      emit('status', { action: 'resetGame', source: 'key' });
      return { action: 'resetGame' };
    }
    const dir = dirFromKey(e);
    if (!dir) return null;
    if (typeof e.preventDefault === 'function') e.preventDefault();
    return intent(dir, 'key');
  }

  function handleTouchButton(btn) {
    const dir = dirFromTouchBtn(btn);
    if (!dir) return null;
    return intent(dir, 'touch');
  }

  const pt = { active: false, id: null, x: 0, y: 0, fired: false };
  function pointerDown(e) {
    if (!e) return;
    pt.active = true;
    pt.id = e.pointerId == null ? null : e.pointerId;
    pt.x = Number(e.clientX) || 0;
    pt.y = Number(e.clientY) || 0;
    pt.fired = false;
  }
  function pointerMove(e) {
    if (!e || !pt.active || pt.fired) return null;
    if (pt.id !== null && e.pointerId != null && e.pointerId !== pt.id) return null;
    const dx = (Number(e.clientX) || 0) - pt.x;
    const dy = (Number(e.clientY) || 0) - pt.y;
    const dir = classifySwipe(dx, dy);
    if (!dir) return null;
    pt.fired = true;
    return intent(dir, 'pointer');
  }
  function pointerUp(e) {
    if (e && pt.id !== null && e.pointerId != null && e.pointerId !== pt.id) return null;
    const was = pt.fired;
    pt.active = false; pt.id = null; pt.fired = false;
    return was;
  }

  const listeners = [];
  const add = (el, type, fn, opts) => {
    if (!el || typeof el.addEventListener !== 'function') return;
    el.addEventListener(type, fn, opts);
    listeners.push([el, type, fn, opts]);
  };
  const onKey = (e) => handleKey(e);
  const onBtn = (e) => { const b = e && e.target ? e.target : null; handleTouchButton(b); };
  const onDown = (e) => pointerDown(e);
  const onMove = (e) => pointerMove(e);
  const onUp = (e) => pointerUp(e);

  add(keyTarget, 'keydown', onKey);
  if (padRoot && typeof padRoot.querySelectorAll === 'function') {
    const btns = padRoot.querySelectorAll('[data-dir]');
    for (let i = 0; i < btns.length; i++) add(btns[i], 'click', onBtn);
  }
  if (boardRoot) {
    add(boardRoot, 'pointerdown', onDown);
    add(boardRoot, 'pointermove', onMove);
    add(boardRoot, 'pointerup', onUp);
    add(boardRoot, 'pointercancel', onUp);
  }

  function destroy() {
    for (const [el, type, fn, opts] of listeners) {
      if (el && typeof el.removeEventListener === 'function') el.removeEventListener(type, fn, opts);
    }
    listeners.length = 0;
  }

  return { intent, handleKey, handleTouchButton, pointerDown, pointerMove, pointerUp, destroy };
}
