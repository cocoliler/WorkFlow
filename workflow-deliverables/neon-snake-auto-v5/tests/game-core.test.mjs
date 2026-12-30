import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE,
  createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot
} from '../src/core.js';

function started() {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  return g;
}

function eatOnce(g) {
  const head = g.snake[0];
  g.food = { x: head.x + 1, y: head.y };
}

test('1 constants and 20x20 board with 160ms base', () => {
  const g = createGame();
  assert.equal(GRID_SIZE, 20);
  assert.equal(g.gridSize, 20);
  assert.equal(BASE_INTERVAL_MS, 160);
  assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70);
  assert.equal(SCORE_PER_FOOD, 10);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.status, 'ready');
  assert.equal(g.snake.length, 3);
});

test('2 food never spawns on snake body', () => {
  const g = createGame({ random: () => 0 });
  for (const cell of g.snake) assert.notDeepEqual(cell, g.food);
  const g2 = createGame({ random: () => 0.999 });
  assert.deepEqual(g2.food, { x: 19, y: 19 });
});

test('3 non running states reject stepping', () => {
  const g = createGame();
  const before = getSnapshot(g);
  assert.equal(stepGame(g, 1000).moved, false);
  assert.deepEqual(getSnapshot(g), before);
  g.status = 'paused';
  assert.equal(stepGame(g, 1000).moved, false);
  g.status = 'over';
  assert.equal(stepGame(g, 1000).moved, false);
});

test('4 duplicate input is ignored', () => {
  const g = started();
  assert.equal(queueDirection(g, 'right'), 'duplicate');
  assert.deepEqual(g.queue, []);
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'up'), 'duplicate');
  assert.deepEqual(g.queue, ['up']);
});

test('5 direct reversal is rejected', () => {
  const g = started();
  assert.equal(queueDirection(g, 'left'), 'reversal');
  assert.equal(g.direction, 'right');
  assert.deepEqual(g.queue, []);
});

test('6 capacity two then queue-full keeps first two', () => {
  const g = started();
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.equal(g.queue.length, 2);
  assert.equal(queueDirection(g, 'down'), 'queue-full');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('7 reversal is checked against queue tail', () => {
  const g = started();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(queueDirection(g, 'right'), 'reversal');
  assert.deepEqual(g.queue, ['up', 'left']);
  const h = started();
  queueDirection(h, 'up');
  assert.equal(queueDirection(h, 'down'), 'reversal');
  assert.deepEqual(h.queue, ['up']);
});

test('8 queue-full when tail is not reverse of new input', () => {
  const g = started();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  const res = queueDirection(g, 'down');
  assert.equal(res, 'queue-full');
  assert.notEqual(res, 'reversal');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('9 each step consumes exactly one queued turn', () => {
  const g = started();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  stepGame(g, 160);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
  assert.equal(g.snake[0].y, g.snake[1].y - 1);
});

test('10 multiple snapshots before tick keep state, one step moves one cell', () => {
  const g = started();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  const snap = getSnapshot(g);
  for (let i = 0; i < 50; i++) assert.deepEqual(getSnapshot(g), snap);
  assert.deepEqual(g.queue, ['up', 'left']);
  const res = stepGame(g, 160);
  assert.equal(res.moved, true);
  assert.equal(g.queue.length, 1);
  assert.equal(g.snake.length, 3);
});

test('11 eating gives +10 score, +1 length, +1 speed level, -10ms interval', () => {
  const g = started();
  eatOnce(g);
  const res = stepGame(g, 160);
  assert.equal(res.ate, true);
  assert.equal(g.score, 10);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.speedLevel, 2);
  assert.equal(g.intervalMs, 150);
});

test('12 interval floor at 70ms while growth and scoring continue', () => {
  const g = started();
  for (let i = 0; i < 30; i++) {
    g.snake = [{ x: 2, y: 10 }, { x: 1, y: 10 }, { x: 0, y: 10 }];
    g.direction = 'right';
    g.queue.length = 0;
    g.food = { x: 3, y: 10 };
    const score = g.score;
    stepGame(g, g.intervalMs);
    assert.equal(g.score, score + 10);
    assert.equal(g.length, g.snake.length);
  }
  assert.equal(g.intervalMs, 70);
  assert.equal(g.speedLevel, 31);
});

test('13 interval reaches exactly 70ms after consecutive eats', () => {
  const g = started();
  const seen = [];
  for (let i = 0; i < 9; i++) {
    g.snake = [{ x: 1, y: 1 }, { x: 0, y: 1 }];
    g.direction = 'right';
    g.queue.length = 0;
    g.food = { x: 2, y: 1 };
    stepGame(g, g.intervalMs);
    seen.push(g.intervalMs);
  }
  assert.deepEqual(seen, [150, 140, 130, 120, 110, 100, 90, 80, 70]);
  assert.equal(g.speedLevel, 10);
});

test('14 wall hit ends game and clears queue', () => {
  const g = createGame({ random: () => 0 });
  g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }];
  g.direction = 'right';
  g.status = 'running';
  g.food = { x: 0, y: 0 };
  g.queue = [];
  const res = stepGame(g, 160);
  assert.equal(res.gameOver, true);
  assert.equal(res.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('15 self collision ends game and clears queue', () => {
  const g = createGame({ random: () => 0 });
  g.snake = [{ x: 5, y: 5 }, { x: 5, y: 6 }, { x: 4, y: 6 }, { x: 4, y: 5 }, { x: 4, y: 4 }, { x: 6, y: 5 }];
  g.direction = 'down';
  g.status = 'running';
  g.food = { x: 0, y: 0 };
  g.queue = [];
  const res = stepGame(g, 160);
  assert.equal(g.status, 'over');
  assert.equal(res.gameOver, true);
  assert.deepEqual(g.queue, []);
});

test('16 pause clears queue and resume keeps original direction', () => {
  const g = started();
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  assert.equal(togglePause(g), 'paused');
  assert.deepEqual(g.queue, []);
  assert.equal(togglePause(g), 'running');
  assert.equal(g.direction, 'right');
  const head = g.snake[0];
  stepGame(g, 160);
  assert.equal(g.snake[0].y, head.y);
  assert.equal(g.snake[0].x, head.x + 1);
});

test('17 resetGame clears snake, queue, score, length and speed', () => {
  const g = started();
  queueDirection(g, 'up');
  g.score = 70;
  g.length = 9;
  g.speedLevel = 8;
  g.intervalMs = 90;
  g.status = 'over';
  resetGame(g);
  assert.equal(g.status, 'ready');
  assert.deepEqual(g.queue, []);
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.direction, 'right');
  assert.equal(g.snake.length, 3);
  assert.ok(g.food);
});

test('18 getSnapshot returns a deep copy', () => {
  const g = started();
  queueDirection(g, 'up');
  const snap = getSnapshot(g);
  snap.snake[0].x = -100;
  snap.queue.push('left');
  snap.food.x = -7;
  assert.notEqual(g.snake[0].x, -100);
  assert.deepEqual(g.queue, ['up']);
  assert.notEqual(g.food.x, -7);
});
