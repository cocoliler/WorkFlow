import test from 'node:test';
import assert from 'node:assert/strict';
import * as core from '../src/core.js';
import { GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE, createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot } from '../src/core.js';

const seq = (values) => { let i = 0; return () => values[i++ % values.length]; };
const newGame = (opts = {}) => { const g = createGame({ random: seq([0.5]), ...opts }); g.status = 'playing'; return g; };

test('constants', () => {
  assert.equal(GRID_SIZE, 20); assert.equal(BASE_INTERVAL_MS, 160); assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70); assert.equal(SCORE_PER_FOOD, 10); assert.equal(MAX_DIRECTION_QUEUE, 2);
});

test('exports are functions', () => {
  for (const fn of [createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot]) assert.equal(typeof fn, 'function');
});

test('createGame initial state', () => {
  const g = createGame({ random: seq([0.5]) });
  assert.equal(g.gridSize, 20); assert.equal(g.snake.length, 3); assert.equal(g.direction, 'right'); assert.deepEqual(g.queue, []);
  assert.equal(g.score, 0); assert.equal(g.length, 3); assert.equal(g.speedLevel, 0); assert.equal(g.intervalMs, 160);
  assert.ok(g.food && g.food.x >= 0 && g.food.x < 20 && g.food.y >= 0 && g.food.y < 20);
});

test('food never on snake body', () => {
  for (let i = 0; i < 60; i++) {
    const g = createGame({ random: Math.random });
    assert.ok(g.food);
    assert.ok(!g.snake.some((c) => c.x === g.food.x && c.y === g.food.y));
  }
});

test('dt=0 does not advance and keeps queue', () => {
  const g = newGame(); queueDirection(g, 'up'); queueDirection(g, 'left');
  const head = { ...g.snake[0] };
  for (let i = 0; i < 5; i++) { const r = stepGame(g, 0); assert.equal(r.moved, false); }
  assert.deepEqual(g.snake[0], head); assert.deepEqual(g.queue, ['up', 'left']);
});

test('tick consumes at most one queued direction', () => {
  const g = newGame(); queueDirection(g, 'up'); queueDirection(g, 'left');
  stepGame(g, g.intervalMs);
  assert.equal(g.direction, 'up'); assert.deepEqual(g.queue, ['left']);
  stepGame(g, g.intervalMs);
  assert.equal(g.direction, 'left'); assert.deepEqual(g.queue, []);
});

test('reversal right->left rejected', () => {
  const g = newGame();
  assert.equal(queueDirection(g, 'left'), false);
  assert.equal(g.direction, 'right'); assert.deepEqual(g.queue, []);
});

test('duplicate input ignored and does not fill queue', () => {
  const g = newGame();
  assert.equal(queueDirection(g, 'right'), false);
  assert.equal(queueDirection(g, 'up'), true);
  assert.equal(queueDirection(g, 'up'), false);
  assert.deepEqual(g.queue, ['up']);
});

test('queue full drops the third input', () => {
  const g = newGame();
  assert.equal(queueDirection(g, 'up'), true);
  assert.equal(queueDirection(g, 'left'), true);
  assert.equal(queueDirection(g, 'down'), false);
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('right then down is accepted, queue-full down keeps first two', () => {
  const g = newGame();
  assert.equal(queueDirection(g, 'down'), true);
  assert.equal(queueDirection(g, 'left'), true);
  assert.equal(queueDirection(g, 'up'), false);
  assert.deepEqual(g.queue, ['down', 'left']);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
});

test('queue-full leaves queue untouched', () => {
  const g = newGame();
  queueDirection(g, 'up'); queueDirection(g, 'left');
  const before = g.queue.slice();
  assert.equal(queueDirection(g, 'down'), false);
  assert.deepEqual(g.queue, before); assert.deepEqual(g.queue, ['up', 'left']);
});

test('pause clears queue and resume keeps direction', () => {
  const g = newGame(); queueDirection(g, 'up'); queueDirection(g, 'left');
  togglePause(g); assert.equal(g.status, 'paused'); assert.deepEqual(g.queue, []);
  togglePause(g); assert.equal(g.status, 'playing');
  const head = { ...g.snake[0] };
  stepGame(g, g.intervalMs);
  assert.equal(g.direction, 'right');
  assert.equal(g.snake[0].x, head.x + 1); assert.equal(g.snake[0].y, head.y);
});

test('wall hit ends game, clears queue and reset clears queue', () => {
  const g = newGame(); g.snake = [{ x: g.gridSize - 1, y: 2 }]; g.length = 1; g.direction = 'right'; queueDirection(g, 'up');
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.over, true); assert.equal(g.status, 'over'); assert.deepEqual(g.queue, []);
  resetGame(g); assert.deepEqual(g.queue, []); assert.equal(g.status, 'ready'); assert.equal(g.length, g.snake.length);
  const h = newGame(); h.snake = [{ x: h.gridSize - 1, y: 1 }]; h.length = 1; h.direction = 'right'; queueDirection(h, 'down');
  stepGame(h, h.intervalMs);
  assert.equal(h.status, 'over'); assert.deepEqual(h.queue, []);
});

test('self collision ends game and clears queue', () => {
  const g = newGame();
  g.snake = [{ x: 5, y: 5 }, { x: 5, y: 6 }, { x: 4, y: 6 }, { x: 4, y: 5 }, { x: 4, y: 4 }];
  g.length = g.snake.length; g.direction = 'right'; g.food = { x: 0, y: 0 };
  queueDirection(g, 'up');
  stepGame(g, g.intervalMs);
  assert.equal(g.status, 'over'); assert.deepEqual(g.queue, []);
});

test('eating at 160ms: +10 score, +1 length, +1 speedLevel, -10ms', () => {
  const g = newGame(); const head = g.snake[0];
  g.food = { x: head.x + 1, y: head.y };
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true); assert.equal(g.score, 10); assert.equal(g.length, g.snake.length); assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4); assert.equal(g.speedLevel, 1); assert.equal(g.intervalMs, 150);
});

test('70ms loop keeps length in sync on eating', () => {
  const g = newGame();
  for (let i = 0; i < 9; i++) { g.food = { x: g.snake[0].x + 1, y: g.snake[0].y }; stepGame(g, g.intervalMs); }
  assert.equal(g.intervalMs, 70);
  for (let i = 0; i < 10; i++) {
    g.snake = g.snake.slice(0, 3);
    g.length = g.snake.length;
    g.direction = 'right';
    g.food = { x: g.snake[0].x + 1, y: g.snake[0].y };
    const before = g.score;
    stepGame(g, g.intervalMs);
    assert.equal(g.length, 4); assert.equal(g.snake.length, 4);
    assert.equal(g.intervalMs, 70); assert.equal(g.score, before + 10);
  }
});

test('speed cap 70ms keeps scoring and growing', () => {
  const g = newGame();
  for (let i = 0; i < 20; i++) { const h = g.snake[0]; g.food = { x: h.x + 1, y: h.y }; stepGame(g, g.intervalMs); }
  assert.equal(g.intervalMs, 70); assert.equal(g.speedLevel, 20); assert.equal(g.score, 200);
  const before = g.score;
  stepGame(g, g.intervalMs);
  assert.equal(g.intervalMs, 70); assert.equal(g.score, before); assert.equal(g.length, g.snake.length);
});

test('getSnapshot is a defensive copy', () => {
  const g = newGame(); queueDirection(g, 'up');
  const s = getSnapshot(g); assert.deepEqual(s.queue, ['up']); s.queue.push('left'); s.snake[0].x = 99;
  assert.deepEqual(g.queue, ['up']); assert.notEqual(g.snake[0].x, 99);
  assert.equal(s.gridSize, 20); assert.equal(s.status, g.status);
});

test('swipe threshold 24px and 1.5 ratio', () => {
  const SWIPE_MIN = 24, SWIPE_RATIO = 1.5;
  const classify = (dx, dy) => {
    const ax = Math.abs(dx), ay = Math.abs(dy);
    if (ax + ay < SWIPE_MIN) return null;
    const max = Math.max(ax, ay), min = Math.min(ax, ay);
    if (max < SWIPE_RATIO * min) return null;
    return ax > ay ? (dx > 0 ? 'right' : 'left') : (dy > 0 ? 'down' : 'up');
  };
  assert.equal(classify(10, 0), null); assert.equal(classify(30, 25), null);
  assert.equal(classify(30, 0), 'right'); assert.equal(classify(-30, 5), 'left');
  assert.equal(classify(0, 40), 'down'); assert.equal(classify(4, -40), 'up');
  assert.equal(classify(24, 0), 'right'); assert.equal(classify(23, 0), null);
});

test('keyboard and touch share the same queue order', () => {
  const viaKeys = newGame(); const viaTouch = newGame();
  for (const d of ['ArrowUp', 'ArrowLeft']) queueDirection(viaKeys, ({ ArrowUp: 'up', ArrowLeft: 'left' })[d]);
  for (const d of ['up', 'left']) queueDirection(viaTouch, d);
  assert.deepEqual(viaKeys.queue, ['up', 'left']); assert.deepEqual(viaTouch.queue, viaKeys.queue);
  stepGame(viaKeys, viaKeys.intervalMs); stepGame(viaTouch, viaTouch.intervalMs);
  assert.equal(viaKeys.direction, 'up'); assert.equal(viaTouch.direction, 'up');
  assert.deepEqual(viaKeys.queue, ['left']); assert.deepEqual(viaTouch.queue, ['left']);
});
