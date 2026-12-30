import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const CELL = 640 / GRID_SIZE;
const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

const $ = (id) => document.getElementById(id);
const canvas = $("board");
const ctx = canvas.getContext("2d");
const el = {
  score: $("score"), best: $("best"), len: $("len"), speed: $("speed"),
  record: $("record"), tip: $("tip"), final: $("final-score"),
  start: $("ov-start"), pause: $("ov-pause"), over: $("ov-over"),
  bStart: $("btn-start"), bResume: $("btn-resume"), bRestart: $("btn-restart"),
  bPause: $("btn-pause"), bNew: $("btn-new"), bMute: $("btn-mute"),
  pad: $("pad"), wrap: $("stage") || canvas.parentElement
};

function lsGet(key, def) {
  try { const v = localStorage.getItem(key); return v === null ? def : v; } catch { return def; }
}
function lsSet(key, val) { try { localStorage.setItem(key, val); } catch { /* storage unavailable */ } }

let game = createGame();
let best = Math.max(0, parseInt(lsGet(BEST_KEY, "0"), 10) || 0);
let muted = lsGet(MUTE_KEY, "0") === "1";
let input = null;
let audio = null;
let raf = 0;
let last = 0;
let acc = 0;
let flash = 0;
let newRecord = false;
let shownStatus = null;

/* ---------- Web Audio (created on first user gesture) ---------- */
function audioCtx() {
  if (audio) return audio;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    audio = new AC();
  } catch { audio = null; }
  return audio;
}
function unlockAudio() {
  const a = audioCtx();
  if (a && a.state === "suspended") { try { a.resume(); } catch { /* ignore */ } }
}
function tone(freq, dur, type, vol, delay) {
  const a = audioCtx();
  if (!a || muted) return;
  try {
    const t0 = a.currentTime + (delay || 0);
    const o = a.createOscillator();
    const g = a.createGain();
    o.type = type || "square";
    o.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(vol || 0.12, t0 + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g).connect(a.destination);
    o.start(t0);
    o.stop(t0 + dur + 0.02);
  } catch { /* audio failure is non-fatal */ }
}
const sfxEat = () => { tone(660, 0.09, "square", 0.1, 0); tone(990, 0.11, "square", 0.08, 0.05); };
const sfxOver = () => { tone(320, 0.18, "sawtooth", 0.12, 0); tone(200, 0.26, "sawtooth", 0.1, 0.14); tone(120, 0.4, "triangle", 0.1, 0.3); };

/* ---------- HUD + overlays ---------- */
function speedOf(g) {
  return Math.max(1, Math.round((160 - g.intervalMs) / 10) + 1);
}
function syncHud() {
  el.score.textContent = String(game.score);
  el.best.textContent = String(best);
  el.len.textContent = String(game.length);
  el.speed.textContent = String(game.speedLevel || speedOf(game));
  el.final.textContent = String(game.score);
  el.record.hidden = !newRecord;
  el.record.classList.toggle("is-on", newRecord);
  el.bMute.textContent = muted ? "音效：关" : "音效：开";
  el.bMute.setAttribute("aria-pressed", String(muted));
}
function setTip(msg) { if (el.tip) el.tip.textContent = msg; }
function syncOverlays() {
  const st = game.status;
  el.start.hidden = st !== "ready";
  el.pause.hidden = st !== "paused";
  el.over.hidden = st !== "over";
  el.start.classList.toggle("is-on", st === "ready");
  el.pause.classList.toggle("is-on", st === "paused");
  el.over.classList.toggle("is-on", st === "over");
  el.bPause.textContent = st === "paused" ? "继续" : "暂停";
  el.bPause.disabled = st === "ready" || st === "over";
  if (shownStatus !== st) {
    shownStatus = st;
    if (st === "paused") setTip("已暂停 - 空格 / P 继续");
    else if (st === "over") setTip("游戏结束 - R 或「重新开始」再战一局");
    else if (st === "ready") setTip("方向键 / WASD / 滑动或触控键控制方向 - 空格或 P 暂停");
    else setTip("吃食物成长加速 - 空格或 P 暂停 - R 重开");
  }
}

/* ---------- game flow ---------- */
function startRun() {
  if (game.status === "paused") { resumeRun(); return; }
  if (game.status !== "ready") return;
  game.status = "running";
  acc = 0; last = 0;
  syncOverlays(); syncHud();
}
function resumeRun() {
  if (game.status !== "paused") return;
  game.status = "running";
  acc = 0; last = 0;
  syncOverlays();
}
function pauseRun() {
  if (game.status !== "running") return;
  const g = togglePause(game);
  if (g) game = g;
  acc = 0; last = 0;
  syncOverlays();
}
function restartRun() {
  const g = resetGame(game);
  if (g) game = g;
  game.status = "running";
  acc = 0; last = 0; flash = 0; newRecord = false; shownStatus = null;
  syncOverlays(); syncHud();
  setTip("新的一局 - 吃食物成长加速");
}
function togglePauseRun() {
  if (game.status === "running") pauseRun();
  else if (game.status === "paused") resumeRun();
  else if (game.status === "ready") startRun();
}
function commitBest() {
  if (game.score > best) {
    best = game.score;
    newRecord = true;
    lsSet(BEST_KEY, String(best));
  }
}
function toggleMute() {
  muted = !muted;
  lsSet(MUTE_KEY, muted ? "1" : "0");
  syncHud();
}

/* ---------- fixed-interval stepping via requestAnimationFrame ---------- */
function advance(dt) {
  acc += dt;
  let guard = 0;
  while (game.status === "running" && acc >= game.intervalMs && guard < 4) {
    acc -= game.intervalMs;
    const res = stepGame(game);
    guard++;
    if (res === false) continue;
    if (res && res.ate) { flash = 1; sfxEat(); }
    if ((res && res.gameOver) || game.status === "over") {
      commitBest(); sfxOver(); acc = 0;
      syncOverlays(); syncHud();
      return;
    }
  }
  if (game.status !== "running") acc = 0;
}
function loop(ts) {
  raf = requestAnimationFrame(loop);
  if (!last) { last = ts; return; }
  const dt = Math.min(120, Math.max(0, ts - last));
  last = ts;
  if (flash > 0) flash = Math.max(0, flash - dt / 260);
  if (game.status === "running") advance(dt);
  syncHud();
  draw(ts);
}

/* ---------- drawing ---------- */
const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)");
function isStill() { return !!(reduceMotion && reduceMotion.matches); }
function cellStyle(i, n) {
  const t = n <= 1 ? 0 : i / (n - 1);
  const h = 285 - 130 * t;
  return `hsl(${h} ${90 - 20 * t}% ${62 - 12 * t}%)`;
}
function drawBoard() {
  const size = GRID_SIZE * CELL;
  ctx.fillStyle = "#0a0f1e";
  ctx.fillRect(0, 0, size, size);
  for (let y = 0; y < GRID_SIZE; y++) {
    for (let x = 0; x < GRID_SIZE; x++) {
      ctx.fillStyle = (x + y) % 2 === 0 ? "rgba(24,40,72,0.55)" : "rgba(14,24,46,0.55)";
      ctx.fillRect(x * CELL, y * CELL, CELL, CELL);
    }
  }
  ctx.strokeStyle = "rgba(90,220,255,0.10)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i++) {
    const p = Math.round(i * CELL) + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, size); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(size, p); ctx.stroke();
  }
  ctx.strokeStyle = "rgba(80,255,235,0.55)";
  ctx.lineWidth = 2;
  ctx.shadowColor = "rgba(80,255,235,0.8)";
  ctx.shadowBlur = 12;
  ctx.strokeRect(1, 1, size - 2, size - 2);
  ctx.shadowBlur = 0;
}
function drawFood(ts) {
  const f = game.food;
  if (!f) return;
  const pulse = isStill() ? 0.5 : Math.sin(ts / 190) * 0.5 + 0.5;
  const r = CELL * (0.26 + 0.08 * pulse);
  const cx = f.x * CELL + CELL / 2;
  const cy = f.y * CELL + CELL / 2;
  const g = ctx.createRadialGradient(cx, cy, r * 0.2, cx, cy, r * 2.4);
  g.addColorStop(0, "#fff2a8");
  g.addColorStop(0.4, "#ffb340");
  g.addColorStop(1, "rgba(255,90,60,0)");
  ctx.shadowColor = "rgba(255,170,60,0.9)";
  ctx.shadowBlur = 16 + 8 * pulse;
  ctx.fillStyle = g;
  ctx.beginPath();
  ctx.arc(cx, cy, r * 2.2, 0, Math.PI * 2);
  ctx.fill();
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fillStyle = "#ffd166";
  ctx.fill();
  ctx.shadowBlur = 0;
}
function drawSnake() {
  const s = game.snake;
  const n = s.length;
  for (let i = n - 1; i >= 0; i--) {
    const seg = s[i];
    const pad = i === 0 ? 1.5 : 2.6;
    const x = seg.x * CELL + pad;
    const y = seg.y * CELL + pad;
    const w = CELL - pad * 2;
    const isHead = i === 0;
    ctx.save();
    if (isHead) {
      ctx.shadowColor = "rgba(120,255,240,0.95)";
      ctx.shadowBlur = 18;
      ctx.fillStyle = "#c8fff6";
    } else {
      ctx.shadowColor = "rgba(90,130,255,0.55)";
      ctx.shadowBlur = 8;
      const lg = ctx.createLinearGradient(x, y, x + w, y + w);
      lg.addColorStop(0, cellStyle(i, n));
      lg.addColorStop(1, "rgba(40,80,190,0.85)");
      ctx.fillStyle = lg;
    }
    const r = isHead ? 5 : 4;
    ctx.beginPath();
    if (typeof ctx.roundRect === "function") ctx.roundRect(x, y, w, w, r);
    else ctx.rect(x, y, w, w);
    ctx.fill();
    if (isHead) {
      const d = game.direction;
      const ox = d === "left" ? -1 : d === "right" ? 1 : 0;
      const oy = d === "up" ? -1 : d === "down" ? 1 : 0;
      const ex = seg.x * CELL + CELL / 2 + ox * CELL * 0.16;
      const ey = seg.y * CELL + CELL / 2 + oy * CELL * 0.16;
      const px = -oy * CELL * 0.18;
      const py = ox * CELL * 0.18;
      ctx.shadowBlur = 0;
      ctx.fillStyle = "#06213a";
      ctx.beginPath(); ctx.arc(ex + px, ey + py, 2, 0, Math.PI * 2); ctx.fill();
      ctx.beginPath(); ctx.arc(ex - px, ey - py, 2, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#ff5bd0";
      ctx.beginPath(); ctx.arc(ex, ey, 1.6, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }
}
function drawScanlines(ts) {
  const size = GRID_SIZE * CELL;
  ctx.save();
  ctx.globalAlpha = isStill() ? 0.05 : 0.09;
  ctx.fillStyle = "#000";
  for (let y = 0; y < size; y += 4) ctx.fillRect(0, y, size, 2);
  ctx.restore();
  if (!isStill()) {
    const sy = ((ts / 14) % (size + 120)) - 60;
    const g = ctx.createLinearGradient(0, sy, 0, sy + 60);
    g.addColorStop(0, "rgba(120,255,240,0)");
    g.addColorStop(0.5, "rgba(120,255,240,0.12)");
    g.addColorStop(1, "rgba(120,255,240,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, sy, size, 60);
  }
}
function drawFlash() {
  if (flash <= 0 || isStill()) return;
  const size = GRID_SIZE * CELL;
  ctx.save();
  ctx.globalCompositeOperation = "lighter";
  ctx.fillStyle = `rgba(90,255,230,${(0.22 * flash).toFixed(3)})`;
  ctx.fillRect(0, 0, size, size);
  ctx.restore();
}
function drawDim() {
  if (game.status !== "paused") return;
  const size = GRID_SIZE * CELL;
  ctx.save();
  ctx.fillStyle = "rgba(4,8,18,0.45)";
  ctx.fillRect(0, 0, size, size);
  ctx.restore();
}
function draw(ts) {
  const size = GRID_SIZE * CELL;
  if (canvas.width !== size) canvas.width = size;
  if (canvas.height !== size) canvas.height = size;
  drawBoard();
  drawDim();
  drawFood(ts || 0);
  drawSnake();
  drawFlash();
  drawScanlines(ts || 0);
}

/* ---------- wiring ---------- */
function qDir(dir) {
  if (!input || typeof input.handleKey !== "function") return;
  const map = { up: "ArrowUp", down: "ArrowDown", left: "ArrowLeft", right: "ArrowRight" };
  try { input.handleKey({ key: map[dir], preventDefault() {} }); } catch { /* ignore */ }
}
function bindPad() {
  const buttons = el.pad ? Array.from(el.pad.querySelectorAll("[data-dir]")) : [];
  buttons.forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.preventDefault();
      unlockAudio();
      if (game.status === "ready") startRun();
      if (input && typeof input.handleTouchButton === "function") {
        input.handleTouchButton(btn);
      } else {
        qDir(btn.getAttribute("data-dir"));
      }
    });
  });
}
function bindButtons() {
  el.bStart.addEventListener("click", () => { unlockAudio(); startRun(); });
  el.bResume.addEventListener("click", () => { unlockAudio(); resumeRun(); });
  el.bPause.addEventListener("click", () => { unlockAudio(); togglePauseRun(); });
  el.bRestart.addEventListener("click", () => { unlockAudio(); restartRun(); });
  el.bNew.addEventListener("click", () => { unlockAudio(); restartRun(); });
  el.bMute.addEventListener("click", () => { unlockAudio(); toggleMute(); });
}
function onGesture() { unlockAudio(); }
window.addEventListener("pointerdown", onGesture, { passive: true });
window.addEventListener("keydown", onGesture, { passive: true });

function boot() {
  el.record.hidden = true;
  syncHud();
  syncOverlays();
  bindButtons();
  bindPad();

  input = mountInput(game, {
    target: window,
    root: el.wrap || canvas,
    touchRoot: el.wrap || canvas,
    onChange: () => { syncHud(); },
    onStatus: () => {
      if (game.status === "over") { commitBest(); syncOverlays(); syncHud(); }
      else syncOverlays();
    }
  });

  window.addEventListener("keydown", (ev) => {
    if (ev.key === "r" || ev.key === "R") { unlockAudio(); restartRun(); }
  }, { passive: true });

  draw(0);
  raf = requestAnimationFrame(loop);
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
