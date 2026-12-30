export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

const DELTA = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPPOSITE = { up: 'down', down: 'up', left: 'right', right: 'left' };

function isDir(d) {
  return typeof d === 'string' && Object.prototype.hasOwnProperty.call(DELTA, d);
}

function occupied(game, x, y) {
  return game.snake.some((s) => s.x === x && s.y === y);
}

function spawnFood(game) {
  const free = [];
  for (let y = 0; y < game.gridSize; y++) {
    for (let x = 0; x < game.gridSize; x++) {
      if (!occupied(game, x, y)) free.push({ x, y });
    }
  }
  if (!free.length) return null;
  const rnd = typeof game.random === 'function' ? game.random() : Math.random();
  const idx = Math.min(free.length - 1, Math.max(0, Math.floor(rnd * free.length)));
  return { x: free[idx].x, y: free[idx].y };
}

export function createGame(options = {}) {
  const gridSize = options.gridSize ?? GRID_SIZE;
  const startX = Math.floor(gridSize / 2);
  const startY = Math.floor(gridSize / 2);
  const game = {
    gridSize,
    snake: [{ x: startX, y: startY }, { x: startX - 1, y: startY }, { x: startX - 2, y: startY }],
    direction: 'right',
    queue: [],
    food: null,
    score: 0,
    length: 3,
    speedLevel: 1,
    intervalMs: BASE_INTERVAL_MS,
    status: 'ready',
    random: typeof options.random === 'function' ? options.random : Math.random,
  };
  game.food = spawnFood(game);
  return game;
}

export function queueDirection(game, dir) {
  if (!game || !isDir(dir)) return 'invalid';
  const tail = game.queue.length ? game.queue[game.queue.length - 1] : game.direction;
  if (dir === tail) return 'duplicate';
  if (OPPOSITE[tail] === dir) return 'reversal';
  if (game.queue.length >= MAX_DIRECTION_QUEUE) return 'queue-full';
  game.queue.push(dir);
  return 'queued';
}

export function stepGame(game, elapsedMs = 0) {
  if (game.status !== 'running') return { moved: false, gameOver: false, ate: false };
  if (!(elapsedMs >= game.intervalMs)) return { moved: false, gameOver: false, ate: false };

  let nx = game.snake[0].x;
  let ny = game.snake[0].y;

  const wall = (x, y) => x < 0 || y < 0 || x >= game.gridSize || y >= game.gridSize;

  if (wall(nx + DELTA[game.direction].x, ny + DELTA[game.direction].y)) {
    game.status = 'over';
    game.queue.length = 0;
    return { moved: false, gameOver: true, ate: false };
  }

  if (game.queue.length) game.direction = game.queue.shift();
  nx += DELTA[game.direction].x;
  ny += DELTA[game.direction].y;

  const eating = !!game.food && game.food.x === nx && game.food.y === ny;
  const body = eating ? game.snake : game.snake.slice(0, game.snake.length - 1);

  if (wall(nx, ny) || body.some((s) => s.x === nx && s.y === ny)) {
    game.status = 'over';
    game.queue.length = 0;
    return { moved: false, gameOver: true, ate: false };
  }

  game.snake.unshift({ x: nx, y: ny });
  if (eating) {
    game.score += SCORE_PER_FOOD;
    game.length = game.snake.length;
    game.speedLevel += 1;
    game.intervalMs = Math.max(MIN_INTERVAL_MS, game.intervalMs - INTERVAL_STEP_MS);
    game.food = spawnFood(game);
  } else {
    game.snake.pop();
    game.length = game.snake.length;
  }

  return { moved: true, gameOver: false, ate: eating };
}

export function togglePause(game) {
  if (game.status === 'running') {
    game.status = 'paused';
    game.queue.length = 0;
    return 'paused';
  }
  if (game.status === 'paused') {
    game.status = 'running';
    game.queue.length = 0;
    return 'resumed';
  }
  return 'ignored';
}

export function resetGame(game) {
  const gridSize = game.gridSize;
  const startX = Math.floor(gridSize / 2);
  const startY = Math.floor(gridSize / 2);
  game.snake = [{ x: startX, y: startY }, { x: startX - 1, y: startY }, { x: startX - 2, y: startY }];
  game.direction = 'right';
  game.queue.length = 0;
  game.score = 0;
  game.length = game.snake.length;
  game.speedLevel = 1;
  game.intervalMs = BASE_INTERVAL_MS;
  game.status = 'ready';
  game.food = spawnFood(game);
  return game;
}

export function getSnapshot(game) {
  return {
    gridSize: game.gridSize,
    snake: game.snake.map((s) => ({ x: s.x, y: s.y })),
    direction: game.direction,
    queue: game.queue.slice(),
    food: game.food ? { x: game.food.x, y: game.food.y } : null,
    score: game.score,
    length: game.length,
    speedLevel: game.speedLevel,
    intervalMs: game.intervalMs,
    status: game.status,
  };
}
