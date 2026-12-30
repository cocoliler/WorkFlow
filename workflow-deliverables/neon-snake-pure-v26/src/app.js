import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const canvas = document.getElementById("board");
const ctx = canvas.getContext("2d");
const CELL = canvas.width / GRID_SIZE;

const $ = (id) => document.getElementById(id);
const elScore = $("score"), elBest = $("best"), elLen = $("len"), elSpeed = $("speed");
const elRecord = $("record"), elTip = $("tip");
const elFinal = $("final-score"), elFinalInline = $("final-score-inline");
const btnMute = $("btn-mute");
const overlays = { ready: $("ov-start"), paused: $("ov-pause"), over: $("ov-over") };

const KEY_BEST = "neon-snake-best";
const KEY_MUTE = "neon-snake-mute";

let best = 0;
let muted = false;
let newRecord = false;
let flash = 0;
let acc = 0;
let lastTs = 0;
let overNotified = false;

let game = createGame();
window.__neonSnake = { game };

function loadBest() {
  try {
    const v = parseInt(window.localStorage.getItem(KEY_BEST) || "0", 10);
    return Number.isFinite(v) && v > 0 ? v : 0;
  } catch (e) { return 0; }
}
function saveBest(v) {
  try { window.localStorage.setItem(KEY_BEST, String(v)); } catch (e) {}
}
function loadMute() {
  try { return window.localStorage.getItem(KEY_MUTE) === "1"; } catch (e) { return false; }
}
function saveMute(v) {
  try { window.localStorage.setItem(KEY_MUTE, v ? "1" : "0"); } catch (e) {}
}

let audioCtx = null;
function initAudio() {
  if (audioCtx || muted) return;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) audioCtx = new AC();
  } catch (e) { audioCtx = null; }
}
function tone(freq, dur, type, gainPeak) {
  if (muted || !audioCtx) return;
  try {
    const t0 = audioCtx.currentTime;
    const osc = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gainPeak || 0.12, t0 + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g); g.connect(audioCtx.destination);
    osc.start(t0); osc.stop(t0 + dur + 0.02);
  } catch (e) {}
}
const sfx = {
  eat() { tone(660, 0.09, "square", 0.1); },
  pause() { tone(300, 0.08, "triangle", 0.08); },
  over() { tone(180, 0.35, "sawtooth", 0.12); },
  record() { tone(880, 0.12, "square", 0.1); setTimeout(() => tone(1180, 0.16, "square", 0.1), 110); }
};

function syncMute() {
  btnMute.setAttribute("aria-pressed", String(muted));
  btnMute.textContent = muted ? "🔇 静音" : "🔊 音效";
}

function syncOverlay() {
  const st = game.status;
  showOverlay("ready", st === "ready");
  showOverlay("paused", st === "paused");
  showOverlay("over", st === "over");
  elRecord.hidden = !(newRecord && st === "over");
  elRecord.classList.toggle("hidden", !(newRecord && st === "over"));
  elRecord.textContent = (newRecord && st === "over") ? "新纪录！" : "";
  elFinal.textContent = String(game.score);
  elFinalInline.textContent = String(game.score);
  elTip.textContent = st === "ready" ? "空格 / P 暂停 · R 重开" :
    st === "running" ? "空格 / P 暂停 · R 重开" :
    st === "paused" ? "已暂停" : "按 R 或重新开始";
}
function showOverlay(name, on) {
  const node = overlays[name];
  if (!node) return;
  node.hidden = !on;
  node.classList.toggle("hidden", !on);
}

function syncHud() {
  elScore.textContent = String(game.score);
  elBest.textContent = String(best);
  elLen.textContent = String(game.length);
  elSpeed.textContent = String(game.speedLevel);
}

function startRun() {
  initAudio();
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    acc = 0; lastTs = 0;
  } else if (game.status === "paused") {
    togglePause(game);
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    acc = 0; lastTs = 0;
  }
  newRecord = false; overNotified = false;
  syncHud(); syncOverlay();
}

function restartRun() {
  initAudio();
  resetGame(game);
  game.status = "running";
  game.queue = [];
  acc = 0; lastTs = 0;
  newRecord = false; overNotified = false;
  syncHud(); syncOverlay();
}

function onStatus(status, prev) {
  if (status === "over") {
    if (overNotified) return;
    overNotified = true;
    if (game.score > best) {
      newRecord = true;
      best = game.score;
      saveBest(best);
      sfx.record();
    } else {
      newRecord = false;
    }
    sfx.over();
  } else if (status === "paused") {
    sfx.pause();
  }
  syncHud(); syncOverlay();
}

function onChange() {
  syncHud(); syncOverlay();
}

function draw() {
  const W = canvas.width, H = canvas.height;
  ctx.fillStyle = "#08080f";
  ctx.fillRect(0, 0, W, H);
  for (let y = 0; y < GRID_SIZE; y++) {
    for (let x = 0; x < GRID_SIZE; x++) {
      if ((x + y) % 2 === 0) {
        ctx.fillStyle = "#0d0d18";
        ctx.fillRect(x * CELL, y * CELL, CELL, CELL);
      }
    }
  }
  // food pulse
  const pulse = 0.6 + 0.4 * Math.sin(performance.now() / 180);
  if (game.food) {
    const fx = game.food.x * CELL + CELL / 2, fy = game.food.y * CELL + CELL / 2;
    ctx.save();
    ctx.shadowColor = "#ff2d95"; ctx.shadowBlur = 18 * pulse;
    ctx.fillStyle = "#ff2d95";
    ctx.beginPath(); ctx.arc(fx, fy, CELL * 0.34 * pulse, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }
  // snake
  const n = game.snake.length;
  for (let i = n - 1; i >= 1; i--) {
    const s = game.snake[i];
    const t = i / n;
    ctx.fillStyle = "rgba(0,240,255," + (0.35 + 0.55 * (1 - t)) + ")";
    roundRect(s.x * CELL + 2, s.y * CELL + 2, CELL - 4, CELL - 4, 5);
    ctx.fill();
  }
  if (n) {
    const h = game.snake[0];
    ctx.save();
    ctx.shadowColor = "#39ff14"; ctx.shadowBlur = 16;
    ctx.fillStyle = "#a6ff00";
    roundRect(h.x * CELL + 1, h.y * CELL + 1, CELL - 2, CELL - 2, 6);
    ctx.fill();
    ctx.restore();
  }
  if (flash > 0.01) {
    ctx.fillStyle = "rgba(57,255,20," + (flash * 0.25) + ")";
    ctx.fillRect(0, 0, W, H);
  }
  // scanline
  ctx.fillStyle = "rgba(255,255,255,0.03)";
  for (let y = 0; y < H; y += 4) ctx.fillRect(0, y, W, 1);
}
function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function frame(ts) {
  requestAnimationFrame(frame);
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 500) dt = 500;
  if (flash > 0.01) flash = Math.max(0, flash - dt / 300);

  if (game.status === "running") {
    acc += dt;
    let step = game.intervalMs;
    while (acc >= step && game.status === "running") {
      acc -= step;
      const prevStatus = game.status;
      const prevScore = game.score;
      stepGame(game, step);
      if (game.score > prevScore) { sfx.eat(); flash = 1; }
      if (game.status === "over" && prevStatus !== "over") {
        onStatus("over", prevStatus);
      }
      syncHud();
      syncOverlay();
      step = game.intervalMs;
    }
  } else {
    acc = 0;
  }
  if (game.status === "over" && !overNotified) {
    onStatus("over", "running");
  }
  draw();
}

function onMuteClick() {
  muted = !muted;
  saveMute(muted);
  syncMute();
}

function bindReadyTouchStart() {
  const pad = $("pad");
  if (!pad) return;
  pad.querySelectorAll("[data-dir]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (game.status === "ready") startRun();
    });
  });
}

function init() {
  best = loadBest();
  muted = loadMute();
  syncMute();
  syncHud();
  syncOverlay();

  $("btn-start").addEventListener("click", startRun);
  $("btn-resume").addEventListener("click", () => {
    if (game.status === "paused") togglePause(game);
    syncHud(); syncOverlay();
  });
  $("btn-pause").addEventListener("click", () => {
    if (game.status === "running") togglePause(game);
    syncHud(); syncOverlay();
  });
  $("btn-restart").addEventListener("click", restartRun);
  $("btn-new").addEventListener("click", restartRun);
  btnMute.addEventListener("click", onMuteClick);

  bindReadyTouchStart();

  mountInput(game, {
    target: window,
    root: document.getElementById("board-area") || canvas.parentElement,
    touchRoot: document.getElementById("pad"),
    onChange,
    onStatus
  });

  requestAnimationFrame(frame);
}

init();
