import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const K_BEST = "neon-snake-best";
const K_MUTE = "neon-snake-mute";
const DIRV = {up:[0,-1], down:[0,1], left:[-1,0], right:[1,0], up2:0};
DIRV.up2 = 0;

function readLS(key, fallback) {
  try {
    const v = window.localStorage.getItem(key);
    return v === null || v === undefined ? fallback : v;
  } catch (e) { return fallback; }
}
function writeLS(key, value) {
  try { window.localStorage.setItem(key, value); } catch (e) { /* 降级：忽略配额/隐私模式错误 */ }
}

const canvas = document.getElementById("board");
const ctx = canvas ? canvas.getContext("2d") : null;
const el = (id) => document.getElementById(id);
const $score = el("score"), $best = el("best"), $len = el("len"), $speed = el("speed");
const $record = el("record"), $tip = el("tip"), $final = el("final-score");
const $finalView = el("final-score-view");
const $ovStart = el("ov-start"), $ovPause = el("ov-pause"), $ovOver = el("ov-over");
const $btnStart = el("btn-start"), $btnResume = el("btn-resume"), $btnRestart = el("btn-restart");
const $btnPause = el("btn-pause"), $btnNew = el("btn-new"), $btnMute = el("btn-mute");
const $pad = el("pad"), $boardArea = el("board-area");

const game = createGame();
let best = parseInt(readLS(K_BEST, "0"), 10) || 0;
let muted = readLS(K_MUTE, "0") === "1";
let acc = 0;
let lastTs = 0;
let newRecord = false;
let flash = 0;
let phase = 0;

function show(node, on) {
  if (!node) return;
  node.classList.toggle("hidden", !on);
  node.hidden = !on;
  node.style.display = on ? "flex" : "none";
  node.setAttribute("aria-hidden", on ? "false" : "true");
}

let ac = null;
function tone(freq, dur, type, vol) {
  if (muted) return;
  try {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return;
    if (!ac) ac = new Ctor();
    if (ac.state === "suspended" && ac.resume) ac.resume();
    const t = ac.currentTime;
    const o = ac.createOscillator();
    const g = ac.createGain();
    o.type = type || "square";
    o.frequency.setValueAtTime(freq, t);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol || 0.09, t + 0.015);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); g.connect(ac.destination);
    o.start(t); o.stop(t + dur + 0.02);
  } catch (e) { /* 音频不可用时静默降级 */ }
}
const sfxEat = () => { tone(660, 0.09, "square", 0.09); tone(990, 0.09, "triangle", 0.06); };
const sfxPause = () => tone(300, 0.14, "sine", 0.08);
const sfxOver = () => { tone(220, 0.22, "sawtooth", 0.09); tone(120, 0.34, "sine", 0.08); };
const sfxRecord = () => { tone(880, 0.1, "triangle", 0.09); tone(1320, 0.16, "sine", 0.08); };

function syncHud() {
  if ($score) $score.textContent = String(game.score);
  if ($best) $best.textContent = String(best);
  if ($len) $len.textContent = String(game.length || (game.snake ? game.snake.length : 0));
  if ($speed) $speed.textContent = game.intervalMs + "ms";
  if ($record) $record.textContent = newRecord ? "新纪录！" : "—";
  if ($final) $final.textContent = String(game.score);
  if ($finalView) $finalView.textContent = String(game.score);
  if ($btnPause) $btnPause.textContent = game.status === "paused" ? "继续" : "暂停";
}

function syncOverlays() {
  show($ovStart, game.status === "ready");
  show($ovPause, game.status === "paused");
  show($ovOver, game.status === "over");
  if ($ovOver) $ovOver.classList.toggle("record", newRecord);
  if ($tip) {
    $tip.textContent = game.status === "ready" ? "按开始键出发"
      : game.status === "paused" ? "已暂停 · 空格/P 继续"
      : game.status === "over" ? "按 R 或重新开始"
      : "方向键 / WASD / 滑动转向";
  }
}

function render() { syncHud(); syncOverlays(); }

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    acc = 0; lastTs = 0;
  } else if (game.status === "paused") {
    togglePause(game);
    acc = 0; lastTs = 0;
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    acc = 0; lastTs = 0;
    newRecord = false;
  }
  render();
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  acc = 0; lastTs = 0;
  newRecord = false;
  render();
}

function pauseToggle() {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    if (game.status === "paused") sfxPause();
    render();
  }
}

function onStatus() {
  if (game.status === "over") {
    if (game.score > best) { best = game.score; newRecord = true; writeLS(K_BEST, String(best)); sfxRecord(); }
    sfxOver();
  }
  render();
}

function onChange() { render(); }

function handleStep() {
  const res = stepGame(game);
  if (res && res.ate) {
    flash = 1;
    sfxEat();
    if (game.score > best) { best = game.score; newRecord = true; writeLS(K_BEST, String(best)); }
  }
  if (game.status === "over") onStatus(); else render();
}

function grid() { return (game.gridSize || GRID_SIZE) || 20; }
function cellPx() { return canvas.width / grid(); }

function drawBoard(g) {
  const n = grid(), cw = cellPx();
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#04070f";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "rgba(62,242,255,0.10)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= n; i++) {
    const p = Math.round(i * cw) + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, canvas.height); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(canvas.width, p); ctx.stroke();
  }
}

function drawSnake(g) {
  const cw = cellPx(), s = g.snake || [];
  ctx.save();
  for (let i = s.length - 1; i >= 0; i--) {
    const seg = s[i], t = s.length > 1 ? i / (s.length - 1) : 0;
    const x = seg.x * cw, y = seg.y * cw, pad = cw * 0.1;
    const col = i === 0 ? "#8dff5b" : "rgb(" + Math.round(62 + 193 * t) + "," + Math.round(242 - 180 * t) + "," + Math.round(255 - 90 * t) + ")";
    ctx.fillStyle = col;
    ctx.shadowColor = col;
    ctx.shadowBlur = i === 0 ? 22 : 10;
    ctx.beginPath();
    const r = cw * 0.26, w = cw - pad * 2;
    const rx = x + pad, ry = y + pad;
    ctx.moveTo(rx + r, ry);
    ctx.lineTo(rx + w - r, ry);
    ctx.quadraticCurveTo(rx + w, ry, rx + w, ry + r);
    ctx.lineTo(rx + w, ry + w - r);
    ctx.quadraticCurveTo(rx + w, ry + w, rx + w - r, ry + w);
    ctx.lineTo(rx + r, ry + w);
    ctx.quadraticCurveTo(rx, ry + w, rx, ry + w - r);
    ctx.lineTo(rx, ry + r);
    ctx.quadraticCurveTo(rx, ry, rx + r, ry);
    ctx.closePath(); ctx.fill();
  }
  ctx.restore();
}

function drawFood(g) {
  if (!g.food) return;
  const cw = cellPx();
  const pulse = 1 + 0.16 * Math.sin(phase * 0.18);
  const cx = (g.food.x + 0.5) * cw, cy = (g.food.y + 0.5) * cw;
  ctx.save();
  ctx.shadowColor = "#ff3ea5"; ctx.shadowBlur = 22;
  ctx.fillStyle = "#ff3ea5";
  ctx.beginPath(); ctx.arc(cx, cy, cw * 0.34 * pulse, 0, Math.PI * 2); ctx.fill();
  ctx.globalAlpha = 0.5; ctx.fillStyle = "#fff";
  ctx.beginPath(); ctx.arc(cx - cw * 0.09, cy - cw * 0.09, cw * 0.09 * pulse, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}

function drawFx() {
  if (flash > 0.01) {
    ctx.save();
    ctx.fillStyle = "rgba(141,255,91," + (flash * 0.16).toFixed(3) + ")";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.restore();
    flash *= 0.86;
  }
  ctx.save();
  ctx.globalAlpha = 0.06; ctx.fillStyle = "#3ef2ff";
  for (let y = 0; y < canvas.height; y += 4) ctx.fillRect(0, y, canvas.width, 1);
  ctx.restore();
}

function paint(now) {
  phase = now || 0;
  const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce) phase = 0;
  if (ctx) { drawBoard(game); drawSnake(game); drawFood(game); drawFx(); }
  if (game.status === "paused" && ctx) {
    ctx.save(); ctx.fillStyle = "rgba(5,10,20,0.45)";
    ctx.fillRect(0, 0, canvas.width, canvas.height); ctx.restore();
  }
}

function frame(ts) {
  const now = ts || 0;
  if (game.status === "running") {
    if (!lastTs) lastTs = now;
    let dt = now - lastTs;
    lastTs = now;
    if (dt > 500) dt = game.intervalMs;
    acc += dt;
    let guard = 0;
    const iv = Math.max(16, game.intervalMs || 160);
    while (acc >= iv && game.status === "running" && guard < 4) {
      acc -= iv; guard++;
      handleStep();
    }
  } else {
    lastTs = 0;
  }
  paint(now);
  window.requestAnimationFrame(frame);
}

function syncMuteBtn() {
  if (!$btnMute) return;
  $btnMute.textContent = muted ? "音效：关" : "音效：开";
  $btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
}

function wire() {
  if ($btnStart) $btnStart.addEventListener("click", () => { startRun(); if (game.status === "running") sfxEat(); });
  if ($btnResume) $btnResume.addEventListener("click", () => { if (game.status === "paused") { togglePause(game); acc = 0; lastTs = 0; render(); } });
  if ($btnRestart) $btnRestart.addEventListener("click", restartRun);
  if ($btnPause) $btnPause.addEventListener("click", pauseToggle);
  if ($btnNew) $btnNew.addEventListener("click", restartRun);
  if ($btnMute) $btnMute.addEventListener("click", () => { muted = !muted; writeLS(K_MUTE, muted ? "1" : "0"); syncMuteBtn(); if (!muted) sfxPause(); });

  mountInput(game, {
    target: window,
    root: $boardArea || (canvas && canvas.parentElement),
    touchRoot: $pad,
    onChange,
    onStatus
  });

  if ($pad) {
    const onPad = (ev) => {
      const t = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
      if (t && game.status === "ready") startRun();
    };
    $pad.addEventListener("pointerdown", onPad);
  }

  if (canvas && canvas.addEventListener) {
    canvas.addEventListener("pointerdown", () => {
      if (game.status === "ready") startRun();
    });
  }
}

function boot() {
  syncMuteBtn();
  if (canvas && $boardArea) { try { canvas.width = 640; canvas.height = 640; } catch (e) {} }
  render();
  wire();
  window.__neonSnake = {game, startRun, restartRun, render, get best() { return best; }};
  window.requestAnimationFrame(frame);
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
