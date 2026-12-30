export const GRID_SIZE = 20;
export const BASE_INTERVAL_MS = 160;
export const INTERVAL_STEP_MS = 10;
export const MIN_INTERVAL_MS = 70;
export const SCORE_PER_FOOD = 10;
export const MAX_DIRECTION_QUEUE = 2;

const VEC = { up: { x: 0, y: -1 }, down: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
const OPPOSITE = { up: 'down', down: 'up', left: 'right', right: 'left' };
const DIRS = ['up', 'down', 'left', 'right'];

export function createGame(random = Math.random) {
  const snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  const game = {
    gridSize: GRID_SIZE,
    snake,
    direction: 'right',
    queue: [],
    food: null,
    score: 0,
    length: snake.length,
    speedLevel: 1,
    intervalMs: BASE_INTERVAL_MS,
    status: 'ready',
    random: typeof random === 'function' ? random : Math.random
  };
  game.food = spawnFood(game);
  return game;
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
  let i = Math.floor(game.random() * free.length);
  if (!(i >= 0 && i < free.length)) i = 0;
  return free[i];
}

export function queueDirection(game, dir) {
  if (!game || game.status !== 'running') return 'ignored';
  if (!DIRS.includes(dir)) return 'ignored';
  const queue = game.queue;
  const ref = queue.length ? queue[queue.length - 1] : game.direction;
  if (dir === ref) return 'duplicate';
  if (dir === OPPOSITE[ref]) return 'reversal';
  if (queue.length >= MAX_DIRECTION_QUEUE) return 'queue-full';
  queue.push(dir);
  return 'queued';
}

export function stepGame(game, dt = Infinity) {
  if (!game || game.status !== 'running') return { moved: false, ate: false, gameOver: false };
  if (dt < game.intervalMs) return { moved: false, ate: false, gameOver: false };
  if (game.queue.length) game.direction = game.queue.shift();
  const head = game.snake[0];
  const v = VEC[game.direction];
  const nx = head.x + v.x;
  const ny = head.y + v.y;
  if (nx < 0 || ny < 0 || nx >= game.gridSize || ny >= game.gridSize) {
    game.status = 'over';
    game.queue = [];
    return { moved: false, ate: false, gameOver: true };
  }
  const willEat = !!game.food && nx === game.food.x && ny === game.food.y;
  const body = willEat ? game.snake : game.snake.slice(0, -1);
  if (body.some((s) => s.x === nx && s.y === ny)) {
    game.status = 'over';
    game.queue = [];
    return { moved: false, ate: false, gameOver: true };
  }
  game.snake.unshift({ x: nx, y: ny });
  if (!willEat) {
    game.snake.pop();
    game.length = game.snake.length;
    return { moved: true, ate: false, gameOver: false };
  }
  game.score += SCORE_PER_FOOD;
  game.length = game.snake.length;
  game.speedLevel += 1;
  game.intervalMs = Math.max(MIN_INTERVAL_MS, game.intervalMs - INTERVAL_STEP_MS);
  game.food = spawnFood(game);
  return { moved: true, ate: true, gameOver: false };
}

export function togglePause(game) {
  if (!game) return 'ready';
  if (game.status === 'running') {
    game.status = 'paused';
    game.queue = [];
  } else if (game.status === 'paused') {
    game.status = 'running';
    game.queue = [];
  }
  return game.status;
}

export function resetGame(game) {
  const random = game.random;
  const g = createGame(random);
  Object.assign(game, g);
  return game;
}

export function getSnapshot(game) {
  return JSON.parse(JSON.stringify({
    gridSize: game.gridSize,
    snake: game.snake.map((s) => ({ x: s.x, y: s.y })),
    direction: game.direction,
    queue: game.queue.slice(),
    food: game.food ? { x: game.food.x, y: game.food.y } : null,
    score: game.score,
    length: game.length,
    speedLevel: game.speedLevel,
    intervalMs: game.intervalMs,
    status: game.status
  }));
}
