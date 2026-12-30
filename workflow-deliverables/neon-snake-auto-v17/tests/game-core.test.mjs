import test from "node:test";
import assert from "node:assert/strict";
import core from "../src/core.js";

const { GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE,
  createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot } = core;

function run(g) { g.status = "running"; return g; }
function resetLen3(g) {
  g.snake = [{ x: 5, y: 5 }, { x: 4, y: 5 }, { x: 3, y: 5 }];
  g.direction = "right";
  g.queue = [];
  g.length = 3;
  g.food = { x: 6, y: 5 };
  g.status = "running";
  return g;
}
const onSnake = (g, c) => g.snake.some((s) => s.x === c.x && s.y === c.y);

test("constants are the fixed defaults", () => {
  assert.equal(GRID_SIZE, 20);
  assert.equal(BASE_INTERVAL_MS, 160);
  assert.equal(INTERVAL_STEP_MS, 10);
  assert.equal(MIN_INTERVAL_MS, 70);
  assert.equal(SCORE_PER_FOOD, 10);
  assert.equal(MAX_DIRECTION_QUEUE, 2);
});

test("createGame initial state", () => {
  const g = createGame();
  assert.equal(g.gridSize, 20);
  assert.deepEqual(g.snake, [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }]);
  assert.equal(g.direction, "right");
  assert.deepEqual(g.queue, []);
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, 160);
  assert.equal(g.status, "ready");
  assert.equal(typeof g.random, "function");
});

test("food spawns on an empty in-board cell", () => {
  let s = 0.13;
  const g = createGame({ random: () => { s = (s * 9301 + 49297) % 233280 / 233280; return s; } });
  for (let i = 0; i < 200; i++) {
    resetGame(g);
    assert.equal(g.food.x >= 0 && g.food.x < 20 && g.food.y >= 0 && g.food.y < 20, true);
    assert.equal(onSnake(g, g.food), false);
  }
});

test("queueDirection is ignored unless running", () => {
  const g = createGame();
  assert.equal(queueDirection(g, "up"), "ignored");
  assert.deepEqual(g.queue, []);
  run(g);
  assert.equal(queueDirection(g, "up"), "queued");
  assert.deepEqual(g.queue, ["up"]);
  togglePause(g);
  assert.equal(g.status, "paused");
  assert.deepEqual(g.queue, []);
  assert.equal(queueDirection(g, "left"), "ignored");
  assert.deepEqual(g.queue, []);
  g.status = "over";
  assert.equal(queueDirection(g, "left"), "ignored");
  assert.deepEqual(g.queue, []);
});

test("same direction is a duplicate and takes no capacity", () => {
  const g = run(createGame());
  assert.equal(queueDirection(g, "right"), "duplicate");
  assert.deepEqual(g.queue, []);
  assert.equal(queueDirection(g, "up"), "queued");
  assert.equal(queueDirection(g, "up"), "duplicate");
  assert.deepEqual(g.queue, ["up"]);
});

test("direct 180 degree reversal is rejected", () => {
  const g = run(createGame());
  assert.equal(queueDirection(g, "left"), "reversal");
  assert.deepEqual(g.queue, []);
  assert.equal(g.direction, "right");
});

test("capacity 2: duplicate against tail then queue-full", () => {
  const g = run(createGame());
  assert.equal(queueDirection(g, "up"), "queued");
  assert.equal(queueDirection(g, "left"), "queued");
  assert.deepEqual(g.queue, ["up", "left"]);
  assert.equal(queueDirection(g, "left"), "duplicate");
  assert.equal(queueDirection(g, "down"), "queue-full");
  assert.deepEqual(g.queue, ["up", "left"]);
});

test("reversal is judged against the queue tail", () => {
  const g = run(createGame());
  assert.equal(queueDirection(g, "up"), "queued");
  assert.equal(queueDirection(g, "down"), "reversal");
  assert.deepEqual(g.queue, ["up"]);
  assert.equal(queueDirection(g, "left"), "queued");
  assert.deepEqual(g.queue, ["up", "left"]);
});

test("one tick consumes exactly one queued direction", () => {
  const g = run(createGame());
  queueDirection(g, "up");
  queueDirection(g, "left");
  assert.equal(stepGame(g, g.intervalMs).moved, true);
  assert.equal(g.direction, "up");
  assert.deepEqual(g.queue, ["left"]);
  assert.equal(stepGame(g, g.intervalMs).moved, true);
  assert.equal(g.direction, "left");
  assert.deepEqual(g.queue, []);
});

test("sub-interval frames do not move, consume or accumulate", () => {
  const g = run(createGame());
  queueDirection(g, "up");
  queueDirection(g, "left");
  const snap = getSnapshot(g);
  for (let i = 0; i < 30; i++) assert.equal(stepGame(g, 16).moved, false);
  assert.deepEqual(getSnapshot(g), snap);
  assert.deepEqual(g.queue, ["up", "left"]);
  assert.equal(g.snake[0].x, 10);
  assert.equal(g.snake[0].y, 10);
});

test("non-running statuses never step", () => {
  const ready = createGame();
  assert.equal(stepGame(ready, 10000).moved, false);
  assert.equal(ready.snake[0].x, 10);
  const paused = run(createGame());
  togglePause(paused);
  assert.equal(stepGame(paused, 10000).moved, false);
  assert.equal(paused.snake[0].x, 10);
  const over = createGame();
  over.status = "over";
  assert.equal(stepGame(over, 10000).moved, false);
  assert.equal(over.snake[0].x, 10);
});

test("eating adds 10 score, grows 1, levels up and cuts 10ms", () => {
  const g = resetLen3(run(createGame()));
  const beforeLen = g.length;
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true);
  assert.equal(r.moved, true);
  assert.equal(g.score, 10);
  assert.equal(g.length, beforeLen + 1);
  assert.equal(g.length, 4);
  assert.equal(g.snake.length, 4);
  assert.equal(g.speedLevel, 2);
  assert.equal(g.intervalMs, 150);
  assert.equal(onSnake(g, g.food), false);
});

test("interval floor: food still grows, scores and levels at 70ms", () => {
  const g = resetLen3(run(createGame()));
  stepGame(g, g.intervalMs);
  g.intervalMs = MIN_INTERVAL_MS;
  resetLen3(g);
  const beforeLen = g.length, beforeScore = g.score, beforeLevel = g.speedLevel;
  const r = stepGame(g, MIN_INTERVAL_MS);
  assert.equal(r.ate, true);
  assert.equal(g.length, beforeLen + 1);
  assert.equal(g.length, 4);
  assert.equal(g.score, beforeScore + 10);
  assert.equal(g.speedLevel, beforeLevel + 1);
  assert.equal(g.intervalMs, MIN_INTERVAL_MS);
});

test("ten foods: score 100, level 11, interval clamped at 70ms", () => {
  const g = run(createGame());
  for (let i = 0; i < 10; i++) {
    resetLen3(g);
    const beforeLen = g.length, lb = g.speedLevel;
    const r = stepGame(g, g.intervalMs);
    assert.equal(r.ate, true);
    assert.equal(g.length, beforeLen + 1);
    assert.equal(g.length, 4);
    assert.equal(g.speedLevel, lb + 1);
  }
  assert.equal(g.score, 100);
  assert.equal(g.speedLevel, 11);
  assert.equal(g.intervalMs, 70);
});

test("wall collision ends the game and clears the queue", () => {
  const g = run(createGame());
  g.snake = [{ x: 19, y: 0 }, { x: 18, y: 0 }, { x: 17, y: 0 }];
  g.length = 3;
  g.direction = "right";
  g.queue = ["up"];
  g.food = { x: 0, y: 10 };
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, "over");
  assert.deepEqual(g.queue, []);
});

test("self collision with the body middle ends the game", () => {
  const g = run(createGame());
  g.snake = [{ x: 5, y: 5 }, { x: 5, y: 6 }, { x: 6, y: 6 }, { x: 6, y: 5 },
    { x: 6, y: 4 }, { x: 5, y: 4 }, { x: 4, y: 4 }, { x: 4, y: 5 }];
  g.length = 8;
  g.direction = "right";
  g.queue = ["up"];
  g.food = { x: 19, y: 19 };
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.gameOver, true);
  assert.equal(r.moved, false);
  assert.equal(g.status, "over");
  assert.deepEqual(g.queue, []);
});

test("entering the tail cell vacated this tick is allowed", () => {
  const g = run(createGame());
  g.snake = [{ x: 5, y: 5 }, { x: 4, y: 4 }, { x: 5, y: 4 }, { x: 4, y: 5 }];
  g.length = 4;
  g.direction = "left";
  g.queue = [];
  g.food = { x: 19, y: 19 };
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.gameOver, false);
  assert.equal(r.moved, true);
  assert.equal(g.status, "running");
  assert.deepEqual(g.snake[0], { x: 4, y: 5 });
});

test("pause clears the queue and resume keeps the direction", () => {
  const g = run(createGame());
  queueDirection(g, "up");
  queueDirection(g, "left");
  assert.deepEqual(g.queue, ["up", "left"]);
  assert.equal(togglePause(g), "paused");
  assert.deepEqual(g.queue, []);
  assert.equal(togglePause(g), "running");
  assert.deepEqual(g.queue, []);
  assert.equal(stepGame(g, g.intervalMs).moved, true);
  assert.equal(g.direction, "right");
  assert.equal(g.snake[0].x, 11);
  assert.equal(g.snake[0].y, 10);
});

test("resetGame restores every field and clears the queue", () => {
  const g = resetLen3(run(createGame()));
  stepGame(g, g.intervalMs);
  queueDirection(g, "up");
  g.score = 90;
  g.speedLevel = 9;
  g.intervalMs = 80;
  resetGame(g);
  assert.equal(g.status, "ready");
  assert.deepEqual(g.snake, [{ x: 10, y: 10 }, { x: 9, y: 10 }, { x: 8, y: 10 }]);
  assert.equal(g.direction, "right");
  assert.deepEqual(g.queue, []);
  assert.equal(g.score, 0);
  assert.equal(g.length, 3);
  assert.equal(g.speedLevel, 1);
  assert.equal(g.intervalMs, 160);
});

test("getSnapshot returns a deep copy", () => {
  const g = run(createGame());
  queueDirection(g, "up");
  const snap = getSnapshot(g);
  snap.snake[0].x = 999;
  snap.snake.push({ x: 1, y: 1 });
  snap.queue.push("down");
  snap.food.x = 999;
  assert.equal(g.snake[0].x, 10);
  assert.equal(g.snake.length, 3);
  assert.deepEqual(g.queue, ["up"]);
  assert.notEqual(g.food.x, 999);
});
