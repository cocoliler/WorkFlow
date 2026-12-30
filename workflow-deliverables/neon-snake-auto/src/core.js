'use strict';

export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

const DIRS = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPPOSITE = { up: 'down', down: 'up', left: 'right', right: 'left' };

export function createGame(options = {}) {
  const gridSize = Number.isInteger(options.gridSize) ? options.gridSize : GRID_SIZE;
  const random = typeof options.random === 'function' ? options.random : Math.random;
  const snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  const game = {
    gridSize,
    snake,
    direction: 'right',
    queue: [],
    food: { x: 0, y: 0 },
    score: 0,
    length: snake.length,
    speedLevel: 1,
    intervalMs: BASE_INTERVAL_MS,
    status: 'ready',
    random,
  };
  game.food = spawnFood(game);
  return game;
}

function spawnFood(game) {
  const occupied = new Set(game.snake.map((s) => s.x + ',' + s.y));
  const free = [];
  for (let y = 0; y < game.gridSize; y++) {
    for (let x = 0; x < game.gridSize; x++) {
      if (!occupied.has(x + ',' + y)) free.push({ x, y });
    }
  }
  if (!free.length) return { x: -1, y: -1 };
  const r = game.random();
  const idx = Math.min(free.length - 1, Math.max(0, Math.floor(r * free.length)));
  return free[idx];
}

export function queueDirection(game, dir) {
  if (!Object.prototype.hasOwnProperty.call(DIRS, dir)) {
    return { accepted: false, reason: 'invalid', queued: game.queue.length };
  }
  if (game.status !== 'running') {
    return { accepted: false, reason: 'not-running', queued: game.queue.length };
  }
  const ref = game.queue.length > 0 ? game.queue[game.queue.length - 1] : game.direction;
  if (dir === ref) {
    return { accepted: false, reason: 'duplicate', queued: game.queue.length };
  }
  if (dir === OPPOSITE[ref]) {
    return { accepted: false, reason: 'reversal', queued: game.queue.length };
  }
  if (game.queue.length >= MAX_DIRECTION_QUEUE) {
    return { accepted: false, reason: 'queue-full', queued: game.queue.length };
  }
  game.queue.push(dir);
  return { accepted: true, reason: null, queued: game.queue.length };
}

function outOfBounds(game, x, y) {
  return x < 0 || y < 0 || x >= game.gridSize || y >= game.gridSize;
}

export function stepGame(game) {
  if (game.status !== 'running') {
    return { gameOver: false, moved: false, ate: false, speedUp: false };
  }
  if (game.queue.length > 0) {
    game.direction = game.queue.shift();
  }
  const vec = DIRS[game.direction];
  const head = game.snake[0];
  const nx = head.x + vec.x;
  const ny = head.y + vec.y;
  const eating = game.food.x === nx && game.food.y === ny;
  const body = eating ? game.snake : game.snake.slice(0, game.snake.length - 1);
  const hitSelf = body.some((s) => s.x === nx && s.y === ny);
  if (outOfBounds(game, nx, ny) || hitSelf) {
    game.status = 'over';
    game.queue = [];
    return { gameOver: true, moved: false, ate: false, speedUp: false };
  }
  game.snake.unshift({ x: nx, y: ny });
  if (!eating) {
    game.snake.pop();
    return { gameOver: false, moved: true, ate: false, speedUp: false };
  }
  game.score += SCORE_PER_FOOD;
  game.length = game.snake.length;
  game.speedLevel += 1;
  const next = game.intervalMs - INTERVAL_STEP_MS;
  const clamped = next < MIN_INTERVAL_MS ? MIN_INTERVAL_MS : next;
  const speedUp = clamped < game.intervalMs;
  game.intervalMs = clamped;
  game.food = spawnFood(game);
  return { gameOver: false, moved: true, ate: true, speedUp };
}

export function togglePause(game) {
  if (game.status === 'running') {
    game.status = 'paused';
    game.queue = [];
    return 'paused';
  }
  if (game.status === 'paused') {
    game.status = 'running';
    return 'running';
  }
  return game.status;
}

export function resetGame(game) {
  const random = game.random;
  game.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  game.direction = 'right';
  game.queue = [];
  game.score = 0;
  game.length = game.snake.length;
  game.speedLevel = 1;
  game.intervalMs = BASE_INTERVAL_MS;
  game.status = 'ready';
  game.random = random;
  game.food = spawnFood(game);
  return game;
}

export function getSnapshot(game) {
  return {
    gridSize: game.gridSize,
    snake: game.snake.map((s) => ({ x: s.x, y: s.y })),
    direction: game.direction,
    queue: game.queue.slice(),
    food: { x: game.food.x, y: game.food.y },
    score: game.score,
    length: game.length,
    speedLevel: game.speedLevel,
    intervalMs: game.intervalMs,
    status: game.status,
  };
}
