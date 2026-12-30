export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;
const DIRS = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPP = { up: "down", down: "up", left: "right", right: "left" };
const clone = (p) => p.map((s) => ({ x: s.x, y: s.y }));
const DIR_LIST = ["up", "down", "left", "right"];
export function createGame(rand) {
  const r = typeof rand === "function" ? rand : Math.random;
  return { gridSize: GRID_SIZE, snake: [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }], direction: "right", queue: [], food: { x: 15, y: 10 }, score: 0, length: 3, speedLevel: 1, intervalMs: BASE_INTERVAL_MS, status: "ready", random: r };
}
export function inSnake(g, x, y) {
  for (const s of g.snake) if (s.x === x && s.y === y) return true;
  return false;
}
export function spawnFood(g) {
  const n = g.gridSize, free = [];
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (!inSnake(g, x, y)) free.push({ x, y });
  if (!free.length) { g.food = null; return null; }
  const idx = Math.floor(g.random() * free.length);
  g.food = { x: free[idx].x, y: free[idx].y };
  return g.food;
}
export function queueDirection(g, dir) {
  if (!Object.prototype.hasOwnProperty.call(DIRS, dir)) return { queued: false, reason: "invalid" };
  const tail = g.queue.length ? g.queue[g.queue.length - 1] : g.direction;
  if (dir === tail || dir === g.direction) return { queued: false, reason: "duplicate" };
  if (dir === OPP[tail]) return { queued: false, reason: "reversal" };
  if (g.queue.length >= MAX_DIRECTION_QUEUE) return { queued: false, reason: "queue-full" };
  g.queue.push(dir);
  return { queued: true, reason: "queued" };
}
export function stepGame(g, dt = Infinity) {
  if (g.status !== "running") return { moved: false, ate: false, gameOver: false, reason: "not-running" };
  if (!(dt >= g.intervalMs)) return { moved: false, ate: false, gameOver: false, reason: "not-due" };
  if (g.queue.length) g.direction = g.queue.shift();
  const d = DIRS[g.direction], h = g.snake[0];
  const nx = h.x + d.x, ny = h.y + d.y;
  const eating = !!g.food && g.food.x === nx && g.food.y === ny;
  if (nx < 0 || ny < 0 || nx >= g.gridSize || ny >= g.gridSize) {
    g.status = "over"; g.queue = [];
    return { moved: false, ate: false, gameOver: true, reason: "wall" };
  }
  const body = eating ? g.snake : g.snake.slice(0, g.snake.length - 1);
  for (const s of body) if (s.x === nx && s.y === ny) {
    g.status = "over"; g.queue = [];
    return { moved: false, ate: false, gameOver: true, reason: "self" };
  }
  g.snake.unshift({ x: nx, y: ny });
  if (eating) {
    g.score += SCORE_PER_FOOD;
    g.length = g.snake.length;
    g.speedLevel += 1;
    g.intervalMs = Math.max(MIN_INTERVAL_MS, g.intervalMs - INTERVAL_STEP_MS);
    spawnFood(g);
  } else {
    g.snake.pop();
  }
  return { moved: true, ate: eating, gameOver: false, reason: "moved" };
}
export function togglePause(g) {
  if (g.status === "running") g.status = "paused";
  else if (g.status === "paused") g.status = "running";
  g.queue = [];
  return g.status;
}
export function resetGame(g) {
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.direction = "right";
  g.queue = [];
  g.score = 0; g.length = 3; g.speedLevel = 1; g.intervalMs = BASE_INTERVAL_MS; g.status = "ready";
  g.food = g.food || { x: 15, y: 10 };
  return g;
}
export function getSnapshot(g) {
  return { gridSize: g.gridSize, snake: clone(g.snake), direction: g.direction, queue: g.queue.slice(), food: g.food ? { x: g.food.x, y: g.food.y } : null, score: g.score, length: g.length, speedLevel: g.speedLevel, intervalMs: g.intervalMs, status: g.status };
}
