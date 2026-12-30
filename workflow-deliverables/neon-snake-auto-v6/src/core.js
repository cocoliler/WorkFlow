export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

export const DIRECTIONS = Object.freeze({ up: Object.freeze({ x: 0, y: -1 }), down: Object.freeze({ x: 0, y: 1 }), left: Object.freeze({ x: -1, y: 0 }), right: Object.freeze({ x: 1, y: 0 }) });
const norm = (d) => typeof d === 'string' ? d.trim().toLowerCase() : '';
const keyOf = (c) => c.y + ',' + c.x;
export function createRandom(seed = 123456789) {
  let s = (seed >>> 0) || 1;
  return function () {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function randInt(random, max) {
  const r = Number(random());
  const v = ((Number.isFinite(r) && r >= 0) ? r : 0) % 1;
  return Math.min(max - 1, Math.floor(v * max));
}
function spawnFood(snake, gridSize, random) {
  const taken = new Set(snake.map(keyOf));
  const free = [];
  for (let y = 0; y < gridSize; y++) for (let x = 0; x < gridSize; x++) if (!taken.has(keyOf({ x, y }))) free.push({ x, y });
  if (!free.length) return null;
  return { ...free[randInt(random, free.length)] };
}
export function createGame(options = {}) {
  const gridSize = options.gridSize || GRID_SIZE;
  const random = typeof options.random === 'function' ? options.random : createRandom(options.seed);
  const mid = Math.floor(gridSize / 2);
  const snake = [{ x: mid, y: mid }, { x: mid - 1, y: mid }, { x: mid - 2, y: mid }];
  const game = { gridSize, snake, direction: 'right', queue: [], food: null, score: 0, length: snake.length, speedLevel: 0, intervalMs: BASE_INTERVAL_MS, status: 'ready', random, elapsedMs: 0 };
  game.food = spawnFood(snake, gridSize, random);
  return game;
}
function opposite(a, b) {
  if (!DIRECTIONS[a] || !DIRECTIONS[b]) return false;
  return DIRECTIONS[a].x + DIRECTIONS[b].x === 0 && DIRECTIONS[a].y + DIRECTIONS[b].y === 0;
}
export function queueDirection(game, dir) {
  if (!game || game.status !== 'playing') return false;
  const d = norm(dir);
  if (!DIRECTIONS[d]) return false;
  const base = game.queue.length ? game.queue[game.queue.length - 1] : game.direction;
  if (d === base || opposite(d, base)) return false;
  if (game.queue.length >= MAX_DIRECTION_QUEUE) return false;
  game.queue.push(d);
  return true;
}
export function stepGame(game, dt = Infinity) {
  if (!game || game.status !== 'playing') return { moved: false, ate: false, over: false };
  const stepMs = Math.max(1, Number(game.intervalMs) || BASE_INTERVAL_MS);
  const el = Number.isFinite(game.elapsedMs) ? game.elapsedMs : 0;
  const delta = Number.isFinite(dt) && dt >= 0 ? dt : stepMs;
  game.elapsedMs = Math.min(el + delta, stepMs);
  if (game.elapsedMs < stepMs) return { moved: false, ate: false, over: false };
  game.elapsedMs = 0;
  if (game.queue.length) game.direction = game.queue.shift();
  const v = DIRECTIONS[game.direction];
  const head = game.snake[0];
  const next = { x: head.x + v.x, y: head.y + v.y };
  if (next.x < 0 || next.y < 0 || next.x >= game.gridSize || next.y >= game.gridSize) { game.status = 'over'; game.queue = []; return { moved: true, ate: false, over: true }; }
  const willEat = !!game.food && next.x === game.food.x && next.y === game.food.y;
  const body = willEat ? game.snake : game.snake.slice(0, -1);
  if (body.some((c) => c.x === next.x && c.y === next.y)) { game.status = 'over'; game.queue = []; return { moved: true, ate: false, over: true }; }
  game.snake.unshift(next);
  if (willEat) {
    game.score += SCORE_PER_FOOD;
    game.speedLevel += 1;
    game.intervalMs = Math.max(MIN_INTERVAL_MS, game.intervalMs - INTERVAL_STEP_MS);
  } else {
    game.snake.pop();
  }
  game.length = Number(game.length) + (willEat ? 1 : 0);
  if (willEat) {
    game.food = spawnFood(game.snake, game.gridSize, game.random);
    if (!game.food) { game.status = 'over'; game.queue = []; }
  }
  return { moved: true, ate: willEat, over: game.status === 'over' };
}
export function togglePause(game) {
  if (!game) return 'ready';
  if (game.status === 'playing') { game.status = 'paused'; game.queue = []; }
  else if (game.status === 'paused') game.status = 'playing';
  return game.status;
}
export function resetGame(game, options = {}) {
  if (!game) return createGame(options);
  const fresh = createGame({ gridSize: game.gridSize, random: typeof options.random === 'function' ? options.random : game.random });
  Object.assign(game, fresh);
  game.status = options.status || 'ready';
  return game;
}
export function getSnapshot(game) {
  return { gridSize: game.gridSize, snake: game.snake.map((c) => ({ x: c.x, y: c.y })), direction: game.direction, queue: game.queue.slice(), food: game.food ? { x: game.food.x, y: game.food.y } : null, score: game.score, length: game.length, speedLevel: game.speedLevel, intervalMs: game.intervalMs, status: game.status };
}
