import { createGame, stepGame, togglePause, resetGame, GRID_SIZE } from "./core.js";
import { mountInput } from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";

function byId(id) {
  return document.getElementById(id);
}

function readStore(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (err) {
    return null;
  }
}

function writeStore(key, value) {
  try {
    window.localStorage.setItem(key, String(value));
  } catch (err) {
    /* storage unavailable: degrade silently */
  }
}

function init() {
  const canvas = byId("board");
  const boardArea = byId("board-area");
  const pad = byId("pad");
  const elScore = byId("score");
  const elBest = byId("best");
  const elLen = byId("len");
  const elSpeed = byId("speed");
  const elFinal = byId("final-score");
  const elFinalInline = byId("final-score-inline");
  const elRecord = byId("record");
  const elTip = byId("tip");
  const ovStart = byId("ov-start");
  const ovPause = byId("ov-pause");
  const ovOver = byId("ov-over");
  const btnStart = byId("btn-start");
  const btnResume = byId("btn-resume");
  const btnRestart = byId("btn-restart");
  const btnPause = byId("btn-pause");
  const btnNew = byId("btn-new");
  const btnMute = byId("btn-mute");

  const ctx = canvas && canvas.getContext ? canvas.getContext("2d") : null;
  const game = createGame();

  let best = 0;
  {
    const rawBest = readStore(BEST_KEY);
    const parsed = rawBest === null ? 0 : parseInt(rawBest, 10);
    best = Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
  }

  let muted = readStore(MUTE_KEY) === "1";
  let newRecord = false;
  let acc = 0;
  let lastTs = 0;
  let flash = 0;
  let phase = 0;
  let audioCtx = null;
  let lastStatus = game.status;

  /* ---------- audio ---------- */
  function ensureAudio() {
    if (muted) return null;
    try {
      if (!audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return null;
        audioCtx = new AC();
      }
      if (audioCtx.state === "suspended" && audioCtx.resume) audioCtx.resume();
      return audioCtx;
    } catch (err) {
      return null;
    }
  }

  function tone(freq, dur, type, gain, delay) {
    if (muted) return;
    const ac = ensureAudio();
    if (!ac) return;
    try {
      const t0 = ac.currentTime + (delay || 0);
      const osc = ac.createOscillator();
      const amp = ac.createGain();
      osc.type = type || "square";
      osc.frequency.setValueAtTime(freq, t0);
      amp.gain.setValueAtTime(0.0001, t0);
      amp.gain.exponentialRampToValueAtTime(gain || 0.08, t0 + 0.012);
      amp.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
      osc.connect(amp);
      amp.connect(ac.destination);
      osc.start(t0);
      osc.stop(t0 + dur + 0.03);
    } catch (err) {
      /* audio failure must never break the game */
    }
  }

  const sfx = {
    eat: function () {
      tone(760, 0.08, "square", 0.09, 0);
      tone(1140, 0.1, "square", 0.07, 0.06);
    },
    pause: function () {
      tone(360, 0.1, "triangle", 0.08, 0);
    },
    over: function () {
      tone(300, 0.16, "sawtooth", 0.09, 0);
      tone(200, 0.24, "sawtooth", 0.08, 0.12);
    },
    record: function () {
      tone(880, 0.09, "square", 0.08, 0);
      tone(1180, 0.09, "square", 0.08, 0.09);
      tone(1560, 0.14, "square", 0.08, 0.18);
    },
  };

  /* ---------- hud / overlay ---------- */
  function syncHud() {
    if (elScore) elScore.textContent = String(game.score);
    if (elBest) elBest.textContent = String(Math.max(best, game.score));
    if (elLen) elLen.textContent = String(game.length);
    if (elSpeed) elSpeed.textContent = String(game.speedLevel);
    const fs = String(game.score);
    if (elFinal) elFinal.textContent = fs;
    if (elFinalInline) elFinalInline.textContent = fs;
    if (elRecord) {
      const show = newRecord && game.status === "over";
      elRecord.hidden = !show;
      if (show) elRecord.textContent = "新纪录！";
    }
  }

  function showOverlay(node, on) {
    if (!node) return;
    node.hidden = !on;
    if (node.classList) node.classList.toggle("hidden", !on);
  }

  function syncOverlay() {
    const s = game.status;
    showOverlay(ovStart, s === "ready");
    showOverlay(ovPause, s === "paused");
    showOverlay(ovOver, s === "over");
    if (elTip) {
      if (s === "ready") elTip.textContent = "按开始游戏，或用方向键 / WASD 出发";
      else if (s === "paused") elTip.textContent = "已暂停 · 空格 / P 继续";
      else if (s === "over") elTip.textContent = "按 R 或点击重新开始";
      else elTip.textContent = "方向键 / WASD 转向 · 空格暂停 · R 重开";
    }
  }

  function syncMute() {
    writeStore(MUTE_KEY, muted ? "1" : "0");
    if (btnMute) {
      btnMute.setAttribute("aria-pressed", String(muted));
      btnMute.textContent = muted ? "音效：关" : "音效：开";
    }
  }

  function paint() {
    syncHud();
    syncOverlay();
    lastStatus = game.status;
  }

  /* ---------- state machine ---------- */
  function startRun() {
    const st = game.status;
    if (st === "paused") {
      togglePause(game);
    } else if (st === "over") {
      resetGame(game);
      game.status = "running";
      game.queue = [];
      acc = 0;
      lastTs = 0;
      newRecord = false;
    } else if (st === "ready") {
      game.status = "running";
      game.queue = [];
      acc = 0;
      lastTs = 0;
      newRecord = false;
    }
    paint();
  }

  function restartRun() {
    resetGame(game);
    game.status = "running";
    game.queue = [];
    acc = 0;
    lastTs = 0;
    newRecord = false;
    flash = 0;
    paint();
  }

  function handlePauseKey() {
    if (game.status === "running" || game.status === "paused") {
      togglePause(game);
      sfx.pause();
      paint();
      return true;
    }
    return false;
  }

  function commitBest(score) {
    if (score > best) {
      best = score;
      writeStore(BEST_KEY, best);
      return true;
    }
    return false;
  }

  function onStatus(next, prev) {
    if (next === "over") {
      newRecord = commitBest(game.score);
      sfx.over();
      if (newRecord) sfx.record();
      paint();
      return;
    }
    if (next === "paused") {
      if (prev === "running") sfx.pause();
      paint();
      return;
    }
    if (next === "ready") {
      newRecord = false;
      paint();
    }
  }

  function onChange() {
    paint();
  }

  function finishOnce() {
    if (game.status === "over") {
      newRecord = commitBest(game.score);
      paint();
      onStatus("over", "running");
    }
  }

  /* ---------- input ---------- */
  mountInput(game, {
    target: window,
    root: boardArea || (canvas && canvas.parentElement) || document.body,
    touchRoot: pad,
    onChange: onChange,
    onStatus: onStatus,
  });

  if (pad) {
    const padButtons = pad.querySelectorAll("[data-dir]");
    for (let i = 0; i < padButtons.length; i += 1) {
      padButtons[i].addEventListener("click", function () {
        if (game.status === "ready") startRun();
      });
    }
  }

  window.addEventListener("keydown", function (ev) {
    const k = ev.key;
    if (!k) return;
    if (k === " " || k === "Spacebar" || k === "p" || k === "P") {
      ev.preventDefault();
      handlePauseKey();
    } else if (k === "r" || k === "R") {
      ev.preventDefault();
      restartRun();
    } else if (game.status === "ready") {
      if (k === "ArrowUp" || k === "ArrowDown" || k === "ArrowLeft" || k === "ArrowRight") {
        startRun();
      }
    }
  });

  window.addEventListener("pointerdown", function () {
    ensureAudio();
  }, { passive: true });

  /* ---------- buttons ---------- */
  function bind(node, fn) {
    if (!node) return;
    node.addEventListener("click", function (ev) {
      ensureAudio();
      if (node.blur) node.blur();
      fn(ev);
    });
  }

  bind(btnStart, function () {
    startRun();
  });
  bind(btnResume, function () {
    if (game.status === "paused") {
      togglePause(game);
      paint();
    }
  });
  bind(btnPause, function () {
    handlePauseKey();
  });
  bind(btnRestart, function () {
    restartRun();
  });
  bind(btnNew, function () {
    restartRun();
  });
  bind(btnMute, function () {
    muted = !muted;
    if (!muted) ensureAudio();
    syncMute();
  });

  /* ---------- render ---------- */
  function drawBoard() {
    if (!ctx || !canvas) return;
    const W = canvas.width;
    const H = canvas.height;
    const cell = Math.min(W, H) / GRID_SIZE;
    ctx.clearRect(0, 0, W, H);

    const bg = ctx.createLinearGradient(0, 0, W, H);
    bg.addColorStop(0, "#040b16");
    bg.addColorStop(1, "#02060d");
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    ctx.lineWidth = 1;
    ctx.strokeStyle = "rgba(57,246,255,0.10)";
    for (let i = 1; i < GRID_SIZE; i += 1) {
      const p = Math.round(i * cell) + 0.5;
      ctx.beginPath();
      ctx.moveTo(p, 0); ctx.lineTo(p, H);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(0, p); ctx.lineTo(W, p);
      ctx.stroke();
    }

    if (game.food) {
      const fx = game.food.x * cell + cell / 2;
      const fy = game.food.y * cell + cell / 2;
      const pulse = 1 + 0.16 * Math.sin(phase * 0.16);
      const fr = (cell * 0.34) * pulse;
      const glow = ctx.createRadialGradient(fx, fy, 0, fx, fy, fr * 2.4);
      glow.addColorStop(0, "rgba(255,63,216,0.95)");
      glow.addColorStop(0.5, "rgba(255,63,216,0.35)");
      glow.addColorStop(1, "rgba(255,63,216,0)");
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(fx, fy, fr * 2.4, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#ffd6f6";
      ctx.beginPath();
      ctx.arc(fx, fy, fr, 0, Math.PI * 2);
      ctx.fill();
    }

    const snake = game.snake || [];
    const n = snake.length;
    for (let i = n - 1; i >= 0; i -= 1) {
      const seg = snake[i];
      if (!seg) continue;
      const t = n > 1 ? i / (n - 1) : 0;
      const x = seg.x * cell;
      const y = seg.y * cell;
      const pad2 = 1.5;
      const size = cell - pad2 * 2;
      if (i === 0) {
        ctx.save();
        ctx.shadowColor = "#39f6ff";
        ctx.shadowBlur = 18;
        ctx.fillStyle = "#d9fbff";
      } else {
        const r = Math.round(120 + 130 * (1 - t));
        const g = Math.round(246 - 40 * t);
        const b = Math.round(210 + 40 * t);
        ctx.fillStyle = "rgb(" + r + "," + g + "," + b + ")";
      }
      const rad = Math.max(2, size * 0.22);
      const rx = x + pad2;
      const ry = y + pad2;
      ctx.beginPath();
      if (ctx.roundRect) {
        ctx.roundRect(rx, ry, size, size, rad);
      } else {
        ctx.rect(rx, ry, size, size);
      }
      ctx.fill();
      if (i === 0) ctx.restore();
    }

    const sy = (phase * 1.4) % (H + 60) - 30;
    const scan = ctx.createLinearGradient(0, sy - 30, 0, sy + 30);
    scan.addColorStop(0, "rgba(57,246,255,0)");
    scan.addColorStop(0.5, "rgba(57,246,255,0.10)");
    scan.addColorStop(1, "rgba(57,246,255,0)");
    ctx.fillStyle = scan;
    ctx.fillRect(0, sy - 30, W, 60);

    if (flash > 0) {
      ctx.fillStyle = "rgba(255,255,255," + (flash * 0.28).toFixed(3) + ")";
      ctx.fillRect(0, 0, W, H);
    }
  }

  /* ---------- main loop ---------- */
  function frame(ts) {
    if (!lastTs) lastTs = ts;
    let dt = ts - lastTs;
    lastTs = ts;
    if (dt < 0) dt = 0;
    if (dt > 250) dt = 250;

    phase += dt;
    if (flash > 0) {
      flash -= dt / 260;
      if (flash < 0) flash = 0;
    }

    if (game.status === "running") {
      acc += dt;
      let guard = 0;
      while (game.status === "running" && acc >= game.intervalMs && guard < 4) {
        guard += 1;
        acc -= game.intervalMs;
        const step = game.intervalMs;
        const prevScore = game.score;
        stepGame(game, step);
        if (game.score > prevScore) {
          flash = 1;
          sfx.eat();
        }
        if (game.status === "over") {
          acc = 0;
          if (lastStatus !== "over") finishOnce();
          break;
        }
        syncHud();
      }
      if (acc > game.intervalMs * 4) acc = 0;
    } else {
      acc = 0;
    }

    lastStatus = game.status;
    syncHud();
    syncOverlay();
    drawBoard();
    window.requestAnimationFrame(frame);
  }

  /* ---------- boot ---------- */
  syncMute();
  paint();
  drawBoard();

  window.__neonSnake = { game: game };

  window.requestAnimationFrame(frame);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", function () {
    try { init(); } catch (err) { console.error(err); }
  });
} else {
  try { init(); } catch (err) { console.error(err); }
}
