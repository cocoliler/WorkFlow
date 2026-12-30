import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const $ = (id) => document.getElementById(id);
const canvas = $("board");
const ctx = canvas.getContext("2d");
const SIZE = canvas.width;
const CELL = SIZE / GRID_SIZE;
const $score = $("score"), $best = $("best"), $len = $("len"), $speed = $("speed");
const $record = $("record"), $tip = $("tip"), $final = $("final-score");
const $ovStart = $("ov-start"), $ovPause = $("ov-pause"), $ovOver = $("ov-over");
const $btnStart = $("btn-start"), $btnResume = $("btn-resume"), $btnRestart = $("btn-restart");
const $btnPause = $("btn-pause"), $btnNew = $("btn-new"), $btnMute = $("btn-mute");
const $pad = $("pad");
const boardArea = $("board-area") || canvas.parentElement;

const K_BEST = "neon-snake-best";
const K_MUTE = "neon-snake-mute";

function readStore(key, fallback) {
  try {
    const v = window.localStorage.getItem(key);
    return v === null || v === undefined ? fallback : v;
  } catch (err) {
    return fallback;
  }
}
function writeStore(key, value) {
  try {
    window.localStorage.setItem(key, String(value));
    return true;
  } catch (err) {
    return false;
  }
}

let best = Number.parseInt(readStore(K_BEST, "0"), 10) || 0;
let muted = readStore(K_MUTE, "0") === "1";
let record = false;
let flash = 0;
let audioCtx = null;
let prevScore = 0;

const game = createGame();
game.best = best;

function audio() {
  if (muted) return null;
  try {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    if (!audioCtx) audioCtx = new Ctor();
    if (audioCtx.state === "suspended") {
      const p = audioCtx.resume();
      if (p && typeof p.catch === "function") p.catch(() => {});
    }
    return audioCtx;
  } catch (err) {
    return null;
  }
}

function beep(freq, dur, type, gainValue, slideTo) {
  const ac = audio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime;
    const osc = ac.createOscillator();
    const gain = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    if (slideTo) osc.frequency.linearRampToValueAtTime(slideTo, t0 + dur);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.linearRampToValueAtTime(gainValue, t0 + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(gain);
    gain.connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  } catch (err) {}
}

const sfx = {
  food: () => beep(660, 0.11, "square", 0.06, 1180),
  pause: () => beep(320, 0.13, "sine", 0.06, 220),
  over: () => beep(300, 0.42, "sawtooth", 0.05, 70),
  record: () => {
    beep(880, 0.14, "triangle", 0.07, 1320);
    beep(1320, 0.18, "triangle", 0.06, 1760);
  }
};

function setOverlay(status) {
  [$ovStart, $ovPause, $ovOver].forEach((el) => el && el.classList.remove("is-on"));
  if (status === "ready") $ovStart && $ovStart.classList.add("is-on");
  else if (status === "paused") $ovPause && $ovPause.classList.add("is-on");
  else if (status === "over") $ovOver && $ovOver.classList.add("is-on");
}

function updateHud() {
  if ($score) $score.textContent = String(game.score);
  if ($best) $best.textContent = String(Math.max(best, game.score));
  if ($len) $len.textContent = String(game.length);
  if ($speed) $speed.textContent = "Lv " + (game.speedLevel + 1);
  if ($final && game.status === "over") $final.textContent = String(game.score);
  if ($record) {
    $record.textContent = record ? "新纪录" : String(best);
    $record.style.color = record ? "#ffe66d" : "";
  }
  if ($tip) $tip.textContent = record ? "新纪录！按 R 或重新开始再来一局" : "提示：禁止直接反向，转向最多缓存 2 条";
}

function updateMuteButton() {
  if (!$btnMute) return;
  $btnMute.textContent = muted ? "音效：关" : "音效：开";
  $btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
}

function sync(status) {
  setOverlay(status);
  updateHud();
}

function resetClock() {
  acc = 0;
  last = 0;
}

function startRun() {
  resetGame(game);
  record = false;
  prevScore = 0;
  flash = 0;
  game.status = "running";
  resetClock();
  sync("running");
}

function onStatus(status) {
  if (status === "paused") sfx.pause();
  else if (status === "running") sfx.pause();
  sync(status);
}

function onEat() {
  flash = 1;
  const before = best;
  if (game.score > best) {
    best = game.score;
    writeStore(K_BEST, best);
  }
  game.best = best;
  if (best > before) {
    record = true;
    sfx.record();
  } else {
    sfx.food();
  }
  sync(game.status);
}

function afterStep() {
  if (game.status === "over") {
    const before = best;
    if (game.score > best) {
      best = game.score;
      writeStore(K_BEST, best);
    }
    game.best = best;
    record = best > before;
    if ($final) $final.textContent = String(game.score);
    sfx.over();
    if (record) sfx.record();
    sync("over");
    return;
  }
  if (game.score !== prevScore) {
    prevScore = game.score;
    onEat();
  } else {
    sync(game.status);
  }
}

mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: $pad,
  onChange: () => sync(game.status),
  onStatus: onStatus
});

if ($btnStart) $btnStart.addEventListener("click", startRun);
if ($btnResume) $btnResume.addEventListener("click", () => {
  if (game.status === "paused") { togglePause(game); onStatus(game.status); }
});
if ($btnPause) $btnPause.addEventListener("click", () => {
  if (game.status === "ready") { startRun(); return; }
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    onStatus(game.status);
  }
});
if ($btnRestart) $btnRestart.addEventListener("click", startRun);
if ($btnNew) $btnNew.addEventListener("click", () => {
  resetGame(game);
  record = false;
  prevScore = 0;
  flash = 0;
  resetClock();
  sync(game.status);
});
if ($btnMute) $btnMute.addEventListener("click", () => {
  muted = !muted;
  writeStore(K_MUTE, muted ? "1" : "0");
  updateMuteButton();
});

if ($pad) {
  $pad.addEventListener("click", (ev) => {
    const t = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
    if (t && game.status === "ready") startRun();
  });
}

window.addEventListener("keydown", (ev) => {
  if (game.status === "ready" && (ev.key === " " || ev.key === "Enter")) startRun();
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden && game.status === "running") {
    togglePause(game);
    onStatus(game.status);
  }
});

function resizeCanvas() {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const css = canvas.getBoundingClientRect().width || SIZE;
  const px = Math.max(1, Math.round(css * dpr));
  if (canvas.width !== px) {
    canvas.width = px;
    canvas.height = px;
  }
}

function rr(x, y, w, h, r) {
  const k = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + k, y);
  ctx.arcTo(x + w, y, x + w, y + h, k);
  ctx.arcTo(x + w, y + h, x, y + h, k);
  ctx.arcTo(x, y + h, x, y, k);
  ctx.arcTo(x, y, x + w, y, k);
  ctx.closePath();
}

function drawBoard(now) {
  const scale = canvas.width / SIZE;
  const cell = (SIZE / GRID_SIZE) * scale;
  ctx.save();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = "#04070f";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  ctx.strokeStyle = "rgba(0,240,255,0.10)";
  ctx.lineWidth = Math.max(1, scale);
  ctx.beginPath();
  for (let i = 1; i < GRID_SIZE; i++) {
    const p = i * cell;
    ctx.moveTo(p, 0);
    ctx.lineTo(p, canvas.height);
    ctx.moveTo(0, p);
    ctx.lineTo(canvas.width, p);
  }
  ctx.stroke();

  const pulse = 0.72 + 0.28 * Math.sin(now / 220);
  if (game.food) {
    const fx = game.food.x * cell + cell / 2;
    const fy = game.food.y * cell + cell / 2;
    const fr = cell * (0.26 + 0.08 * pulse);
    ctx.save();
    ctx.shadowColor = "#ff2fd0";
    ctx.shadowBlur = cell * 0.9;
    ctx.fillStyle = "#ff2fd0";
    ctx.beginPath();
    ctx.arc(fx, fy, fr * pulse, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 0.85;
    ctx.fillStyle = "#ffe66d";
    ctx.beginPath();
    ctx.arc(fx, fy, fr * 0.45 * pulse, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  const total = Math.max(1, game.snake.length);
  for (let i = total - 1; i >= 0; i--) {
    const seg = game.snake[i];
    const t = i / total;
    const x = seg.x * cell + cell * 0.08;
    const y = seg.y * cell + cell * 0.08;
    const w = cell * 0.84;
    ctx.save();
    const light = Math.round(58 + t * 30);
    const sat = Math.round(100 - t * 10);
    ctx.fillStyle = i === 0 ? "#7dfcff" : "hsl(" + (i === 0 ? 186 : 180 - t * 40) + " " + sat + "% " + light + "%)";
    ctx.shadowColor = i === 0 ? "#00f0ff" : "#2f7bff";
    ctx.shadowBlur = i === 0 ? cell * 1.1 : cell * 0.45;
    rr(x, y, w, w, i === 0 ? cell * 0.4 : cell * 0.28);
    ctx.fill();
    if (i === 0) {
      const d = game.direction || "right";
      const ex = d === "left" ? -0.16 : d === "right" ? 0.16 : 0;
      const ey = d === "up" ? -0.16 : d === "down" ? 0.16 : 0;
      ctx.shadowBlur = 0;
      ctx.fillStyle = "#04070f";
      const cx = x + w / 2, cy = y + w / 2;
      const ox = ey === 0 ? 0 : w * 0.22;
      const oy = ex === 0 ? 0 : w * 0.22;
      ctx.beginPath();
      ctx.arc(cx + ex * w + ox, cy + ey * w + oy, w * 0.11, 0, Math.PI * 2);
      ctx.arc(cx + ex * w - ox, cy + ey * w - oy, w * 0.11, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  if (flash > 0) {
    ctx.save();
    ctx.globalAlpha = Math.min(0.5, flash * 0.5);
    ctx.fillStyle = "#00f0ff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.restore();
    flash = Math.max(0, flash - 0.06);
  }

  ctx.restore();
}

let acc = 0;
let last = 0;
const reduce = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function frame(now) {
  if (!last) last = now;
  const dt = Math.min(240, Math.max(0, now - last));
  last = now;
  if (game.status === "running") {
    acc += dt;
    let steps = 0;
    while (acc >= game.intervalMs && game.status === "running" && steps < 8) {
      acc -= game.intervalMs;
      stepGame(game);
      afterStep();
      steps++;
    }
    if (game.status !== "running") acc = 0;
  } else if (game.status === "ready" || game.status === "paused" || game.status === "over") {
    acc = 0;
  }
  if (!reduce) drawBoard(now);
  else drawBoard(0);
  requestAnimationFrame(frame);
}

function boot() {
  resizeCanvas();
  window.addEventListener("resize", resizeCanvas);
  readContent();
  updateMuteButton();
  sync(game.status);
  requestAnimationFrame(frame);
}

function readContent() {
  if ($score) $score.textContent = String(game.score);
  if ($best) $best.textContent = String(best);
  if ($len) $len.textContent = String(game.length);
  if ($speed) $speed.textContent = "Lv " + (game.speedLevel + 1);
}

boot();
