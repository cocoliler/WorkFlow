(function (root) {
  "use strict";
  const GRID_SIZE = 20, BASE_INTERVAL_MS = 160, INTERVAL_STEP_MS = 10, MIN_INTERVAL_MS = 70, SCORE_PER_FOOD = 10, MAX_DIRECTION_QUEUE = 2;
  const DIR = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
  const OPP = { up: "down", down: "up", left: "right", right: "left" };
  const key = (c) => c.x + "," + c.y;
  const same = (a, b) => !!a && !!b && a.x === b.x && a.y === b.y;
  const known = (d) => typeof d === "string" && Object.prototype.hasOwnProperty.call(DIR, d);
  const copy = (c) => ({ x: c.x, y: c.y });
  function placeFood(g, rnd) {
    const size = g.gridSize || GRID_SIZE;
    const taken = new Set(g.snake.map(key));
    const free = [];
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (!taken.has(x + "," + y)) free.push({ x: x, y: y });
    if (!free.length) return null;
    let r = Number((typeof rnd === "function" ? rnd : Math.random)());
    if (!isFinite(r) || r < 0) r = 0;
    if (r >= 1) r = 0.9999999999;
    return free[Math.floor(r * free.length)];
  }
  function createGame(options) {
    const opts = options || {};
    const g = {
      gridSize: GRID_SIZE,
      snake: [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }],
      direction: "right",
      queue: [],
      food: null,
      score: 0,
      length: 3,
      speedLevel: 1,
      intervalMs: BASE_INTERVAL_MS,
      status: "ready",
      random: typeof opts.random === "function" ? opts.random : Math.random
    };
    g.food = placeFood(g, g.random) || { x: 0, y: 0 };
    return g;
  }
  function queueDirection(g, dir) {
    if (!g || g.status !== "running" || !known(dir)) return "ignored";
    const q = g.queue || (g.queue = []);
    const ref = q.length ? q[q.length - 1] : g.direction;
    if (dir === ref) return "duplicate";
    if (dir === OPP[ref]) return "reversal";
    if (q.length >= MAX_DIRECTION_QUEUE) return "queue-full";
    q.push(dir);
    return "queued";
  }
  function togglePause(g) {
    if (!g) return null;
    if (g.status === "running") { g.status = "paused"; g.queue = []; }
    else if (g.status === "paused") { g.status = "running"; g.queue = []; }
    return g.status;
  }
  function resetGame(g) {
    if (!g) return null;
    g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
    g.direction = "right";
    g.queue = [];
    g.score = 0;
    g.length = 3;
    g.speedLevel = 1;
    g.intervalMs = BASE_INTERVAL_MS;
    g.status = "ready";
    g.food = placeFood(g, g.random) || { x: 0, y: 0 };
    return g;
  }
  function stepGame(g, dt) {
    const idle = { moved: false, ate: false, gameOver: false };
    if (!g || g.status !== "running") return idle;
    const delta = dt === undefined ? Infinity : dt;
    if (!(delta >= g.intervalMs)) return idle;
    const q = g.queue || (g.queue = []);
    const next = q.length ? q.shift() : g.direction;
    if (known(next)) g.direction = next;
    const d = DIR[g.direction];
    const head = g.snake[0];
    const target = { x: head.x + d.x, y: head.y + d.y };
    const size = g.gridSize || GRID_SIZE;
    const ate = same(target, g.food);
    let hit = target.x < 0 || target.y < 0 || target.x >= size || target.y >= size;
    if (!hit) {
      const body = ate ? g.snake.length : g.snake.length - 1;
      for (let i = 0; i < body; i++) if (same(target, g.snake[i])) { hit = true; break; }
    }
    if (hit) {
      g.status = "over";
      g.queue = [];
      return { moved: false, ate: false, gameOver: true };
    }
    g.snake.unshift(target);
    if (ate) {
      g.score += SCORE_PER_FOOD;
      g.speedLevel += 1;
      g.intervalMs = Math.max(MIN_INTERVAL_MS, g.intervalMs - INTERVAL_STEP_MS);
      g.food = placeFood(g, g.random) || { x: 0, y: 0 };
    } else {
      g.snake.pop();
    }
    g.length = g.snake.length;
    return { moved: true, ate: ate, gameOver: false };
  }
  function getSnapshot(g) {
    if (!g) return null;
    return {
      gridSize: g.gridSize,
      snake: g.snake.map(copy),
      direction: g.direction,
      queue: (g.queue || []).slice(),
      food: g.food ? copy(g.food) : null,
      score: g.score,
      length: g.length,
      speedLevel: g.speedLevel,
      intervalMs: g.intervalMs,
      status: g.status
    };
  }
  const api = {
    GRID_SIZE: GRID_SIZE, BASE_INTERVAL_MS: BASE_INTERVAL_MS, INTERVAL_STEP_MS: INTERVAL_STEP_MS,
    MIN_INTERVAL_MS: MIN_INTERVAL_MS, SCORE_PER_FOOD: SCORE_PER_FOOD, MAX_DIRECTION_QUEUE: MAX_DIRECTION_QUEUE,
    DIRECTIONS: DIR, OPPOSITE: OPP,
    createGame: createGame, queueDirection: queueDirection, stepGame: stepGame,
    togglePause: togglePause, resetGame: resetGame, getSnapshot: getSnapshot
  };
  return api;
})(typeof globalThis !== "undefined" ? globalThis : this);
