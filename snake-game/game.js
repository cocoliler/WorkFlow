(function startSnakeGame() {
  "use strict";

  const core = window.SnakeCore;
  const canvas = document.getElementById("game-canvas");
  const context = canvas.getContext("2d");

  const elements = {
    canvasWrap: document.getElementById("canvas-wrap"),
    overlay: document.getElementById("game-overlay"),
    overlayKicker: document.getElementById("overlay-kicker"),
    overlayTitle: document.getElementById("overlay-title"),
    overlayCopy: document.getElementById("overlay-copy"),
    overlayAction: document.getElementById("overlay-action"),
    overlayActionLabel: document.getElementById("overlay-action-label"),
    statusPill: document.getElementById("status-pill"),
    statusLabel: document.getElementById("status-label"),
    score: document.getElementById("score-value"),
    best: document.getElementById("best-value"),
    length: document.getElementById("length-value"),
    speed: document.getElementById("speed-value"),
    pauseButton: document.getElementById("pause-button"),
    pauseButtonLabel: document.getElementById("pause-button-label"),
    restartButton: document.getElementById("restart-button"),
    soundToggle: document.getElementById("sound-toggle"),
    soundLabel: document.getElementById("sound-label"),
  };

  const KEY_DIRECTIONS = {
    ArrowUp: "up",
    w: "up",
    W: "up",
    ArrowDown: "down",
    s: "down",
    S: "down",
    ArrowLeft: "left",
    a: "left",
    A: "left",
    ArrowRight: "right",
    d: "right",
    D: "right",
  };

  const state = core.createInitialState();
  let phase = "ready";
  let bestScore = readBestScore();
  let soundEnabled = true;
  let audioContext = null;
  let lastFrameTime = performance.now();
  let accumulator = 0;
  let canvasSize = 0;
  let pixelRatio = 1;
  let activeTouch = null;

  function readBestScore() {
    try {
      const stored = Number.parseInt(window.localStorage.getItem("snake-club-best"), 10);
      return Number.isFinite(stored) && stored > 0 ? stored : 0;
    } catch (error) {
      return 0;
    }
  }

  function saveBestScore() {
    try {
      window.localStorage.setItem("snake-club-best", String(bestScore));
    } catch (error) {
      // The game remains fully playable when storage is unavailable.
    }
  }

  function updateBestScore() {
    if (state.score > bestScore) {
      bestScore = state.score;
      saveBestScore();
    }
  }

  function tickInterval() {
    return Math.max(82, 180 - state.score * 5);
  }

  function currentSpeed() {
    return (180 / tickInterval()).toFixed(1);
  }

  function formatScore(value) {
    return String(value).padStart(2, "0");
  }

  function setPhase(nextPhase) {
    phase = nextPhase;
    accumulator = 0;
    lastFrameTime = performance.now();
    updateInterface();
  }

  function beginGame() {
    if (phase === "ready") {
      ensureAudioContext();
      setPhase("running");
    }
  }

  function restartGame(autoStart = true) {
    core.resetState(state);
    accumulator = 0;
    lastFrameTime = performance.now();
    setPhase(autoStart ? "running" : "ready");
  }

  function pauseGame() {
    if (phase === "running") {
      setPhase("paused");
    }
  }

  function resumeGame() {
    if (phase === "paused") {
      setPhase("running");
    }
  }

  function togglePause() {
    if (phase === "running") {
      pauseGame();
    } else if (phase === "paused") {
      resumeGame();
    } else if (phase === "ready") {
      beginGame();
    } else {
      restartGame(true);
    }
  }

  function activateOverlayAction() {
    if (phase === "ready") {
      beginGame();
    } else if (phase === "paused") {
      resumeGame();
    } else {
      restartGame(true);
    }
  }

  function finishGame(result) {
    updateBestScore();
    setPhase(result.event === "won" ? "won" : "gameover");
    playSound(result.event === "won" ? "win" : "collision");
  }

  function handleDirection(direction, button) {
    if (button) {
      flashButton(button);
    }

    if (phase === "gameover" || phase === "won") {
      restartGame(true);
    } else if (phase === "ready") {
      beginGame();
    } else if (phase === "paused") {
      resumeGame();
    }

    core.turn(state, direction);
  }

  function flashButton(button) {
    button.classList.add("is-pressed");
    window.setTimeout(() => button.classList.remove("is-pressed"), 120);
  }

  function showOverlay(kicker, title, copy, actionLabel) {
    elements.overlay.hidden = false;
    elements.overlayKicker.textContent = kicker;
    elements.overlayTitle.textContent = title;
    elements.overlayCopy.textContent = copy;
    elements.overlayActionLabel.textContent = actionLabel;
  }

  function updateInterface() {
    const phaseDetails = {
      ready: { label: "等待开始", kicker: "READY?", title: "准备好了吗？", copy: "吃掉第一个果实，保持移动。", action: "开始游戏" },
      running: { label: "游戏进行中" },
      paused: { label: "游戏已暂停", kicker: "PAUSED", title: "先歇一小会儿", copy: "按空格键或点击下方按钮继续。", action: "继续游戏" },
      gameover: {
        label: "本局结束",
        kicker: "GAME OVER",
        title: state.collision === "self" ? "撞到自己了" : "撞到墙壁了",
        copy: `本局得到 ${state.score} 分，整理一下节奏再试一次。`,
        action: "再来一局",
      },
      won: {
        label: "满格通关",
        kicker: "BOARD CLEARED",
        title: "棋盘已占满！",
        copy: `太厉害了，你用 ${state.score} 分完成了满格挑战。`,
        action: "再玩一次",
      },
    };

    const details = phaseDetails[phase];
    elements.statusPill.dataset.phase = phase;
    elements.canvasWrap.dataset.phase = phase;
    elements.statusLabel.textContent = details.label;
    elements.score.textContent = formatScore(state.score);
    elements.best.textContent = formatScore(bestScore);
    elements.length.textContent = String(state.snake.length);
    elements.speed.textContent = currentSpeed();
    elements.pauseButtonLabel.textContent = phase === "running" ? "暂停" : phase === "paused" ? "继续" : phase === "ready" ? "开始" : "再来一局";
    canvas.setAttribute(
      "aria-label",
      `贪吃蛇棋盘，蛇身长度 ${state.snake.length}，当前得分 ${state.score}`,
    );

    if (phase === "running") {
      elements.overlay.hidden = true;
      if (document.activeElement === elements.overlayAction) {
        elements.overlayAction.blur();
      }
    } else {
      showOverlay(details.kicker, details.title, details.copy, details.action);
    }
  }

  function processFrame(now) {
    const elapsed = Math.min(100, Math.max(0, now - lastFrameTime));
    lastFrameTime = now;

    if (phase === "running") {
      accumulator += elapsed;
      let processedTicks = 0;

      while (phase === "running" && accumulator >= tickInterval() && processedTicks < 4) {
        accumulator -= tickInterval();
        processedTicks += 1;
        const result = core.tick(state);

        if (result.event === "ate") {
          updateBestScore();
          playSound("eat");
          updateInterface();
        } else if (result.event === "collision" || result.event === "won") {
          finishGame(result);
        }
      }
    }

    drawBoard(now);
    window.requestAnimationFrame(processFrame);
  }

  function resizeCanvasIfNeeded() {
    const bounds = canvas.getBoundingClientRect();
    const nextSize = Math.max(1, Math.floor(Math.min(bounds.width, bounds.height)));
    const nextPixelRatio = Math.min(window.devicePixelRatio || 1, 2);
    const backingSize = Math.round(nextSize * nextPixelRatio);

    if (canvas.width !== backingSize || canvas.height !== backingSize) {
      canvas.width = backingSize;
      canvas.height = backingSize;
    }

    canvasSize = nextSize;
    pixelRatio = nextPixelRatio;
  }

  function roundedRectPath(ctx, x, y, width, height, radius) {
    const safeRadius = Math.min(radius, width / 2, height / 2);
    ctx.beginPath();
    ctx.moveTo(x + safeRadius, y);
    ctx.arcTo(x + width, y, x + width, y + height, safeRadius);
    ctx.arcTo(x + width, y + height, x, y + height, safeRadius);
    ctx.arcTo(x, y + height, x, y, safeRadius);
    ctx.arcTo(x, y, x + width, y, safeRadius);
    ctx.closePath();
  }

  function mixColor(from, to, amount) {
    const start = [Number.parseInt(from.slice(1, 3), 16), Number.parseInt(from.slice(3, 5), 16), Number.parseInt(from.slice(5, 7), 16)];
    const end = [Number.parseInt(to.slice(1, 3), 16), Number.parseInt(to.slice(3, 5), 16), Number.parseInt(to.slice(5, 7), 16)];
    const values = start.map((value, index) => Math.round(value + (end[index] - value) * amount));
    return `rgb(${values[0]}, ${values[1]}, ${values[2]})`;
  }

  function drawBoard(now) {
    resizeCanvasIfNeeded();
    const size = canvasSize;
    const cell = size / state.columns;

    context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
    context.clearRect(0, 0, size, size);

    const boardGradient = context.createLinearGradient(0, 0, size, size);
    boardGradient.addColorStop(0, "#0e3231");
    boardGradient.addColorStop(1, "#092526");
    context.fillStyle = boardGradient;
    context.fillRect(0, 0, size, size);

    for (let y = 0; y < state.rows; y += 1) {
      for (let x = 0; x < state.columns; x += 1) {
        if ((x + y) % 2 === 0) {
          context.fillStyle = "rgba(255, 255, 255, 0.018)";
          context.fillRect(x * cell, y * cell, cell, cell);
        }
      }
    }

    context.strokeStyle = "rgba(206, 242, 216, 0.045)";
    context.lineWidth = 1;
    for (let index = 1; index < state.columns; index += 1) {
      const position = Math.round(index * cell) + 0.5;
      context.beginPath();
      context.moveTo(position, 0);
      context.lineTo(position, size);
      context.stroke();
      context.beginPath();
      context.moveTo(0, position);
      context.lineTo(size, position);
      context.stroke();
    }

    if (state.food) {
      drawFood(state.food, cell, now);
    }

    drawSnake(cell);
  }

  function drawFood(food, cell, now) {
    const centerX = (food.x + 0.5) * cell;
    const centerY = (food.y + 0.5) * cell;
    const pulse = 1 + Math.sin(now / 210) * 0.045;
    const radius = cell * 0.24 * pulse;

    context.save();
    context.shadowColor = "rgba(255, 105, 73, 0.55)";
    context.shadowBlur = cell * 0.55;
    context.fillStyle = "#ff6949";
    context.beginPath();
    context.arc(centerX, centerY + cell * 0.025, radius, 0, Math.PI * 2);
    context.fill();
    context.restore();

    context.fillStyle = "rgba(255, 255, 255, 0.62)";
    context.beginPath();
    context.arc(centerX - radius * 0.34, centerY - radius * 0.34, radius * 0.2, 0, Math.PI * 2);
    context.fill();

    context.strokeStyle = "#5cba61";
    context.lineWidth = Math.max(2, cell * 0.07);
    context.lineCap = "round";
    context.beginPath();
    context.moveTo(centerX + radius * 0.1, centerY - radius * 0.78);
    context.quadraticCurveTo(centerX + radius * 0.36, centerY - radius * 1.22, centerX + radius * 0.86, centerY - radius * 0.92);
    context.stroke();
  }

  function drawSnake(cell) {
    const snake = state.snake;

    context.save();
    context.lineCap = "round";
    context.lineJoin = "round";
    context.strokeStyle = "#49b877";
    context.lineWidth = cell * 0.38;

    for (let index = snake.length - 1; index > 0; index -= 1) {
      const front = snake[index - 1];
      const back = snake[index];
      if (Math.abs(front.x - back.x) + Math.abs(front.y - back.y) === 1) {
        context.beginPath();
        context.moveTo((front.x + 0.5) * cell, (front.y + 0.5) * cell);
        context.lineTo((back.x + 0.5) * cell, (back.y + 0.5) * cell);
        context.stroke();
      }
    }

    for (let index = snake.length - 1; index >= 0; index -= 1) {
      const segment = snake[index];
      const progress = snake.length === 1 ? 0 : index / (snake.length - 1);
      const color = progress < 0.55
        ? mixColor("#9dea62", "#45b978", progress / 0.55)
        : mixColor("#45b978", "#218b73", (progress - 0.55) / 0.45);
      const inset = cell * (index === 0 ? 0.105 : 0.125);
      const x = segment.x * cell + inset;
      const y = segment.y * cell + inset;
      const segmentSize = cell - inset * 2;

      context.save();
      if (index === 0) {
        context.shadowColor = "rgba(157, 234, 98, 0.42)";
        context.shadowBlur = cell * 0.34;
      }
      context.fillStyle = color;
      roundedRectPath(context, x, y, segmentSize, segmentSize, cell * 0.2);
      context.fill();
      context.restore();

      context.fillStyle = "rgba(255, 255, 255, 0.11)";
      roundedRectPath(
        context,
        x + segmentSize * 0.16,
        y + segmentSize * 0.12,
        segmentSize * 0.68,
        segmentSize * 0.25,
        cell * 0.09,
      );
      context.fill();
    }

    drawSnakeEyes(snake[0], cell);
  }

  function drawSnakeEyes(head, cell) {
    const direction = state.direction;
    const side = { x: -direction.y, y: direction.x };
    const centerX = (head.x + 0.5) * cell;
    const centerY = (head.y + 0.5) * cell;
    const forwardOffset = cell * 0.15;
    const sideOffset = cell * 0.16;
    const eyeRadius = cell * 0.074;
    const pupilRadius = cell * 0.034;

    [-1, 1].forEach((sideSign) => {
      const eyeX = centerX + direction.x * forwardOffset + side.x * sideOffset * sideSign;
      const eyeY = centerY + direction.y * forwardOffset + side.y * sideOffset * sideSign;

      context.fillStyle = "#f7fff1";
      context.beginPath();
      context.arc(eyeX, eyeY, eyeRadius, 0, Math.PI * 2);
      context.fill();

      context.fillStyle = "#123a36";
      context.beginPath();
      context.arc(
        eyeX + direction.x * cell * 0.024,
        eyeY + direction.y * cell * 0.024,
        pupilRadius,
        0,
        Math.PI * 2,
      );
      context.fill();
    });
  }

  function ensureAudioContext() {
    if (!soundEnabled) {
      return null;
    }

    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) {
      return null;
    }

    if (!audioContext) {
      audioContext = new AudioContextClass();
    }

    if (audioContext.state === "suspended") {
      audioContext.resume();
    }

    return audioContext;
  }

  function playSingleTone(audio, frequency, start, duration, type, volume) {
    const oscillator = audio.createOscillator();
    const gain = audio.createGain();
    oscillator.type = type;
    oscillator.frequency.setValueAtTime(frequency, start);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(volume, start + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    oscillator.connect(gain);
    gain.connect(audio.destination);
    oscillator.start(start);
    oscillator.stop(start + duration + 0.02);
  }

  function playSound(kind) {
    const audio = ensureAudioContext();
    if (!audio) {
      return;
    }

    const now = audio.currentTime;
    if (kind === "eat") {
      playSingleTone(audio, 520, now, 0.09, "sine", 0.045);
      playSingleTone(audio, 740, now + 0.06, 0.11, "sine", 0.04);
    } else if (kind === "collision") {
      playSingleTone(audio, 210, now, 0.16, "sawtooth", 0.035);
      playSingleTone(audio, 145, now + 0.1, 0.22, "triangle", 0.035);
    } else if (kind === "win") {
      [523, 659, 784].forEach((frequency, index) => {
        playSingleTone(audio, frequency, now + index * 0.11, 0.2, "sine", 0.04);
      });
    }
  }

  function handleKeydown(event) {
    const activeElement = document.activeElement;
    const isButtonFocused = activeElement && activeElement.tagName === "BUTTON";
    const key = event.key;

    if (KEY_DIRECTIONS[key]) {
      event.preventDefault();
      handleDirection(KEY_DIRECTIONS[key]);
      return;
    }

    if ((key === " " || key === "Spacebar") && !isButtonFocused) {
      event.preventDefault();
      togglePause();
      return;
    }

    if ((key === "r" || key === "R") && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      restartGame(true);
      return;
    }

    if ((key === "p" || key === "P") && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      if (phase === "running") {
        pauseGame();
      } else if (phase === "paused") {
        resumeGame();
      }
    }
  }

  function handlePointerDown(event) {
    if (event.pointerType === "mouse") {
      return;
    }

    activeTouch = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
    };

    try {
      canvas.setPointerCapture(event.pointerId);
    } catch (error) {
      // Synthetic pointer events do not own a capture target.
    }
  }

  function handlePointerUp(event) {
    if (!activeTouch || activeTouch.id !== event.pointerId) {
      return;
    }

    const deltaX = event.clientX - activeTouch.x;
    const deltaY = event.clientY - activeTouch.y;
    activeTouch = null;

    if (Math.max(Math.abs(deltaX), Math.abs(deltaY)) < 24) {
      return;
    }

    const direction = Math.abs(deltaX) > Math.abs(deltaY)
      ? (deltaX > 0 ? "right" : "left")
      : (deltaY > 0 ? "down" : "up");
    handleDirection(direction);
  }

  function handlePointerCancel(event) {
    if (activeTouch && activeTouch.id === event.pointerId) {
      activeTouch = null;
    }
  }

  elements.overlayAction.addEventListener("click", activateOverlayAction);
  elements.pauseButton.addEventListener("click", togglePause);
  elements.restartButton.addEventListener("click", () => restartGame(true));
  elements.soundToggle.addEventListener("click", () => {
    soundEnabled = !soundEnabled;
    elements.soundToggle.setAttribute("aria-pressed", String(soundEnabled));
    elements.soundLabel.textContent = soundEnabled ? "音效 开" : "音效 关";
    if (soundEnabled) {
      playSound("eat");
    }
  });

  document.querySelectorAll("[data-direction]").forEach((button) => {
    button.addEventListener("click", () => handleDirection(button.dataset.direction, button));
  });

  canvas.addEventListener("pointerdown", handlePointerDown);
  canvas.addEventListener("pointerup", handlePointerUp);
  canvas.addEventListener("pointercancel", handlePointerCancel);
  window.addEventListener("keydown", handleKeydown);
  window.addEventListener("blur", pauseGame);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      pauseGame();
    }
  });

  updateInterface();
  window.requestAnimationFrame(processFrame);
})();
