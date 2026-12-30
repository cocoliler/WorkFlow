import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const canvas = document.getElementById("board");
const ctx = canvas.getContext("2d");
const el = (id) => document.getElementById(id);

const ui = {
  score: el("score"), best: el("best"), len: el("len"), speed: el("speed"),
  record: el("record"), tip: el("tip"), finalScore: el("final-score"),
  ovStart: el("ov-start"), ovPause: el("ov-pause"), ovOver: el("ov-over"),
  btnStart: el("btn-start"), btnResume: el("btn-resume"), btnRestart: el("btn-restart"),
  btnPause: el("btn-pause"), btnNew: el("btn-new"), btnMute: el("btn-mute"),
  pad: el("pad"), boardArea: el("board-area") || canvas.parentElement
};

const STORE_BEST = "neon-snake-best";
const STORE_MUTE = "neon-snake-mute";

let best = 0;
let muted = false;
let record = false;
let acc = 0;
let lastTs = 0;
let flashAt = 0;
let prevScore = 0;
let audioCtx = null;

function readStore(k, fallback) {
  try {
    const v = window.localStorage.getItem(k);
    return v === null || v === undefined ? fallback : v;
  } catch (e) { return fallback; }
}
function writeStore(k, v) {
  try { window.localStorage.setItem(k, v); } catch (e) { /* ignore */ }
}
function loadPrefs() {
  const b = Number(readStore(STORE_BEST, "0"));
  best = isFinite(b) && b > 0 ? Math.floor(b) : 0;
  muted = readStore(STORE_MUTE, "0") === "1";
}
function syncMute() {
  if (!ui.btnMute) return;
  ui.btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
  ui.btnMute.textContent = muted ? "音效：关" : "音效：开";
}

function ensureAudio() {
  if (muted) return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!audioCtx) { try { audioCtx = new AC(); } catch (e) { audioCtx = null; } }
  if (audioCtx && audioCtx.state === "suspended") { try { audioCtx.resume(); } catch (e) { /* ignore */ } }
  return audioCtx;
}
function tone(freq, dur, type, gain, delay) {
  const ac = ensureAudio();
  if (!ac) return;
  const t0 = ac.currentTime + (delay || 0);
  const osc = ac.createOscillator();
  const g = ac.createGain();
  osc.type = type || "square";
  osc.frequency.setValueAtTime(freq, t0);
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(gain || 0.06, t0 + 0.012);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  osc.connect(g);
  g.connect(ac.destination);
  osc.start(t0);
  osc.stop(t0 + dur + 0.02);
}
function sfxEat() { tone(880, 0.09, "square", 0.05, 0); tone(1320, 0.07, "square", 0.04, 0.06); }
function sfxPause() { tone(440, 0.11, "triangle", 0.05, 0); }
function sfxOver() { tone(320, 0.16, "sawtooth", 0.05, 0); tone(180, 0.26, "sawtooth", 0.05, 0.13); }
function sfxRecord() { tone(1046, 0.09, "square", 0.05, 0); tone(1318, 0.09, "square", 0.05, 0.09); tone(1568, 0.14, "square", 0.05, 0.18); }

const game = createGame();
window.__neonSnake = { game, get best() { return best; } };

function persistBest() {
  if (game.score > best) {
    best = game.score;
    writeStore(STORE_BEST, String(best));
  }
}

function resetClocks() { acc = 0; lastTs = 0; }

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
  } else if (game.status === "paused") {
    togglePause(game);
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
  }
  resetClocks();
  prevScore = game.score;
  record = false;
  flashAt = 0;
  ensureAudio();
  sync();
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  resetClocks();
  prevScore = 0;
  record = false;
  flashAt = 0;
  ensureAudio();
  sync();
}

function pauseRun() {
  if (game.status === "running") {
    togglePause(game);
    sfxPause();
    sync();
  }
}

function resumeRun() {
  if (game.status === "paused") {
    togglePause(game);
    resetClocks();
    sfxPause();
    sync();
  }
}

function toggle(node, on) {
  if (!node) return;
  node.classList.toggle("hidden", !on);
  node.hidden = !on;
}

function sync() {
  if (ui.score) ui.score.textContent = String(game.score);
  if (ui.best) ui.best.textContent = String(Math.max(best, game.score));
  if (ui.len) ui.len.textContent = String(game.length);
  if (ui.speed) ui.speed.textContent = String(game.speedLevel);
  if (ui.record) ui.record.textContent = record ? "新纪录：" + game.score : "本局纪录：0";
  if (ui.finalScore && game.status === "over") ui.finalScore.textContent = String(game.score);
  toggle(ui.ovStart, game.status === "ready");
  toggle(ui.ovPause, game.status === "paused");
  toggle(ui.ovOver, game.status === "over");
  if (ui.btnPause) {
    ui.btnPause.textContent = game.status === "running" ? "暂停" : "继续";
    ui.btnPause.setAttribute("aria-disabled", game.status === "ready" || game.status === "over" ? "true" : "false");
  }
}

function onChange() { sync(); }
function onStatus(state) {
  if (state === "paused") { acc = 0; lastTs = 0; sfxPause(); }
  if (state === "ready") { acc = 0; lastTs = 0; prevScore = 0; record = false; }
  if (state === "running") { acc = 0; lastTs = 0; }
  sync();
}

if (ui.btnStart) ui.btnStart.addEventListener("click", startRun);
if (ui.btnNew) ui.btnNew.addEventListener("click", startRun);
if (ui.btnRestart) ui.btnRestart.addEventListener("click", restartRun);
if (ui.btnResume) ui.btnResume.addEventListener("click", resumeRun);
if (ui.btnPause) ui.btnPause.addEventListener("click", function () {
  if (game.status === "running") pauseRun();
  else if (game.status === "paused") resumeRun();
});
if (ui.btnMute) ui.btnMute.addEventListener("click", function () {
  muted = !muted;
  writeStore(STORE_MUTE, muted ? "1" : "0");
  syncMute();
});

if (ui.pad) {
  ui.pad.addEventListener("click", function (ev) {
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
    if (btn && game.status === "ready") startRun();
  });
}

mountInput(game, {
  target: window,
  root: ui.boardArea,
  touchRoot: ui.pad,
  onChange,
  onStatus
});

window.addEventListener("keydown", function (ev) {
  if (ev.repeat) return;
  if (ev.code === "KeyR" || ev.key === "r" || ev.key === "R") restartRun();
});

function roundRect(c, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  c.beginPath();
  c.moveTo(x + rr, y);
  c.arcTo(x + w, y, x + w, y + h, rr);
  c.arcTo(x + w, y + h, x, y + h, rr);
  c.arcTo(x, y + h, x, y, rr);
  c.arcTo(x, y, x + w, y, rr);
  c.closePath();
}

function render(ts) {
  const n = game.gridSize || GRID_SIZE;
  const cell = canvas.width / n;
  const now = ts || 0;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#04060f";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "rgba(34,230,255,.08)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= n; i++) {
    const p = Math.round(i * cell) + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, canvas.height); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(canvas.width, p); ctx.stroke();
  }

  const food = game.food;
  if (food) {
    const pulse = 1 + Math.sin(now / 180) * 0.14;
    const fx = (food.x + 0.5) * cell, fy = (food.y + 0.5) * cell;
    const r = cell * 0.36 * pulse;
    ctx.save();
    ctx.shadowColor = "#ffd166";
    ctx.shadowBlur = 22;
    ctx.fillStyle = "#ffd166";
    ctx.beginPath();
    ctx.arc(fx, fy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  const snake = game.snake || [];
  const total = Math.max(1, snake.length - 1);
  for (let i = snake.length - 1; i >= 0; i--) {
    const seg = snake[i];
    if (!seg) continue;
    const t = i / total;
    const pad = i === 0 ? 1.5 : 2.5;
    const x = seg.x * cell + pad, y = seg.y * cell + pad;
    const w = cell - pad * 2;
    ctx.save();
    ctx.fillStyle = i === 0
      ? "#22e6ff"
      : "hsl(" + Math.round(185 + t * 125) + ",100%," + Math.round(60 - t * 14) + "%)";
    ctx.shadowColor = i === 0 ? "#22e6ff" : "rgba(255,43,214,.75)";
    ctx.shadowBlur = i === 0 ? 20 : 12;
    roundRect(ctx, x, y, w, w, 6);
    ctx.fill();
    ctx.restore();
  }

  if (now - flashAt < 280 && flashAt > 0) {
    const a = 1 - (now - flashAt) / 280;
    ctx.save();
    ctx.globalAlpha = Math.max(0, a) * 0.5;
    ctx.fillStyle = "#22e6ff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.restore();
  }

  ctx.save();
  ctx.globalAlpha = 0.07;
  ctx.fillStyle = "#ffffff";
  const off = Math.floor((now / 24) % 4);
  for (let y = off; y < canvas.height; y += 4) ctx.fillRect(0, y, canvas.width, 1);
  ctx.restore();
}

function loop(ts) {
  if (!lastTs) lastTs = ts;
  const dt = Math.min(200, Math.max(0, ts - lastTs));
  lastTs = ts;

  if (game.status === "running") {
    acc += dt;
    const interval = game.intervalMs || 160;
    let guard = 0;
    while (acc >= interval && game.status === "running" && guard++ < 8) {
      acc -= interval;
      stepGame(game);
    }
    if (game.score !== prevScore) {
      prevScore = game.score;
      flashAt = ts;
      if (game.score > best) {
        best = game.score;
        record = true;
        writeStore(STORE_BEST, String(best));
        sfxRecord();
      } else {
        sfxEat();
      }
    }
    if (game.status === "over") {
      persistBest();
      sfxOver();
      resetClocks();
    }
    sync();
  } else {
    resetClocks();
  }

  render(ts);
  window.requestAnimationFrame(loop);
}

loadPrefs();
syncMute();
sync();
render(0);
window.requestAnimationFrame(loop);

window.__neonSnake.startRun = startRun;
window.__neonSnake.restartRun = restartRun;
