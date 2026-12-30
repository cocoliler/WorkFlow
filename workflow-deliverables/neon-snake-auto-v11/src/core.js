export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;
const DIRS = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPP = { up: "down", down: "up", left: "right", right: "left" };
function isDir(d) { return typeof d === "string" && Object.prototype.hasOwnProperty.call(DIRS, d); }
function makeBody() { const s = []; for (let i = 0; i < 3; i++) s.push({ x: 3 - i, y: 10 }); return s; }
export function createGame(opts = {}) {
  const random = typeof opts.random === "function" ? opts.random : Math.random;
  const gridSize = opts.gridSize || GRID_SIZE;
  const snake = makeBody();
  const game = { gridSize, snake, direction: "right", queue: [], food: null, score: 0, length: snake.length, speedLevel: 1, intervalMs: BASE_INTERVAL_MS, status: "ready", random };
  game.food = spawnFood(game);
  return game;
}
function spawnFood(game) {
  const occ = new Set(game.snake.map((s) => s.x + "," + s.y));
  const free = [];
  for (let y = 0; y < game.gridSize; y++) for (let x = 0; x < game.gridSize; x++) if (!occ.has(x + "," + y)) free.push({ x, y });
  if (!free.length) return null;
  const r = Math.floor(game.random() * free.length);
  const c = free[r < 0 ? 0 : r >= free.length ? free.length - 1 : r];
  return { x: c.x, y: c.y };
}
export function queueDirection(game, dir) {
  if (!game || game.status === "over" || game.status === "paused") return "ignored";
  if (!isDir(dir)) return "invalid";
  const queue = game.queue;
  const ref = queue.length ? queue[queue.length - 1] : game.direction;
  if (dir === ref) return "duplicate";
  if (dir === OPP[ref]) return "reversal";
  if (queue.length >= MAX_DIRECTION_QUEUE) return "queue-full";
  queue.push(dir);
  return "queued";
}
export function stepGame(game, dt = Infinity) {
  if (!game || game.status !== "running") return { moved: false, ate: false, gameOver: false };
  if (dt < game.intervalMs) return { moved: false, ate: false, gameOver: false };
  if (game.queue.length) { game.direction = game.queue.shift(); }
  const d = DIRS[game.direction];
  const head = game.snake[0];
  const nx = head.x + d.x, ny = head.y + d.y;
  if (nx < 0 || ny < 0 || nx >= game.gridSize || ny >= game.gridSize) {
    game.status = "over"; game.queue = [];
    return { moved: false, ate: false, gameOver: true };
  }
  const body = game.snake;
  const last = body.length - 1;
  for (let i = 0; i < body.length; i++) {
    if (i === last && !(game.food && nx === game.food.x && ny === game.food.y)) continue;
    if (body[i].x === nx && body[i].y === ny) { game.status = "over"; game.queue = []; return { moved: false, ate: false, gameOver: true }; }
  }
  body.unshift({ x: nx, y: ny });
  let ate = false;
  if (game.food && nx === game.food.x && ny === game.food.y) {
    ate = true; game.score += SCORE_PER_FOOD; game.length = body.length; game.speedLevel += 1;
    game.intervalMs = Math.max(MIN_INTERVAL_MS, BASE_INTERVAL_MS - INTERVAL_STEP_MS * (game.speedLevel - 1));
  } else { body.pop(); }
  game.length = body.length;
  if (ate) game.food = spawnFood(game);
  return { moved: true, ate, gameOver: false };
}
export function togglePause(game) {
  if (!game) return game;
  if (game.status === "running") game.status = "paused"; else if (game.status === "paused") game.status = "running";
  game.queue = [];
  return game;
}
export function resetGame(game, opts = {}) {
  game.snake = makeBody(); game.direction = "right"; game.queue = []; game.score = 0; game.length = game.snake.length;
  game.speedLevel = 1; game.intervalMs = BASE_INTERVAL_MS; game.status = "ready";
  if (typeof opts.random === "function") game.random = opts.random;
  game.food = spawnFood(game);
  return game;
}
export function getSnapshot(game) {
  return { gridSize: game.gridSize, snake: game.snake.map((s) => ({ x: s.x, y: s.y })), direction: game.direction, queue: game.queue.slice(), food: game.food ? { x: game.food.x, y: game.food.y } : null, score: game.score, length: game.length, speedLevel: game.speedLevel, intervalMs: game.intervalMs, status: game.status };
}
