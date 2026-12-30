import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

function $(id) { return document.getElementById(id); }

function safeGet(key, fallback) {
  try { const v = window.localStorage.getItem(key); return v === null ? fallback : v; }
  catch (e) { return fallback; }
}
function safeSet(key, value) {
  try { window.localStorage.setItem(key, String(value)); } catch (e) {}
}

const canvas = $("board");
const ctx = canvas ? canvas.getContext("2d") : null;
const pad = $("pad");
const el = {
  score: $("score"), best: $("best"), len: $("len"), speed: $("speed"),
  record: $("record"), tip: $("tip"),
  finalScore: $("final-score"), finalScoreInline: $("final-score-inline"),
  ovStart: $("ov-start"), ovPause: $("ov-pause"), ovOver: $("ov-over"),
  btnStart: $("btn-start"), btnResume: $("btn-resume"), btnPause: $("btn-pause"),
  btnRestart: $("btn-restart"), btnNew: $("btn-new"), btnMute: $("btn-mute")
};

const game = createGame();
window.__neonSnake = { game };

let best = parseInt(safeGet(BEST_KEY, "0"), 10) || 0;
let muted = safeGet(MUTE_KEY, "0") === "1";
let newRecord = false;
let acc = 0;
let lastTs = 0;
let flash = 0;
let overNotified = false;
let audioCtx = null;

function sfx() {
  if (muted) return;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    if (!audioCtx) audioCtx = new AC();
    if (audioCtx.state === "suspended" && audioCtx.resume) audioCtx.resume();
  } catch (e) {}
}
function tone(freq, from, dur, type) {
  if (muted) return;
  try {
    sfx();
    if (!audioCtx) return;
    const t0 = audioCtx.currentTime + from;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(0.12, t0 + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(gain); gain.connect(audioCtx.destination);
    osc.start(t0); osc.stop(t0 + dur + 0.02);
  } catch (e) {}
}
const sound = {
  eat: function () { tone(660, 0, 0.09); tone(990, 0.06, 0.09); },
  pause: function () { tone(300, 0, 0.12, "sine"); },
  over: function () { tone(240, 0, 0.16, "sawtooth"); tone(120, 0.14, 0.28, "sawtooth"); },
  record: function () { tone(880, 0, 0.1); tone(1100, 0.09, 0.1); tone(1320, 0.18, 0.16); }
};

function syncMute() {
  if (el.btnMute) {
    el.btnMute.setAttribute("aria-pressed", String(muted));
    el.btnMute.textContent = muted ? "音效：关" : "音效：开";
  }
  safeSet(MUTE_KEY, muted ? "1" : "0");
}

function syncHud() {
  const shownBest = Math.max(best, game.score);
  if (el.score) el.score.textContent = String(game.score);
  if (el.best) el.best.textContent = String(shownBest);
  if (el.len) el.len.textContent = String(game.length);
  if (el.speed) el.speed.textContent = String(game.speedLevel);
  if (el.finalScore) el.finalScore.textContent = String(game.score);
  if (el.finalScoreInline) el.finalScoreInline.textContent = String(game.score);
}

function showOverlay(node, on) {
  if (!node) return;
  node.hidden = !on;
  node.classList.toggle("hidden", !on);
}

function syncOverlay() {
  const s = game.status;
  showOverlay(el.ovStart, s === "ready");
  showOverlay(el.ovPause, s === "paused");
  showOverlay(el.ovOver, s === "over");
  if (el.record) {
    const show = s === "over" && newRecord;
    el.record.hidden = !show;
    el.record.classList.toggle("hidden", !show);
    if (show) el.record.textContent = "新纪录！";
  }
  if (el.tip) el.tip.textContent = (s === "paused") ? "已暂停" : (s === "over" ? "游戏结束" : "方向键或 WASD 移动");
}

function afterChange() {
  syncHud();
  syncOverlay();
}

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    acc = 0; lastTs = 0; overNotified = false; newRecord = false; flash = 0;
  } else if (game.status === "paused") {
    togglePause(game);
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    acc = 0; lastTs = 0; overNotified = false; newRecord = false; flash = 0;
  }
  afterChange();
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  acc = 0; lastTs = 0; overNotified = false; newRecord = false; flash = 0;
  afterChange();
}

function onStatus(status, prev) {
  newRecord = false;
  if (status === "over") {
    if (overNotified) return;
    overNotified = true;
    if (game.score > best) {
      newRecord = true;
      best = game.score;
      safeSet(BEST_KEY, String(best));
      sound.over();
      sound.record();
    } else {
      sound.over();
    }
  } else if (status === "paused") {
    sound.pause();
  }
  afterChange();
}

function onChange() { afterChange(); }

mountInput(game, {
  target: window,
  root: $("board-area") || (canvas ? canvas.parentElement : null),
  touchRoot: pad,
  onChange: onChange,
  onStatus: onStatus
});

if (pad) {
  pad.addEventListener("click", function (ev) {
    const t = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
    if (!t) return;
    if (game.status === "ready") startRun();
  });
}

if (el.btnStart) el.btnStart.addEventListener("click", function () { startRun(); });
if (el.btnResume) el.btnResume.addEventListener("click", function () { if (game.status === "paused") togglePause(game); afterChange(); });
if (el.btnPause) el.btnPause.addEventListener("click", function () { togglePause(game); afterChange(); });
if (el.btnRestart) el.btnRestart.addEventListener("click", function () { restartRun(); });
if (el.btnNew) el.btnNew.addEventListener("click", function () { restartRun(); });
if (el.btnMute) el.btnMute.addEventListener("click", function () { muted = !muted; syncMute(); });

function cell() { return canvas ? canvas.width / GRID_SIZE : 0; }

function draw() {
  if (!ctx || !canvas) return;
  const c = cell();
  const w = canvas.width, h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#070a17";
  ctx.fillRect(0, 0, w, h);
  ctx.strokeStyle = "rgba(80,120,220,0.16)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i++) {
    ctx.beginPath(); ctx.moveTo(i * c, 0); ctx.lineTo(i * c, h); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, i * c); ctx.lineTo(w, i * c); ctx.stroke();
  }
  const f = game.food;
  if (f) {
    const pulse = 1 + 0.12 * Math.sin(Date.now() / 160);
    const r = c * 0.34 * pulse;
    const cx = f.x * c + c / 2, cy = f.y * c + c / 2;
    const grd = ctx.createRadialGradient(cx, cy, 1, cx, cy, r * 2.4);
    grd.addColorStop(0, "#ff8ae0");
    grd.addColorStop(1, "rgba(255,80,180,0)");
    ctx.fillStyle = grd;
    ctx.beginPath(); ctx.arc(cx, cy, r * 2.4, 0, Math.PI * 2); ctx.fill();
  }
  const snake = game.snake || [];
  for (let i = snake.length - 1; i >= 0; i--) {
    const seg = snake[i];
    const t = snake.length > 1 ? i / (snake.length - 1) : 0;
    const g = 220 - t * 120;
    ctx.fillStyle = i === 0 ? "#9dff5a" : "rgb(" + Math.round(60 + t * 40) + "," + Math.round(g) + ",210)";
    ctx.shadowColor = i === 0 ? "#7dff3c" : "#22d3ee";
    ctx.shadowBlur = i === 0 ? 22 : 8;
    const pad = c * 0.08;
    ctx.fillRect(seg.x * c + pad, seg.y * c + pad, c - pad * 2, c - pad * 2);
  }
  ctx.shadowBlur = 0;
  if (flash > 0.02) {
    ctx.fillStyle = "rgba(120,255,170," + (flash * 0.28).toFixed(3) + ")";
    ctx.fillRect(0, 0, w, h);
  }
}

function frame(ts) {
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 100) dt = 100;
  if (game.status === "running") {
    acc += dt;
    let guard = 0;
    while (game.status === "running" && acc >= game.intervalMs && guard < 4) {
      const step = game.intervalMs;
      acc -= step;
      guard++;
      const prevScore = game.score;
      const prevStatus = game.status;
      stepGame(game, step);
      if (game.score > prevScore) { flash = 1; sound.eat(); }
      if (game.status === "over" && prevStatus !== "over") onStatus("over", prevStatus);
      syncHud();
    }
    if (guard >= 4) acc = 0;
    if (game.status !== "running") acc = 0;
  } else {
    acc = 0;
  }
  if (flash > 0) flash = Math.max(0, flash - dt / 320);
  draw();
  syncHud();
  syncOverlay();
  window.requestAnimationFrame(frame);
}

syncHud();
syncOverlay();
syncMute();
window.requestAnimationFrame(frame);
