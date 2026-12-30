import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GRID_SIZE,
  BASE_INTERVAL_MS,
  INTERVAL_STEP_MS,
  MIN_INTERVAL_MS,
  SCORE_PER_FOOD,
  MAX_DIRECTION_QUEUE,
  createGame,
  queueDirection,
  stepGame,
  togglePause,
  resetGame,
  getSnapshot,
} from '../src/core.js';

function gridFill() {
  const c = [];
  for (let y = 0; y < GRID_SIZE; y++) for (let x = 0; x < GRID_SIZE; x++) c.push({ x, y });
  return c;
}

function rng(value) {
  const sequence = Array.isArray(value) ? value : [value];
  let i = 0;
  return () => (i < sequence.length ? sequence[i++] : sequence[sequence.length - 1]);
}

test('constants: grid 20x20 and base interval 160ms', () => {
  assert.equal(GRID_SIZE, 20);
  assert.equal(BASE_INTERVAL_MS, 160);
  assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70);
  assert.equal(SCORE_PER_FOOD, 10);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
  const g = createGame({ random: () => 0 });
  assert.equal(g.gridSize, 20);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.status, 'ready');
  assert.equal(g.direction, 'right');
  assert.equal(g.length, 3);
  assert.equal(g.snake.length, 3);
});

test('food spawns only on an empty cell', () => {
  const g = createGame({ random: () => 0 });
  for (let y = 0; y < g.gridSize; y++) {
    for (let x = 0; x < g.gridSize; x++) {
      const occupied = g.snake.some((s) => s.x === x && s.y === y);
      assert.ok(occupied || g.food === null || g.food.x !== x || g.food.y !== y);
    }
  }
  /* exhaustive scan with random()=0 always lands on first free cell */
  let freeCount = 0;
  for (const cell of gridFill()) {
    if (!g.snake.some((s) => s.x === cell.x && s.y === cell.y)) freeCount++;
  }
  assert.ok(freeCount > 0);
  assert.equal(g.snake.some((s) => s.x === g.food.x && s.y === g.food.y), false);
  /* after eating, new food never lands on the lengthened body */
  g.status = 'running';
  g.food = { x: g.snake[0].x + 1, y: g.snake[0].y };
  const r = stepGame(g, 160);
  assert.equal(r.ate, true);
  assert.equal(g.snake.some((s) => s.x === g.food.x && s.y === g.food.y), false);
});

test('stepGame rejects progress while not running', () => {
  for (const status of ['ready', 'paused', 'over']) {
    const g = createGame({ random: () => 0 });
    g.status = status;
    const before = g.snake.map((s) => ({ ...s }));
    const r = stepGame(g, 160);
    assert.equal(r.moved, false);
    assert.deepEqual(g.snake, before);
  }
});

test('duplicate direction is ignored', () => {
  const g = createGame({ random: () => 0 });
  g.direction = 'right';
  g.queue = [];
  assert.equal(queueDirection(g, 'right'), 'duplicate');
  assert.deepEqual(g.queue, []);
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'up'), 'duplicate');
  assert.deepEqual(g.queue, ['up']);
});

test('direct 180 degree reversal is rejected', () => {
  const g = createGame({ random: () => 0 });
  g.direction = 'right';
  assert.equal(queueDirection(g, 'left'), 'reversal');
  assert.deepEqual(g.queue, []);
  assert.equal(g.direction, 'right');
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'down'), 'reversal');
  assert.deepEqual(g.queue, ['up']);
});

test('queue capacity is 0..2 and full queue drops newest input', () => {
  const g = createGame({ random: () => 0 });
  g.direction = 'right';
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.equal(g.queue.length, 2);
  assert.equal(queueDirection(g, 'down'), 'queue-full');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('down reports queue-full, then right reports reversal with queue unchanged', () => {
  const g = createGame({ random: () => 0 });
  g.direction = 'right';
  g.queue = [];
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  /* queue-full evaluated because tail is left and down is not reversal/duplicate */
  assert.equal(queueDirection(g, 'down'), 'queue-full');
  assert.deepEqual(g.queue, ['up', 'left']);
  /* right is opposite of tail left => reversal */
  assert.equal(queueDirection(g, 'right'), 'reversal');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('reversal is judged against the queue tail', () => {
  const g = createGame({ random: () => 0 });
  g.direction = 'right';
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'down'), 'reversal');
  assert.deepEqual(g.queue, ['up']);
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(queueDirection(g, 'right'), 'reversal');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('each tick consumes at most one queued direction', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  g.direction = 'right';
  g.queue.push('up', 'left');
  const r1 = stepGame(g, 160);
  assert.equal(r1.moved, true);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
  const r2 = stepGame(g, 160);
  assert.equal(r2.moved, true);
  assert.equal(g.direction, 'left');
  assert.deepEqual(g.queue, []);
});

test('repeated frames without interval leave position and queue untouched', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  g.direction = 'right';
  g.queue.push('up', 'left');
  const head = { ...g.snake[0] };
  for (let i = 0; i < 5; i++) {
    const r = stepGame(g, 60);
    assert.equal(r.moved, false);
    assert.deepEqual(g.snake[0], head);
    assert.deepEqual(g.queue, ['up', 'left']);
  }
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.snake[0].x, head.x + 1);
  assert.equal(g.snake[0].y, head.y);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
});

test('eating adds score, length, speed level and cuts interval', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  const head = g.snake[0];
  g.food = { x: head.x + 1, y: head.y };
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true);
  assert.equal(r.moved, true);
  assert.equal(g.score, 10);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.speedLevel, 2);
  assert.equal(g.intervalMs, 150);
});

test('speed caps at 70ms but keeps growing and scoring', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  for (let i = 0; i < 12; i++) {
    g.snake = [{ x: 5, y: 9 }, { x: 4, y: 9 }, { x: 3, y: 9 }];
    g.length = g.snake.length;
    g.direction = 'right';
    g.queue = [];
    g.food = { x: 6, y: 9 };
    const r = stepGame(g, g.intervalMs);
    assert.equal(r.ate, true);
    assert.equal(g.length, 4);
    assert.equal(g.snake.length, 4);
  }
  assert.equal(g.intervalMs, MIN_INTERVAL_MS);
  assert.equal(g.speedLevel, 13);
  assert.equal(g.score, 120);
});

test('consecutive eating reaches the 70ms floor', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  for (let i = 0; i < 9; i++) {
    g.snake = [{ x: 5, y: 9 }, { x: 4, y: 9 }, { x: 3, y: 9 }];
    g.length = g.snake.length;
    g.direction = 'right';
    g.queue = [];
    g.food = { x: 6, y: 9 };
    stepGame(g, g.intervalMs);
    assert.equal(g.length, 4);
    assert.equal(g.snake.length, 4);
  }
  assert.equal(g.speedLevel, 10);
  assert.equal(g.intervalMs, 70);
});

test('wall collision ends the game and clears the queue', () => {
  const g = createGame({ random: () => 0 });
  g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }];
  g.length = g.snake.length;
  g.direction = 'right';
  g.status = 'running';
  g.queue = [];
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('self collision ends the game and clears the queue', () => {
  const g = createGame({ random: () => 0 });
  g.snake = [{ x: 5, y: 5 }, { x: 6, y: 5 }, { x: 6, y: 6 }, { x: 5, y: 6 }, { x: 4, y: 6 }];
  g.length = g.snake.length;
  g.direction = 'down';
  g.status = 'running';
  g.queue = [];
  g.food = { x: 0, y: 0 };
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('pause clears the queue and resume keeps the current direction', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  g.direction = 'right';
  g.queue.push('up', 'left');
  assert.equal(togglePause(g), 'paused');
  assert.equal(g.status, 'paused');
  assert.deepEqual(g.queue, []);
  const before = g.snake.map((s) => ({ ...s }));
  assert.equal(stepGame(g, 160).moved, false);
  assert.deepEqual(g.snake, before);
  assert.equal(togglePause(g), 'resumed');
  assert.equal(g.status, 'running');
  const head = { ...g.snake[0] };
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.snake[0].x, head.x + 1);
  assert.equal(g.snake[0].y, head.y);
  assert.equal(g.direction, 'right');
});

test('resetGame clears snake, queue, score, length and speed', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  g.snake = [{ x: 9, y: 9 }, { x: 8, y: 9 }, { x: 7, y: 9 }, { x: 6, y: 9 }];
  g.length = 4;
  g.score = 30;
  g.speedLevel = 4;
  g.intervalMs = 130;
  g.queue.push('up');
  resetGame(g);
  assert.equal(g.status, 'ready');
  assert.deepEqual(g.queue, []);
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.snake.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, BASE_INTERVAL_MS);
  assert.equal(g.direction, 'right');
  assert.equal(g.food !== null, true);
});

test('getSnapshot returns a deep copy', () => {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  g.queue.push('up', 'left');
  const snap = getSnapshot(g);
  snap.snake[0].x = 99;
  snap.queue.push('down');
  snap.food.x = 77;
  snap.score = 555;
  assert.notEqual(g.snake[0].x, 99);
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.notEqual(g.food.x, 77);
  assert.equal(g.score, 0);
});
