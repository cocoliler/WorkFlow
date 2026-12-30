export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

const DELTA = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPPOSITE = { up: 'down', down: 'up', left: 'right', right: 'left' };

function isDir(d) { return typeof d === 'string' && Object.prototype.hasOwnProperty.call(DELTA, d); }

function sameCell(a, b) { return a.x === b.x && a.y === b.y; }

function inBounds(p, size) { return p.x >= 0 && p.y >= 0 && p.x < size && p.y < size; }

function occupied(snake, x, y) { return snake.some(s => s.x === x && s.y === y); }

function spawnFood(game) {
  const free = [], size = game.gridSize;
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (!occupied(game.snake, x, y)) free.push({ x, y });
  if (!free.length) return null;
  const r = typeof game.random === 'function' ? game.random() : Math.random();
  const i = Math.min(free.length - 1, Math.max(0, Math.floor(r * free.length)));
  return free[i];
}

export function createGame(options = {}) {
  const size = Number.isFinite(options.gridSize) ? options.gridSize : GRID_SIZE;
  const cx = Math.floor(size / 2), cy = Math.floor(size / 2);
  const game = {
    gridSize: size,
    snake: [{ x: cx, y: cy }, { x: cx - 1, y: cy }, { x: cx - 2, y: cy }],
    direction: 'right',
    queue: [],
    food: null,
    score: 0,
    length: 3,
    speedLevel: 1,
    intervalMs: BASE_INTERVAL_MS,
    status: 'ready',
    random: typeof options.random === 'function' ? options.random : Math.random
  };
  game.food = spawnFood(game);
  return game;
}

export function queueDirection(game, dir) {
  if (!isDir(dir)) return 'invalid';
  const tail = game.queue.length ? game.queue[game.queue.length - 1] : game.direction;
  if (dir === tail) return 'duplicate';
  if (dir === OPPOSITE[tail]) return 'reversal';
  if (game.queue.length >= MAX_DIRECTION_QUEUE) return 'queue-full';
  game.queue.push(dir);
  return 'queued';
}

export function stepGame(game, dt = Infinity) {
  if (game.status !== 'running') return { moved: false, gameOver: false, reason: 'not-running' };
  if (!(dt >= game.intervalMs)) return { moved: false, gameOver: false, reason: 'interval' };
  if (game.queue.length) game.direction = game.queue.shift();
  const head = game.snake[0];
  const d = DELTA[game.direction];
  const next = { x: head.x + d.x, y: head.y + d.y };
  const eating = !!game.food && sameCell(next, game.food);
  const body = eating ? game.snake : game.snake.slice(0, -1);
  if (!inBounds(next, game.gridSize) || body.some(s => sameCell(s, next))) {
    game.status = 'over';
    game.queue.length = 0;
    return { moved: false, gameOver: true, reason: 'collision' };
  }
  game.snake.unshift(next);
  if (eating) {
    game.score += SCORE_PER_FOOD;
    game.length += 1;
    game.speedLevel += 1;
    game.intervalMs = Math.max(MIN_INTERVAL_MS, game.intervalMs - INTERVAL_STEP_MS);
    game.food = spawnFood(game);
    return { moved: true, gameOver: false, ate: true };
  }
  game.snake.pop();
  return { moved: true, gameOver: false, ate: false };
}

export function togglePause(game) {
  if (game.status === 'running') game.status = 'paused';
  else if (game.status === 'paused') game.status = 'running';
  else return game.status;
  game.queue.length = 0;
  return game.status;
}

export function resetGame(game) {
  const fresh = createGame({ gridSize: game.gridSize, random: game.random });
  Object.assign(game, fresh);
  return game;
}

export function getSnapshot(game) {
  return {
    gridSize: game.gridSize,
    snake: game.snake.map(s => ({ x: s.x, y: s.y })),
    direction: game.direction,
    queue: game.queue.slice(),
    food: game.food ? { x: game.food.x, y: game.food.y } : null,
    score: game.score,
    length: game.length,
    speedLevel: game.speedLevel,
    intervalMs: game.intervalMs,
    status: game.status
  };
}
