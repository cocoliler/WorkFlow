export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

const DIRS = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPP = { up: 'down', down: 'up', left: 'right', right: 'left' };

function isDir(d) { return typeof d === 'string' && Object.prototype.hasOwnProperty.call(DIRS, d); }

function placeFood(g) {
  const cells = [];
  for (let y = 0; y < g.gridSize; y++) {
    for (let x = 0; x < g.gridSize; x++) {
      if (!g.snake.some(s => s.x === x && s.y === y)) cells.push({ x, y });
    }
  }
  if (!cells.length) return null;
  const r = typeof g.random === 'function' ? g.random() : Math.random();
  let i = Math.floor(r * cells.length);
  if (!(i >= 0)) i = 0;
  if (i >= cells.length) i = cells.length - 1;
  return cells[i];
}

export function createGame(opts = {}) {
  const g = {
    gridSize: opts.gridSize || GRID_SIZE,
    initialLength: opts.initialLength || 3,
    snake: [],
    direction: 'right',
    queue: [],
    food: null,
    score: 0,
    length: 0,
    speedLevel: 0,
    intervalMs: BASE_INTERVAL_MS,
    status: 'ready',
    random: typeof opts.random === 'function' ? opts.random : Math.random
  };
  resetGame(g);
  return g;
}

export function resetGame(g) {
  const n = g.gridSize || GRID_SIZE;
  const y = Math.floor(n / 2);
  g.snake = [];
  for (let i = 0; i < g.initialLength; i++) g.snake.push({ x: Math.floor(n / 2) - i, y });
  g.direction = 'right';
  g.queue = [];
  g.score = 0;
  g.length = g.snake.length;
  g.speedLevel = 0;
  g.intervalMs = BASE_INTERVAL_MS;
  g.status = 'ready';
  g._acc = 0;
  g.food = placeFood(g);
  return g;
}

export function queueDirection(g, dir) {
  if (!isDir(dir)) return 'invalid';
  if (!g.queue) g.queue = [];
  const last = g.queue.length ? g.queue[g.queue.length - 1] : g.direction;
  if (dir === last) return 'duplicate';
  if (OPP[last] === dir) return 'reversal';
  if (g.queue.length >= MAX_DIRECTION_QUEUE) return 'queue-full';
  g.queue.push(dir);
  return 'queued';
}

export function togglePause(g) {
  if (g.status === 'running') { g.status = 'paused'; g.queue = []; }
  else if (g.status === 'paused') { g.status = 'running'; }
  else if (g.status === 'ready') { g.status = 'running'; g.queue = []; }
  return g.status;
}

export function stepGame(g, dt = 0) {
  if (g.status !== 'running') return { moved: false, ate: false, gameOver: g.status === 'over' };
  const base = g.intervalMs;
  g._acc = (g._acc || 0) + dt;
  if (g._acc < base) return { moved: false, ate: false, gameOver: false };
  g._acc -= base;
  if (g._acc > base) g._acc = 0;
  if (g.queue && g.queue.length) g.direction = g.queue.shift();
  const d = DIRS[g.direction];
  const head = g.snake[0];
  const nx = head.x + d.x, ny = head.y + d.y;
  const n = g.gridSize;
  const willGrow = !!(g.food && g.food.x === nx && g.food.y === ny);
  if (nx < 0 || ny < 0 || nx >= n || ny >= n) {
    g.status = 'over'; g.queue = [];
    return { moved: false, ate: false, gameOver: true };
  }
  const body = willGrow ? g.snake : g.snake.slice(0, g.snake.length - 1);
  if (body.some(s => s.x === nx && s.y === ny)) {
    g.status = 'over'; g.queue = [];
    return { moved: false, ate: false, gameOver: true };
  }
  g.snake.unshift({ x: nx, y: ny });
  let ate = false;
  if (willGrow) {
    ate = true;
    g.score += SCORE_PER_FOOD;
    g.speedLevel += 1;
    g.intervalMs = Math.max(MIN_INTERVAL_MS, g.intervalMs - INTERVAL_STEP_MS);
    g.food = placeFood(g);
  } else {
    g.snake.pop();
  }
  g.length = g.snake.length;
  return { moved: true, ate, gameOver: false };
}

export function getSnapshot(g) {
  return {
    gridSize: g.gridSize,
    snake: g.snake.map(s => ({ x: s.x, y: s.y })),
    direction: g.direction,
    queue: g.queue.slice(),
    food: g.food ? { x: g.food.x, y: g.food.y } : null,
    score: g.score,
    length: g.length,
    speedLevel: g.speedLevel,
    intervalMs: g.intervalMs,
    status: g.status
  };
}
