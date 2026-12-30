import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS,
  SCORE_PER_FOOD, MAX_DIRECTION_QUEUE,
  createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot
} from '../src/core.js';

function resetLen3(g) {
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = 3;
  g.direction = 'right';
  g.queue = [];
  g.food = { x: 6, y: 10 };
}

function dirEq(a, b) {
  assert.equal(a.moved, b.moved);
  assert.equal(a.ate, b.ate);
  assert.equal(a.gameOver, b.gameOver);
}

test('T01 常量与初始状态: 20x20 网格, 160ms 间隔', () => {
  const g = createGame(() => 0);
  assert.equal(GRID_SIZE, 20);
  assert.equal(BASE_INTERVAL_MS, 160);
  assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70);
  assert.equal(SCORE_PER_FOOD, 10);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
  assert.equal(g.gridSize, 20);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.status, 'ready');
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.snake.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.deepEqual(g.snake[0], { x: 5, y: 10 });
});

test('T02 食物只生成在空格且在棋盘内', () => {
  for (let k = 0; k < 30; k++) {
    const g = createGame();
    const f = g.food;
    assert.ok(f !== null, 'food non-null');
    assert.ok(f.x >= 0 && f.x < 20 && f.y >= 0 && f.y < 20, 'food in board');
    let inSnake = false;
    for (let y = 0; y < 20; y++) {
      for (let x = 0; x < 20; x++) {
        const occupied = g.snake.some((s) => s.x === x && s.y === y);
        assert.ok(!occupied || g.food === null || g.food.x !== x || g.food.y !== y, 'food never on snake');
        if (g.food && g.food.x === x && g.food.y === y && occupied) inSnake = true;
      }
    }
    assert.equal(inSnake, false);
  }
});

test('T03 非 running 状态拒绝推进', () => {
  const g = createGame();
  const before = getSnapshot(g);
  assert.equal(before.status, 'ready');
  assert.equal(stepGame(g, 999).moved, false);
  assert.deepEqual(getSnapshot(g), before);

  g.status = 'running';
  togglePause(g);
  assert.equal(g.status, 'paused');
  assert.equal(stepGame(g, 999).moved, false);
  assert.equal(g.status, 'paused');

  g.status = 'over';
  assert.equal(stepGame(g, 999).moved, false);
  assert.equal(g.status, 'over');

  g.status = 'ready';
  assert.deepEqual(getSnapshot(g), before);
});

test('T04 同向重复返回 duplicate 不占容量', () => {
  const g = createGame();
  g.status = 'running';
  assert.equal(queueDirection(g, 'right'), 'duplicate');
  assert.deepEqual(g.queue, []);
});

test('T05 直接 180 度反向返回 reversal', () => {
  const g = createGame();
  g.status = 'running';
  assert.equal(queueDirection(g, 'left'), 'reversal');
  assert.deepEqual(g.queue, []);
});

test('T06 队列容量 2 与满队列 queue-full', () => {
  const g = createGame();
  g.status = 'running';
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(queueDirection(g, 'down'), 'queue-full');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('T07 满队列下与队尾反向返回 reversal 且队列不变', () => {
  const g = createGame();
  g.status = 'running';
  assert.equal(queueDirection(g, 'up'), 'queued');
  assert.equal(queueDirection(g, 'left'), 'queued');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(queueDirection(g, 'right'), 'reversal');
  assert.deepEqual(g.queue, ['up', 'left']);
});

test('T08 队尾反向判定 (上,下) 只保留 上', () => {
  const g = createGame();
  g.status = 'running';
  queueDirection(g, 'up');
  assert.equal(queueDirection(g, 'down'), 'reversal');
  assert.deepEqual(g.queue, ['up']);
});

test('T09 每个节拍只消费 1 条转向', () => {
  const g = createGame();
  g.status = 'running';
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  g.direction = 'right';
  g.queue = [];
  g.food = null;
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  const r1 = stepGame(g, 160);
  assert.equal(r1.moved, true);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
  assert.deepEqual(g.snake[0], { x: 10, y: 9 });
  const r2 = stepGame(g, 160);
  assert.equal(r2.moved, true);
  assert.equal(g.direction, 'left');
  assert.deepEqual(g.queue, []);
  assert.deepEqual(g.snake[0], { x: 9, y: 9 });
});

test('T10 未推进时快照不变, 一次到期节拍移动一格', () => {
  const g = createGame();
  g.status = 'running';
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  g.direction = 'right';
  g.queue = ['up', 'left'];
  g.food = null;
  const head = { x: 10, y: 10 };
  const before = getSnapshot(g);
  for (let i = 0; i < 5; i++) {
    const r = stepGame(g, 60);
    assert.equal(r.moved, false);
    assert.deepEqual(g.queue, ['up', 'left']);
    assert.deepEqual(g.snake[0], head);
    assert.deepEqual(getSnapshot(g), before);
  }
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.direction, 'up');
  assert.deepEqual(g.queue, ['left']);
  assert.deepEqual(g.snake[0], { x: head.x, y: head.y - 1 });
});

test('T11 进食 +10 / 长度+1 / 等级+1 / 间隔-10', () => {
  const g = createGame(() => 0);
  g.status = 'running';
  resetLen3(g);
  g.food = { x: 6, y: 10 };
  const r = stepGame(g, 160);
  assert.equal(r.ate, true);
  assert.equal(g.score, 10);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.speedLevel, 2);
  assert.equal(g.intervalMs, 150);
  assert.ok(g.food !== null);
});

test('T12 70ms 封顶后继续进食仍成长计分且间隔不变', () => {
  const g = createGame(() => 0);
  g.status = 'running';
  resetLen3(g);
  for (let i = 0; i < 9; i++) {
    resetLen3(g);
    g.length = g.snake.length;
    g.food = { x: 6, y: 10 };
    const r = stepGame(g, g.intervalMs);
    assert.equal(r.ate, true);
    assert.equal(g.length, 4);
    assert.ok(g.snake.length === 4);
  }
  assert.equal(g.intervalMs, 70);
  resetLen3(g);
  g.length = g.snake.length;
  g.food = { x: 6, y: 10 };
  const scoreBefore = g.score;
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.score, scoreBefore + 10);
  assert.equal(g.speedLevel, 10);
  assert.equal(g.intervalMs, 70);
});

test('T13 连续进食使间隔逐步降到 70ms', () => {
  const g = createGame(() => 0);
  g.status = 'running';
  const intervals = [];
  for (let i = 0; i < 9; i++) {
    resetLen3(g);
    g.length = g.snake.length;
    g.food = { x: 6, y: 10 };
    stepGame(g, g.intervalMs);
    assert.equal(g.length, 4);
    assert.equal(g.snake.length, 4);
    intervals.push(g.intervalMs);
  }
  assert.deepEqual(intervals, [150, 140, 130, 120, 110, 100, 90, 80, 70]);
});

test('T14 撞墙结束并清空队列', () => {
  const g = createGame();
  g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }];
  g.length = 3;
  g.direction = 'right';
  g.queue = [];
  g.food = { x: 0, y: 0 };
  g.status = 'running';
  assert.deepEqual(g.queue, []);
  const r = stepGame(g, 160);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('T15 撞到身体中部结束并清空队列', () => {
  const g = createGame();
  g.status = 'running';
  g.direction = 'right';
  g.queue = ['up'];
  g.snake = [
    { x: 5, y: 5 }, { x: 5, y: 6 }, { x: 6, y: 6 }, { x: 6, y: 5 },
    { x: 6, y: 4 }, { x: 5, y: 4 }, { x: 4, y: 4 }, { x: 4, y: 5 }
  ];
  g.length = g.snake.length;
  g.food = null;
  const r = stepGame(g, 160);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, 'over');
  assert.deepEqual(g.queue, []);
});

test('T16 暂停清空队列, 恢复后沿原方向继续', () => {
  const g = createGame();
  g.status = 'running';
  g.snake = [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }];
  g.length = 3;
  g.direction = 'right';
  g.queue = [];
  g.food = null;
  queueDirection(g, 'up');
  queueDirection(g, 'left');
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(togglePause(g), 'paused');
  assert.deepEqual(g.queue, []);
  assert.equal(togglePause(g), 'running');
  assert.deepEqual(g.queue, []);
  const r = stepGame(g, 160);
  assert.equal(r.moved, true);
  assert.equal(g.direction, 'right');
  assert.deepEqual(g.snake[0], { x: 11, y: 10 });
});

test('T17 重开清空全部状态', () => {
  const g = createGame(() => 0);
  g.status = 'running';
  g.score = 120;
  g.speedLevel = 5;
  g.intervalMs = 120;
  g.queue = ['up'];
  g.snake.push({ x: 2, y: 10 });
  g.length = g.snake.length;
  resetGame(g);
  assert.equal(g.status, 'ready');
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.snake.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.direction, 'right');
  assert.deepEqual(g.queue, []);
  assert.ok(g.food !== null);
});

test('T18 getSnapshot 返回深拷贝', () => {
  const g = createGame(() => 0);
  g.status = 'running';
  g.queue = ['up', 'left'];
  const snap = getSnapshot(g);
  snap.snake[0].x = 999;
  snap.queue.push('down');
  snap.score = 777;
  snap.food.x = 888;
  assert.equal(g.snake[0].x, 5);
  assert.deepEqual(g.queue, ['up', 'left']);
  assert.equal(g.score, 0);
  assert.notEqual(g.food.x, 888);
});
