import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const SIZE = 640;
const CELL = SIZE / GRID_SIZE;
const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

function $(id) { return document.getElementById(id); }

const canvas = $("board");
const boardArea = $("board-area") || (canvas && canvas.parentElement);
const ctx = canvas ? canvas.getContext("2d") : null;
const el = {
  score: $("score"), best: $("best"), len: $("len"), speed: $("speed"),
  record: $("record"), tip: $("tip"), finalScore: $("final-score"),
  ovStart: $("ov-start"), ovPause: $("ov-pause"), ovOver: $("ov-over"),
  btnStart: $("btn-start"), btnResume: $("btn-resume"), btnPause: $("btn-pause"),
  btnRestart: $("btn-restart"), btnNew: $("btn-new"), btnMute: $("btn-mute"),
  pad: $("pad")
};

function readStore(key, fallback) {
  try { const v = window.localStorage.getItem(key); return v === null ? fallback : v; }
  catch (e) { return fallback; }
}
function writeStore(key, value) {
  try { window.localStorage.setItem(key, value); } catch (e) { /* 降级 */ }
}
function readBest() {
  const n = parseInt(readStore(BEST_KEY, "0"), 10);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

const game = createGame();
const view = {
  best: readBest(),
  muted: readStore(MUTE_KEY, "0") === "1",
  record: false,
  recordTimer: 0,
  acc: 0,
  last: 0,
  motion: true,
  prev: null
};
game.best = view.best;
window.__neonSnake = { game: game, view: view };

let audio = null;
function ensureAudio() {
  if (view.muted) return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  try {
    if (!audio) audio = new AC();
    if (audio.state === "suspended") { const p = audio.resume(); if (p && p.catch) p.catch(function () {}); }
    return audio;
  } catch (e) { return null; }
}
function tone(freq, start, dur, type, gain) {
  const ac = audio;
  if (!ac || ac.state === "closed") return;
  const t0 = ac.currentTime + start;
  const osc = ac.createOscillator();
  const g = ac.createGain();
  osc.type = type || "square";
  osc.frequency.setValueAtTime(freq, t0);
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(gain || 0.1, t0 + 0.01);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  osc.connect(g); g.connect(ac.destination);
  osc.start(t0); osc.stop(t0 + dur + 0.03);
}
function sfx(kind) {
  if (view.muted || !ensureAudio()) return;
  if (kind === "eat") { tone(680, 0, 0.07, "square", 0.11); tone(1020, 0.07, 0.09, "square", 0.09); }
  else if (kind === "pause") tone(300, 0, 0.11, "sine", 0.12);
  else if (kind === "over") { tone(300, 0, 0.13, "sawtooth", 0.11); tone(200, 0.13, 0.15, "sawtooth", 0.11); tone(120, 0.29, 0.32, "sawtooth", 0.1); }
  else if (kind === "record") { tone(660, 0, 0.1, "triangle", 0.12); tone(880, 0.1, 0.1, "triangle", 0.12); tone(1320, 0.2, 0.2, "triangle", 0.12); }
}

function clearRecord() {
  view.record = false;
  view.recordTimer = 0;
  if (el.record) el.record.classList.remove("is-on");
}
function setRecord() {
  view.record = true;
  view.recordTimer = 2200;
  if (el.record) el.record.classList.add("is-on");
}
function saveBest(flag) {
  if (game.score > view.best) {
    view.best = game.score;
    game.best = view.best;
    writeStore(BEST_KEY, String(view.best));
    if (flag) { setRecord(); sfx("record"); }
  }
}

function sync() {
  const s = game.status;
  if (el.score) el.score.textContent = String(game.score);
  if (el.best) el.best.textContent = String(view.best);
  if (el.len) el.len.textContent = String(game.length);
  if (el.speed) el.speed.textContent = String(game.intervalMs) + "ms";
  showOverlay(el.ovStart, s === "ready");
  showOverlay(el.ovPause, s === "paused");
  showOverlay(el.ovOver, s === "over");
  if (el.finalScore) el.finalScore.textContent = s === "over" ? String(game.score) : el.finalScore.textContent;
  if (el.tip) el.tip.textContent = statusTip(s);
  if (el.btnPause) el.btnPause.textContent = s === "paused" ? "继续" : "暂停";
  if (el.btnMute) {
    el.btnMute.textContent = view.muted ? "音效：关" : "音效：开";
    el.btnMute.setAttribute("aria-pressed", view.muted ? "true" : "false");
  }
  if (el.record) el.record.classList.toggle("is-on", !!view.record);
}
function showOverlay(node, on) {
  if (!node) return;
  if (on) { node.hidden = false; node.style.display = ""; node.classList.add("overlay-show"); }
  else { node.hidden = true; node.style.display = "none"; node.classList.remove("overlay-show"); }
}
function statusTip(s) {
  if (s === "ready") return "按方向键或 WASD 开始；空格或 P 暂停，R 重新开始。";
  if (s === "running") return "空格或 P 暂停；方向键 / WASD / 滑动转向；R 重开。";
  if (s === "paused") return "已暂停：按空格、P 或点击「继续游戏」。";
  return "游戏结束：按 R、空格或点击「重新开始」。";
}

function preferDir(queue) {
  return queue && queue.length ? queue[0] : null;
}
function upload() {
  view.prev = { score: game.score, length: game.length, snake: game.snake.map(function (p) { return { x: p.x, y: p.y }; }) };
}

/* 启动：ready 时直接 running（不经过 togglePause）；paused 用 togglePause 恢复；over 先 resetGame 再直接 running */
function startRun() {
  clearRecord();
  if (game.status === "over") resetGame(game);
  if (game.status === "paused") togglePause(game);
  else {
    game.status = "running";
    if (Array.isArray(game.queue)) game.queue.length = 0;
  }
  if (Array.isArray(game.queue)) game.queue.length = 0;
  view.acc = 0;
  view.last = 0;
  upload();
  ensureAudio();
  sfx("pause");
  sync();
}
function restartRun() {
  clearRecord();
  resetGame(game);
  game.status = "running";
  if (Array.isArray(game.queue)) game.queue.length = 0;
  view.acc = 0;
  view.last = 0;
  ensureAudio();
  sync();
}
function resumeRun() {
  if (game.status === "paused") togglePause(game);
  view.acc = 0;
  view.last = 0;
  sync();
}
function toggleRun() {
  if (game.status === "ready") { startRun(); return; }
  if (game.status === "over") { restartRun(); return; }
  const was = game.status;
  togglePause(game);
  view.acc = 0;
  view.last = 0;
  if (was === "running") sfx("pause");
  upload();
  sync();
}
function toggleMute() {
  view.muted = !view.muted;
  writeStore(MUTE_KEY, view.muted ? "1" : "0");
  if (el.btnMute) {
    el.btnMute.textContent = view.muted ? "音效：关" : "音效：开";
    el.btnMute.setAttribute("aria-pressed", view.muted ? "true" : "false");
  }
  if (!view.muted && ensureAudio()) sfx("pause");
}

function onChange() { sync(); }
function onStatus(prev, next) {
  if (next === "running") { view.acc = 0; view.last = 0; }
  if (next === "paused") { sfx("pause"); sync(); }
  if (next === "over") {
    saveBest(false);
    sfx("over");
    sync();
  }
}

function step(dt) {
  view.acc += dt;
  let guard = 0;
  while (game.status === "running" && view.acc >= game.intervalMs && guard < 4) {
    view.acc -= game.intervalMs;
    guard++;
    const before = game.score;
    const r = stepGame(game);
    const ate = (r && r.ate) || game.score > before;
    if (ate) sfx("eat");
    if (ate && game.score > view.best) {
      view.best = game.score;
      game.best = view.best;
      writeStore(BEST_KEY, String(view.best));
      setRecord();
      sfx("record");
    }
    if (game.status === "over") { sfx("over"); saveBest(false); }
    sync();
  }
  if (view.acc > game.intervalMs * 3) view.acc = 0;
}

function roundRect(x, y, w, h, r) {
  const rr = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.lineTo(x + w - rr, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
  ctx.lineTo(x + w, y + h - rr);
  ctx.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
  ctx.lineTo(x + rr, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - rr);
  ctx.lineTo(x, y + rr);
  ctx.quadraticCurveTo(x, y, x + rr, y);
  ctx.closePath();
}

function drawBoard(t) {
  if (!ctx) return;
  ctx.clearRect(0, 0, SIZE, SIZE);
  ctx.fillStyle = "#04050d";
  ctx.fillRect(0, 0, SIZE, SIZE);
  ctx.lineWidth = 1;
  ctx.strokeStyle = "rgba(0,240,255,0.10)";
  ctx.beginPath();
  for (let i = 1; i < GRID_SIZE; i++) {
    const p = Math.round(i * CELL) + 0.5;
    ctx.moveTo(p, 0); ctx.lineTo(p, SIZE);
    ctx.moveTo(0, p); ctx.lineTo(SIZE, p);
  }
  ctx.stroke();

  if (game.food) {
    const fx = game.food.x * CELL + CELL / 2;
    const fy = game.food.y * CELL + CELL / 2;
    const pulse = view.motion ? 1 + 0.16 * Math.sin(t / 210) : 1;
    const rad = CELL * 0.3 * pulse;
    ctx.save();
    ctx.shadowColor = "#ff2fd0"; ctx.shadowBlur = 22;
    ctx.fillStyle = "#ff9cf0";
    ctx.beginPath(); ctx.arc(fx, fy, rad, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = "#ff2fd0";
    ctx.beginPath(); ctx.arc(fx, fy, rad * 0.66, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  const n = game.snake.length;
  for (let i = n - 1; i >= 0; i--) {
    const seg = game.snake[i];
    const x = seg.x * CELL + 1, y = seg.y * CELL + 1, w = CELL - 2;
    const k = n > 1 ? i / (n - 1) : 0;
    const r = Math.round(104 - 14 * k);
    const g = Math.round(243 - 217 * k);
    const b = Math.round(255 - 57 * k);
    const isHead = i === 0;
    ctx.save();
    ctx.shadowColor = isHead ? "#00f0ff" : "rgba(0,240,255,0.5)";
    ctx.shadowBlur = isHead ? 20 : 8;
    ctx.fillStyle = isHead ? "#d8feff" : "rgb(" + r + "," + g + "," + b + ")";
    roundRect(x, y, w, w, w * (isHead ? 0.34 : 0.28));
    ctx.fill();
    ctx.restore();
    if (isHead) {
      const d = game.direction || "right";
      const ox = d === "right" ? 4 : d === "left" ? -4 : 0;
      const oy = d === "down" ? 4 : d === "up" ? -4 : 0;
      const ex = x + w / 2 + ox, ey = y + w / 2 + oy;
      const px = (d === "up" || d === "down") ? 5 : 0;
      const py = (d === "left" || d === "right") ? 5 : 0;
      ctx.fillStyle = "#04121a";
      ctx.beginPath(); ctx.arc(ex - px, ey - py, 2, 0, Math.PI * 2); ctx.fill();
      ctx.beginPath(); ctx.arc(ex + px, ey + py, 2, 0, Math.PI * 2); ctx.fill();
    }
  }

  ctx.save();
  ctx.strokeStyle = "rgba(0,240,255,0.5)";
  ctx.lineWidth = 3;
  ctx.strokeRect(1.5, 1.5, SIZE - 3, SIZE - 3);
  const sp = ctx.createLinearGradient(0, 0, 0, SIZE);
  sp.addColorStop(0, "rgba(255,255,255,0.05)");
  sp.addColorStop(0.5, "rgba(255,255,255,0)");
  sp.addColorStop(1, "rgba(255,255,255,0.04)");
  ctx.fillStyle = sp;
  ctx.fillRect(0, 0, SIZE, SIZE);
  ctx.restore();
}

function frame(ts) {
  const t = typeof ts === "number" ? ts : performance.now();
  const dt = view.last ? Math.max(0, Math.min(120, t - view.last)) : 0;
  view.last = t;
  if (view.recordTimer > 0) {
    view.recordTimer -= dt;
    if (view.recordTimer <= 0) clearRecord();
  }
  if (game.status === "running") step(dt);
  else view.acc = 0;
  drawBoard(t);
  window.requestAnimationFrame(frame);
}

function bind(node, fn) { if (node) node.addEventListener("click", fn); }
bind(el.btnStart, startRun);
bind(el.btnResume, resumeRun);
bind(el.btnPause, toggleRun);
bind(el.btnRestart, restartRun);
bind(el.btnNew, restartRun);
bind(el.btnMute, toggleMute);

/* 触控键：input.js 负责 queueDirection；这里仅额外提供 ready 时自动开局 */
if (el.pad) {
  const dirs = el.pad.querySelectorAll("[data-dir]");
  for (let i = 0; i < dirs.length; i++) {
    dirs[i].addEventListener("click", function () {
      if (game.status === "ready") startRun();
    });
  }
}

const reduceMq = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
view.motion = !(reduceMq && reduceMq.matches);
if (reduceMq && reduceMq.addEventListener) {
  reduceMq.addEventListener("change", function (e) { view.motion = !e.matches; });
}

document.addEventListener("keydown", function (e) {
  const k = e.key;
  if (k === " " || k === "Spacebar" || k === "p" || k === "P") {
    if (e.repeat) return;
    e.preventDefault();
    toggleRun();
    return;
  }
  if ((k === "r" || k === "R") && !e.repeat) { e.preventDefault(); restartRun(); }
});
document.addEventListener("visibilitychange", function () {
  if (document.hidden && game.status === "running") toggleRun();
  view.last = 0;
});

document.addEventListener("keydown", function (e) {
  const k = e.key;
  if (k === "ArrowUp" || k === "ArrowDown" || k === "ArrowLeft" || k === "ArrowRight" ||
      k === "w" || k === "a" || k === "s" || k === "d" || k === "W" || k === "A" || k === "S" || k === "D") {
    e.preventDefault();
  }
}, { passive: false });

mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: el.pad,
  onChange: onChange,
  onStatus: onStatus
});

upload();
sync();
window.requestAnimationFrame(frame);
export { startRun, restartRun, resumeRun, toggleRun, toggleMute };
