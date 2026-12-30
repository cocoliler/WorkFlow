import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

let best = 0;
let muted = false;
let newRecord = false;
let flash = 0;
let lastFlash = 0;

const game = createGame();

const canvas = document.getElementById("board");
const ctx = canvas ? canvas.getContext("2d") : null;
const boardArea = document.getElementById("board-area") || (canvas && canvas.parentElement);
const pad = document.getElementById("pad");
const elScore = document.getElementById("score");
const elBest = document.getElementById("best");
const elLen = document.getElementById("len");
const elSpeed = document.getElementById("speed");
const elRecord = document.getElementById("record");
const elTip = document.getElementById("tip");
const elFinal = document.getElementById("final-score");
const elFinalInline = document.getElementById("final-score-inline");
const ovStart = document.getElementById("ov-start");
const ovPause = document.getElementById("ov-pause");
const ovOver = document.getElementById("ov-over");
const btnStart = document.getElementById("btn-start");
const btnResume = document.getElementById("btn-resume");
const btnRestart = document.getElementById("btn-restart");
const btnPause = document.getElementById("btn-pause");
const btnNew = document.getElementById("btn-new");
const btnMute = document.getElementById("btn-mute");

function safeRead(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (err) {
    return null;
  }
}
function safeWrite(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch (err) {
    /* storage unavailable */
  }
}

best = Number(safeRead(BEST_KEY)) || 0;
muted = safeRead(MUTE_KEY) === "1";

/* ---------- Web Audio —— 合成音效 ---------- */
let audioCtx = null;
function ensureAudio() {
  if (muted) return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  try {
    if (!audioCtx) audioCtx = new AC();
    if (audioCtx.state === "suspended") audioCtx.resume();
  } catch (err) {
    return null;
  }
  return audioCtx;
}
function tone(freq, dur, type, gainPeak, delay) {
  const ac = ensureAudio();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + (delay || 0);
    const osc = ac.createOscillator();
    const g = ac.createGain();
    osc.type = type || "sine";
    osc.frequency.setValueAtTime(freq, t0);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(gainPeak || 0.12, t0 + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g);
    g.connect(ac.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  } catch (err) {
    /* ignore */
  }
}
const sfx = {
  eat() {
    tone(660, 0.12, "square", 0.09);
    tone(990, 0.14, "square", 0.07, 0.06);
  },
  pause() {
    tone(360, 0.14, "triangle", 0.09);
  },
  over() {
    tone(300, 0.2, "sawtooth", 0.11);
    tone(200, 0.24, "sawtooth", 0.1, 0.12);
    tone(120, 0.34, "sawtooth", 0.1, 0.26);
  },
  record() {
    tone(720, 0.12, "square", 0.08);
    tone(960, 0.12, "square", 0.08, 0.1);
    tone(1280, 0.18, "square", 0.08, 0.2);
  },
};

/* ---------- 状态 / 队列工具 ---------- */
const OPPOSITE = { up: "down", down: "up", left: "right", right: "left" };
const VECTOR = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };

function clearQueue() {
  if (Array.isArray(game.queue)) game.queue.length = 0;
  else game.queue = [];
}

function startRun() {
  ensureAudio();
  newRecord = false;
  flash = 0;
  if (game.status === "over") {
    resetGame(game);
    game.status = "running";
    clearQueue();
  } else if (game.status === "paused") {
    togglePause(game);
    if (game.status === "ready") game.status = "running";
    clearQueue();
  } else {
    game.status = "running";
    clearQueue();
  }
  lastTime = 0;
  acc = 0;
  updateHud();
  syncOverlay();
}

function restartRun() {
  ensureAudio();
  newRecord = false;
  flash = 0;
  resetGame(game);
  game.status = "running";
  clearQueue();
  lastTime = 0;
  acc = 0;
  updateHud();
  syncOverlay();
}

function endRun() {
  newRecord = false;
  if (game.score > best) {
    newRecord = true;
    best = game.score;
    safeWrite(BEST_KEY, String(best));
  }
  syncOverlay();
  sfx.over();
  if (newRecord) sfx.record();
}

function afterChange(info) {
  if (!info || !info.reason) {
    updateHud();
    return;
  }
  if (info.reason === "paused") {
    clearQueue();
    updateHud();
    syncOverlay();
    sfx.pause();
  } else if (info.reason === "resumed") {
    updateHud();
    syncOverlay();
    sfx.pause();
  } else if (info.reason === "reset") {
    newRecord = false;
    flash = 0;
    lastTime = 0;
    acc = 0;
    updateHud();
    syncOverlay();
  } else {
    updateHud();
    syncOverlay();
  }
}

/* ---------- UI 同步 ---------- */
function updateHud() {
  if (elScore) elScore.textContent = String(game.score);
  if (elBest) elBest.textContent = String(best);
  if (elLen) elLen.textContent = String(game.length);
  if (elSpeed) elSpeed.textContent = "Lv." + String(game.speedLevel || 1);
  if (elFinal) elFinal.textContent = String(game.score);
  if (elFinalInline) elFinalInline.textContent = String(game.score);
}

function showOverlay(node, on) {
  if (!node) return;
  node.hidden = !on;
  node.classList.toggle("hidden", !on);
  node.style.display = on ? "flex" : "none";
}

function syncOverlay() {
  const st = game.status;
  showOverlay(ovStart, st === "ready");
  showOverlay(ovPause, st === "paused");
  showOverlay(ovOver, st === "over");
  if (elFinal) elFinal.textContent = String(game.score);
  if (elFinalInline) elFinalInline.textContent = String(game.score);
  if (elRecord) {
    if (st === "over" && newRecord) {
      elRecord.hidden = false;
      elRecord.classList.remove("hidden");
      elRecord.textContent = "新纪录！";
    } else {
      elRecord.hidden = true;
      elRecord.classList.add("hidden");
    }
  }
  if (elTip) {
    if (st === "ready") elTip.textContent = "按方向键或点击开始";
    else if (st === "paused") elTip.textContent = "已暂停";
    else if (st === "over") elTip.textContent = "游戏结束";
    else elTip.textContent = "方向键 / WASD 控制";
  }
}

function syncMute() {
  if (btnMute) {
    btnMute.setAttribute("aria-pressed", muted ? "true" : "false");
    btnMute.textContent = muted ? "静音：开" : "音效：开";
  }
}

/* ---------- 渲染 ---------- */
function drawBoard() {
  if (!ctx || !canvas) return;
  const W = canvas.width;
  const H = canvas.height;
  const gs = (game.gridSize || GRID_SIZE);
  const cell = W / gs;

  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#0a0a1a";
  ctx.fillRect(0, 0, W, H);

  // 棋盘格
  for (let y = 0; y < gs; y++) {
    for (let x = 0; x < gs; x++) {
      if ((x + y) % 2 === 0) {
        ctx.fillStyle = "rgba(120, 90, 255, 0.06)";
        ctx.fillRect(x * cell, y * cell, cell, cell);
      }
    }
  }

  // 食物（脉动）
  if (game.food) {
    const t = (typeof performance !== "undefined" ? performance.now() : Date.now()) / 1000;
    const pulse = 0.75 + 0.25 * Math.sin(t * 6);
    const cx = game.food.x * cell + cell / 2;
    const cy = game.food.y * cell + cell / 2;
    const r = (cell * 0.32) * pulse;
    ctx.save();
    ctx.shadowColor = "#ff4fa3";
    ctx.shadowBlur = 18;
    ctx.fillStyle = "#ff4fa3";
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  // 蛇身（渐变 + 发光）
  const snake = game.snake || [];
  for (let i = snake.length - 1; i >= 0; i--) {
    const seg = snake[i];
    const px = seg.x * cell;
    const py = seg.y * cell;
    if (i === 0) {
      ctx.save();
      ctx.shadowColor = "#5effd0";
      ctx.shadowBlur = 24;
      ctx.fillStyle = "#5effd0";
      ctx.fillRect(px + 2, py + 2, cell - 4, cell - 4);
      ctx.restore();
    } else {
      const ratio = i / Math.max(snake.length, 1);
      const r = Math.round(60 + ratio * 120);
      const g = Math.round(90 + ratio * 50);
      const b = Math.round(255 - ratio * 100);
      ctx.fillStyle = "rgb(" + r + "," + g + "," + b + ")";
      ctx.fillRect(px + 3, py + 3, cell - 6, cell - 6);
    }
  }

  // 扫描线
  ctx.save();
  ctx.globalAlpha = 0.05;
  ctx.fillStyle = "#ffffff";
  for (let y = 0; y < H; y += 4) {
    ctx.fillRect(0, y, W, 1);
  }
  ctx.restore();

  // 进食闪光
  if (flash > 0) {
    ctx.save();
    ctx.globalAlpha = Math.min(flash, 1) * 0.18;
    ctx.fillStyle = "#5effd0";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }
}

/* ---------- 调度（统一毫秒） ---------- */
let lastTime = 0;
let acc = 0;
const MAX_FRAME_MS = 250;

function frame(ts) {
  if (!lastTime) lastTime = ts;
  let dt = ts - lastTime;
  lastTime = ts;
  if (dt < 0) dt = 0;
  if (dt > MAX_FRAME_MS) dt = MAX_FRAME_MS;

  if (flash > 0) {
    const decay = (dt / 1000) * 2.2;
    flash = Math.max(0, flash - decay);
  }

  if (game.status === "running") {
    acc += dt;
    const step = game.intervalMs;
    let guard = 0;
    while (acc >= step && game.status === "running" && guard < 4) {
      const prevStatus = game.status;
      const prevScore = game.score;
      stepGame(game, step);
      acc -= step;
      guard++;
      if (game.status === "running" && game.score > prevScore) {
        sfx.eat();
        flash = 1;
      }
      if (game.status === "over" && prevStatus === "running") {
        endRun();
      }
    }
    if (game.status !== "running") acc = 0;
  } else {
    acc = 0;
  }

  updateHud();
  syncOverlay();
  drawBoard();
  window.requestAnimationFrame(frame);
}

/* ---------- 事件绑定 ---------- */
function bindClick(node, fn) {
  if (node) node.addEventListener("click", fn);
}

bindClick(btnStart, startRun);
bindClick(btnResume, function () {
  if (game.status === "paused") {
    ensureAudio();
    togglePause(game);
    clearQueue();
    updateHud();
    syncOverlay();
    sfx.pause();
  }
});
bindClick(btnPause, function () {
  if (game.status === "running" || game.status === "paused") {
    togglePause(game);
    if (game.status === "paused") clearQueue();
    updateHud();
    syncOverlay();
    sfx.pause();
  }
});
bindClick(btnRestart, restartRun);
bindClick(btnNew, restartRun);
bindClick(btnMute, function () {
  ensureAudio();
  muted = !muted;
  safeWrite(MUTE_KEY, muted ? "1" : "0");
  syncMute();
});

// 触摸键在 ready 状态自动开局：仅调用 startRun（不重复绑定 direction）
if (pad) {
  const touchBtns = pad.querySelectorAll("[data-dir]");
  touchBtns.forEach(function (b) {
    b.addEventListener("click", function () {
      if (game.status === "ready") startRun();
    });
  });
}

/* ---------- 输入接线 ---------- */
mountInput(game, {
  target: window,
  root: boardArea,
  touchRoot: pad,
  onChange: afterChange,
  onStatus: function (status, prev) {
    if (status === "paused") {
      clearQueue();
      updateHud();
      syncOverlay();
      sfx.pause();
    } else if (status === "resumed") {
      clearQueue();
      updateHud();
      syncOverlay();
      sfx.pause();
    } else if (status === "over") {
      if (prev === "running") {
        endRun();
      } else {
        syncOverlay();
      }
    } else if (status === "ready") {
      newRecord = false;
      flash = 0;
      lastTime = 0;
      acc = 0;
      updateHud();
      syncOverlay();
    } else {
      updateHud();
      syncOverlay();
    }
  },
});

/* ---------- 初始化 ---------- */
syncMute();
updateHud();
syncOverlay();
drawBoard();
lastTime = 0;
acc = 0;
window.requestAnimationFrame(frame);

window.__neonSnake = { game: game };
window.__neonSnake = { game: game };
