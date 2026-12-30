import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const K_BEST = "neon-snake-best", K_MUTE = "neon-snake-mute";
const store = {
  get(k, d) { try { const v = window.localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } },
  set(k, v) { try { window.localStorage.setItem(k, String(v)); } catch (e) {} }
};

const $ = (id) => document.getElementById(id);
const canvas = $("board");
const ctx = canvas ? canvas.getContext("2d") : null;
const elScore = $("score"), elBest = $("best"), elLen = $("len"), elSpeed = $("speed");
const elRecord = $("record"), elTip = $("tip"), elFinal = $("final-score"), elFinalInline = $("final-score-inline");
const ovStart = $("ov-start"), ovPause = $("ov-pause"), ovOver = $("ov-over");
const btnStart = $("btn-start"), btnResume = $("btn-resume"), btnRestart = $("btn-restart");
const btnPause = $("btn-pause"), btnNew = $("btn-new"), btnMute = $("btn-mute");
const pad = $("pad");

let muted = store.get(K_MUTE, "0") === "1";
let best = parseInt(store.get(K_BEST, "0"), 10);
if (!isFinite(best) || best < 0) best = 0;
let newRecord = false;
let flash = 0;
let game = createGame();
window.__neonSnake = {game};

/* ---------- audio (Web Audio synth) ---------- */
let actx = null;
function audioInit() {
  if (muted) return;
  if (!actx) {
    try { const AC = window.AudioContext || window.webkitAudioContext; if (AC) actx = new AC(); } catch (e) { actx = null; }
  }
  if (actx && actx.state === "suspended") { try { actx.resume(); } catch (e) {} }
}
function beep(freq, dur, type, gain, at) {
  if (muted || !actx) return;
  try {
    const t0 = actx.currentTime + (at || 0);
    const o = actx.createOscillator(), g = actx.createGain();
    o.type = type || "square";
    o.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gain || 0.08, t0 + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g); g.connect(actx.destination);
    o.start(t0); o.stop(t0 + dur + 0.02);
  } catch (e) {}
}
const sfx = {
  eat() { audioInit(); beep(880, 0.08, "square", 0.09, 0); beep(1320, 0.09, "square", 0.07, 0.06); },
  pause() { audioInit(); beep(440, 0.12, "triangle", 0.07, 0); },
  over() { audioInit(); beep(300, 0.16, "sawtooth", 0.08, 0); beep(200, 0.2, "sawtooth", 0.08, 0.13); beep(120, 0.3, "sawtooth", 0.08, 0.3); },
  record() { audioInit(); beep(660, 0.09, "square", 0.08, 0); beep(880, 0.09, "square", 0.08, 0.09); beep(1175, 0.16, "square", 0.09, 0.18); }
};

/* ---------- overlays / HUD ---------- */
function showOverlay(node, on) {
  if (!node) return;
  node.hidden = !on;
  if (node.classList) node.classList.toggle("hidden", !on);
  node.style.display = on ? "flex" : "none";
}
function syncMute() {
  if (btnMute) {
    if (btnMute.setAttribute) btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
    btnMute.classList.toggle("muted", muted);
    btnMute.textContent = muted ? "🔇 音效关" : "🔊 音效开";
  }
}
function syncHud() {
  if (elScore) elScore.textContent = String(game.score);
  if (elBest) elBest.textContent = String(best);
  if (elLen) elLen.textContent = String(game.snake ? game.snake.length : game.length || 0);
  if (elSpeed) elSpeed.textContent = String(game.speedLevel || 1);
}
function syncOverlay() {
  const st = game.status;
  showOverlay(ovStart, st === "ready");
  showOverlay(ovPause, st === "paused");
  showOverlay(ovOver, st === "over");
  const fs = String(game.score);
  if (elFinal) elFinal.textContent = fs;
  if (elFinalInline) elFinalInline.textContent = fs;
  if (elRecord) {
    if (st === "over" && newRecord) {
      elRecord.hidden = false;
      elRecord.classList.toggle("hidden", false);
      elRecord.textContent = "新纪录！";
    } else {
      elRecord.hidden = true;
      elRecord.classList.toggle("hidden", true);
      elRecord.textContent = "最高分";
    }
  }
  if (elTip) {
    elTip.textContent = st === "ready" ? "按 开始 或 方向键出发" : st === "paused" ? "已暂停，按空格或 P 继续" : st === "over" ? "按 R 重新开始" : "方向键 / WASD / 滑动";
  }
  if (btnPause) btnPause.textContent = st === "paused" ? "继续" : "暂停";
}

/* ---------- state transitions ---------- */
function resetAccumulators() { acc = 0; lastTs = 0; }
function startRun() {
  audioInit();
  newRecord = false;
  flash = 0;
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    resetAccumulators();
  } else if (game.status === "paused") {
    togglePause(game);
    resetAccumulators();
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    resetAccumulators();
  }
  syncHud(); syncOverlay();
}
function restartRun() {
  newRecord = false;
  flash = 0;
  resetGame(game);
  game.status = "running";
  game.queue = [];
  resetAccumulators();
  syncHud(); syncOverlay();
}
function doPause() {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    resetAccumulators();
    sfx.pause();
    syncHud(); syncOverlay();
  }
}

/* ---------- input wiring ---------- */
function onChange(info) {
  const st = game.status;
  if (st === "ready") {
    if (info && info.kind === "dir") startRun();
    else return;
  }
  syncHud(); syncOverlay();
}
function onStatus(status, prev) {
  if (status === "over" && prev === "running") {
    const beat = game.score > best;
    newRecord = beat;
    if (beat) { best = game.score; store.set(K_BEST, best); sfx.record(); }
    sfx.over();
    syncHud(); syncOverlay();
    return;
  }
  if (status === "paused") { sfx.pause(); }
  syncHud(); syncOverlay();
}

const root = $("board-area") || (canvas && canvas.parentElement);
mountInput(game, {target: window, root: root, touchRoot: pad, onChange: onChange, onStatus: onStatus});

/* auto-start on touch pad buttons in ready state (only startRun, no direction binding) */
if (pad) {
  pad.querySelectorAll("[data-dir]").forEach((b) => {
    b.addEventListener("click", () => { if (game.status === "ready") startRun(); });
  });
}

/* ---------- buttons ---------- */
if (btnStart) btnStart.addEventListener("click", () => { audioInit(); startRun(); });
if (btnResume) btnResume.addEventListener("click", () => { if (game.status === "paused") { audioInit(); togglePause(game); resetAccumulators(); syncHud(); syncOverlay(); } });
if (btnPause) btnPause.addEventListener("click", () => { audioInit(); doPause(); });
if (btnRestart) btnRestart.addEventListener("click", () => { audioInit(); restartRun(); });
if (btnNew) btnNew.addEventListener("click", () => { audioInit(); restartRun(); });
if (btnMute) btnMute.addEventListener("click", () => {
  muted = !muted; store.set(K_MUTE, muted ? "1" : "0"); syncMute(); if (!muted) { audioInit(); sfx.pause(); }
});

/* ---------- rendering ---------- */
const CELL = canvas ? canvas.width / GRID_SIZE : 32;
function roundRect(x, y, w, h, r) {
  ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r); ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}
function drawBoard() {
  if (!ctx) return;
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const bg = ctx.createLinearGradient(0, 0, W, H);
  bg.addColorStop(0, "#0a0f1e"); bg.addColorStop(1, "#060812");
  ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);
  ctx.strokeStyle = "rgba(0,229,255,0.08)"; ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i++) {
    ctx.beginPath(); ctx.moveTo(i * CELL + 0.5, 0); ctx.lineTo(i * CELL + 0.5, H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, i * CELL + 0.5); ctx.lineTo(W, i * CELL + 0.5); ctx.stroke();
  }
  ctx.strokeStyle = "rgba(0,229,255,0.45)"; ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, W - 2, H - 2);
}
function drawFood(t) {
  if (!ctx || !game.food) return;
  const pulse = 0.5 + 0.5 * Math.sin(t / 220);
  const cx = game.food.x * CELL + CELL / 2, cy = game.food.y * CELL + CELL / 2;
  const r = CELL * 0.28 + pulse * CELL * 0.06;
  ctx.save();
  ctx.shadowColor = "#ff2d95"; ctx.shadowBlur = 14 + pulse * 12;
  const g = ctx.createRadialGradient(cx, cy, 1, cx, cy, r);
  g.addColorStop(0, "#ffd1ec"); g.addColorStop(0.6, "#ff2d95"); g.addColorStop(1, "#b3005f");
  ctx.fillStyle = g; ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}
function drawSnake() {
  if (!ctx || !game.snake) return;
  const n = game.snake.length;
  for (let i = n - 1; i >= 0; i--) {
    const s = game.snake[i];
    const x = s.x * CELL + 2, y = s.y * CELL + 2, w = CELL - 4;
    const f = n > 1 ? i / (n - 1) : 0;
    const r = Math.round(0 + f * 120), g2 = Math.round(229 - f * 90), b = Math.round(255 - f * 60);
    ctx.save();
    if (i === 0) { ctx.shadowColor = "#00f0ff"; ctx.shadowBlur = 16 + flash * 18; }
    else { ctx.shadowColor = "rgba(0,229,255,0.25)"; ctx.shadowBlur = 5; }
    ctx.fillStyle = "rgb(" + r + "," + g2 + "," + b + ")";
    roundRect(x, y, w, w, i === 0 ? 8 : 6); ctx.fill();
    ctx.restore();
    if (i === 0) {
      ctx.fillStyle = "rgba(5,8,18,0.85)";
      const ex = 0.3 * CELL, ey = 0.32 * CELL, es = Math.max(3, CELL * 0.12);
      ctx.fillRect(s.x * CELL + ex, s.y * CELL + ey, es, es);
      ctx.fillRect(s.x * CELL + CELL - ex - es, s.y * CELL + ey, es, es);
    }
  }
  if (flash > 0.02) {
    ctx.save(); ctx.globalAlpha = flash * 0.5; ctx.fillStyle = "#ff2d95"; ctx.fillRect(0, 0, canvas.width, canvas.height); ctx.restore();
  }
}
function drawScanlines(t) {
  if (!ctx) return;
  ctx.save(); ctx.globalAlpha = 0.06; ctx.fillStyle = "#000";
  for (let y = 0; y < canvas.height; y += 4) ctx.fillRect(0, y, canvas.width, 1);
  ctx.globalAlpha = 0.12;
  const sy = (t / 8) % (canvas.height + 60) - 30;
  const sg = ctx.createLinearGradient(0, sy, 0, sy + 30);
  sg.addColorStop(0, "rgba(0,229,255,0)"); sg.addColorStop(0.5, "rgba(0,229,255,0.5)"); sg.addColorStop(1, "rgba(0,229,255,0)");
  ctx.fillStyle = sg; ctx.fillRect(0, sy, canvas.width, 30);
  ctx.restore();
}
function render(t) {
  drawBoard(); drawFood(t); drawSnake(); drawScanlines(t);
}

/* ---------- main loop (ms) ---------- */
let acc = 0, lastTs = 0;
function frame(ts) {
  requestAnimationFrame(frame);
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs; lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 200) dt = 200;
  if (game.status === "running") {
    acc += dt;
    const step = game.intervalMs || 160;
    let guard = 0;
    while (acc >= step && guard < 3) {
      acc -= step; guard++;
      const prevScore = game.score;
      const prevStatus = game.status;
      stepGame(game, step);
      if (game.score > prevScore) { sfx.eat(); flash = 1; syncHud(); }
      if (game.status === "over" && prevStatus === "running") {
        onStatus("over", "running");
        acc = 0;
        break;
      }
      if (game.status !== "running") break;
    }
  }
  if (flash > 0) flash = Math.max(0, flash - dt / 500);
  render(ts);
}

/* ---------- init ---------- */
syncMute(); syncHud(); syncOverlay(); render(0);
requestAnimationFrame(frame);
