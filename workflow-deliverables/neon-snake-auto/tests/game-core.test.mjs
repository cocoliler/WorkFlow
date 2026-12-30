import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS,
  SCORE_PER_FOOD, MAX_DIRECTION_QUEUE, createGame, queueDirection,
  stepGame, togglePause, resetGame, getSnapshot,
} from '../src/core.js';

function running(overrides = {}) {
  const g = createGame();
  g.status = 'running';
  Object.assign(g, overrides);
  return g;
}

function head(g) {
  return { x: g.snake[0].x, y: g.snake[0].y };
}

test('constants and 20x20 / 160ms defaults', () => {
  assert.equal(GRID_SIZE, 20);
  assert.equal(BASE_INTERVAL_MS, 160);
  assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70);
  assert.equal(SCORE_PER_FOOD, 10);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
  const g = createGame();
  assert.equal(g.gridSize, 20);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.status, 'ready');
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.deepEqual(g.queue, []);
  assert.equal(g.direction, 'right');
  assert.deepEqual(g.snake, [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }]);
});

test('food is always placed on an empty cell', () => {
  for (let i = 0; i < 50; i++) {
    const g = createGame({ random: () => i / 50 });
    const occupied = g.snake.some((s) => s.x === g.food.x && s.y === g.food.y);
    assert.equal(occupied, false);
    assert.ok(g.food.x >= 0 && g.food.x < 20 && g.food.y >= 0 && g.food.y < 20);
  }
});

test('queueDirection rejects when not running', () => {
  const g = createGame();
  const r = queueDirection(g, 'up');
  assert.equal(r.accepted, false);
  assert.equal(r.reason, 'not-running');
  assert.deepEqual(g.queue, []);
});

test('queueDirection rejects duplicate and direct reversal', () => {
  const g = running();
  assert.equal(queueDirection(g, 'left').reason, 'reversal');
  assert.equal(queueDirection(g, 'right').reason, 'duplicate');
  assert.deepEqual(g.queue, []);
});

test('queueDirection buffers two turns and rejects the third', () => {
  const g = running();
  assert.equal(queueDirection(g, 'up').accepted, true);
  assert.equal(queueDirection(g, 'left').accepted, true);
  assert.deepEqual(g.queue, ['up', 'left']);
  const r = queueDirection(g, 'down');
  assert.equal(r.accepted, false);
  assert.equal(r.reason, 'reversal');
  assert.equal(queueDirection(g, 'right').reason, 'queue-full');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('reversal is compared against the queue tail', () => {
  const g = running();
  assert.equal(queueDirection(g, 'up').accepted, true);
  assert.equal(queueDirection(g, 'down').reason, 'reversal');
  assert.equal(queueDirection(g, 'up').reason, 'duplicate');
  assert.deepEqual(g.queue, ['up']);
});

test('each step consumes at most one queued direction', () => {
  const g = running();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  assert.equal(g.queue.length, 2);
  const first = stepGame(g);
  assert.equal(first.moved, true);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.snake[0], { x: 10, y: 9 });
  assert.deepEqual(g.queue, ['left']);
  const second = stepGame(g);
  assert.equal(second.moved, true);
  assert.equal(g.direction, 'left');
  assert.deepEqual(g.snake[0], { x: 9, y: 9 });
  assert.deepEqual(g.queue, []);
});

test('repeated snapshots do not advance, then one step moves one cell', () => {
  const g = running();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  const base = getSnapshot(g);
  const a = getSnapshot(g);
  const b = getSnapshot(g);
  const c = getSnapshot(g);
  assert.deepEqual(a.snake, base.snake);
  assert.deepEqual(b.snake, base.snake);
  assert.deepEqual(c.snake, base.snake);
  assert.deepEqual(c.queue, ['up', 'left']);
  assert.equal(c.queue.length, 2);
  stepGame(g);
  assert.deepEqual(head(g), { x: 10, y: 9 });
  assert.equal(g.queue.length, 1);
  assert.deepEqual(g.queue, ['left']);
});

test('eating grows the snake, scores 10 and shortens the interval by 10ms', () => {
  const g = running();
  g.food = { x: 11, y: 10 };
  const res = stepGame(g);
  assert.equal(res.ate, true);
  assert.equal(res.speedUp, true);
  assert.equal(g.score, 10);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.speedLevel, 2);
  assert.equal(g.intervalMs, 150);
  assert.equal(g.snake.some((s) => s.x === g.food.x && s.y === g.food.y), false);
});

test('interval stops at 70ms while growth and score continue', () => {
  const g = running();
  g.intervalMs = 70;
  g.food = { x: 11, y: 10 };
  const res = stepGame(g);
  assert.equal(res.ate, true);
  assert.equal(res.speedUp, false);
  assert.equal(g.intervalMs, 70);
  assert.equal(g.score, 10);
  assert.equal(g.length, 4);
  assert.equal(g.speedLevel, 2);
});

test('interval never drops below 70ms across many meals', () => {
  const g = running();
  for (let i = 0; i < 12; i++) {
    g.food = { x: g.snake[0].x + 1, y: g.snake[0].y };
    if (g.snake[0].x + 1 >= g.gridSize) break;
    stepGame(g);
  }
  assert.ok(g.intervalMs >= MIN_INTERVAL_MS);
  assert.equal(g.intervalMs, MIN_INTERVAL_MS);
});

test('hitting the wall ends the game and clears the queue', () => {
  const g = running();
  g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }];
  g.direction = 'right';
  g.queue = ['up'];
  const res = stepGame(g);
  assert.equal(res.gameOver, true);
  assert.equal(res.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('hitting its own body ends the game', () => {
  const g = running();
  g.snake = [
    { x: 5, y: 5 }, { x: 4, y: 5 }, { x: 3, y: 5 }, { x: 3, y: 4 },
    { x: 4, y: 4 }, { x: 5, y: 4 }, { x: 6, y: 4 }, { x: 6, y: 5 },
  ];
  g.direction = 'right';
  g.queue = ['up'];
  const res = stepGame(g);
  assert.equal(res.gameOver, true);
  assert.equal(res.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('pausing clears the queue and resuming continues on the old direction', () => {
  const g = running();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  assert.equal(togglePause(g), 'paused');
  assert.equal(g.status, 'paused');
  assert.deepEqual(g.queue, []);
  const blocked = stepGame(g);
  assert.equal(blocked.moved, false);
  assert.deepEqual(head(g), { x: 10, y: 10 });
  assert.equal(togglePause(g), 'running');
  stepGame(g);
  assert.equal(g.direction, 'right');
  assert.deepEqual(head(g), { x: 11, y: 10 });
  assert.deepEqual(g.queue, []);
});

test('reset clears queue, input, score and speed', () => {
  const g = running();
  queueDirection(g, 'up');
  g.score = 40;
  g.intervalMs = 120;
  g.speedLevel = 4;
  resetGame(g);
  assert.equal(g.status, 'ready');
  assert.deepEqual(g.queue, []);
  assert.equal(g.direction, 'right');
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, 160);
  assert.deepEqual(g.snake, [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }]);
  g.status = 'running';
  assert.equal(queueDirection(g, 'up').accepted, true);
});

test('stepGame is a no-op unless running', () => {
  const g = createGame();
  const res = stepGame(g);
  assert.equal(res.moved, false);
  assert.equal(res.gameOver, false);
  assert.deepEqual(head(g), { x: 10, y: 10 });
});

test('getSnapshot returns a deep copy', () => {
  const g = running();
  queueDirection(g, 'up');
  const snap = getSnapshot(g);
  snap.snake[0].x = 99;
  snap.queue.push('left');
  assert.equal(g.snake[0].x, 10);
  assert.deepEqual(g.queue, ['up']);
});
