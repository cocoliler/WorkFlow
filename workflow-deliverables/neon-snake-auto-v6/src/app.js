import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const app = document.getElementById("app");
const canvas = document.getElementById("board");
const pad = document.getElementById("pad");
const ctx = canvas ? canvas.getContext("2d") : null;
const byId = (id) => document.getElementById(id);
const scoreEl = byId("score"), bestEl = byId("best"), lenEl = byId("len"), speedEl = byId("speed");
const recordEl = byId("record"), tipEl = byId("tip"), finalEl = byId("final-score");
const ovStart = byId("ov-start"), ovPause = byId("ov-pause"), ovOver = byId("ov-over");
const btnStart = byId("btn-start"), btnResume = byId("btn-resume"), btnRestart = byId("btn-restart");
const btnRestartOver = byId("btn-restart-over"), btnPause = byId("btn-pause"), btnNew = byId("btn-new"), btnMute = byId("btn-mute");

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";
const FX_MS = 280;
const noMotion = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const game = createGame();
let best = readNumber(BEST_KEY, 0);
let muted = readFlag(MUTE_KEY, true);
let newRecord = false, acc = 0, lastTime = 0, boardPx = 640;
let prevLen = game.length, prevScore = game.score, lastStatus = game.status;
let eatAt = 0, eatCell = null, foodSeen = game.food;

function readStore(key) { try { return window.localStorage.getItem(key); } catch (e) { return null; } }
function writeStore(key, value) { try { window.localStorage.setItem(key, value); } catch (e) { /* 存储不可用时静默降级 */ } }
function readNumber(key, fallback) {
  const raw = readStore(key), n = raw === null ? NaN : parseInt(raw, 10);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}
function readFlag(key, fallback) {
  const raw = readStore(key);
  return raw === "1" ? true : raw === "0" ? false : fallback;
}

/* Web Audio 合成音效：音效开关关闭时完全不创建或播放 */
let audio = null;
function ac() {
  if (muted) return null;
  try {
    if (!audio) {
      const Ctor = window.AudioContext || window.webkitAudioContext;
      if (!Ctor) return null;
      audio = new Ctor();
    }
    if (audio.state === "suspended" && audio.resume) audio.resume();
    return audio;
  } catch (e) { audio = null; return null; }
}
function tone(freq, dur, type, gain, delay, toFreq) {
  const a = ac();
  if (!a) return;
  try {
    const t = a.currentTime + (delay || 0);
    const osc = a.createOscillator(), amp = a.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t);
    if (toFreq) osc.frequency.exponentialRampToValueAtTime(toFreq, t + dur);
    amp.gain.setValueAtTime(0.0001, t);
    amp.gain.exponentialRampToValueAtTime(gain || 0.08, t + 0.012);
    amp.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    osc.connect(amp); amp.connect(a.destination);
    osc.start(t); osc.stop(t + dur + 0.03);
  } catch (e) { /* 忽略音频限制 */ }
}
const sfx = {
  eat() { if (muted) return; tone(520, 0.09, "square", 0.07, 0, 880); tone(880, 0.1, "triangle", 0.05, 0.07, 0); },
  pause() { if (muted) return; tone(300, 0.12, "sawtooth", 0.05, 0, 180); },
  resume() { if (muted) return; tone(260, 0.1, "triangle", 0.05, 0, 520); },
  over() { if (muted) return; tone(240, 0.16, "sawtooth", 0.07, 0, 150); tone(330, 0.16, "sawtooth", 0.07, 0.14, 110); tone(420, 0.24, "square", 0.06, 0.28, 90); },
  record() { if (muted) return; tone(660, 0.1, "triangle", 0.06, 0.48, 0); tone(990, 0.16, "triangle", 0.06, 0.6, 0); }
};

/* 画布尺寸与绘制 */
function resizeBoard() {
  if (!canvas || !ctx) return;
  const host = byId("board-area") || canvas.parentElement || canvas;
  const size = Math.max(220, Math.round(Math.min(host.getBoundingClientRect().width || 640, 640)));
  if (size === boardPx) return;
  boardPx = size;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.round(boardPx * dpr);
  canvas.height = Math.round(boardPx * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw(performance.now());
}
function roundRect(x, y, w, h, r) {
  const q = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + q, y);
  ctx.arcTo(x + w, y, x + w, y + h, q);
  ctx.arcTo(x + w, y + h, x, y + h, q);
  ctx.arcTo(x, y + h, x, y, q);
  ctx.arcTo(x, y, x + w, y, q);
  ctx.closePath();
}
function drawGrid() {
  const cell = boardPx / GRID_SIZE;
  ctx.fillStyle = "#07050f";
  ctx.fillRect(0, 0, boardPx, boardPx);
  const g = ctx.createRadialGradient(boardPx / 2, boardPx * 0.32, boardPx * 0.05, boardPx / 2, boardPx / 2, boardPx * 0.78);
  g.addColorStop(0, "rgba(123,92,255,0.24)");
  g.addColorStop(1, "rgba(6,4,13,0)");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, boardPx, boardPx);
  ctx.lineWidth = 1;
  ctx.strokeStyle = "rgba(123,92,255,0.16)";
  ctx.beginPath();
  for (let i = 1; i < GRID_SIZE; i += 1) {
    const p = Math.round(i * cell) + 0.5;
    ctx.moveTo(p, 0); ctx.lineTo(p, boardPx);
    ctx.moveTo(0, p); ctx.lineTo(boardPx, p);
  }
  ctx.stroke();
  ctx.lineWidth = 2;
  ctx.strokeStyle = "rgba(57,255,208,0.45)";
  ctx.strokeRect(1, 1, boardPx - 2, boardPx - 2);
}
function drawFood(now) {
  const f = game.food;
  if (!f) return;
  const cell = boardPx / GRID_SIZE;
  const pulse = noMotion ? 0.5 : (Math.sin(now / 210) + 1) / 2;
  const cx = (f.x + 0.5) * cell, cy = (f.y + 0.5) * cell, r = cell * (0.24 + 0.1 * pulse);
  ctx.save();
  ctx.shadowColor = "rgba(255,61,139,0.95)";
  ctx.shadowBlur = cell * (0.7 + 0.5 * pulse);
  const g = ctx.createRadialGradient(cx, cy, r * 0.15, cx, cy, r * 1.25);
  g.addColorStop(0, "#fff0f7");
  g.addColorStop(0.45, "#ff3d8b");
  g.addColorStop(1, "rgba(255,61,139,0)");
  ctx.fillStyle = g;
  ctx.beginPath(); ctx.arc(cx, cy, r * 1.25, 0, Math.PI * 2); ctx.fill();
  ctx.shadowBlur = 0;
  ctx.fillStyle = "#fff4fa";
  ctx.beginPath(); ctx.arc(cx, cy, r * 0.34, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}
function drawSnake(now) {
  const body = game.snake;
  if (!body || !body.length) return;
  const cell = boardPx / GRID_SIZE, n = body.length;
  const over = game.status === "over";
  ctx.save();
  for (let i = n - 1; i >= 0; i -= 1) {
    const p = body[i];
    if (!p) continue;
    const t = n === 1 ? 0 : i / (n - 1);
    const pad = Math.max(1, cell * (i === 0 ? 0.06 : 0.12));
    const x = p.x * cell + pad, y = p.y * cell + pad, s = cell - pad * 2;
    if (i === 0) {
      ctx.shadowColor = over ? "rgba(255,61,139,0.95)" : "rgba(57,255,208,0.95)";
      ctx.shadowBlur = cell * 1.05;
      ctx.fillStyle = over ? "#ff6aa2" : "#d9fff5";
      roundRect(x, y, s, s, s * 0.42);
      ctx.fill();
      ctx.shadowBlur = 0;
      ctx.fillStyle = over ? "#3a0418" : "#06231d";
      ctx.beginPath();
      ctx.arc(x + s * 0.34, y + s * 0.37, Math.max(1, s * 0.1), 0, Math.PI * 2);
      ctx.arc(x + s * 0.68, y + s * 0.37, Math.max(1, s * 0.1), 0, Math.PI * 2);
      ctx.fill();
      continue;
    }
    const r0 = Math.round(57 + 198 * t), g0 = Math.round(255 - 194 * t), b0 = Math.round(208 - 69 * t);
    ctx.shadowColor = "rgba(" + r0 + "," + g0 + "," + b0 + ",0.7)";
    ctx.shadowBlur = cell * 0.5;
    ctx.fillStyle = "rgba(" + r0 + "," + g0 + "," + b0 + "," + (0.95 - t * 0.3).toFixed(3) + ")";
    roundRect(x, y, s, s, s * 0.34);
    ctx.fill();
  }
  ctx.restore();
  if (!noMotion && eatCell) {
    const age = now - eatAt;
    if (age >= 0 && age < FX_MS) {
      const k = age / FX_MS;
      ctx.save();
      ctx.globalAlpha = 1 - k;
      ctx.strokeStyle = "#39ffd0";
      ctx.shadowColor = "rgba(57,255,208,0.9)";
      ctx.shadowBlur = cell * 0.9;
      ctx.lineWidth = Math.max(2, cell * 0.12);
      ctx.beginPath();
      ctx.arc((eatCell.x + 0.5) * cell, (eatCell.y + 0.5) * cell, cell * (0.3 + 1.6 * k), 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
  }
  if (over) {
    ctx.save();
    ctx.fillStyle = "rgba(255,61,139,0.12)";
    ctx.fillRect(0, 0, boardPx, boardPx);
    ctx.restore();
  }
}
function draw(now) {
  if (!ctx) return;
  drawGrid();
  drawFood(now);
  drawSnake(now);
}

/* HUD 与 overlay 同步 */
function setOverlay(node, visible) {
  if (!node) return;
  node.hidden = !visible;
  node.classList.toggle("is-visible", visible);
}
function syncHud() {
  if (scoreEl) scoreEl.textContent = String(game.score);
  if (bestEl) bestEl.textContent = String(Math.max(best, game.score));
  if (lenEl) lenEl.textContent = String(game.length);
  if (speedEl) speedEl.textContent = String(game.speedLevel);
  if (finalEl) finalEl.textContent = String(game.score);
  if (recordEl) recordEl.hidden = !newRecord;
}
function syncOverlays() {
  const s = game.status;
  setOverlay(ovStart, s === "ready");
  setOverlay(ovPause, s === "paused");
  setOverlay(ovOver, s === "over");
  if (app) {
    app.classList.toggle("is-paused", s === "paused");
    app.classList.toggle("is-over", s === "over");
    app.classList.toggle("is-record", newRecord);
  }
  if (btnPause) {
    const paused = s === "paused";
    btnPause.textContent = paused ? "继续" : "暂停";
    btnPause.setAttribute("aria-pressed", paused ? "true" : "false");
    btnPause.setAttribute("aria-label", paused ? "继续游戏" : "暂停游戏");
  }
}
function syncTip(text) {
  if (tipEl && typeof text === "string" && tipEl.textContent !== text) tipEl.textContent = text;
}
function syncMute() {
  if (!btnMute) return;
  btnMute.textContent = muted ? "音效：关" : "音效：开";
  btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
  btnMute.setAttribute("aria-label", muted ? "音效已关闭，点击开启" : "音效已开启，点击关闭");
}
function flashEat() {
  if (!app || noMotion) return;
  app.classList.remove("is-eating");
  void app.offsetWidth;
  app.classList.add("is-eating");
  window.setTimeout(function () { app.classList.remove("is-eating"); }, 300);
}
function saveBest() {
  if (game.score > best) {
    best = game.score;
    writeStore(BEST_KEY, String(best));
  }
}

function handleChange() {
  const grew = game.length > prevLen || game.score > prevScore;
  if (grew) {
    if (game.score > best) {
      best = game.score;
      newRecord = true;
      writeStore(BEST_KEY, String(best));
    }
    eatCell = foodSeen || (game.snake[0] || null);
    eatAt = performance.now();
    flashEat();
    sfx.eat();
  }
  prevLen = game.length;
  prevScore = game.score;
  foodSeen = game.food;
  syncHud();
}

function handleStatus() {
  const s = game.status;
  if (s === "over" && lastStatus !== "over") {
    saveBest();
    newRecord = game.score > 0 && game.score >= best;
    syncHud();
    sfx.over();
    if (newRecord) sfx.record();
    syncTip(newRecord ? "新纪录！本局得分 " + game.score + " 分，按 R 或点击重新开始。" : "游戏结束，本局得分 " + game.score + " 分，按 R 或点击重新开始。");
  } else if (s === "paused" && lastStatus !== "paused") {
    sfx.pause();
    syncTip("已暂停，按空格或 P 继续。");
  } else if (s === "running" && lastStatus === "paused") {
    sfx.resume();
    syncTip("继续游戏：方向键 / WASD 转向，空格或 P 暂停。");
  }
  lastStatus = s;
  acc = 0;
  syncOverlays();
  syncHud();
}

/* 控制动作 */
function beginRun(fresh) {
  if (fresh) resetGame(game);
  newRecord = false;
  prevLen = game.length;
  prevScore = game.score;
  foodSeen = game.food;
  eatCell = null;
  eatAt = 0;
  lastStatus = "running";
  acc = 0;
  lastTime = 0;
  game.status = "running";
  ac();
  syncOverlays();
  syncHud();
  syncTip(fresh ? "新一局开始：方向键 / WASD 转向，空格或 P 暂停。" : "游戏开始：方向键 / WASD 转向，空格或 P 暂停。");
  requestFrame();
}
function startRun() {
  if (game.status !== "ready") return;
  beginRun(false);
}
function restartRun() {
  beginRun(true);
}
function togglePauseNow() {
  const before = game.status;
  togglePause(game);
  if (before === "ready" && game.status === "ready") {
    syncTip("按“开始游戏”开始，游戏中按空格可暂停。");
    return;
  }
  handleStatus();
}

if (btnStart) btnStart.addEventListener("click", startRun);
if (btnResume) btnResume.addEventListener("click", togglePauseNow);
if (btnRestart) btnRestart.addEventListener("click", restartRun);
if (btnRestartOver) btnRestartOver.addEventListener("click", restartRun);
if (btnNew) btnNew.addEventListener("click", restartRun);
if (btnPause) btnPause.addEventListener("click", togglePauseNow);
if (btnMute) {
  btnMute.addEventListener("click", function () {
    muted = !muted;
    writeStore(MUTE_KEY, muted ? "1" : "0");
    syncMute();
    if (!muted) ac();
    syncTip(muted ? "音效已关闭。" : "音效已开启。");
  });
}
/* 触控转向由 input.js 处理，此处仅负责 ready 状态下的开始 */
if (pad) {
  pad.addEventListener("click", function (event) {
    const dirBtn = event.target && event.target.closest ? event.target.closest("[data-dir]") : null;
    if (dirBtn) return;
    if (game.status === "ready") startRun();
  });
}
window.addEventListener("keydown", function (event) {
  if (event.code === "Enter" && game.status === "ready") startRun();
});
window.addEventListener("blur", function () {
  if (game.status === "running") { togglePause(game); handleStatus(); }
});
document.addEventListener("visibilitychange", function () {
  if (document.hidden && game.status === "running") { togglePause(game); handleStatus(); }
});

/* 主循环：按 game.intervalMs 推进规则 */
function requestFrame() { window.requestAnimationFrame(frame); }
function frame(time) {
  const now = typeof time === "number" ? time : performance.now();
  if (!lastTime) lastTime = now;
  const dt = Math.min(now - lastTime, 1000);
  lastTime = now;
  if (game.status === "running") {
    acc += dt;
    let guard = 0;
    while (game.status === "running" && acc >= game.intervalMs && guard < 8) {
      acc -= game.intervalMs;
      guard += 1;
      stepGame(game, game.intervalMs);
      handleChange();
      if (game.status !== "running") { handleStatus(); break; }
    }
  } else {
    acc = 0;
  }
  draw(now);
  requestFrame();
}

syncMute();
syncHud();
syncOverlays();
syncTip("按“开始游戏”或空格开始");
resizeBoard();
window.addEventListener("resize", resizeBoard);

mountInput(game, {
  target: window,
  root: document.getElementById("board-area") || canvas.parentElement,
  touchRoot: document.getElementById("pad"),
  onChange: handleChange,
  onStatus: handleStatus
});

requestFrame();
