import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

const ls = {
  get(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* ignore */ } }
};

const canvas = document.getElementById("board");
const ctx = canvas ? canvas.getContext("2d") : null;
const boardArea = document.getElementById("board-area") || (canvas && canvas.parentElement) || null;
const pad = document.getElementById("pad");

const el = {
  score: document.getElementById("score"),
  best: document.getElementById("best"),
  len: document.getElementById("len"),
  speed: document.getElementById("speed"),
  record: document.getElementById("record"),
  tip: document.getElementById("tip"),
  finalScore: document.getElementById("final-score"),
  finalInline: document.getElementById("final-score-inline"),
  ovStart: document.getElementById("ov-start"),
  ovPause: document.getElementById("ov-pause"),
  ovOver: document.getElementById("ov-over"),
  btnStart: document.getElementById("btn-start"),
  btnResume: document.getElementById("btn-resume"),
  btnRestart: document.getElementById("btn-restart"),
  btnPause: document.getElementById("btn-pause"),
  btnNew: document.getElementById("btn-new"),
  btnMute: document.getElementById("btn-mute")
};

let best = 0;
let muted = false;
let newRecord = false;
let flash = 0;
const parsedBest = parseInt(ls.get(BEST_KEY), 10);
if (Number.isFinite(parsedBest) && parsedBest > 0) best = parsedBest;
muted = ls.get(MUTE_KEY) === "1";

const game = createGame();
game.status = "ready";
if (!Array.isArray(game.queue)) game.queue = [];

try { window.__neonSnake = {game}; } catch (e) { /* ignore */ }

let actx = null;
function audio() {
  if (muted) return null;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!actx) actx = new AC();
    if (actx.state === "suspended" && actx.resume) actx.resume();
    return actx;
  } catch (e) { return null; }
}
function tone(freq, dur, type, gain, when) {
  const ac = audio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + (when || 0);
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gain || 0.12, t0 + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g); g.connect(ac.destination);
    osc.start(t0); osc.stop(t0 + dur + 0.02);
  } catch (e) { /* ignore */ }
}
const sfx = {
  eat() { tone(660, 0.09, "square", 0.1, 0); tone(990, 0.09, "square", 0.08, 0.06); },
  pause() { tone(440, 0.12, "triangle", 0.08, 0); },
  over() { tone(300, 0.22, "sawtooth", 0.12, 0); tone(180, 0.34, "sawtooth", 0.12, 0.16); },
  record() { tone(880, 0.1, "square", 0.09, 0); tone(1320, 0.12, "square", 0.09, 0.1); }
};

function showOverlay(node, on) {
  if (!node) return;
  node.hidden = !on;
  if (node.classList) node.classList.toggle("hidden", !on);
  if (node.style) node.style.display = on ? "flex" : "none";
}
function syncOverlay() {
  const st = game.status;
  showOverlay(el.ovStart, st === "ready");
  showOverlay(el.ovPause, st === "paused");
  showOverlay(el.ovOver, st === "over");
  if (el.finalScore) el.finalScore.textContent = String(game.score);
  if (el.finalInline) el.finalInline.textContent = String(game.score);
  if (el.record) {
    const show = st === "over" && newRecord;
    el.record.hidden = !show;
    if (el.record.classList) el.record.classList.toggle("hidden", !show);
    if (show) el.record.textContent = "新纪录！";
  }
}
function syncHud() {
  if (el.score) el.score.textContent = String(game.score);
  if (el.len) el.len.textContent = String(game.length);
  if (el.speed) el.speed.textContent = String(game.speedLevel);
  if (el.best) el.best.textContent = String(Math.max(best, game.score));
}
function syncMute() {
  if (!el.btnMute) return;
  el.btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
  el.btnMute.textContent = muted ? "音效：关" : "音效：开";
}
function setTip(t) { if (el.tip) el.tip.textContent = t; }

let lastTs = 0;
let acc = 0;

function startRun() {
  newRecord = false;
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    lastTs = 0; acc = 0;
    setTip("游戏进行中");
  } else if (game.status === "paused") {
    togglePause(game);
    lastTs = 0; acc = 0;
    setTip("游戏进行中");
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    lastTs = 0; acc = 0;
    setTip("游戏进行中");
  }
  syncHud(); syncOverlay();
}
function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  newRecord = false;
  flash = 0;
  lastTs = 0; acc = 0;
  setTip("游戏进行中");
  syncHud(); syncOverlay();
}

function onChange(info) {
  if (game.status === "paused" && !info) { syncOverlay(); }
  syncHud();
}
function onStatus(status, _prev) {
  if (status === "over") {
    const prevBest = best;
    const isRecord = game.score > prevBest;
    newRecord = isRecord && game.score > 0;
    if (game.score > best) { best = game.score; ls.set(BEST_KEY, String(best)); }
    sfx.over();
    if (newRecord) sfx.record();
    setTip(newRecord ? "新纪录！" : "撞掉了，再来一局");
    syncHud(); syncOverlay();
    return;
  }
  if (status === "paused") { sfx.pause(); setTip("已暂停"); }
  else if (status === "running") { setTip("游戏进行中"); }
  syncHud(); syncOverlay();
}

const MAX_FRAME_MS = 250;

function frame(ts) {
  requestAnimationFrame(frame);
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > MAX_FRAME_MS) dt = MAX_FRAME_MS;

  if (game.status === "running") {
    acc += dt;
    let step = game.intervalMs;
    if (!Number.isFinite(step) || step <= 0) step = 160;
    let steps = 0;
    while (acc >= step && game.status === "running" && steps < 4) {
      const prevScore = game.score;
      const prevStatus = "running";
      stepGame(game, step);
      acc -= step;
      steps++;
      if (game.score > prevScore) { flash = 1; sfx.eat(); }
      if (game.status === "over") { onStatus("over", prevStatus); break; }
      step = game.intervalMs;
    }
    if (acc > step * 4) acc = 0;
    syncHud();
  } else {
    acc = 0;
  }
  if (flash > 0) flash = Math.max(0, flash - dt / 320);
  render(ts);
}

function render(ts) {
  if (!ctx || !canvas) return;
  const W = canvas.width, H = canvas.height;
  const cell = W / GRID_SIZE;
  const t = (ts || 0) / 1000;

  ctx.clearRect(0, 0, W, H);
  const g = ctx.createLinearGradient(0, 0, W, H);
  g.addColorStop(0, "#0a0f24"); g.addColorStop(1, "#120a24");
  ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);

  ctx.strokeStyle = "rgba(120,200,255,0.08)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i++) {
    const p = Math.round(i * cell) + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(W, p); ctx.stroke();
  }

  if (game.food) {
    const fx = game.food.x * cell + cell / 2;
    const fy = game.food.y * cell + cell / 2;
    const pulse = 0.5 + 0.5 * Math.sin(t * 6);
    const r = cell * (0.28 + 0.1 * pulse);
    ctx.save();
    ctx.shadowColor = "#ff3d81"; ctx.shadowBlur = 18 + 14 * pulse;
    ctx.fillStyle = "#ff3d81";
    ctx.beginPath(); ctx.arc(fx, fy, r, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  const snake = game.snake || [];
  for (let i = snake.length - 1; i >= 0; i--) {
    const s = snake[i];
    const x = s.x * cell, y = s.y * cell;
    const f = snake.length > 1 ? i / (snake.length - 1) : 0;
    const isHead = i === 0;
    const hue = 190 - 70 * (1 - f);
    ctx.save();
    if (isHead) { ctx.shadowColor = "#6ef7ff"; ctx.shadowBlur = 22; }
    ctx.fillStyle = "hsl(" + hue + ",100%," + (isHead ? 68 : 58 - 18 * f) + "%)";
    const pad2 = isHead ? 1.5 : 2.5;
    roundRect(ctx, x + pad2, y + pad2, cell - pad2 * 2, cell - pad2 * 2, isHead ? 8 : 6);
    ctx.fill();
    ctx.restore();
  }

  if (flash > 0) {
    ctx.save();
    ctx.fillStyle = "rgba(110,247,255," + (0.22 * flash) + ")";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }

  ctx.save();
  ctx.fillStyle = "rgba(0,0,0,0.14)";
  const off = (t * 24) % 4;
  for (let y = -4 + off; y < H; y += 4) ctx.fillRect(0, y, W, 1.4);
  ctx.restore();

  ctx.save();
  ctx.strokeStyle = "rgba(110,247,255,0.35)";
  ctx.lineWidth = 2; ctx.strokeRect(1, 1, W - 2, H - 2);
  ctx.restore();
}
function roundRect(c, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  c.beginPath();
  c.moveTo(x + rr, y);
  c.arcTo(x + w, y, x + w, y + h, rr);
  c.arcTo(x + w, y + h, x, y + h, rr);
  c.arcTo(x, y + h, x, y, rr);
  c.arcTo(x, y, x + w, y, rr);
  c.closePath();
}

function bind(node, fn) { if (node && node.addEventListener) node.addEventListener("click", fn); }

if (canvas && canvas.addEventListener) {
  canvas.addEventListener("pointerdown", function () { audio(); }, {passive: true});
}

mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: pad,
  onChange: onChange,
  onStatus: onStatus
});

bind(el.btnStart, function () { startRun(); });

bind(el.btnResume, function () {
  if (game.status === "paused") { togglePause(game); lastTs = 0; acc = 0; setTip("游戏进行中"); syncHud(); syncOverlay(); }
});

bind(el.btnPause, function () {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    lastTs = 0; acc = 0;
    syncHud(); syncOverlay();
  }
});

bind(el.btnRestart, function () { restartRun(); });
bind(el.btnNew, function () { restartRun(); });

bind(el.btnMute, function () {
  muted = !muted;
  ls.set(MUTE_KEY, muted ? "1" : "0");
  syncMute();
  if (!muted) audio();
});

if (pad && pad.querySelectorAll) {
  const dirBtns = pad.querySelectorAll("[data-dir]");
  for (let i = 0; i < dirBtns.length; i++) {
    dirBtns[i].addEventListener("click", function () {
      if (game.status === "ready") startRun();
    });
  }
}

syncMute();
syncHud();
syncOverlay();
setTip("准备开始");
requestAnimationFrame(frame);
