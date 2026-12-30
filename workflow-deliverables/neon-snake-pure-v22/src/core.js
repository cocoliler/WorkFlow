export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

const DIRS = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPPOSITE = { up: 'down', down: 'up', left: 'right', right: 'left' };
const INITIAL_SNAKE = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];

function spawnFood(snake, random) { const free = []; for (let y = 0; y < GRID_SIZE; y += 1) { for (let x = 0; x < GRID_SIZE; x += 1) { if (!snake.some((seg) => seg.x === x && seg.y === y)) { free.push({ x, y }); } } } if (free.length === 0) { return null; } const r = typeof random === 'function' ? Number(random()) : Math.random(); const idx = Math.min(free.length - 1, Math.max(0, Math.floor(r * free.length))); return free[idx]; }

export function createGame(options) { const opts = options || {}; const random = typeof opts.random === 'function' ? opts.random : Math.random; const snake = INITIAL_SNAKE.map((seg) => ({ x: seg.x, y: seg.y })); const game = { gridSize: GRID_SIZE, snake, direction: 'right', queue: [], food: spawnFood(snake, random), score: 0, length: snake.length, speedLevel: 1, intervalMs: BASE_INTERVAL_MS, status: 'ready', random }; return game; }

export function queueDirection(game, dir) { if (!game || game.status !== 'running') { return 'ignored'; } if (!Object.prototype.hasOwnProperty.call(DIRS, dir)) { return 'ignored'; } const queue = Array.isArray(game.queue) ? game.queue : (game.queue = []); const ref = queue.length > 0 ? queue[queue.length - 1] : game.direction; if (dir === ref) { return 'duplicate'; } if (dir === OPPOSITE[ref]) { return 'reversal'; } if (queue.length >= MAX_DIRECTION_QUEUE) { return 'queue-full'; } queue.push(dir); return 'queued'; }

export function stepGame(game, dt) { const delta = typeof dt === 'number' ? dt : Infinity; if (!game || game.status !== 'running' || !(delta >= game.intervalMs)) { return { moved: false, gameOver: false }; } const queue = Array.isArray(game.queue) ? game.queue : (game.queue = []); if (queue.length > 0) { const next = queue.shift(); if (Object.prototype.hasOwnProperty.call(DIRS, next) && next !== OPPOSITE[game.direction]) { game.direction = next; } } const vec = DIRS[game.direction]; const head = game.snake[0]; const nx = head.x + vec.x; const ny = head.y + vec.y; const eats = !!game.food && game.food.x === nx && game.food.y === ny; const body = eats ? game.snake : (game.snake.length > 1 ? game.snake.slice(0, -1) : game.snake); const outOfBounds = nx < 0 || ny < 0 || nx >= game.gridSize || ny >= game.gridSize; const selfHit = !outOfBounds && body.some((seg) => seg.x === nx && seg.y === ny); if (outOfBounds || selfHit) { game.status = 'over'; game.queue = []; return { moved: false, gameOver: true }; } game.snake.unshift({ x: nx, y: ny }); if (eats) { game.score += SCORE_PER_FOOD; game.speedLevel += 1; game.intervalMs = Math.max(MIN_INTERVAL_MS, game.intervalMs - INTERVAL_STEP_MS); game.food = spawnFood(game.snake, game.random); } else { game.snake.pop(); } game.length = game.snake.length; return { moved: true, gameOver: false }; }

export function togglePause(game) { if (!game) { return 'ignored'; } if (game.status === 'running') { game.status = 'paused'; game.queue = []; return 'paused'; } if (game.status === 'paused') { game.status = 'running'; return 'running'; } return 'ignored'; }

export function resetGame(game) { if (!game) { return null; } const fresh = createGame({ random: game.random }); game.gridSize = fresh.gridSize; game.snake = fresh.snake; game.direction = fresh.direction; game.queue = []; game.food = fresh.food; game.score = fresh.score; game.length = fresh.length; game.speedLevel = fresh.speedLevel; game.intervalMs = fresh.intervalMs; game.status = fresh.status; return game; }

export function getSnapshot(game) { return { gridSize: game.gridSize, snake: game.snake.map((seg) => ({ x: seg.x, y: seg.y })), direction: game.direction, queue: Array.isArray(game.queue) ? game.queue.slice() : [], food: game.food ? { x: game.food.x, y: game.food.y } : null, score: game.score, length: game.length, speedLevel: game.speedLevel, intervalMs: game.intervalMs, status: game.status }; }

export default { GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE, createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot };
