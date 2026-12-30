import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

const $ = (id) => document.getElementById(id);

const canvas = $("board");
const ctx = canvas.getContext("2d");
const boardArea = $("board-area") || canvas.parentElement;
const pad = $("pad");

 const el = {
  score: $("score"),
  best: $("best"),
  len: $("len"),
  speed: $("speed"),
  record: $("record"),
  tip: $("tip"),
  finalScore: $("final-score"),
  finalScoreInline: $("final-score-inline"),
  ovStart: $("ov-start"),
  ovPause: $("ov-pause"),
  ovOver: $("ov-over"),
  btnStart: $("btn-start"),
  btnResume: $("btn-resume"),
  btnRestart: $("btn-restart"),
  btnPause: $("btn-pause"),
  btnNew: $("btn-new"),
  btnMute: $("btn-mute")
};

let game = createGame();
window.__neonSnake = { game };

function safeGet(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (e) {
    return null;
  }
}

function safeSet(key, value) {
  try {
    window.localStorage.setItem(key, String(value));
    return true;
  } catch (e) {
    return false;
  }
}

let best = Math.max(0, parseInt(safeGet(BEST_KEY) || "0", 10) || 0);
let muted = safeGet(MUTE_KEY) === "1";
let flash = 0;
let newRecord = false;
let acc = 0;
let lastTs = 0;

/* ---------------------------- audio (synthesized) ---------------------------- */

let audioCtx = null;

function ensureAudio() {
  if (muted) return null;
  try {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      audioCtx = new AC();
    }
    if (audioCtx.state === "suspended") audioCtx.resume();
    return audioCtx;
  } catch (e) {
    return null;
  }
}

function tone(freq, dur, type, gain, when, drift) {
  const ac = ensureAudio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + (when || 0);
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    if (drift) osc.frequency.exponentialRampToValueAtTime(Math.max(40, freq + drift), t0 + dur);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gain || 0.08, t0 + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g).connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.03);
  } catch (e) {}
}

const sfx = {
  eat() {
    tone(660, 0.09, "square", 0.07, 0, 320);
    tone(990, 0.07, "triangle", 0.05, 0.05, 180);
  },
  pause() {
    tone(320, 0.12, "sine", 0.06, 0, -120);
  },
  over() {
    tone(420, 0.16, "sawtooth", 0.07, 0, -260);
    tone(240, 0.22, "sawtooth", 0.07, 0.14, -140);
    tone(120, 0.34, "square", 0.05, 0.32, -60);
  },
  record() {
    tone(523, 0.1, "triangle", 0.07, 0, 0);
    tone(659, 0.1, "triangle", 0.07, 0.1, 0);
    tone(784, 0.16, "triangle", 0.07, 0.2, 0);
  }
};

/* --------------------------------- state flow -------------------------------- */

function hide(node) {
  if (!node) return;
  node.hidden = true;
  node.classList.add("hidden");
  node.style.display = "none";
}

function show(node) {
  if (!node) return;
  node.hidden = false;
  node.classList.remove("hidden");
  node.style.display = "";
}

function resetCounters() {
  acc = 0;
  lastTs = 0;
}

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    resetCounters();
  } else if (game.status === "paused") {
    togglePause(game);
    resetCounters();
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    resetCounters();
  }
  ensureAudio();
  syncOverlay();
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  resetCounters();
  newRecord = false;
  flash = 0;
  ensureAudio();
  syncOverlay();
}

function pauseRun() {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    sfx.pause();
    resetCounters();
    syncOverlay();
  }
}

function resumeRun() {
  if (game.status === "paused") {
    togglePause(game);
    resetCounters();
    syncOverlay();
  }
}

function commitRecord() {
  if (game.score > best) {
    best = game.score;
    safeSet(BEST_KEY, best);
    return true;
  }
  return false;
}

function syncHud() {
  if (el.score) el.score.textContent = String(game.score);
  if (el.best) el.best.textContent = String(Math.max(best, game.score));
  if (el.len) el.len.textContent = String(game.length);
  if (el.speed) el.speed.textContent = String(game.speedLevel);
}

function syncOverlay() {
  const s = game.status;
  if (s === "ready") {
    show(el.ovStart);
    hide(el.ovPause);
    hide(el.ovOver);
  } else if (s === "running") {
    hide(el.ovStart);
    hide(el.ovPause);
    hide(el.ovOver);
  } else if (s === "paused") {
    hide(el.ovStart);
    show(el.ovPause);
    hide(el.ovOver);
  } else if (s === "over") {
    hide(el.ovStart);
    hide(el.ovPause);
    show(el.ovOver);
  }
  const text = String(game.score);
  if (el.finalScore) el.finalScore.textContent = text;
  if (el.finalScoreInline) el.finalScoreInline.textContent = text;
  if (el.record) {
    if (s === "over" && newRecord) {
      el.record.textContent = "新纪录！";
      el.record.hidden = false;
      el.record.classList.remove("hidden");
      el.record.style.display = "";
      el.record.classList.add("show");
    } else {
      el.record.hidden = true;
      el.record.classList.add("hidden");
      el.record.style.display = "none";
      el.record.classList.remove("show");
      el.record.textContent = "";
    }
  }
  if (el.tip) {
    el.tip.textContent =
      s === "ready"
        ? "按 开始 / 方向键 开始游戏"
        : s === "running"
        ? "空格或 P 暂停 · R 重开"
        : s === "paused"
        ? "已暂停 · 空格或 P 继续"
        : "游戏结束 · 按 R 重新开始";
  }
  syncHud();
  syncMute();
}

function syncMute() {
  if (!el.btnMute) return;
  el.btnMute.textContent = muted ? "🔇 音效关闭" : "🔊 音效开启";
  el.btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
}

function toggleMute() {
  muted = !muted;
  safeSet(MUTE_KEY, muted ? "1" : "0");
  if (!muted) ensureAudio();
  syncMute();
}

function afterChange(info) {
  if (info && info.status === "over") {
    const wasRecord = commitRecord();
    newRecord = wasRecord;
    sfx.over();
    if (wasRecord) sfx.record();
  }
  syncOverlay();
}

/* ---------------------------------- drawing ---------------------------------- */

let scanOffset = 0;
const NEON_HEAD = "#7df9ff";
const NEON_BODY = ["#39d4ff", "#4f7cff", "#a04bff"];
const NEON_FOOD = "#ff4d9d";

function boardSize() {
  return canvas.width;
}

function cellSize() {
  return boardSize() / game.gridSize;
}

function drawBackground(size) {
  ctx.clearRect(0, 0, size, size);
  const g = ctx.createLinearGradient(0, 0, size, size);
  g.addColorStop(0, "#070a18");
  g.addColorStop(0.5, "#0b1026");
  g.addColorStop(1, "#0a0f22");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);

  const cs = cellSize();
  ctx.lineWidth = 1;
  for (let i = 0; i <= game.gridSize; i++) {
    const p = Math.round(i * cs) + 0.5;
    ctx.strokeStyle = i === 0 || i === game.gridSize ? "rgba(125,249,255,0.35)" : "rgba(90,120,255,0.10)";
    ctx.beginPath();
    ctx.moveTo(p, 0);
    ctx.lineTo(p, size);
    ctx.moveTo(0, p);
    ctx.lineTo(size, p);
    ctx.stroke();
  }
}

function roundRect(x, y, w, h, r) {
  if (ctx.roundRect) {
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, r);
    return;
  }
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function drawSnake(size) {
  const cs = cellSize();
  const snake = game.snake;
  ctx.save();
  ctx.shadowColor = "rgba(79,124,255,0.55)";
  ctx.shadowBlur = 14;
  for (let i = snake.length - 1; i >= 1; i--) {
    const seg = snake[i];
    const t = snake.length > 1 ? i / (snake.length - 1) : 0;
    const col = NEON_BODY[Math.min(NEON_BODY.length - 1, Math.floor(t * NEON_BODY.length))];
    const pad = cs * 0.12;
    ctx.fillStyle = col;
    ctx.globalAlpha = i === snake.length - 1 ? 0.72 : 0.95;
    roundRect(seg.x * cs + pad, seg.y * cs + pad, cs - pad * 2, cs - pad * 2, cs * 0.28);
    ctx.fill();
  }
  ctx.restore();

  const head = snake[0];
  if (head) {
    const cs2 = cellSize();
    const pad = cs2 * 0.06;
    ctx.save();
    ctx.shadowColor = NEON_HEAD;
    ctx.shadowBlur = 22;
    ctx.fillStyle = NEON_HEAD;
    roundRect(head.x * cs2 + pad, head.y * cs2 + pad, cs2 - pad * 2, cs2 - pad * 2, cs2 * 0.32);
    ctx.fill();
    ctx.restore();
    ctx.fillStyle = "#04121a";
    ctx.beginPath();
    ctx.arc(head.x * cs2 + cs2 * 0.36, head.y * cs2 + cs2 * 0.38, cs2 * 0.09, 0, Math.PI * 2);
    ctx.arc(head.x * cs2 + cs2 * 0.64, head.y * cs2 + cs2 * 0.38, cs2 * 0.09, 0, Math.PI * 2);
    ctx.fill();
  }
  void size;
}

function drawFood() {
  const f = game.food;
  if (!f) return;
  const cs = cellSize();
  const cx = f.x * cs + cs / 2;
  const cy = f.y * cs + cs / 2;
  const pulse = 1 + 0.16 * Math.sin(performance.now() / 170);
  const r = cs * 0.32 * pulse;
  ctx.save();
  ctx.shadowColor = NEON_FOOD;
  ctx.shadowBlur = 20;
  const g = ctx.createRadialGradient(cx, cy, r * 0.2, cx, cy, r);
  g.addColorStop(0, "#ffe1f0");
  g.addColorStop(0.5, NEON_FOOD);
  g.addColorStop(1, "#7a1046");
  ctx.fillStyle = g;
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function drawScanlines(size) {
  scanOffset = (scanOffset + 0.6) % 4;
  ctx.save();
  ctx.globalAlpha = 0.10;
  ctx.fillStyle = "#7df9ff";
  for (let y = -4 + scanOffset; y < size; y += 4) {
    ctx.fillRect(0, y, size, 1);
  }
  ctx.restore();
}

function drawFlash(size) {
  if (flash <= 0) return;
  ctx.save();
  ctx.globalAlpha = Math.min(0.5, flash * 0.5);
  ctx.fillStyle = "#aefcff";
  ctx.fillRect(0, 0, size, size);
  ctx.restore();
}

function render() {
  const size = boardSize();
  drawBackground(size);
  drawFood();
  drawSnake(size);
  drawFlash(size);
  drawScanlines(size);
}

/* ----------------------------------- loop ----------------------------------- */

function getStep() {
  const iv = Number.isFinite(game.intervalMs) && game.intervalMs > 0 ? game.intervalMs : 160;
  return iv / 1000;
}

function frame(ts) {
  if (!lastTs) lastTs = ts;
  let dt = (ts - lastTs) / 1000;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 0.5) dt = 0.5;

  if (game.status === "running") {
    acc += dt;
    const step = getStep();
    let guard = 0;
    while (acc >= step && game.status === "running" && guard < 8) {
      acc -= step;
      guard++;
      const prevScore = game.score;
      const res = stepGame(game, step);
      if (game.score > prevScore) {
        sfx.eat();
        flash = 1;
      }
      if (res && res.gameOver) {
        afterChange({ status: "over" });
        break;
      }
    }
  }

  if (flash > 0) flash = Math.max(0, flash - dt * 4);
  render();
  window.requestAnimationFrame(frame);
}

/* ---------------------------------- wiring ----------------------------------- */

if (el.btnStart) el.btnStart.addEventListener("click", startRun);
if (el.btnResume) el.btnResume.addEventListener("click", resumeRun);
if (el.btnPause) el.btnPause.addEventListener("click", pauseRun);
if (el.btnRestart) el.btnRestart.addEventListener("click", restartRun);
if (el.btnNew) el.btnNew.addEventListener("click", restartRun);
if (el.btnMute) el.btnMute.addEventListener("click", toggleMute);

if (pad) {
  const btns = pad.querySelectorAll("[data-dir]");
  btns.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (game.status === "ready") startRun();
    });
  });
}

mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: pad,
  onChange: afterChange,
  onStatus: syncOverlay
});

window.addEventListener("pointerdown", ensureAudio, { once: true });
window.addEventListener("keydown", ensureAudio, { once: true });

document.addEventListener("visibilitychange", () => {
  lastTs = 0;
});

window.addEventListener("resize", () => {
  const size = Math.max(240, Math.min(640, Math.round(boardArea ? boardArea.clientWidth : 640)));
  if (size && canvas.clientWidth === 0) {
    canvas.width = 640;
    canvas.height = 640;
  }
});

syncOverlay();
window.requestAnimationFrame(frame);
