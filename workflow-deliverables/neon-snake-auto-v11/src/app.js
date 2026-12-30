import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";
const PAD_BTNS = [];

function store(k, v) {
  try { window.localStorage.setItem(k, String(v)); } catch (e) { /* 降级：存储不可用 */ }
}

function load(k, d) {
  try {
    const v = window.localStorage.getItem(k);
    return v === null || v === undefined ? d : v;
  } catch (e) { return d; }
}

const el = (id) => document.getElementById(id);
const canvas = el("board");
const ctx = canvas ? canvas.getContext("2d") : null;
const boardArea = el("board-area") || (canvas ? canvas.parentElement : null);
const pad = el("pad");

const ui = {
  score: el("score"),
  best: el("best"),
  len: el("len"),
  speed: el("speed"),
  record: el("record"),
  tip: el("tip"),
  finalScore: el("final-score"),
  overScore: el("over-score"),
  ovStart: el("ov-start"),
  ovPause: el("ov-pause"),
  ovOver: el("ov-over"),
  btnStart: el("btn-start"),
  btnResume: el("btn-resume"),
  btnRestart: el("btn-restart"),
  btnPause: el("btn-pause"),
  btnNew: el("btn-new"),
  btnMute: el("btn-mute"),
  live: el("live-region")
};

const game = createGame();
const rawBest = parseInt(load(BEST_KEY, "0"), 10);
let best = Number.isFinite(rawBest) && rawBest > 0 ? rawBest : 0;
let muted = load(MUTE_KEY, "0") === "1";
let rafId = 0;
let lastFrame = 0;
let acc = 0;
let runBest = 0;
let isRecord = false;
let sound = null;

/* ---------- Web Audio 合成音效（零外部资源） ---------- */
function audioCtx() {
  if (muted) return null;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!sound) sound = new AC();
    if (sound.state === "suspended") sound.resume();
    return sound;
  } catch (e) { return null; }
}

function blip(freq, dur, type, gain, toFreq) {
  const ac = audioCtx();
  if (!ac) return;
  try {
    const t0 = ac.currentTime;
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type || "square";
    osc.frequency.setValueAtTime(freq, t0);
    if (toFreq) osc.frequency.linearRampToValueAtTime(toFreq, t0 + dur);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.linearRampToValueAtTime(gain || 0.06, t0 + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g).connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.03);
  } catch (e) { /* 忽略音频失败 */ }
}

const sfx = {
  eat() { blip(680, 0.09, "square", 0.07, 1180); },
  pause() { blip(340, 0.11, "triangle", 0.06, 220); },
  over() { blip(300, 0.42, "sawtooth", 0.07, 70); },
  record() { blip(880, 0.16, "triangle", 0.07, 1500); setTimeout(() => blip(1320, 0.14, "triangle", 0.05), 90); }
};

/* ---------- HUD / overlay ---------- */
function syncMute() {
  if (!ui.btnMute) return;
  ui.btnMute.textContent = muted ? "音效：关" : "音效：开";
  ui.btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
}

function setTip(text) { if (ui.tip) ui.tip.textContent = text; }

function announce(text) { if (ui.live) ui.live.textContent = text; }

function showOverlay(node) {
  [ui.ovStart, ui.ovPause, ui.ovOver].forEach((n) => {
    if (!n) return;
    n.classList.toggle("hidden", n !== node);
  });
}

function updateHud() {
  if (ui.score) ui.score.textContent = String(game.score);
  if (ui.best) ui.best.textContent = String(best);
  if (ui.len) ui.len.textContent = String(game.length);
  if (ui.speed) ui.speed.textContent = String(game.speedLevel);
  if (ui.record) ui.record.textContent = isRecord ? "新纪录！" : best > 0 ? String(best) : "-";
  if (ui.record) ui.record.classList.toggle("record-pop", isRecord);
  if (ui.finalScore) ui.finalScore.textContent = String(game.status === "over" ? game.score : 0);
  if (ui.overScore) ui.overScore.textContent = String(game.score);
  if (ui.btnPause) {
    ui.btnPause.textContent = game.status === "paused" ? "继续" : "暂停";
    ui.btnPause.disabled = game.status === "over";
  }
}

function syncOverlay() {
  if (game.status === "ready") showOverlay(ui.ovStart);
  else if (game.status === "paused") showOverlay(ui.ovPause);
  else if (game.status === "over") showOverlay(ui.ovOver);
  else showOverlay(null);
}

function padFocusable(on) {
  PAD_BTNS.forEach((b) => { b.disabled = !on; b.setAttribute("aria-disabled", on ? "false" : "true"); });
}

function render() {
  updateHud();
  syncOverlay();
  padFocusable(game.status === "running");
}

/* ---------- 持久化 ---------- */
function commitBest() {
  if (game.score > best) {
    best = game.score;
    store(BEST_KEY, best);
  }
  if (game.score >= best && game.score > 0) runBest = game.score;
}

/* ---------- 状态跃迁 ---------- */
function changed(prevScore) {
  if (game.score !== prevScore) {
    if (game.score > best) {
      best = game.score;
      store(BEST_KEY, best);
      runBest = game.score;
      if (!isRecord) { isRecord = true; sfx.record(); announce("新纪录：" + best + " 分"); }
    } else {
      runBest = Math.max(runBest, game.score);
    }
    sfx.eat();
    if (canvas) {
      canvas.classList.remove("flash");
      void canvas.offsetWidth;
      canvas.classList.add("flash");
    }
  }
  if (game.status === "over") {
    commitBest();
    sfx.over();
    announce("游戏结束，得分 " + game.score + "，最高分 " + best);
  }
  render();
}

function startRun() {
  if (game.status === "ready" || game.status === "paused") { togglePause(game); acc = 0; }
  else if (game.status === "over") { resetGame(game); togglePause(game); acc = 0; isRecord = false; }
  else return;
  render();
}

function pauseRun() {
  if (game.status === "running") { togglePause(game); acc = 0; sfx.pause(); render(); }
  else if (game.status === "paused") { togglePause(game); acc = 0; render(); }
}

function restartRun() {
  resetGame(game);
  acc = 0;
  isRecord = false;
  runBest = 0;
  if (game.status === "ready") togglePause(game);
  render();
}

function toggleMute() {
  muted = !muted;
  store(MUTE_KEY, muted ? "1" : "0");
  syncMute();
  if (!muted) sfx.pause();
}

/* ---------- 主循环：单一 rAF，仅按 intervalMs 推进 ---------- */
function tile() { return canvas.width / GRID_SIZE; }

function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function drawBoard(ts) {
  if (!ctx) return;
  const t = tile();
  const w = canvas.width;
  ctx.clearRect(0, 0, w, w);
  const bg = ctx.createLinearGradient(0, 0, w, w);
  bg.addColorStop(0, "#050916");
  bg.addColorStop(0.5, "#070d1f");
  bg.addColorStop(1, "#04060f");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, w);
  ctx.strokeStyle = "rgba(51,242,255,0.10)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= GRID_SIZE; i += 1) {
    const p = i * t;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, w); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(w, p); ctx.stroke();
  }
  ctx.strokeStyle = "rgba(255,72,208,0.32)";
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, w - 2, w - 2);
  /* 轻量扫描线（prefers-reduced-motion 时静止） */
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const sy = reduced ? w * 0.35 : ((ts || 0) / 6) % w;
  const sg = ctx.createLinearGradient(0, sy - 48, 0, sy + 48);
  sg.addColorStop(0, "rgba(51,242,255,0)");
  sg.addColorStop(0.5, "rgba(51,242,255,0.07)");
  sg.addColorStop(1, "rgba(51,242,255,0)");
  ctx.fillStyle = sg;
  ctx.fillRect(0, sy - 48, w, 96);
}

function drawFood(ts) {
  if (!ctx || !game.food) return;
  const t = tile();
  const pulse = 0.86 + 0.14 * Math.sin((ts || 0) / 220);
  const cx = game.food.x * t + t / 2;
  const cy = game.food.y * t + t / 2;
  ctx.save();
  ctx.shadowColor = "rgba(255,72,208,0.95)";
  ctx.shadowBlur = 16 * pulse;
  ctx.fillStyle = "#ff48d0";
  ctx.beginPath();
  ctx.arc(cx, cy, t * 0.32 * pulse, 0, Math.PI * 2);
  ctx.fill();
  ctx.globalAlpha = 0.55;
  ctx.fillStyle = "#ffd6f4";
  ctx.beginPath();
  ctx.arc(cx - t * 0.09, cy - t * 0.09, t * 0.1 * pulse, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function drawSnake() {
  if (!ctx) return;
  const t = tile();
  const body = game.snake || [];
  const last = Math.max(body.length - 1, 1);
  for (let i = body.length - 1; i >= 0; i -= 1) {
    const seg = body[i];
    const f = i / last;
    const r = 0.28 * t;
    ctx.save();
    const isHead = i === 0;
    const col = isHead
      ? "#eaffff"
      : `rgb(${Math.round(51 + 160 * (1 - f))},${Math.round(242 - 130 * f)},${Math.round(255 - 10 * f)})`;
    ctx.shadowColor = isHead ? "rgba(51,242,255,0.95)" : `rgba(51,242,255,${0.55 - f * 0.3})`;
    ctx.shadowBlur = isHead ? 20 : 12 - f * 6;
    ctx.fillStyle = col;
    roundRect(seg.x * t + 2, seg.y * t + 2, t - 4, t - 4, r);
    ctx.fill();
    if (isHead) {
      ctx.fillStyle = "#04222a";
      const d = game.direction || "right";
      const ox = d === "left" ? -t * 0.16 : d === "right" ? t * 0.16 : 0;
      const oy = d === "up" ? -t * 0.16 : d === "down" ? t * 0.16 : 0;
      const px = seg.x * t + t / 2 + ox;
      const py = seg.y * t + t / 2 + oy;
      const sx = d === "left" || d === "right" ? 0 : t * 0.17;
      const sy = d === "up" || d === "down" ? 0 : t * 0.17;
      ctx.beginPath(); ctx.arc(px + sx, py + sy, t * 0.07, 0, Math.PI * 2); ctx.fill();
      ctx.beginPath(); ctx.arc(px - sx, py - sy, t * 0.07, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }
}

function draw(ts) {
  drawBoard(ts);
  drawFood(ts);
  drawSnake();
}

function frame(ts) {
  rafId = window.requestAnimationFrame(frame);
  if (!lastFrame) lastFrame = ts;
  let dt = ts - lastFrame;
  lastFrame = ts;
  if (dt < 0) dt = 0;
  if (dt > 250) dt = 250;
  if (game.status === "running") {
    acc += dt;
    const step = Math.max(game.intervalMs || 160, 16);
    let guard = 0;
    while (acc >= step && guard < 4) {
      guard += 1;
      acc -= step;
      const before = game.score;
      stepGame(game);
      changed(before);
      if (game.status !== "running") { acc = 0; break; }
    }
  } else {
    acc = 0;
  }
  draw(ts);
}

/* ---------- 输入接线：完全交给 input.js ---------- */
mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: pad,
  onChange: () => { render(); },
  onStatus: () => { render(); }
});

/* 方向感知的目标控制；input.js 已绑定方向键，此处只做按钮级接线 */
if (pad) {
  const nodes = pad.querySelectorAll("[data-dir]");
  for (let i = 0; i < nodes.length; i += 1) PAD_BTNS.push(nodes[i]);
  pad.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-dir]") : null;
    if (!btn || !pad.contains(btn)) return;
    if (game.status === "ready" || game.status === "paused") {
      togglePause(game);
      acc = 0;
      render();
    }
  });
}

if (ui.btnStart) ui.btnStart.addEventListener("click", startRun);
if (ui.btnResume) ui.btnResume.addEventListener("click", () => { if (game.status === "paused") { togglePause(game); acc = 0; render(); } });
if (ui.btnRestart) ui.btnRestart.addEventListener("click", restartRun);
if (ui.btnPause) ui.btnPause.addEventListener("click", pauseRun);
if (ui.btnNew) ui.btnNew.addEventListener("click", restartRun);
if (ui.btnMute) ui.btnMute.addEventListener("click", toggleMute);

window.addEventListener("blur", () => { if (game.status === "running") pauseRun(); });

syncMute();
render();
lastFrame = 0;
rafId = window.requestAnimationFrame(frame);

/* 供调试与验收观察使用（不参与规则推进） */
window.__neonSnake = { game, rafId: () => rafId };
