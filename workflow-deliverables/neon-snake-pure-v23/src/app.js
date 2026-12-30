import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";
const START_INTERVAL_MS = 160;

const $ = (id) => document.getElementById(id);
const canvas = $("board");
const ctx = canvas.getContext("2d");
const elScore = $("score");
const elBest = $("best");
const elLen = $("len");
const elSpeed = $("speed");
const elRecord = $("record");
const elTip = $("tip");
const elFinal = $("final-score");
const elFinalInline = $("final-score-inline");
const ovStart = $("ov-start");
const ovPause = $("ov-pause");
const ovOver = $("ov-over");
const btnStart = $("btn-start");
const btnResume = $("btn-resume");
const btnRestart = $("btn-restart");
const btnPause = $("btn-pause");
const btnNew = $("btn-new");
const btnMute = $("btn-mute");
const pad = $("pad");

const W = canvas.width || 640;
const H = canvas.height || 640;
const CELL = Math.min(W, H) / GRID_SIZE;

const game = createGame({gridSize: GRID_SIZE, intervalMs: START_INTERVAL_MS});

let best = readBest();
let muted = readMuted();
let newRecord = false;
let flash = 0;
let acc = 0;
let lastTs = 0;
let started = false;
let audioCtx = null;

function readBest() {
  try { const v = parseInt(window.localStorage.getItem(BEST_KEY) || "0", 10); return isFinite(v) && v > 0 ? v : 0; }
  catch (e) { return 0; }
}
function writeBest(v) {
  try { window.localStorage.setItem(BEST_KEY, String(v)); } catch (e) {}
}
function readMuted() {
  try { return window.localStorage.getItem(MUTE_KEY) === "1"; }
  catch (e) { return false; }
}
function writeMuted(v) {
  try { window.localStorage.setItem(MUTE_KEY, v ? "1" : "0"); } catch (e) {}
}

function ensureAudio() {
  if (muted) return null;
  try {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      audioCtx = new AC();
    }
    if (audioCtx.state === "suspended" && audioCtx.resume) audioCtx.resume();
    return audioCtx;
  } catch (e) { audioCtx = null; return null; }
}

function beep(freq, dur, type, vol, slide) {
  if (muted) return;
  const ac = ensureAudio();
  if (!ac) return;
  try {
    const now = ac.currentTime;
    const osc = ac.createOscillator();
    const gain = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, now);
    if (slide) osc.frequency.exponentialRampToValueAtTime(Math.max(40, freq * slide), now + dur);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(vol || 0.08, now + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);
    osc.connect(gain); gain.connect(ac.destination);
    osc.start(now); osc.stop(now + dur + 0.02);
  } catch (e) {}
}

const sfx = {
  eat() { beep(660, 0.12, "square", 0.09, 1.6); },
  pause() { beep(320, 0.1, "sine", 0.07, 0.8); },
  over() { beep(200, 0.3, "sawtooth", 0.09, 0.4); },
  record() { beep(880, 0.18, "triangle", 0.1, 1.4); setTimeout(() => beep(1180, 0.2, "triangle", 0.09, 1.3), 110); }
};

function saveBest() {
  if (game.score > best) { best = game.score; writeBest(best); }
}

function startRun() {
  acc = 0;
  flash = 0;
  if (game.status === "paused") {
    togglePause(game);
  } else if (game.status === "over") {
    resetGame(game);
    newRecord = false;
    game.status = "running";
    game.queue = [];
  } else {
    game.status = "running";
    game.queue = [];
  }
  syncOverlay();
  render();
}

function restartRun() {
  resetGame(game);
  newRecord = false;
  acc = 0;
  flash = 0;
  game.status = "running";
  game.queue = [];
  syncOverlay();
  render();
}

function toggleMute() {
  muted = !muted;
  writeMuted(muted);
  if (!muted) ensureAudio();
  syncMute();
}

function syncMute() {
  if (!btnMute) return;
  btnMute.textContent = muted ? "音效：关" : "音效：开";
  btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
}

function showOv(el, on) {
  if (!el) return;
  if (on) { el.classList.remove("hidden"); el.removeAttribute("hidden"); if (el.style) el.style.display = ""; }
  else { el.classList.add("hidden"); el.setAttribute("hidden", ""); if (el.style) el.style.display = "none"; }
}

function syncHud() {
  if (elScore) elScore.textContent = String(game.score);
  if (elBest) elBest.textContent = String(best);
  if (elLen) elLen.textContent = String(game.length);
  if (elSpeed) elSpeed.textContent = String(game.speedLevel);
}

function syncOverlay() {
  const st = game.status;
  showOv(ovStart, st === "ready");
  showOv(ovPause, st === "paused");
  showOv(ovOver, st === "over");
  const finalTxt = String(game.score);
  if (elFinal) elFinal.textContent = finalTxt;
  if (elFinalInline) elFinalInline.textContent = finalTxt;
  if (elRecord) {
    if (st === "over" && newRecord) { elRecord.textContent = "新纪录！"; elRecord.classList.remove("hidden"); elRecord.removeAttribute("hidden"); if (elRecord.style) elRecord.style.display = ""; }
    else { elRecord.classList.add("hidden"); elRecord.setAttribute("hidden", ""); if (elRecord.style) elRecord.style.display = "none"; }
  }
  if (elTip) {
    elTip.textContent = st === "paused" ? "已暂停 — 按空格或 P 继续" : st === "over" ? "游戏结束 — 按 R 重新开始" : st === "ready" ? "按 开始 或方向键 开始" : "" ;
  }
  syncHud();
}

function afterChange() {
  saveBest();
  syncOverlay();
  render();
}

function onStatus(status, prev) {
  if (status === "paused" && prev !== "paused") sfx.pause();
  if (status === "over") {
    const isRec = game.score > best;
    if (isRec) { best = game.score; writeBest(best); newRecord = true; sfx.record(); }
    else newRecord = false;
    sfx.over();
  }
  if (status === "ready") { newRecord = false; }
  syncOverlay();
}

function onChange() { afterChange(); }

function mountAll() {
  const root = (typeof document !== "undefined" && document.getElementById("board-area")) || (canvas && canvas.parentElement) || document.body;
  const touchRoot = pad || null;
  mountInput(game, { target: window, root, touchRoot, onChange, onStatus });

  if (btnStart) btnStart.addEventListener("click", () => { startRun(); });
  if (btnResume) btnResume.addEventListener("click", () => { if (game.status === "paused") { togglePause(game); syncOverlay(); render(); } });
  if (btnPause) btnPause.addEventListener("click", () => { togglePause(game); syncOverlay(); render(); });
  if (btnRestart) btnRestart.addEventListener("click", () => { restartRun(); });
  if (btnNew) btnNew.addEventListener("click", () => { restartRun(); });
  if (btnMute) btnMute.addEventListener("click", () => { toggleMute(); });

  if (pad) {
    pad.querySelectorAll("[data-dir]").forEach((b) => {
      b.addEventListener("click", () => { if (game.status === "ready") startRun(); }, false);
    });
  }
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

function render() {
  ctx.save();
  ctx.clearRect(0, 0, W, H);
  const bg = ctx.createLinearGradient(0, 0, W, H);
  bg.addColorStop(0, "#05060f"); bg.addColorStop(1, "#0b0f24");
  ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);

  ctx.strokeStyle = "rgba(70,110,180,0.16)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i++) {
    const p = i * CELL;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(W, p); ctx.stroke();
  }

  const t = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
  const pulse = 0.5 + 0.5 * Math.sin(t / 220);

  if (game.food) {
    const fx = game.food.x * CELL + CELL / 2;
    const fy = game.food.y * CELL + CELL / 2;
    const fr = CELL * (0.30 + 0.10 * pulse);
    ctx.save();
    ctx.shadowColor = "#ff4fd8"; ctx.shadowBlur = 14 + 10 * pulse;
    ctx.fillStyle = "#ff7de6";
    ctx.beginPath(); ctx.arc(fx, fy, fr, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  const snake = game.snake || [];
  const n = snake.length || 1;
  for (let i = n - 1; i >= 0; i--) {
    const seg = snake[i];
    const k = i / Math.max(1, n - 1);
    const x = seg.x * CELL + 1.5;
    const y = seg.y * CELL + 1.5;
    const s = CELL - 3;
    const r = Math.min(8, s * 0.35);
    if (i === 0) {
      ctx.save();
      ctx.shadowColor = "#3df5ff"; ctx.shadowBlur = 16;
      ctx.fillStyle = "#7ffcff";
      roundRect(x, y, s, s, r); ctx.fill();
      ctx.restore();
    } else {
      const hue = 160 + Math.round(120 * k);
      ctx.fillStyle = "hsl(" + hue + ",100%," + (58 - Math.round(14 * k)) + "%)";
      roundRect(x, y, s, s, r); ctx.fill();
    }
  }

  if (flash > 0.01) {
    ctx.save();
    ctx.globalAlpha = Math.min(0.5, flash * 0.5);
    ctx.fillStyle = "rgba(120,255,220,0.8)";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }

  for (let y = 0; y < H; y += 4) {
    ctx.fillStyle = "rgba(0,0,0,0.06)";
    ctx.fillRect(0, y, W, 1);
  }
  ctx.restore();
}

function loop(ts) {
  if (typeof ts !== "number") ts = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 500) dt = 500;
  if (flash > 0) flash = Math.max(0, flash - dt / 260);

  if (game.status === "running") {
    acc += dt;
    let guard = 0;
    while (acc >= game.intervalMs && guard < 8) {
      const step = game.intervalMs;
      acc -= step;
      guard++;
      const prevScore = game.score;
      try { stepGame(game, step); }
      catch (e) { break; }
      if (game.score > prevScore) { sfx.eat(); flash = 1; }
      if (game.status !== "running") break;
    }
    if (acc > game.intervalMs) acc = game.intervalMs;
  } else {
    acc = 0;
  }

  syncHud();
  if (game.score > best) { best = game.score; writeBest(best); }
  if (game.status === "over") syncOverlay();
  render();
  window.requestAnimationFrame(loop);
}

function init() {
  window.__neonSnake = { game };
  syncMute();
  mountAll();
  syncOverlay();
  render();
  if (!started) { started = true; window.requestAnimationFrame(loop); }
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, {once: true});
else init();
