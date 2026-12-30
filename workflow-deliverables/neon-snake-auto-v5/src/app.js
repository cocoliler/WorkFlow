import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

/* 霓虹贪吃蛇 · NEON SNAKE —— 控制器 / 渲染 / HUD / 音效 / 持久化
 * 规则推进只由 stepGame 完成；渲染层不修改 snake、direction 或 queue。 */

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

const $ = (id) => document.getElementById(id);

/* ---------- 本地存储（try/catch 降级） ---------- */
function readStore(key) {
  try { return window.localStorage.getItem(key); } catch (err) { return null; }
}
function writeStore(key, value) {
  try { window.localStorage.setItem(key, value); return true; } catch (err) { return false; }
}
function loadBest() {
  const raw = readStore(BEST_KEY);
  const n = Number.parseInt(raw == null ? "0" : raw, 10);
  return Number.isFinite(n) && n > 0 ? n : 0;
}
function loadMuted() { return readStore(MUTE_KEY) === "1"; }

/* ---------- DOM ---------- */
const canvas = $("board");
const ctx = canvas && canvas.getContext ? canvas.getContext("2d") : null;
const boardArea = $("board-area") || (canvas ? canvas.parentElement : null);
const pad = $("pad");
const elScore = $("score");
const elBest = $("best");
const elLen = $("len");
const elSpeed = $("speed");
const elFinal = $("final-score");
const elRecord = $("record");
const elTip = $("tip");
const ovStart = $("ov-start");
const ovPause = $("ov-pause");
const ovOver = $("ov-over");
const btnStart = $("btn-start");
const btnResume = $("btn-resume");
const btnPause = $("btn-pause");
const btnRestart = $("btn-restart");
const btnNew = $("btn-new");
const btnMute = $("btn-mute");

/* ---------- 运行时状态 ---------- */
let best = loadBest();
let muted = loadMuted();
let recordBroken = false;
let eatenPulse = 0;
let deathFlash = 0;
let lastLength = 3;
let lastSpeedLevel = 1;
let lastStatus = "ready";
let accumulator = 0;
let lastFrame = 0;

const game = createGame();

/* ---------- Web Audio 合成音效 ---------- */
let audioCtx = null;

function getAudio() {
  if (muted) return null;
  try {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    if (!audioCtx) audioCtx = new Ctor();
    if (audioCtx.state === "suspended" && audioCtx.resume) audioCtx.resume();
    return audioCtx;
  } catch (err) { return null; }
}

function blip(freq, start, duration, type, gainPeak) {
  const ac = getAudio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + start;
    const osc = ac.createOscillator();
    const gain = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(gainPeak || 0.06, t0 + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + duration);
    osc.connect(gain);
    gain.connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + duration + 0.02);
  } catch (err) { /* 音频不可用时静默降级 */ }
}

const sfxEat = () => { blip(660, 0, 0.1, "square", 0.055); blip(990, 0.07, 0.12, "square", 0.045); };
const sfxPause = () => { blip(440, 0, 0.1, "triangle", 0.05); blip(300, 0.08, 0.14, "triangle", 0.04); };
const sfxOver = () => { blip(380, 0, 0.16, "sawtooth", 0.055); blip(260, 0.14, 0.2, "sawtooth", 0.05); blip(150, 0.3, 0.3, "sawtooth", 0.045); };
const sfxRecord = () => { blip(784, 0, 0.1, "triangle", 0.05); blip(988, 0.09, 0.1, "triangle", 0.05); blip(1318, 0.18, 0.18, "triangle", 0.045); };

/* ---------- 静音按钮 / HUD 反馈 ---------- */
function syncMuteButton() {
  if (!btnMute) return;
  btnMute.textContent = muted ? "音效：关" : "音效：开";
  btnMute.setAttribute("aria-pressed", muted ? "false" : "true");
  btnMute.title = muted ? "点击开启音效" : "点击静音";
}

function bump(el) {
  if (!el) return;
  el.classList.remove("pop");
  void el.offsetWidth;
  el.classList.add("pop");
}

function updateHud() {
  if (elScore) elScore.textContent = String(game.score);
  if (elBest) elBest.textContent = String(Math.max(best, game.score));
  if (elLen) elLen.textContent = String(game.length);
  if (elSpeed) elSpeed.textContent = String(game.speedLevel);
}

/* ---------- Overlay 切换 ---------- */
function showOverlay(which) {
  const list = [[ovStart, which === "start"], [ovPause, which === "pause"], [ovOver, which === "over"]];
  for (const [node, on] of list) {
    if (!node) continue;
    node.classList.toggle("hidden", !on);
    if (on) node.removeAttribute("hidden"); else node.setAttribute("hidden", "");
    node.setAttribute("aria-hidden", on ? "false" : "true");
  }
}

function updateStatusUi(prevStatus) {
  const status = game.status;
  if (status === "ready") {
    showOverlay("start");
    if (elTip) elTip.textContent = "点击开始游戏或按方向键出发。";
  } else if (status === "running") {
    showOverlay("none");
  } else if (status === "paused") {
    showOverlay("pause");
  } else if (status === "over") {
    showOverlay("over");
    if (elFinal) elFinal.textContent = String(game.score);
    if (elRecord) {
      elRecord.textContent = recordBroken
        ? "新纪录！最高分 " + best + " —— 继续挑战吧"
        : "本局未破纪录，最高分仍为 " + best;
    }
  }
  if (prevStatus !== status) {
    if (status === "over") { deathFlash = 0.5; sfxOver(); if (recordBroken) sfxRecord(); }
    else if (status === "paused") { sfxPause(); }
  }
}

function detectStepChanges() {
  if (game.score > best) {
    best = game.score;
    writeStore(BEST_KEY, String(best));
    recordBroken = true;
  }
  if (game.length > lastLength) {
    eatenPulse = 0.42;
    bump(elScore);
    bump(elLen);
    sfxEat();
  }
  if (game.speedLevel !== lastSpeedLevel) bump(elSpeed);
  lastLength = game.length;
  lastSpeedLevel = game.speedLevel;
}

function refresh(prevStatus) {
  updateHud();
  updateStatusUi(prevStatus);
  lastStatus = game.status;
}

/* ---------- 操作 ---------- */
function audioUnlock() { getAudio(); }

function startRun() {
  audioUnlock();
  if (game.status === "ready") {
    game.status = "running";
    accumulator = 0;
    refresh("ready");
  }
}

function doPause() {
  if (game.status === "running" || game.status === "paused") {
    const before = game.status;
    togglePause(game);
    accumulator = 0;
    refresh(before);
  }
}

function restartRun() {
  audioUnlock();
  const before = game.status;
  resetGame(game);
  accumulator = 0;
  recordBroken = false;
  eatenPulse = 0;
  deathFlash = 0;
  lastLength = game.length;
  lastSpeedLevel = game.speedLevel;
  refresh(before);
}

function toggleMute() {
  muted = !muted;
  writeStore(MUTE_KEY, muted ? "1" : "0");
  syncMuteButton();
  if (!muted) blip(880, 0, 0.09, "triangle", 0.045);
}

/* ---------- 按钮绑定 ---------- */
if (btnStart) btnStart.addEventListener("click", startRun);
if (btnResume) btnResume.addEventListener("click", doPause);
if (btnPause) btnPause.addEventListener("click", doPause);
if (btnRestart) btnRestart.addEventListener("click", restartRun);
if (btnNew) btnNew.addEventListener("click", restartRun);
if (btnMute) btnMute.addEventListener("click", toggleMute);

/* ---------- 输入接线：方向/暂停/重开全部交给 input.js ---------- */
function onChange(reason) {
  if (reason === "ready" && game.status === "ready") { startRun(); return; }
  refresh(lastStatus);
}

function onStatus(status) {
  if (status === "unlock") { audioUnlock(); return; }
  accumulator = 0;
  refresh(lastStatus);
}

const input = mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: pad,
  onChange,
  onStatus
});

// 仅负责“ready 时自动开局”的触摸键点击；转向队列由 input.js 自己绑定，
// 此处不重复绑定任何转向逻辑，避免一次点击双重入队。
if (pad && pad.addEventListener) {
  pad.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
    if (!btn) return;
    audioUnlock();
    startRun();
  });
}

/* ---------- 主循环：单一 requestAnimationFrame ---------- */
function stepAndRefresh() {
  const before = game.status;
  stepGame(game);
  detectStepChanges();
  refresh(before);
}

function frame(now) {
  if (!lastFrame) lastFrame = now;
  let dt = now - lastFrame;
  lastFrame = now;
  if (!Number.isFinite(dt) || dt < 0) dt = 0;
  if (dt > 250) dt = 250;

  if (game.status === "running") {
    accumulator += dt;
    let guard = 0;
    while (game.status === "running" && accumulator >= game.intervalMs && guard < 8) {
      accumulator -= game.intervalMs;
      stepAndRefresh();
      guard += 1;
    }
    if (game.status !== "running") accumulator = 0;
  } else {
    accumulator = 0;
  }

  if (eatenPulse > 0) eatenPulse = Math.max(0, eatenPulse - dt / 1000);
  if (deathFlash > 0) deathFlash = Math.max(0, deathFlash - dt / 1000);

  render(now);
  requestAnimationFrame(frame);
}

/* ---------- 渲染（只读 game 状态） ---------- */
function roundRect(c, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  c.beginPath();
  c.moveTo(x + rr, y);
  c.lineTo(x + w - rr, y);
  c.quadraticCurveTo(x + w, y, x + w, y + rr);
  c.lineTo(x + w, y + h - rr);
  c.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
  c.lineTo(x + rr, y + h);
  c.quadraticCurveTo(x, y + h, x, y + h - rr);
  c.lineTo(x, y + rr);
  c.quadraticCurveTo(x, y, x + rr, y);
  c.closePath();
}

function render(now) {
  if (!ctx) return;
  const w = canvas.width;
  const h = canvas.height;
  const cell = w / GRID_SIZE;

  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createLinearGradient(0, 0, w, h);
  bg.addColorStop(0, "#060b18");
  bg.addColorStop(1, "#0b0a20");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);

  for (let y = 0; y < GRID_SIZE; y += 1) {
    for (let x = 0; x < GRID_SIZE; x += 1) {
      ctx.fillStyle = (x + y) % 2 === 0 ? "rgba(0,229,255,0.045)" : "rgba(255,45,149,0.035)";
      ctx.fillRect(x * cell, y * cell, cell, cell);
    }
  }

  ctx.strokeStyle = "rgba(0,229,255,0.10)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let i = 0; i <= GRID_SIZE; i += 1) {
    const p = Math.round(i * cell) + 0.5;
    ctx.moveTo(p, 0);
    ctx.lineTo(p, h);
    ctx.moveTo(0, p);
    ctx.lineTo(w, p);
  }
  ctx.stroke();

  ctx.strokeStyle = "rgba(0,229,255,0.55)";
  ctx.lineWidth = 3;
  ctx.shadowColor = "rgba(0,229,255,0.8)";
  ctx.shadowBlur = 16;
  ctx.strokeRect(1.5, 1.5, w - 3, h - 3);
  ctx.shadowBlur = 0;

  if (game.food) {
    const pulse = 0.5 + 0.5 * Math.sin((now / 1000) * 5.4);
    const r = cell * (0.28 + 0.09 * pulse);
    const cx = game.food.x * cell + cell / 2;
    const cy = game.food.y * cell + cell / 2;
    const glow = ctx.createRadialGradient(cx, cy, r * 0.2, cx, cy, r * 2.4);
    glow.addColorStop(0, "rgba(255,120,190,0.95)");
    glow.addColorStop(0.45, "rgba(255,45,149,0.55)");
    glow.addColorStop(1, "rgba(255,45,149,0)");
    ctx.fillStyle = glow;
    ctx.beginPath();
    ctx.arc(cx, cy, r * 2.4, 0, Math.PI * 2);
    ctx.fill();
    ctx.save();
    ctx.shadowColor = "#ff2d95";
    ctx.shadowBlur = 14 + pulse * 10;
    ctx.fillStyle = "#ffd9ef";
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  const snake = game.snake || [];
  const total = snake.length;
  for (let i = total - 1; i >= 1; i -= 1) {
    const seg = snake[i];
    const k = total > 1 ? i / (total - 1) : 0;
    const p = cell * 0.12;
    ctx.fillStyle = "rgb(" + Math.round(60 + 20 * k) + "," + Math.round(255 - 120 * k) + "," + Math.round(200 - 40 * k) + ")";
    ctx.shadowColor = "rgba(0,229,255,0.75)";
    ctx.shadowBlur = 10;
    roundRect(ctx, seg.x * cell + p, seg.y * cell + p, cell - p * 2, cell - p * 2, cell * 0.26);
    ctx.fill();
  }
  ctx.shadowBlur = 0;

  if (total > 0) {
    const head = snake[0];
    const p = cell * 0.07;
    ctx.save();
    ctx.shadowColor = "#00e5ff";
    ctx.shadowBlur = 22 + (eatenPulse > 0 ? 14 : 0) + (deathFlash > 0 ? 16 : 0);
    const hg = ctx.createLinearGradient(head.x * cell, head.y * cell, (head.x + 1) * cell, (head.y + 1) * cell);
    hg.addColorStop(0, "#eaffff");
    hg.addColorStop(0.5, "#7cf6ff");
    hg.addColorStop(1, "#00b8d4");
    ctx.fillStyle = hg;
    roundRect(ctx, head.x * cell + p, head.y * cell + p, cell - p * 2, cell - p * 2, cell * 0.3);
    ctx.fill();
    ctx.restore();

    const dir = game.direction || { x: 1, y: 0 };
    const ex = head.x * cell + cell / 2 + dir.x * cell * 0.16;
    const ey = head.y * cell + cell / 2 + dir.y * cell * 0.16;
    const off = cell * 0.2;
    const sx = dir.y !== 0 ? off : 0;
    const sy = dir.x !== 0 ? off : 0;
    ctx.fillStyle = "#04121c";
    for (const s of [-1, 1]) {
      ctx.beginPath();
      ctx.arc(ex + sx * s, ey + sy * s, cell * 0.1, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // 画布内轻量扫描线
  ctx.save();
  ctx.globalAlpha = 0.06;
  ctx.fillStyle = "#a6dcff";
  const offY = game.status === "running" ? Math.floor((now / 60) % 4) : 0;
  for (let y = offY; y < h; y += 4) ctx.fillRect(0, y, w, 1);
  ctx.restore();

  if (eatenPulse > 0) {
    ctx.save();
    ctx.globalAlpha = eatenPulse * 0.5;
    ctx.fillStyle = "rgba(124,255,107,0.25)";
    ctx.fillRect(0, 0, w, h);
    ctx.restore();
  }
}

/* ---------- 启动 ---------- */
lastLength = game.length;
lastSpeedLevel = game.speedLevel;
syncMuteButton();
updateHud();
updateStatusUi("boot");
lastStatus = game.status;

if (typeof requestAnimationFrame === "function") requestAnimationFrame(frame);
