import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE,
  createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot
} from '../src/core.js';

function fresh(food) {
  const g = createGame({ random: () => 0 });
  g.status = 'running';
  g._acc = 0;
  g.food = food || { x: 17, y: 17 };
  return g;
}

function bodyHas(g, p) { return g.snake.some(s => s.x === p.x && s.y === p.y); }

test('T1 constants: 20x20 grid, 160ms base interval, tunables', () => {
  const g = createGame({ random: () => 0 });
  assert.equal(GRID_SIZE, 20);
  assert.equal(BASE_INTERVAL_MS, 160);
  assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70);
  assert.equal(SCORE_PER_FOOD, 10);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
  assert.equal(g.gridSize, 20);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.status, 'ready');
  assert.equal(g.speedLevel, 0);
  assert.equal(g.score, 0);
});

test('T2 food never spawns on a snake cell and stays inside the 20x20 grid', () => {
  for (const r of [0, 0.13, 0.5, 0.77, 0.999999]) {
    const g = createGame({ random: () => r });
    assert.ok(g.food, 'food exists');
    assert.ok(g.food.x >= 0 && g.food.x < 20 && g.food.y >= 0 && g.food.y < 20, 'food within 20x20');
    assert.ok(!bodyHas(g, g.food), 'food off the snake body');
    for (let y = 0; y < 20; y++) {
      for (let x = 0; x < 20; x++) {
        const occupied = g.snake.some(s => s.x === x && s.y === y);
        assert.ok(!occupied || g.food === null || g.food.x !== x || g.food.y !== y);
      }
    }
  }
});

test('T3 stepGame refuses to advance unless status is running', () => {
  const g = createGame({ random: () => 0 });
  const before = JSON.stringify(getSnapshot(g));
  let r = stepGame(g, 160);
  assert.equal(r.moved, false);
  assert.equal(r.ate, false);
  assert.equal(JSON.stringify(getSnapshot(g)), before);
  g.status = 'paused';
  assert.equal(stepGame(g, 160).moved, false);
  g.status = 'over';
  assert.equal(stepGame(g, 160).moved, false);
});

test('T4 queueDirection reports duplicate for the same direction', () => {
  const g = fresh();
  assert.equal(queueDirection(g, 'right'), 'duplicate');
  assert.deepEqual(g.queue, []);
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'up'), 'duplicate');
  assert.deepEqual(g.queue, ['up']);
});

test('T5 queueDirection rejects a direct 180 degree reversal', () => {
  const g = fresh();
  assert.equal(queueDirection(g, 'left'), 'reversal');
  assert.deepEqual(g.queue, []);
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'down'), 'reversal');
  assert.deepEqual(g.queue, ['up']);
});

test('T6 queue capacity is 2 and a full queue drops the newest input', () => {
  const g = fresh();
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(queueDirection(g, 'down'), 'queue-full');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(queueDirection(g, 'right'), 'reversal');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('T7 reversal is measured against the tail of the queue', () => {
  const g = fresh();
  queueDirection(g, 'up');
  assert.equal(queueDirection(g, 'down'), 'reversal');
  assert.deepEqual(g.queue, ['up']);
  queueDirection(g, 'left');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('T8 each movement tick consumes at most one queued direction', () => {
  const g = fresh();
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
  assert.deepEqual(g.snake[0], { x: 10, y: 9 });
  const r2 = stepGame(g, 150);
  assert.equal(r2.moved, true);
  assert.equal(g.direction, 'left');
  assert.deepEqual(g.queue, []);
  assert.deepEqual(g.snake[0], { x: 9, y: 9 });
});

test('T9 sub-tick snapshots are stable, then one step advances exactly one cell', () => {
  const g = fresh();
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  assert.equal(queueDirection(g, 'up'), 'queued');
  const head = { x: 10, y: 10 };
  const before = getSnapshot(g);
  for (let i = 0; i < 5; i++) {
    const r = stepGame(g, 60);
    assert.equal(r.moved, false);
    assert.deepEqual(getSnapshot(g), before);
    assert.deepEqual(g.queue, ['up']);
  }
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
  assert.deepEqual(g.snake[0], { x: head.x, y: head.y - 1 });
});

test('T10 eating food gives +10 score, +1 length, +1 level and -10ms', () => {
  const g = fresh({ x: 6, y: 10 });
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = 3;
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(r.ate, true);
  assert.equal(g.score, 10);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, 150);
  assert.ok(g.food);
  assert.ok(!bodyHas(g, g.food));
});

test('T11 eating again at the 70ms cap still grows and scores', () => {
  const g = fresh({ x: 6, y: 10 });
  g.intervalMs = 70;
  g.speedLevel = 9;
  g.score = 90;
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = g.snake.length;
  g.direction = 'right';
  g.queue = [];
  g.food = { x: 6, y: 10 };
  g._acc = 0;
  const scoreBefore = g.score;
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.score, scoreBefore + 10);
  assert.equal(g.speedLevel, 10);
  assert.equal(g.intervalMs, 70);
});

test('T12 repeated eating reaches the 70ms floor and stays capped', () => {
  const g = fresh({ x: 6, y: 10 });
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = g.snake.length;
  g.direction = 'right';
  g.queue = [];
  g._acc = 0;
  for (let i = 0; i < 9; i++) {
    g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
    g.length = g.snake.length;
    g.direction = 'right';
    g.queue = [];
    g.food = { x: 6, y: 10 };
    g._acc = 0;
    const r = stepGame(g, g.intervalMs);
    assert.equal(r.ate, true);
    assert.equal(g.length, 4);
    assert.equal(g.snake.length, 4);
  }
  assert.equal(g.intervalMs, 70);
  assert.equal(g.speedLevel, 9);
  const scoreBefore = g.score;
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = g.snake.length;
  g.direction = 'right';
  g.queue = [];
  g.food = { x: 6, y: 10 };
  g._acc = 0;
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.score, scoreBefore + 10);
  assert.equal(g.speedLevel, 10);
  assert.equal(g.intervalMs, 70);
});

test('T13 hitting a wall ends the game and clears the queue', () => {
  const g = fresh();
  g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }];
  g.length = 3;
  g.direction = 'right';
  g.status = 'running';
  g.queue = [];
  g._acc = 0;
  const r = stepGame(g, 160);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('T14 self collision into a middle body cell ends the game and clears the queue', () => {
  const g = fresh();
  g.snake = [
    { x: 5, y: 5 }, { x: 5, y: 6 }, { x: 6, y: 6 }, { x: 6, y: 5 },
    { x: 6, y: 4 }, { x: 5, y: 4 }, { x: 4, y: 4 }, { x: 4, y: 5 }
  ];
  g.length = g.snake.length;
  g.direction = 'right';
  g.queue = ['up'];
  g._acc = 0;
  const r = stepGame(g, 160);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('T15 togglePause clears the queue and resumes along the original direction', () => {
  const g = fresh();
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  g.direction = 'right';
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  togglePause(g);
  assert.equal(g.status, 'paused');
  assert.deepEqual(g.queue, []);
  togglePause(g);
  assert.equal(g.status, 'running');
  g._acc = 0;
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.direction, 'right');
  assert.deepEqual(g.snake[0], { x: 11, y: 10 });
  assert.deepEqual(g.queue, []);
});

test('T16 resetGame clears snake, queue, score, length and speed', () => {
  const g = fresh();
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = 3;
  g.score = 120;
  g.speedLevel = 4;
  g.intervalMs = 120;
  g.queue = ['up', 'left'];
  resetGame(g);
  assert.equal(g.status, 'ready');
  assert.deepEqual(g.queue, []);
  assert.equal(g.score, 0);
  assert.equal(g.speedLevel, 0);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.length, g.snake.length);
  assert.ok(g.length >= 3);
  assert.ok(g.food);
  assert.ok(!bodyHas(g, g.food));
});

test('T17 getSnapshot returns an independent deep copy', () => {
  const g = fresh();
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  const snap = getSnapshot(g);
  snap.snake[0].x = 99;
  snap.queue.push('down');
  snap.food.x = 0;
  assert.equal(g.snake[0].x, 10);
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(g.food.x, 17);
  assert.notEqual(snap.snake, g.snake);
  assert.notEqual(snap.queue, g.queue);
  assert.notEqual(snap.food, g.food);
});
