import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const $ = (id) => document.getElementById(id);
const canvas = $("board");
const ctx = canvas.getContext("2d");
const stage = $("board-area") || canvas.parentElement;
const pad = $("pad");
const el = {score: $("score"), best: $("best"), len: $("len"), speed: $("speed"), tip: $("tip"), record: $("record"), final: $("final-score")};
const ov = {start: $("ov-start"), pause: $("ov-pause"), over: $("ov-over")};
const btn = {start: $("btn-start"), resume: $("btn-resume"), pause: $("btn-pause"), restart: $("btn-restart"), new: $("btn-new"), mute: $("btn-mute")};
if (ov.start) ov.start.hidden = false;
if (ov.pause) ov.pause.hidden = true;
if (ov.over) ov.over.hidden = true;

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";
const load = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
const save = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } };
let bestScore = parseInt(load(BEST_KEY) || "0", 10) || 0;
let muted = load(MUTE_KEY) === "1";
const syncMute = () => {
  if (!btn.mute) return;
  btn.mute.setAttribute("aria-pressed", String(muted));
  btn.mute.textContent = muted ? "音效：关" : "音效：开";
};
syncMute();

const game = createGame();
window.__neonSnake = {game};
let acc = 0;
let lastTs = 0;
let newRecord = false;
let eatFlash = 0;

let AC = null;
function ac() {
  try {
    const C = window.AudioContext || window.webkitAudioContext;
    if (!C) return null;
    if (!AC) AC = new C();
    if (AC.state === "suspended" && AC.resume) AC.resume().catch(() => {});
    return AC;
  } catch (e) { return null; }
}
function tone(freq, dur, type, vol, delay) {
  if (muted) return;
  const c = ac();
  if (!c) return;
  try {
    const t0 = c.currentTime + (delay || 0);
    const o = c.createOscillator();
    const g = c.createGain();
    o.type = type || "square";
    o.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(vol || 0.12, t0 + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g);
    g.connect(c.destination);
    o.start(t0);
    o.stop(t0 + dur + 0.03);
  } catch (e) { /* ignore */ }
}
const sfx = {
  eat: () => { tone(760, 0.07, "square", 0.11, 0); tone(1140, 0.09, "square", 0.09, 0.055); },
  pause: () => { tone(330, 0.13, "triangle", 0.1, 0); },
  resume: () => { tone(500, 0.1, "triangle", 0.09, 0); },
  over: () => { tone(240, 0.28, "sawtooth", 0.11, 0); tone(120, 0.4, "sawtooth", 0.09, 0.16); },
  record: () => { tone(880, 0.09, "square", 0.1, 0); tone(1320, 0.12, "square", 0.1, 0.09); }
};

function syncHud() {
  if (el.score) el.score.textContent = String(game.score);
  if (el.best) el.best.textContent = String(bestScore);
  if (el.len) el.len.textContent = String(game.length);
  if (el.speed) el.speed.textContent = String(game.speedLevel) + "x";
}
function syncOv() {
  const st = game.status;
  if (ov.start) ov.start.hidden = st !== "ready";
  if (ov.pause) ov.pause.hidden = st !== "paused";
  if (ov.over) ov.over.hidden = st !== "over";
  if (st === "over" && el.final) el.final.textContent = String(game.score);
  if (el.record) el.record.hidden = !(st === "over" && newRecord);
  if (el.tip) {
    el.tip.textContent = st === "ready" ? "按“开始游戏”或任意方向键开始"
      : st === "running" ? "空格 / P 暂停 · R 重开"
      : st === "paused" ? "已暂停：空格 / P 继续" : "游戏结束：R 重新开始";
  }
}
function resetAcc() { acc = 0; lastTs = 0; }
function clearQueue() { game.queue = []; }
function sync() { syncHud(); syncOv(); }

function saveBest() {
  if (game.score > bestScore) {
    bestScore = game.score;
    save(BEST_KEY, String(bestScore));
    newRecord = true;
    sfx.record();
  }
}
function onEat() {
  newRecord = false;
  saveBest();
  sfx.eat();
  eatFlash = 1;
  sync();
}
function handleDeath() {
  saveBest();
  sfx.over();
  sync();
}

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    clearQueue();
    resetAcc();
  } else if (game.status === "paused") {
    togglePause(game);
    clearQueue();
    resetAcc();
    sfx.resume();
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    clearQueue();
    resetAcc();
    newRecord = false;
  } else {
    return;
  }
  lastTs = 0;
  sync();
}
function restartRun() {
  resetGame(game);
  game.status = "running";
  clearQueue();
  resetAcc();
  newRecord = false;
  sync();
}
function toggleRun() {
  if (game.status !== "running" && game.status !== "paused") return;
  togglePause(game);
  clearQueue();
  resetAcc();
  if (game.status === "paused") sfx.pause(); else sfx.resume();
  sync();
}

const onChange = (prevSnake) => {
  if (game.status === "over") { clearQueue(); handleDeath(); return; }
  if (prevSnake && prevSnake.length && game.snake.length > prevSnake.length) onEat();
  else sync();
};
const onStatus = () => {
  clearQueue();
  resetAcc();
  if (game.status === "over") handleDeath();
  else if (game.status === "paused") sfx.pause();
  else if (game.status === "running") { newRecord = false; sync(); }
  else sync();
};

let input = null;
try {
  input = mountInput(game, {
    target: window,
    root: stage,
    touchRoot: pad,
    onChange,
    onStatus
  });
} catch (e) { input = null; }

if (pad) {
  pad.querySelectorAll("[data-dir]").forEach((b) => {
    b.addEventListener("click", () => { if (game.status === "ready") startRun(); });
  });
}

if (btn.start) btn.start.addEventListener("click", () => { ac(); startRun(); });
if (btn.resume) btn.resume.addEventListener("click", () => {
  if (game.status !== "paused") return;
  togglePause(game);
  clearQueue();
  resetAcc();
  sfx.resume();
  sync();
});
if (btn.pause) btn.pause.addEventListener("click", () => { toggleRun(); });
if (btn.restart) btn.restart.addEventListener("click", () => { ac(); restartRun(); });
if (btn.new) btn.new.addEventListener("click", () => { ac(); restartRun(); });
if (btn.mute) btn.mute.addEventListener("click", () => {
  muted = !muted;
  save(MUTE_KEY, muted ? "1" : "0");
  syncMute();
  if (!muted) sfx.resume();
});

const dirMap = {ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", w: "up", a: "left", s: "down", d: "right", W: "up", A: "left", S: "down", D: "right"};
if (!input) {
  window.addEventListener("keydown", (ev) => {
    if (ev.repeat) return;
    const d = dirMap[ev.key];
    if (d) {
      ev.preventDefault();
      if (game.status === "ready") startRun();
      if (game.status === "running") {
        if (input && input.queueDirection) input.queueDirection(d);
        else if (game.queue.length < 2) game.queue.push(d);
      }
    } else if (ev.key === " " || ev.key === "p" || ev.key === "P") {
      ev.preventDefault();
      toggleRun();
    } else if (ev.key === "r" || ev.key === "R") {
      restartRun();
    }
  });
}

function draw(ts) {
  const W = canvas.width, H = canvas.height;
  const gs = game.gridSize || GRID_SIZE;
  const cs = W / gs;
  ctx.clearRect(0, 0, W, H);
  const bg = ctx.createLinearGradient(0, 0, W, H);
  bg.addColorStop(0, "#070b16");
  bg.addColorStop(1, "#0b1124");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);
  ctx.strokeStyle = "rgba(53,245,255,0.07)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= gs; i++) {
    const p = Math.floor(i * cs) + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(W, p); ctx.stroke();
  }
  ctx.strokeStyle = "rgba(53,245,255,0.4)";
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, W - 2, H - 2);
  if (game.food) {
    const pulse = 0.5 + 0.5 * Math.sin((ts || 0) / 220);
    const r = cs * (0.30 + 0.08 * pulse);
    const fx = game.food.x * cs + cs / 2, fy = game.food.y * cs + cs / 2;
    ctx.save();
    ctx.shadowColor = "#ff2d78";
    ctx.shadowBlur = 16 + 12 * pulse;
    ctx.fillStyle = "#ff2d78";
    ctx.beginPath();
    ctx.arc(fx, fy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.shadowBlur = 0;
    ctx.fillStyle = "rgba(255,255,255,0.85)";
    ctx.beginPath();
    ctx.arc(fx - r * 0.3, fy - r * 0.3, r * 0.26, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }
  const n = game.snake.length;
  for (let i = n - 1; i >= 0; i--) {
    const s = game.snake[i];
    const x = s.x * cs, y = s.y * cs;
    const t = n > 1 ? i / (n - 1) : 0;
    const r = Math.round(53 + (255 - 53) * t);
    const g = Math.round(245 + (45 - 245) * t);
    const b = Math.round(255 + (120 - 255) * t);
    ctx.save();
    ctx.shadowColor = "rgba(53,245,255,0.85)";
    ctx.shadowBlur = i === 0 ? 20 : 10;
    ctx.fillStyle = "rgb(" + r + "," + g + "," + b + ")";
    const pd = cs * (i === 0 ? 0.08 : 0.13);
    const rr = cs * 0.28;
    const bx = x + pd, by = y + pd, bw = cs - pd * 2, bh = cs - pd * 2;
    ctx.beginPath();
    ctx.moveTo(bx + rr, by);
    ctx.arcTo(bx + bw, by, bx + bw, by + bh, rr);
    ctx.arcTo(bx + bw, by + bh, bx, by + bh, rr);
    ctx.arcTo(bx, by + bh, bx, by, rr);
    ctx.arcTo(bx, by, bx + bw, by, rr);
    ctx.closePath();
    ctx.fill();
    if (i === 0) {
      ctx.shadowBlur = 0;
      ctx.fillStyle = "rgba(255,255,255,0.92)";
      const ex = x + cs * 0.5, ey = y + cs * 0.5;
      const off = cs * 0.18;
      const dv = game.direction;
      const dx = dv === "left" ? -off : dv === "right" ? off : 0;
      const dy = dv === "up" ? -off : dv === "down" ? off : 0;
      ctx.beginPath();
      ctx.arc(ex + dx, ey + dy, cs * 0.08, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }
  if (eatFlash > 0) {
    ctx.save();
    ctx.fillStyle = "rgba(157,255,90," + (0.18 * eatFlash).toFixed(3) + ")";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }
}

function frame(ts) {
  requestAnimationFrame(frame);
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 500) dt = 500;
  if (game.status === "running") {
    acc += dt;
    let guard = 0;
    while (acc >= game.intervalMs && game.status === "running" && guard < 4) {
      acc -= game.intervalMs;
      guard++;
      const lenBefore = game.snake.length;
      stepGame(game);
      if (game.status === "over") {
        clearQueue();
        acc = 0;
        handleDeath();
        break;
      }
      if (game.snake.length > lenBefore) onEat();
      else syncHud();
    }
  }
  if (eatFlash > 0) eatFlash = Math.max(0, eatFlash - dt / 260);
  draw(ts);
}

sync();
requestAnimationFrame(frame);
