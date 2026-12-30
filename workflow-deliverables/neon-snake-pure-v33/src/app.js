import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const $ = (id) => document.getElementById(id);
const KEY_BEST = "neon-snake-best";
const KEY_MUTE = "neon-snake-mute";

let game = createGame();
let best = 0;
let muted = false;
let newRecord = false;
let flash = 0;
let acc = 0;
let lastTs = 0;
let audio = null;

function safeGet(k) {
  try { return window.localStorage.getItem(k); } catch (e) { return null; }
}
function safeSet(k, v) {
  try { window.localStorage.setItem(k, v); } catch (e) { return; }
}

function loadPrefs() {
  const b = safeGet(KEY_BEST);
  const nb = Number(b);
  best = Number.isFinite(nb) && nb > 0 ? Math.floor(nb) : 0;
  muted = safeGet(KEY_MUTE) === "1";
}
function saveBest() { safeSet(KEY_BEST, String(best)); }
function saveMute() { safeSet(KEY_MUTE, muted ? "1" : "0"); }

function beep(freq, dur, type, vol) {
  if (muted) return;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    if (!audio) audio = new AC();
    if (audio.state === "suspended") audio.resume();
    const t = audio.currentTime;
    const o = audio.createOscillator();
    const g = audio.createGain();
    o.type = type || "square";
    o.frequency.setValueAtTime(freq, t);
    g.gain.setValueAtTime(vol || 0.06, t);
    g.gain.exponentialRampToValueAtTime(0.0008, t + dur);
    o.connect(g);
    g.connect(audio.destination);
    o.start(t);
    o.stop(t + dur + 0.01);
  } catch (e) { /* audio unavailable */ }
}
const sfx = {
  eat: () => beep(880, 0.12, "square", 0.07),
  pause: () => beep(320, 0.14, "triangle", 0.05),
  over: () => beep(140, 0.4, "sawtooth", 0.06),
  record: () => beep(1320, 0.28, "sine", 0.07)
};

function syncHud() {
  const s = $("score"), b = $("best"), l = $("len"), sp = $("speed");
  const f1 = $("final-score"), f2 = $("final-score-inline");
  if (s) s.textContent = String(game.score);
  if (b) b.textContent = String(Math.max(best, game.score));
  if (l) l.textContent = String(game.length);
  if (sp) sp.textContent = String(game.speedLevel);
  if (f1) f1.textContent = String(game.score);
  if (f2) f2.textContent = String(game.score);
}

function showOverlay(node, on) {
  if (!node) return;
  node.hidden = !on;
  node.classList.toggle("hidden", !on);
}

function syncOverlay() {
  const st = game.status;
  showOverlay($("ov-start"), st === "ready");
  showOverlay($("ov-pause"), st === "paused");
  showOverlay($("ov-over"), st === "over");
  const rec = $("record");
  if (rec) {
    const on = st === "over" && newRecord;
    rec.hidden = !on;
    rec.classList.toggle("hidden", !on);
    rec.textContent = on ? "新纪录！" : "★ 新纪录";
  }
  const tip = $("tip");
  if (tip) {
    tip.textContent = st === "ready" ? "按开始键发车"
      : st === "running" ? "游戏中"
      : st === "paused" ? "已暂停" : "本局结束";
  }
  const fin1 = $("final-score"), fin2 = $("final-score-inline");
  if (fin1) fin1.textContent = String(game.score);
  if (fin2) fin2.textContent = String(game.score);
}

function syncMute() {
  const btn = $("btn-mute");
  if (!btn) return;
  btn.setAttribute("aria-pressed", String(muted));
  btn.textContent = muted ? "音效：关" : "静音";
}

function resetAcc() { acc = 0; }

function startRun() {
  if (game.status === "ready") {
    game.status = "running";
    game.queue = [];
    resetAcc();
    lastTs = 0;
  } else if (game.status === "paused") {
    togglePause(game);
    resetAcc();
    lastTs = 0;
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    newRecord = false;
    resetAcc();
    lastTs = 0;
  }
  syncHud();
  syncOverlay();
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  game.queue = [];
  newRecord = false;
  resetAcc();
  lastTs = 0;
  syncHud();
  syncOverlay();
}

function onStatus(kind, prev) {
  if (kind === "over" && prev === "running") {
    if (game.score > best) {
      newRecord = true;
      best = game.score;
      saveBest();
      sfx.record();
    } else {
      newRecord = false;
    }
    sfx.over();
  } else if (kind === "paused") {
    sfx.pause();
  }
  syncHud();
  syncOverlay();
}

function onChange() {
  syncHud();
  syncOverlay();
}

const canvas = $("board");
const ctx = canvas ? canvas.getContext("2d") : null;

function draw() {
  if (!ctx || !canvas) return;
  const N = game.gridSize || GRID_SIZE;
  const cell = canvas.width / N;
  const now = performance.now();
  const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#03060e";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "rgba(34,240,255,.10)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= N; i++) {
    const p = i * cell + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, canvas.height); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(canvas.width, p); ctx.stroke();
  }
  const food = game.food;
  if (food) {
    const pulse = reduce ? 1 : 1 + 0.18 * Math.sin(now / 180);
    const fx = (food.x + 0.5) * cell, fy = (food.y + 0.5) * cell;
    const r = cell * 0.38 * pulse;
    const fg = ctx.createRadialGradient(fx, fy, r * 0.2, fx, fy, r * 2.2);
    fg.addColorStop(0, "rgba(255,63,216,1)");
    fg.addColorStop(0.5, "rgba(255,63,216,.55)");
    fg.addColorStop(1, "rgba(255,63,216,0)");
    ctx.fillStyle = fg;
    ctx.beginPath(); ctx.arc(fx, fy, r * 2.2, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = "#ff8be6";
    ctx.beginPath(); ctx.arc(fx, fy, r, 0, Math.PI * 2); ctx.fill();
  }
  const snake = game.snake || [];
  for (let i = snake.length - 1; i >= 0; i--) {
    const seg = snake[i];
    const x = seg.x * cell, y = seg.y * cell;
    const t = snake.length > 1 ? i / (snake.length - 1) : 0;
    if (i === 0) {
      ctx.shadowColor = "#22f0ff";
      ctx.shadowBlur = 18;
      ctx.fillStyle = "#9ffcff";
    } else {
      ctx.shadowColor = "#22f0ff";
      ctx.shadowBlur = 8;
      const g = ctx.createLinearGradient(x, y, x + cell, y + cell);
      const c1 = Math.round(34 + (255 - 34) * t), c2 = Math.round(240 - 180 * t);
      g.addColorStop(0, "rgb(" + c1 + "," + c2 + ",255)");
      g.addColorStop(1, "rgb(" + Math.round(34 + 120 * t) + "," + Math.round(200 - 120 * t) + "," + Math.round(255 - 60 * t) + ")");
      ctx.fillStyle = g;
    }
    const pad = i === 0 ? 1.5 : 3;
    const rad = Math.max(2, cell * 0.28);
    ctx.beginPath();
    const bx = x + pad, by = y + pad, bw = cell - pad * 2, bh = cell - pad * 2;
    ctx.moveTo(bx + rad, by);
    ctx.arcTo(bx + bw, by, bx + bw, by + bh, rad);
    ctx.arcTo(bx + bw, by + bh, bx, by + bh, rad);
    ctx.arcTo(bx, by + bh, bx, by, rad);
    ctx.arcTo(bx, by, bx + bw, by, rad);
    ctx.closePath();
    ctx.fill();
  }
  ctx.shadowBlur = 0;
  if (!reduce) {
    ctx.fillStyle = "rgba(255,255,255,.04)";
    const sy = (now / 12) % canvas.height;
    ctx.fillRect(0, sy, canvas.width, 2);
  }
  if (flash > 0) {
    ctx.fillStyle = "rgba(255,255,255," + (flash * 0.35).toFixed(3) + ")";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }
}

function frame(ts) {
  if (!lastTs) lastTs = ts;
  let dt = ts - lastTs;
  lastTs = ts;
  if (dt < 0) dt = 0;
  if (dt > 120) dt = 120;
  if (flash > 0) flash = Math.max(0, flash - dt / 400);
  if (game.status === "running") {
    acc += dt;
    let guard = 0;
    while (acc >= game.intervalMs && guard < 4) {
      const step = game.intervalMs;
      acc -= step;
      guard++;
      const prevScore = game.score;
      const prevStatus = game.status;
      if (typeof stepGame === "function") stepGame(game, step);
      if (game.score > prevScore) {
        sfx.eat();
        flash = 1;
      }
      if (game.status === "over" && prevStatus === "running") {
        onStatus("over", "running");
      }
    }
    if (acc < 0) acc = 0;
    syncHud();
    syncOverlay();
  }
  draw();
  window.requestAnimationFrame(frame);
}

function bind() {
  const bs = $("btn-start");
  if (bs) bs.addEventListener("click", () => { startRun(); });
  const br = $("btn-resume");
  if (br) br.addEventListener("click", () => {
    if (game.status === "paused") { togglePause(game); resetAcc(); lastTs = 0; syncHud(); syncOverlay(); }
  });
  const bp = $("btn-pause");
  if (bp) bp.addEventListener("click", () => {
    if (game.status === "running" || game.status === "paused") { togglePause(game); resetAcc(); lastTs = 0; syncHud(); syncOverlay(); }
  });
  const brs = $("btn-restart");
  if (brs) brs.addEventListener("click", () => restartRun());
  const bn = $("btn-new");
  if (bn) bn.addEventListener("click", () => restartRun());
  const bm = $("btn-mute");
  if (bm) bm.addEventListener("click", () => {
    muted = !muted;
    saveMute();
    syncMute();
    if (!muted) { try { sfx.pause(); } catch (e) {} }
  });
  const pad = $("pad");
  if (pad) {
    pad.addEventListener("click", (ev) => {
      const t = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
      if (t && game.status === "ready") startRun();
    });
  }
  document.addEventListener("pointerdown", function initAudio() {
    try { if (!audio) { const AC = window.AudioContext || window.webkitAudioContext; if (AC) audio = new AC(); } } catch (e) {}
    document.removeEventListener("pointerdown", initAudio);
  });
}

function init() {
  loadPrefs();
  syncMute();
  syncHud();
  syncOverlay();
  bind();
  const root = $("board-area") || (canvas && canvas.parentElement) || document.body;
  try {
    mountInput(game, {
      target: window,
      root: root,
      touchRoot: $("pad"),
      onChange: onChange,
      onStatus: onStatus
    });
  } catch (e) { /* input unavailable */ }
  window.__neonSnake = { game: game };
  window.requestAnimationFrame(frame);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
