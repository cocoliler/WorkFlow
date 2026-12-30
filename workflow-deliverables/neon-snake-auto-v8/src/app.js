import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

/* ---------- DOM ---------- */
const $ = (id) => document.getElementById(id);
const canvas = $("board");
const ctx = canvas.getContext("2d");
const boardArea = $("board-area") || canvas.parentElement;
const elScore = $("score");
const elBest = $("best");
const elLen = $("len");
const elSpeed = $("speed");
const elRecord = $("record");
const elTip = $("tip");
const elFinal = $("final-score");
const ovStart = $("ov-start");
const ovPause = $("ov-pause");
const ovOver = $("ov-over");
const btnStart = $("btn-start");
const btnResume = $("btn-resume");
const btnRestart = $("btn-restart");
const btnPause = $("btn-pause");
const btnNew = $("btn-new");
const btnMute = $("btn-mute");
const padRoot = $("pad");

const SIZE = GRID_SIZE;
const CSS = canvas.clientWidth || 640;
const dpr = Math.min(window.devicePixelRatio || 1, 2);
canvas.width = Math.round(CSS * dpr);
canvas.height = Math.round(CSS * dpr);
const CELL = canvas.width / SIZE;

/* ---------- 视图状态（不触碰 core 的 snake / direction / queue） ---------- */
const view = { best: 0, muted: false, flash: 0, eatPulse: 0, newRecord: false };

/* ---------- localStorage：全程 try/catch 降级 ---------- */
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
    window.localStorage.setItem(key, value);
  } catch (err) {
    /* 无痕模式 / 配额受限：静默降级为本次会话生效 */
  }
}

/* ---------- Web Audio API 合成音效 ---------- */
let audioCtx = null;
function getAudio() {
  if (view.muted) return null;
  try {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    if (!audioCtx) audioCtx = new Ctor();
    if (audioCtx.state === "suspended" && audioCtx.resume) audioCtx.resume();
    return audioCtx;
  } catch (err) {
    return null;
  }
}
function tone(freq, dur, type, gain, delay) {
  const ac = getAudio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + (delay || 0);
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gain, t0 + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g);
    g.connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  } catch (err) {
    /* 忽略音频合成失败 */
  }
}
const sfx = {
  eat() { tone(660, 0.09, "square", 0.05, 0); tone(990, 0.08, "square", 0.035, 0.06); },
  pause() { tone(320, 0.14, "sine", 0.06, 0); },
  over() { tone(240, 0.2, "sawtooth", 0.06, 0); tone(150, 0.32, "sawtooth", 0.05, 0.16); },
  record() { tone(880, 0.08, "triangle", 0.05, 0); tone(1180, 0.1, "triangle", 0.05, 0.08); tone(1480, 0.12, "triangle", 0.045, 0.16); }
};

/* ---------- 游戏实例 ---------- */
const game = createGame({ gridSize: SIZE });
view.best = Math.max(0, parseInt(readStore("neon-snake-best", "0"), 10) || 0);
view.muted = readStore("neon-snake-mute", "0") === "1";

let acc = 0;

/* ---------- HUD / overlay 同步 ---------- */
function setTip(text) {
  if (elTip) elTip.textContent = text;
}

function syncOverlays() {
  const status = game.status;
  const show = (el, on) => {
    if (!el) return;
    el.hidden = !on;
    if (el.classList) el.classList.toggle("overlay--hidden", !on);
  };
  show(ovStart, status === "ready");
  show(ovPause, status === "paused");
  show(ovOver, status === "over");
  if (btnPause) {
    btnPause.textContent = status === "running" ? "暂停" : "继续";
    btnPause.setAttribute("aria-pressed", status === "paused" ? "true" : "false");
  }
}

function syncHud() {
  const score = game.score || 0;
  if (elScore) elScore.textContent = String(score);
  if (elLen) elLen.textContent = String(game.length || 4);
  if (elSpeed) elSpeed.textContent = String(game.intervalMs || 160) + "ms";
  if (elBest) elBest.textContent = String(Math.max(view.best, score));
  if (elRecord) {
    elRecord.textContent = view.newRecord ? "新纪录！" : (game.status === "ready" ? "未开局" : "第 " + (game.speedLevel || 1) + " 档");
  }
}

function syncAll() {
  syncHud();
  syncOverlays();
}

function syncMute() {
  if (!btnMute) return;
  btnMute.textContent = view.muted ? "音效：关" : "音效：开";
  btnMute.setAttribute("aria-pressed", view.muted ? "true" : "false");
}

function onChange() { syncAll(); }
function onStatus() { syncAll(); }

/* ---------- 开局 / 重开 ---------- */
function startRun() {
  if (game.status === "ready") {
    game.status = "running";
  } else if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    view.newRecord = false;
  } else if (game.status === "paused") {
    game.status = "running";
  }
  acc = 0;
  syncAll();
  setTip("方向键 / WASD 转向 · 空格或 P 暂停 · R 重开");
}

function restartRun() {
  resetGame(game);
  game.status = "running";
  view.newRecord = false;
  acc = 0;
  syncAll();
  setTip("已重新开始，分数归零。");
}

/* ---------- 输入接线：转向 click 完全由 input.js 负责，本文件不再绑定 ---------- */
mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: padRoot,
  onChange: onChange,
  onStatus: onStatus
});

/* 仅负责 ready 状态自动开局：不触碰转向入队，故一次点击最多入队一次 */
if (padRoot) {
  padRoot.addEventListener("click", function (ev) {
    const node = ev.target;
    const btn = node && node.closest ? node.closest("[data-dir]") : null;
    if (!btn) return;
    if (game.status === "ready") startRun();
  });
}

/* ---------- 6 个行为按钮 ---------- */
if (btnStart) btnStart.addEventListener("click", startRun);
if (btnResume) btnResume.addEventListener("click", function () {
  if (game.status === "paused") {
    togglePause(game);
    acc = 0;
    sfx.pause();
  }
  syncAll();
});
if (btnPause) btnPause.addEventListener("click", function () {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    acc = 0;
    sfx.pause();
    setTip(game.status === "paused" ? "已暂停：空格或 P 继续。" : "继续游戏。");
  }
  syncAll();
});
if (btnRestart) btnRestart.addEventListener("click", restartRun);
if (btnNew) btnNew.addEventListener("click", restartRun);
if (btnMute) btnMute.addEventListener("click", function () {
  view.muted = !view.muted;
  writeStore("neon-snake-mute", view.muted ? "1" : "0");
  syncMute();
  if (!view.muted) sfx.pause();
});

/* ---------- 单步推进：唯一的规则步进入口 ---------- */
function driveStep() {
  const beforeScore = game.score || 0;
  const beforeLen = game.length || 0;
  stepGame(game);

  if ((game.score || 0) > beforeScore) {
    view.eatPulse = 1;
    sfx.eat();
    if (game.score > view.best) {
      view.best = game.score;
      writeStore("neon-snake-best", String(view.best));
      if (!view.newRecord) sfx.record();
      view.newRecord = true;
      setTip("新纪录！本局最高分 " + view.best + " 分。");
    } else {
      setTip("吃到食物 +" + (game.score - beforeScore) + " 分，长度 " + (game.length || beforeLen) + "。");
    }
  }

  if (game.status === "over") {
    sfx.over();
    if (elFinal) elFinal.textContent = String(game.score || 0);
    setTip("游戏结束：本局 " + (game.score || 0) + " 分。按 R 或点「再来一局」。");
  }

  syncAll();
}

/* ---------- 调度：单一 requestAnimationFrame，按 game.intervalMs 到点推进 ---------- */
let rafId = 0;
let lastTs = 0;

function frame(ts) {
  rafId = window.requestAnimationFrame(frame);
  const dt = lastTs ? Math.min(ts - lastTs, 250) : 0;
  lastTs = ts;

  if (game.status === "running") {
    acc += dt;
    const interval = Math.max(50, game.intervalMs || 160);
    let guard = 0;
    while (acc >= interval && guard < 4 && game.status === "running") {
      acc -= interval;
      guard += 1;
      driveStep();
    }
  } else {
    acc = 0; /* 暂停 / 结束 / 待开局：不累计、不推进棋盘 */
  }

  draw(ts);
}

/* ---------- 绘制（只读 game，不修改 snake / direction / queue） ---------- */
function roundRect(x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function draw(ts) {
  const W = canvas.width;
  const H = canvas.height;
  const t = ts || 0;

  ctx.clearRect(0, 0, W, H);

  const bg = ctx.createLinearGradient(0, 0, W, H);
  bg.addColorStop(0, "#050a18");
  bg.addColorStop(0.5, "#070d20");
  bg.addColorStop(1, "#04060f");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);

  // 20×20 网格
  ctx.lineWidth = Math.max(1, CELL * 0.04);
  ctx.strokeStyle = "rgba(35,240,216,0.10)";
  ctx.beginPath();
  for (let i = 0; i <= SIZE; i += 1) {
    const p = Math.round(i * CELL) + 0.5;
    ctx.moveTo(p, 0); ctx.lineTo(p, H);
    ctx.moveTo(0, p); ctx.lineTo(W, p);
  }
  ctx.stroke();

  // 霓虹外框
  ctx.lineWidth = Math.max(2, CELL * 0.12);
  ctx.strokeStyle = "rgba(255,61,240,0.34)";
  ctx.shadowColor = "rgba(255,61,240,0.55)";
  ctx.shadowBlur = CELL * 0.6;
  ctx.strokeRect(0, 0, W, H);
  ctx.shadowBlur = 0;

  // 食物（脉动）
  if (game.food && typeof game.food.x === "number") {
    const pulse = 0.5 + 0.5 * Math.sin(t / 220);
    const fx = game.food.x * CELL + CELL / 2;
    const fy = game.food.y * CELL + CELL / 2;
    const r = CELL * (0.28 + 0.08 * pulse);
    const fg = ctx.createRadialGradient(fx, fy, r * 0.15, fx, fy, r * 2.1);
    fg.addColorStop(0, "rgba(255,255,255,0.96)");
    fg.addColorStop(0.35, "rgba(255,61,240,0.92)");
    fg.addColorStop(1, "rgba(255,61,240,0)");
    ctx.fillStyle = fg;
    ctx.shadowColor = "rgba(255,61,240,0.9)";
    ctx.shadowBlur = CELL * (0.8 + 0.6 * pulse);
    ctx.beginPath();
    ctx.arc(fx, fy, r * 2.1, 0, Math.PI * 2);
    ctx.fill();
    ctx.shadowBlur = 0;
  }

  // 蛇身渐变（蛇头 -> 蛇尾）
  const snake = Array.isArray(game.snake) ? game.snake : [];
  for (let i = snake.length - 1; i >= 0; i -= 1) {
    const seg = snake[i];
    if (!seg) continue;
    const k = snake.length > 1 ? i / (snake.length - 1) : 0;
    const red = Math.round(255 * (0.15 + 0.85 * k));
    const green = Math.round(240 * (1 - 0.55 * k));
    const blue = Math.round(216 * (1 - 0.4 * k));
    ctx.fillStyle = "rgb(" + red + "," + green + "," + blue + ")";
    ctx.shadowColor = i === 0 ? "rgba(35,240,216,0.95)" : "rgba(35,240,216,0.32)";
    ctx.shadowBlur = i === 0 ? CELL * 1.1 : CELL * 0.35;
    roundRect(seg.x * CELL + CELL * 0.1, seg.y * CELL + CELL * 0.1, CELL * 0.8, CELL * 0.8, CELL * (i === 0 ? 0.34 : 0.26));
    ctx.fill();
  }
  ctx.shadowBlur = 0;

  // 蛇头高光 + 眼睛
  const head = snake[0];
  if (head) {
    const hx = head.x * CELL + CELL / 2;
    const hy = head.y * CELL + CELL / 2;
    const off = CELL * 0.2;
    const eye = CELL * 0.1;
    const dir = game.direction || "right";
    const vx = dir === "left" ? -1 : dir === "right" ? 1 : 0;
    const vy = dir === "up" ? -1 : dir === "down" ? 1 : 0;
    ctx.fillStyle = "rgba(255,255,255,0.94)";
    ctx.beginPath();
    ctx.arc(hx + vx * off - vy * off, hy + vy * off + vx * off, eye, 0, Math.PI * 2);
    ctx.arc(hx + vx * off + vy * off, hy + vy * off - vx * off, eye, 0, Math.PI * 2);
    ctx.fill();
  }

  // 吃食物视觉反馈
  if (view.eatPulse > 0.01) {
    view.eatPulse *= 0.9;
    ctx.fillStyle = "rgba(35,240,216," + (0.13 * view.eatPulse).toFixed(3) + ")";
    ctx.fillRect(0, 0, W, H);
  }

  // 新纪录反馈光晕
  if (view.newRecord) {
    ctx.fillStyle = "rgba(255,61,240," + (0.05 + 0.05 * Math.sin(t / 260)).toFixed(3) + ")";
    ctx.fillRect(0, 0, W, H);
  }

  // 轻量扫描线
  ctx.save();
  ctx.globalAlpha = 0.16;
  ctx.fillStyle = "rgba(233,247,255,0.55)";
  const step = Math.max(3, Math.round(CELL * 0.22));
  const shift = Math.round((t / 240) % step);
  ctx.beginPath();
  for (let y = shift; y < H; y += step) ctx.rect(0, y, W, 1);
  ctx.fill();
  ctx.restore();
}

/* ---------- 启动 ---------- */
syncMute();
syncAll();
setTip("按「开始游戏」或方向键即可开局。");
rafId = window.requestAnimationFrame(frame);

window.addEventListener("pagehide", function () {
  if (rafId) window.cancelAnimationFrame(rafId);
  rafId = 0;
});
