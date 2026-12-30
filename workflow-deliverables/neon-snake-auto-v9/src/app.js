import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";
const CANVAS_SIZE = 640;
const CELL = CANVAS_SIZE / GRID_SIZE;
const TIPS = {
  ready: "按“开始游戏”或方向键出发",
  running: "方向键 / WASD 或滑动控制，空格或 P 暂停",
  paused: "已暂停 · 按空格或 P 继续",
  over: "游戏结束 · 按 R 或点击重新开始"
};

function safeGet(key) {
  try { return window.localStorage.getItem(key); } catch (err) { return null; }
}
function safeSet(key, value) {
  try { window.localStorage.setItem(key, value); } catch (err) { /* storage unavailable */ }
}

const canvas = document.getElementById("board");
const ctx = canvas.getContext("2d");
const el = {
  score: document.getElementById("score"),
  best: document.getElementById("best"),
  len: document.getElementById("len"),
  speed: document.getElementById("speed"),
  tip: document.getElementById("tip"),
  record: document.getElementById("record"),
  finalScore: document.getElementById("final-score"),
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

const game = createGame();

let best = 0;
let muted = false;
let newRecord = false;
let eatFlash = 0;
let overAt = null;
let lastTs = 0;
let acc = 0;
let rafId = 0;

const audio = { ctx: null };
function getAudio() {
  if (muted) return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!audio.ctx) {
    try { audio.ctx = new AC(); } catch (err) { return null; }
  }
  if (audio.ctx.state === "suspended") { try { audio.ctx.resume(); } catch (err) { /* ignore */ } }
  return audio.ctx;
}
function tone(freq, start, dur, type, gain) {
  const ac = getAudio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + start;
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gain || 0.12, t0 + 0.015);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g);
    g.connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  } catch (err) { /* ignore audio failure */ }
}
const sfx = {
  eat() { tone(520, 0, 0.09, "square", 0.11); tone(780, 0.06, 0.09, "square", 0.09); },
  pause() { tone(280, 0, 0.14, "triangle", 0.09); },
  over() { tone(300, 0, 0.18, "sawtooth", 0.1); tone(200, 0.14, 0.22, "sawtooth", 0.1); tone(120, 0.3, 0.3, "sawtooth", 0.09); },
  record() { tone(660, 0, 0.1, "triangle", 0.1); tone(880, 0.09, 0.1, "triangle", 0.1); tone(1180, 0.18, 0.16, "triangle", 0.1); }
};

function loadStored() {
  const storedBest = parseInt(safeGet(BEST_KEY) || "0", 10);
  best = Number.isFinite(storedBest) && storedBest > 0 ? storedBest : 0;
  muted = safeGet(MUTE_KEY) === "0";
}

function syncMuteButton() {
  if (!el.btnMute) return;
  el.btnMute.setAttribute("aria-pressed", String(muted));
  el.btnMute.textContent = muted ? "音效：关" : "音效：开";
}

function setOverlay(which) {
  const map = [[el.ovStart, "ready"], [el.ovPause, "paused"], [el.ovOver, "over"]];
  for (const pair of map) {
    const node = pair[0];
    if (!node) continue;
    const show = which !== null && pair[1] === which;
    node.classList.toggle("is-hidden", !show);
    node.setAttribute("aria-hidden", String(!show));
  }
}

function syncHud() {
  if (el.score) el.score.textContent = String(game.score);
  if (el.len) el.len.textContent = String(game.length);
  if (el.speed) el.speed.textContent = String(game.speedLevel);
  if (el.best) el.best.textContent = String(Math.max(best, game.score));
  if (el.tip) el.tip.textContent = TIPS[game.status] || TIPS.ready;
  if (el.btnPause) {
    const paused = game.status === "paused";
    el.btnPause.textContent = paused ? "继续" : "暂停";
    el.btnPause.setAttribute("aria-pressed", String(paused));
  }
  if (el.record) el.record.hidden = !(newRecord && game.status === "over");
  if (el.finalScore && game.status === "over") el.finalScore.textContent = String(game.score);
}

function syncUi() {
  syncHud();
  syncMuteButton();
  const s = game.status;
  if (s === "over") setOverlay("over");
  else if (s === "paused") setOverlay("paused");
  else if (s === "ready" || newRecord) setOverlay("start");
  else setOverlay(null);
}

function flashScore() {
  if (!el.score) return;
  el.score.classList.remove("flash-score");
  void el.score.offsetWidth;
  el.score.classList.add("flash-score");
}

function flashBoard() {
  const frame = canvas.parentElement;
  if (!frame) return;
  frame.classList.remove("shake");
  void frame.offsetWidth;
  frame.classList.add("shake");
}

function startRun() {
  resetGame(game);
  newRecord = false;
  overAt = null;
  eatFlash = 0;
  acc = 0;
  game.status = "running";
  syncUi();
  draw(performance.now());
  ensureLoop();
  return game;
}

function onPausePress() {
  if (game.status === "ready") { startRun(); return; }
  if (game.status === "over") { startRun(); return; }
  togglePause(game);
  if (game.status === "paused") sfx.pause();
  acc = 0;
  syncUi();
  draw(performance.now());
}

function onMutePress() {
  muted = !muted;
  safeSet(MUTE_KEY, muted ? "0" : "1");
  syncMuteButton();
  if (!muted) sfx.eat();
}

function onTogglePause(snap) {
  if (snap && snap.status === "paused") sfx.pause();
  acc = 0;
  syncUi();
}

function onStatus(status) {
  if (status === "paused" || status === "ready") acc = 0;
  syncUi();
}

function onChange(snap) {
  if (!snap) return;
  if (snap.status === "running" && game.status !== "running") { startRun(); return; }
  if (snap.status === "over") { syncUi(); return; }
  syncUi();
}

function applyStep(snap, prevScore) {
  if (snap.score > prevScore) {
    eatFlash = 1;
    flashScore();
    sfx.eat();
    if (snap.score > best) {
      best = snap.score;
      safeSet(BEST_KEY, String(best));
      newRecord = true;
      sfx.record();
    }
  }
  if (snap.status === "over") {
    overAt = performance.now();
    flashBoard();
    sfx.over();
  }
  syncUi();
}

function spawnFood() {
  return game.food || null;
}

function drawBoard(now) {
  const pulse = 0.5 + 0.5 * Math.sin(now / 260);
  ctx.clearRect(0, 0, CANVAS_SIZE, CANVAS_SIZE);
  ctx.fillStyle = "#060b16";
  ctx.fillRect(0, 0, CANVAS_SIZE, CANVAS_SIZE);
  ctx.strokeStyle = "rgba(38,230,255,0.09)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i += 1) {
    const p = Math.round(i * CELL) + 0.5;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, CANVAS_SIZE); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(CANVAS_SIZE, p); ctx.stroke();
  }
}

function drawFood(now) {
  const food = spawnFood();
  if (!food) return;
  const cx = food.x * CELL + CELL / 2;
  const cy = food.y * CELL + CELL / 2;
  const pulse = 0.5 + 0.5 * Math.sin(now / 220);
  const r = CELL * (0.24 + 0.06 * pulse);
  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, r * 1.9, 0, Math.PI * 2);
  ctx.fillStyle = "rgba(255,62,165,0.16)";
  ctx.fill();
  ctx.shadowColor = "#ff3ea5";
  ctx.shadowBlur = 16 + pulse * 12;
  const grad = ctx.createRadialGradient(cx - r * 0.3, cy - r * 0.3, r * 0.2, cx, cy, r);
  grad.addColorStop(0, "#fff2a8");
  grad.addColorStop(0.55, "#ff6ec7");
  grad.addColorStop(1, "#ff3ea5");
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fillStyle = grad;
  ctx.fill();
  ctx.restore();
}

function drawSnake() {
  const snake = game.snake || [];
  const total = snake.length || 1;
  for (let i = total - 1; i >= 0; i -= 1) {
    const seg = snake[i];
    if (!seg) continue;
    const t = total > 1 ? i / (total - 1) : 0;
    const r = Math.round(38 + (52 - 38) * t);
    const g = Math.round(245 + (230 - 245) * t);
    const b = Math.round(200 + (255 - 200) * t);
    const pad = i === 0 ? 2 : 3;
    ctx.save();
    ctx.shadowColor = "rgba(38,230,255,0.85)";
    ctx.shadowBlur = i === 0 ? 22 : 10;
    ctx.fillStyle = `rgb(${r},${g},${b})`;
    const x = seg.x * CELL + pad;
    const y = seg.y * CELL + pad;
    const size = CELL - pad * 2;
    const rad = i === 0 ? 7 : 5;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x, y, size, size, rad);
    else ctx.rect(x, y, size, size);
    ctx.fill();
    ctx.restore();
    if (i === 0) {
      ctx.save();
      ctx.fillStyle = "rgba(255,255,255,0.92)";
      const d = game.direction || "right";
      const ex = d === "left" ? -1 : d === "right" ? 1 : 0;
      const ey = d === "up" ? -1 : d === "down" ? 1 : 0;
      const bx = seg.x * CELL + CELL / 2 + ex * CELL * 0.16;
      const by = seg.y * CELL + CELL / 2 + ey * CELL * 0.16;
      const px = -ey * CELL * 0.17;
      const py = ex * CELL * 0.17;
      ctx.beginPath();
      ctx.arc(bx + px, by + py, CELL * 0.09, 0, Math.PI * 2);
      ctx.arc(bx - px, by - py, CELL * 0.09, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }
}

function drawScanline(now) {
  const y = (now / 12) % CANVAS_SIZE;
  ctx.save();
  ctx.fillStyle = "rgba(180,235,255,0.055)";
  ctx.fillRect(0, y, CANVAS_SIZE, 2);
  ctx.restore();
}

function drawEatFlash() {
  if (eatFlash <= 0) return;
  ctx.save();
  ctx.globalAlpha = Math.max(0.15, eatFlash * 0.5);
  ctx.strokeStyle = "#fff27a";
  ctx.lineWidth = 6;
  ctx.strokeRect(3, 3, CANVAS_SIZE - 6, CANVAS_SIZE - 6);
  ctx.restore();
}

function draw(now) {
  drawBoard(now);
  drawFood(now);
  drawSnake();
  drawEatFlash();
  drawScanline(now);
  if (game.status === "paused") {
    ctx.save();
    ctx.fillStyle = "rgba(5,7,15,0.55)";
    ctx.fillRect(0, 0, CANVAS_SIZE, CANVAS_SIZE);
    ctx.restore();
  }
}

function loop(ts) {
  rafId = window.requestAnimationFrame(loop);
  const now = typeof ts === "number" ? ts : performance.now();
  if (!lastTs) lastTs = now;
  const dt = Math.min(now - lastTs, 250);
  lastTs = now;
  if (game.status === "running") {
    acc += dt;
    let guard = 0;
    while (acc >= game.intervalMs && game.status === "running" && guard < 6) {
      acc -= game.intervalMs;
      const prevScore = game.score;
      const result = stepGame(game);
      const snap = result && result.game ? result.game : game;
      applyStep(snap, prevScore);
      guard += 1;
    }
  } else {
    acc = 0;
  }
  if (eatFlash > 0) eatFlash = Math.max(0, eatFlash - dt / 320);
  draw(now);
}

function ensureLoop() {
  if (!rafId) rafId = window.requestAnimationFrame(loop);
}

function bindUi() {
  if (el.btnStart) el.btnStart.addEventListener("click", () => { startRun(); });
  if (el.btnRestart) el.btnRestart.addEventListener("click", () => { startRun(); });
  if (el.btnNew) el.btnNew.addEventListener("click", () => { startRun(); });
  if (el.btnResume) el.btnResume.addEventListener("click", () => {
    if (game.status === "paused") { togglePause(game); acc = 0; syncUi(); }
  });
  if (el.btnPause) el.btnPause.addEventListener("click", onPausePress);
  if (el.btnMute) el.btnMute.addEventListener("click", onMutePress);
  const pad = document.getElementById("pad");
  if (pad) {
    const btns = pad.querySelectorAll("[data-dir]");
    for (const btn of btns) {
      btn.addEventListener("click", () => {
        if (game.status === "ready") startRun();
      });
    }
  }
}

function boot() {
  loadStored();
  bindUi();
  mountInput(game, {
    target: window,
    root: document.getElementById("board-area") || canvas.parentElement,
    touchRoot: document.getElementById("pad"),
    onChange,
    onStatus
  });
  syncUi();
  draw(performance.now());
  ensureLoop();
}

boot();
