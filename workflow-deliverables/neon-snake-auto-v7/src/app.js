import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const KEY_BEST = "neon-snake-best";
const KEY_MUTE = "neon-snake-mute";
const DIRS = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };
const FLASH_MS = 140;
const HINT_READY = "按「开始游戏」或方向键出发";
const HINT_RUN = "吃食物加分 · 速度逐级提升 · 最低 70ms/步";
const HINT_PAUSE = "已暂停 · 空格或 P 继续";
const HINT_OVER = "游戏结束 · 按 R 重开";

function storeGet(key, fallback) {
  try {
    const raw = window.localStorage.getItem(key);
    return raw === null ? fallback : raw;
  } catch (err) {
    return fallback;
  }
}

function storeSet(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch (err) {
    /* storage unavailable: degrade silently */
  }
}

function readBest() {
  const raw = parseInt(storeGet(KEY_BEST, "0"), 10);
  return Number.isFinite(raw) && raw > 0 ? raw : 0;
}

const canvas = document.getElementById("board");
const ctx = canvas.getContext("2d");
const boardArea = document.getElementById("board-area") || canvas.parentElement;
const el = function (id) { return document.getElementById(id); };
const hud = {
  score: el("score"),
  best: el("best"),
  len: el("len"),
  speed: el("speed"),
  record: el("record"),
  tip: el("tip"),
  final: el("final-score"),
  echo: el("final-score-echo")
};
const ov = { start: el("ov-start"), pause: el("ov-pause"), over: el("ov-over") };
const btns = {
  start: el("btn-start"),
  resume: el("btn-resume"),
  pause: el("btn-pause"),
  restart: el("btn-restart"),
  fresh: el("btn-new"),
  mute: el("btn-mute")
};
const pad = el("pad");

let best = readBest();
let muted = storeGet(KEY_MUTE, "0") === "1";
let recordFlag = false;
let activeRecord = false;
const game = createGame();
let acc = 0;
let lastTs = 0;
let eatFlashAt = -1;
let audioCtx = null;

function ensureAudio() {
  if (muted) return null;
  if (!audioCtx) {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    try {
      audioCtx = new Ctor();
    } catch (err) {
      return null;
    }
  }
  if (audioCtx.state === "suspended") {
    try { audioCtx.resume(); } catch (err) { /* ignore */ }
  }
  return audioCtx;
}

function tone(freq, dur, type, gain, delay) {
  const ac = ensureAudio();
  if (!ac) return;
  const t0 = ac.currentTime + (delay || 0);
  const osc = ac.createOscillator();
  const amp = ac.createGain();
  osc.type = type || "square";
  osc.frequency.setValueAtTime(freq, t0);
  amp.gain.setValueAtTime(0.0001, t0);
  amp.gain.linearRampToValueAtTime(gain || 0.08, t0 + 0.01);
  amp.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  osc.connect(amp);
  amp.connect(ac.destination);
  osc.start(t0);
  osc.stop(t0 + dur + 0.03);
}

function sfxEat() {
  tone(880, 0.11, "square", 0.07, 0);
  tone(1320, 0.09, "square", 0.05, 0.06);
}
function sfxRecord() {
  tone(660, 0.12, "triangle", 0.08, 0);
  tone(990, 0.12, "triangle", 0.08, 0.1);
  tone(1480, 0.16, "triangle", 0.07, 0.2);
}
function sfxPause() { tone(440, 0.1, "sine", 0.07, 0); }
function sfxOver() {
  tone(320, 0.16, "sawtooth", 0.08, 0);
  tone(160, 0.3, "sawtooth", 0.07, 0.14);
}

function syncHud() {
  hud.score.textContent = String(game.score);
  hud.best.textContent = String(Math.max(best, game.score));
  hud.len.textContent = String(game.length);
  hud.speed.textContent = String(game.speedLevel);
  hud.record.textContent = activeRecord ? "NEW!" : "—";
  hud.final.textContent = recordFlag
    ? "新纪录！最高分 " + game.score
    : "本局得分：" + game.score;
  hud.final.classList.toggle("is-record", !!recordFlag);
  if (hud.echo) hud.echo.textContent = String(game.score);
  btns.pause.textContent = game.status === "paused" ? "继续" : "暂停";
  btns.pause.disabled = game.status === "ready" || game.status === "over";
  btns.mute.textContent = muted ? "音效：关" : "音效：开";
  btns.mute.setAttribute("aria-pressed", muted ? "true" : "false");
}

function syncOverlays() {
  ov.start.classList.toggle("is-visible", game.status === "ready");
  ov.pause.classList.toggle("is-visible", game.status === "paused");
  ov.over.classList.toggle("is-visible", game.status === "over");
}

function syncAll() {
  syncHud();
  syncOverlays();
}

function syncStatus(status) {
  acc = 0;
  if (status === "ready") {
    recordFlag = false;
    activeRecord = false;
    hud.tip.textContent = HINT_READY;
  } else if (status === "running") {
    hud.tip.textContent = HINT_RUN;
  } else if (status === "paused") {
    hud.tip.textContent = HINT_PAUSE;
  } else if (status === "over") {
    if (!recordFlag) sfxOver();
    hud.tip.textContent = HINT_OVER;
  }
  syncAll();
}

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    recordFlag = false;
    activeRecord = false;
    syncStatus("running");
  } else if (game.status === "paused") {
    togglePause(game);
    syncStatus("running");
  } else if (game.status === "over") {
    restartRun();
  }
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  recordFlag = false;
  activeRecord = false;
  eatFlashAt = -1;
  syncStatus("running");
}

function doPause() {
  if (game.status !== "running" && game.status !== "paused") return;
  togglePause(game);
  sfxPause();
  syncStatus(game.status);
}

/* Direction keys, WASD, space/P, R and pointer swipes are all owned by input.js.
   Only an explicit tap on a touch direction button in ready state boots the run:
   this listener never queues a turn, so one tap enqueues at most one direction. */
function bootFromPad(ev) {
  const el2 = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
  if (!el2) return;
  if (game.status === "ready") startRun();
}

mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: pad,
  onChange: function () { syncAll(); },
  onStatus: syncStatus
});

if (pad) pad.addEventListener("click", bootFromPad);
btns.start.addEventListener("click", startRun);
btns.resume.addEventListener("click", startRun);
btns.pause.addEventListener("click", doPause);
btns.restart.addEventListener("click", restartRun);
btns.fresh.addEventListener("click", restartRun);
btns.mute.addEventListener("click", function () {
  muted = !muted;
  storeSet(KEY_MUTE, muted ? "1" : "0");
  if (!muted) ensureAudio();
  syncHud();
});
window.addEventListener("pointerdown", ensureAudio, { passive: true });
window.addEventListener("keydown", function (ev) {
  const k = ev.key || "";
  if (k === " " || k === "Spacebar" || k === "p" || k === "P" || k === "r" || k === "R") ensureAudio();
}, { passive: true });

function advance(dt) {
  if (game.status !== "running") return;
  acc += dt;
  let guard = 0;
  while (acc >= game.intervalMs && game.status === "running" && guard < 8) {
    acc -= game.intervalMs;
    guard += 1;
    const beforeScore = game.score;
    const beforeLength = game.length;
    const res = stepGame(game);
    if (game.score > beforeScore && game.length > beforeLength) {
      eatFlashAt = performance.now();
      if (!muted) sfxEat();
    }
    if (game.score > best) {
      best = game.score;
      storeSet(KEY_BEST, String(best));
      recordFlag = true;
      activeRecord = true;
      if (!muted) sfxRecord();
    }
    if (res && res.gameOver) {
      syncStatus("over");
      break;
    }
  }
  if (acc > game.intervalMs * 4) acc = 0;
}

function drawBoard() {
  const w = canvas.width;
  const h = canvas.height;
  const cell = w / GRID_SIZE;

  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createLinearGradient(0, 0, w, h);
  bg.addColorStop(0, "#04080f");
  bg.addColorStop(1, "#0a1124");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);

  ctx.strokeStyle = "rgba(51,241,255,0.10)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i += 1) {
    const p = Math.round(i * cell) + 0.5;
    ctx.beginPath();
    ctx.moveTo(p, 0);
    ctx.lineTo(p, h);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0, p);
    ctx.lineTo(w, p);
    ctx.stroke();
  }

  const f = game.food;
  if (f) {
    const pulse = 0.62 + 0.38 * Math.abs(Math.sin(performance.now() / 320));
    const fx = (f.x + 0.5) * cell;
    const fy = (f.y + 0.5) * cell;
    ctx.save();
    ctx.shadowColor = "rgba(255,47,208,0.95)";
    ctx.shadowBlur = 18 * pulse;
    ctx.fillStyle = "rgba(255,47,208," + (0.55 + 0.4 * pulse).toFixed(3) + ")";
    ctx.beginPath();
    ctx.arc(fx, fy, cell * (0.28 + 0.06 * pulse), 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  const body = game.snake || [];
  for (let i = body.length - 1; i >= 0; i -= 1) {
    const seg = body[i];
    const ratio = body.length > 1 ? i / (body.length - 1) : 0;
    const sx = seg.x * cell + 2;
    const sy = seg.y * cell + 2;
    const size = cell - 4;
    ctx.save();
    if (i === 0) {
      ctx.shadowColor = "rgba(51,241,255,0.95)";
      ctx.shadowBlur = 20;
      ctx.fillStyle = "#7dfcff";
    } else {
      const grad = ctx.createLinearGradient(sx, sy, sx + size, sy + size);
      grad.addColorStop(0, "rgba(51,241,255," + (0.85 - ratio * 0.45).toFixed(3) + ")");
      grad.addColorStop(1, "rgba(255,47,208," + (0.55 - ratio * 0.28).toFixed(3) + ")");
      ctx.fillStyle = grad;
      ctx.shadowColor = "rgba(255,47,208,0.55)";
      ctx.shadowBlur = 10;
    }
    ctx.beginPath();
    if (typeof ctx.roundRect === "function") ctx.roundRect(sx, sy, size, size, i === 0 ? 7 : 5);
    else ctx.rect(sx, sy, size, size);
    ctx.fill();
    ctx.restore();
  }

  if (body.length) {
    const head = body[0];
    const d = DIRS[game.direction] || DIRS.right;
    const hx = (head.x + 0.5) * cell + d[0] * cell * 0.18;
    const hy = (head.y + 0.5) * cell + d[1] * cell * 0.18;
    ctx.fillStyle = "#04121b";
    ctx.beginPath();
    ctx.arc(hx + d[1] * cell * 0.2, hy - d[0] * cell * 0.2, cell * 0.09, 0, Math.PI * 2);
    ctx.fill();
    ctx.beginPath();
    ctx.arc(hx - d[1] * cell * 0.2, hy + d[0] * cell * 0.2, cell * 0.09, 0, Math.PI * 2);
    ctx.fill();
  }

  if (eatFlashAt > 0) {
    const age = performance.now() - eatFlashAt;
    if (age > FLASH_MS) {
      eatFlashAt = -1;
    } else {
      ctx.save();
      ctx.globalAlpha = 0.35 * (1 - age / FLASH_MS);
      ctx.fillStyle = "#33f1ff";
      ctx.fillRect(0, 0, w, h);
      ctx.restore();
    }
  }

  ctx.strokeStyle = "rgba(51,241,255,0.5)";
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, w - 2, h - 2);
}

function frame(ts) {
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 250) dt = 250;
  if (game.status === "running") advance(dt);
  drawBoard();
  window.requestAnimationFrame(frame);
}

hud.tip.textContent = HINT_READY;
syncAll();
window.requestAnimationFrame(frame);
