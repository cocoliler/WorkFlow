import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const KEY_BEST = "neon-snake-best";
const KEY_MUTE = "neon-snake-mute";
const CELL = 32;
const SIZE = 640;
const DIRS = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const REDUCED = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

const q = (id) => document.getElementById(id);
const canvas = q("board");
const ctx = canvas && canvas.getContext ? canvas.getContext("2d") : null;
const ui = {
  score: q("score"), best: q("best"), len: q("len"), speed: q("speed"), record: q("record"),
  tip: q("tip"), finalScore: q("final-score"),
  start: q("ov-start"), pause: q("ov-pause"), over: q("ov-over"),
  btnStart: q("btn-start"), btnResume: q("btn-resume"), btnPause: q("btn-pause"),
  btnRestart: q("btn-restart"), btnNew: q("btn-new"), btnMute: q("btn-mute"),
  boardArea: q("board-area") || (canvas ? canvas.parentElement : null), pad: q("pad")
};

const store = {
  get(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { window.localStorage.setItem(k, String(v)); } catch (e) { /* degrade silently */ } }
};

let best = parseInt(store.get(KEY_BEST) || "0", 10);
if (!Number.isFinite(best) || best < 0) best = 0;
let muted = store.get(KEY_MUTE) === "1";
let recordBroken = false;
let acc = 0;
let lastTs = 0;
let pulse = 0;
let audioCtx = null;

const game = createGame();
game.status = "ready";
game.queue = [];
window.__neonSnake = { game, get best() { return best; }, get muted() { return muted; } };

function audio() {
  if (muted) return null;
  try {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      audioCtx = new AC();
    }
    if (audioCtx.state === "suspended" && audioCtx.resume) audioCtx.resume();
    return audioCtx;
  } catch (e) { return null; }
}

function beep(freq, dur, type, gain) {
  const ac = audio();
  if (!ac) return;
  try {
    const o = ac.createOscillator();
    const g = ac.createGain();
    o.type = type || "square";
    o.frequency.value = freq;
    g.gain.value = gain || 0.05;
    g.gain.exponentialRampToValueAtTime(0.0001, ac.currentTime + dur);
    o.connect(g); g.connect(ac.destination);
    o.start(); o.stop(ac.currentTime + dur);
  } catch (e) { /* ignore audio errors */ }
}

const sfx = {
  eat() { beep(720, 0.09, "square", 0.06); beep(1080, 0.08, "triangle", 0.04); },
  pause() { beep(320, 0.12, "sine", 0.05); },
  over() { beep(180, 0.35, "sawtooth", 0.07); },
  record() { beep(880, 0.1, "triangle", 0.06); beep(1320, 0.16, "triangle", 0.05); }
};

function setOverlay(node, show) { if (node) node.hidden = !show; }

function syncHud() {
  if (ui.score) ui.score.textContent = String(game.score);
  if (ui.best) ui.best.textContent = String(best);
  if (ui.len) ui.len.textContent = String(game.length);
  if (ui.speed) ui.speed.textContent = game.intervalMs + "ms";
  if (ui.record) ui.record.textContent = recordBroken ? "新纪录!" : "未破纪录";
  if (ui.finalScore) ui.finalScore.textContent = String(game.score);
  if (ui.btnMute) {
    ui.btnMute.textContent = muted ? "音效：关" : "音效：开";
    ui.btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
  }
  if (ui.btnPause) {
    ui.btnPause.textContent = game.status === "paused" ? "继续" : "暂停";
    ui.btnPause.disabled = game.status === "over";
  }
  setOverlay(ui.start, game.status === "ready");
  setOverlay(ui.pause, game.status === "paused");
  setOverlay(ui.over, game.status === "over");
  if (ui.tip) ui.tip.textContent = recordBroken ? "新纪录！再来一局继续挑战！" : "再来一局挑战新纪录！";
}

function startRun() {
  if (game.status === "over") resetGame(game);
  if (game.status === "paused") {
    togglePause(game);
  } else if (game.status !== "running") {
    game.status = "running";
  }
  game.queue = [];
  acc = 0;
  lastTs = 0;
  syncHud();
  render();
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  acc = 0;
  lastTs = 0;
  recordBroken = false;
  syncHud();
  render();
}

function togglePauseRun() {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    acc = 0;
    lastTs = 0;
    sfx.pause();
    syncHud();
    render();
  }
}

function toggleMute() {
  muted = !muted;
  store.set(KEY_MUTE, muted ? "1" : "0");
  if (ui.btnMute) {
    ui.btnMute.textContent = muted ? "音效：关" : "音效：开";
    ui.btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
  }
}

function onFood() {
  if (game.score > best) {
    if (!recordBroken) { recordBroken = true; sfx.record(); }
    best = game.score;
    store.set(KEY_BEST, best);
  }
  sfx.eat();
}

function onOver() {
  acc = 0;
  sfx.over();
}

function onChange() { syncHud(); render(); }
function onStatus() { syncHud(); render(); }

function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function drawBoard() {
  ctx.fillStyle = "#050b14";
  ctx.fillRect(0, 0, SIZE, SIZE);
  ctx.strokeStyle = "rgba(0,229,255,0.10)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i++) {
    const p = i * CELL + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, SIZE); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(SIZE, p); ctx.stroke();
  }
}

function drawFood() {
  if (!game.food) return;
  const t = REDUCED ? 0.5 : 0.5 + 0.5 * Math.sin(pulse * 0.12);
  const r = CELL * 0.30 + t * 3;
  const cx = game.food.x * CELL + CELL / 2;
  const cy = game.food.y * CELL + CELL / 2;
  ctx.save();
  ctx.shadowColor = "#ff2bd6";
  ctx.shadowBlur = 18 + t * 14;
  const g = ctx.createRadialGradient(cx, cy, 2, cx, cy, r + 4);
  g.addColorStop(0, "#fff2fb");
  g.addColorStop(1, "#ff2bd6");
  ctx.fillStyle = g;
  ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}

function drawSnake() {
  const snake = game.snake || [];
  const n = snake.length;
  for (let i = n - 1; i >= 0; i--) {
    const s = snake[i];
    const k = n > 1 ? i / (n - 1) : 0;
    const r = Math.round(255 * k);
    const g = Math.round(229 + (43 - 229) * k);
    const b = Math.round(255 + (214 - 255) * k);
    const pad = i === 0 ? 2 : 4;
    ctx.save();
    ctx.shadowColor = i === 0 ? "#00e5ff" : "rgba(0,229,255,0.5)";
    ctx.shadowBlur = i === 0 ? 22 : 10;
    ctx.fillStyle = "rgb(" + r + "," + g + "," + b + ")";
    roundRect(s.x * CELL + pad, s.y * CELL + pad, CELL - pad * 2, CELL - pad * 2, 7);
    ctx.fill();
    ctx.restore();
  }
  if (n) {
    const h = snake[0];
    const d = DIRS[game.direction] || DIRS.right;
    ctx.save();
    ctx.fillStyle = "#04121f";
    const ex = h.x * CELL + CELL / 2 + d.x * 6;
    const ey = h.y * CELL + CELL / 2 + d.y * 6;
    ctx.beginPath(); ctx.arc(ex - 4, ey - 4, 2.2, 0, 7); ctx.arc(ex + 4, ey + 4, 2.2, 0, 7); ctx.fill();
    ctx.restore();
  }
}

function render() {
  if (!ctx) return;
  drawBoard();
  drawFood();
  drawSnake();
}

function frame(ts) {
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 250) dt = 250;
  if (game.status === "running") {
    acc += dt;
    const interval = game.intervalMs > 0 ? game.intervalMs : 160;
    let guard = 0;
    while (acc >= interval && guard < 4) {
      acc -= interval;
      guard++;
      const before = game.score;
      const st = game.status;
      const res = stepGame(game);
      if (res && res.ate) onFood();
      else if (game.score > before) onFood();
      if (st !== "over" && res && res.gameOver) onOver();
      if (game.status !== "running") { acc = 0; break; }
    }
  }
  if (!REDUCED) pulse++;
  syncHud();
  render();
  window.requestAnimationFrame(frame);
}

function bind(id, fn) {
  const el = q(id);
  if (!el || !el.addEventListener) return;
  el.addEventListener("click", fn);
  if (id !== "btn-mute" && el.addEventListener) {
    el.addEventListener("click", () => { if (audio()) { /* unlock audio on gesture */ } });
  }
}

bind("btn-start", () => startRun());
bind("btn-resume", () => { if (game.status === "paused") togglePauseRun(); });
bind("btn-pause", () => togglePauseRun());
bind("btn-restart", () => restartRun());
bind("btn-new", () => restartRun());
bind("btn-mute", () => toggleMute());

if (ui.pad && ui.pad.querySelectorAll) {
  const padButtons = ui.pad.querySelectorAll("[data-dir]");
  for (let i = 0; i < padButtons.length; i++) {
    padButtons[i].addEventListener("click", () => {
      if (game.status === "ready") startRun();
    });
  }
}

mountInput(game, {
  target: window,
  root: ui.boardArea,
  touchRoot: ui.pad,
  onChange,
  onStatus
});

if (document && document.addEventListener) {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && game.status === "running") {
      togglePause(game);
      acc = 0;
      lastTs = 0;
      syncHud();
    }
  });
}

syncHud();
render();
window.requestAnimationFrame(frame);
