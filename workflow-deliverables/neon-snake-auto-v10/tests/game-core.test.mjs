import test from "node:test";
import assert from "node:assert/strict";
import { GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE, createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot, spawnFood } from "../src/core.js";
const mk = (rand = () => 0) => { const g = createGame(rand); g.status = "running"; return g; };
const fixedFood = (g, x, y) => { g.food = { x, y }; };
const resetLen3 = (g) => { if (g.snake.length === 3) { g.length = 3; return; } g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }]; g.length = g.snake.length; g.direction = "right"; g.queue = []; g.food = { x: 6, y: 10 }; };
test("T1 constants and defaults: 20x20, 160ms", () => {
  assert.equal(GRID_SIZE, 20); assert.equal(BASE_INTERVAL_MS, 160); assert.equal(INTERVAL_STEP_MS, 10); assert.equal(MIN_INTERVAL_MS, 70); assert.equal(SCORE_PER_FOOD, 10); assert.equal(MAX_DIRECTION_QUEUE, 2);
  const g = createGame(() => 0.5);
  assert.equal(g.gridSize, 20); assert.equal(g.intervalMs, 160); assert.equal(g.status, "ready"); assert.equal(g.score, 0); assert.equal(g.snake[0].x, 10); assert.equal(typeof g.random, "function");
});
test("T2 food spawns on empty cell not occupied by snake", () => {
  for (let i = 0; i < 40; i++) {
    const g = createGame(() => (i * 37 % 100) / 100);
    g.snake = []; for (let y = 0; y < 20; y++) for (let x = 0; x < 20; x++) if (x < 19 || y < 18) g.snake.push({ x, y });
    const food = spawnFood(g);
    assert.ok(food); assert.ok(food.x >= 0 && food.x < 20 && food.y >= 0 && food.y < 20);
    let occupied = false; for (const s of g.snake) { if (s.x === food.x && s.y === food.y) occupied = true; }
    assert.ok(!occupied || g.food === null || g.food.x !== food.x || g.food.y !== food.y);
    assert.ok(food); assert.ok(food.x >= 0 && food.x < 20 && food.y >= 0 && food.y < 20);
    let inBody = false; for (const s of g.snake) if (s.x === food.x && s.y === food.y) inBody = true;
    assert.equal(inBody, false);
  }
});
test("T3 not-running rejects step", () => {
  const g = createGame(); g.status = "ready";
  const r = stepGame(g, 160); assert.equal(r.moved, false); assert.equal(g.snake[0].x, 10);
  g.status = "paused"; assert.equal(stepGame(g, 160).moved, false);
  g.status = "over"; assert.equal(stepGame(g, 160).moved, false);
});
test("T4 duplicate same direction ignored", () => {
  const g = mk(); g.direction = "right"; assert.equal(queueDirection(g, "right").reason, "duplicate"); assert.deepEqual(g.queue, []);
});
test("T5 direct reversal rejected", () => {
  const g = mk(); g.direction = "right"; assert.equal(queueDirection(g, "left").reason, "reversal"); assert.deepEqual(g.queue, []); assert.equal(g.direction, "right");
});
test("T6 capacity 2 and queue-full drops newest", () => {
  const g = mk(); g.direction = "right";
  assert.equal(queueDirection(g, "up").reason, "queued"); assert.equal(queueDirection(g, "left").reason, "queued"); assert.deepEqual(g.queue, ["up", "left"]);
  assert.equal(queueDirection(g, "down").reason, "queue-full"); assert.deepEqual(g.queue, ["up", "left"]);
});
test("T7 tail reversal vs full queue: down is queue-full, right is reversal", () => {
  const g = mk(); g.direction = "right"; queueDirection(g, "up"); queueDirection(g, "left"); assert.deepEqual(g.queue, ["up", "left"]);
  assert.equal(queueDirection(g, "down").reason, "queue-full"); assert.deepEqual(g.queue, ["up", "left"]);
  assert.equal(queueDirection(g, "right").reason, "reversal"); assert.deepEqual(g.queue, ["up", "left"]);
});
test("T8 one direction consumed per tick", () => {
  const g = mk(); g.direction = "right"; g.queue = ["up", "left"]; const hx = g.snake[0].x, hy = g.snake[0].y;
  let r = stepGame(g, 160); assert.equal(r.moved, true); assert.deepEqual(g.queue, ["left"]); assert.equal(g.direction, "up"); assert.deepEqual(g.snake[0], { x: hx, y: hy - 1 });
  r = stepGame(g, 160); assert.equal(r.moved, true); assert.deepEqual(g.queue, []); assert.equal(g.direction, "left"); assert.deepEqual(g.snake[0], { x: hx - 1, y: hy - 1 });
});
test("T9 small dt never accumulates; 5x60ms do nothing then 160ms moves up", () => {
  const g = mk(); g.direction = "right"; g.queue = ["up", "left"];
  const snap = JSON.stringify(getSnapshot(g));
  for (let i = 0; i < 5; i++) { const r = stepGame(g, 60); assert.equal(r.moved, false); assert.equal(JSON.stringify(getSnapshot(g)), snap); }
  assert.equal(stepGame(g, 159).moved, false);
  const hx = g.snake[0].x, hy = g.snake[0].y;
  const r = stepGame(g, 160); assert.equal(r.moved, true);
  assert.deepEqual(g.snake[0], { x: hx, y: hy - 1 }); assert.equal(g.direction, "up"); assert.deepEqual(g.queue, ["left"]);
});
test("T10 eating: +10 score, +1 length, +1 level, -10ms interval", () => {
  const g = mk(); g.direction = "right"; g.queue = []; g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }]; g.length = 3; fixedFood(g, 6, 10);
  const r = stepGame(g, 160); assert.equal(r.ate, true); assert.equal(r.moved, true); assert.equal(g.score, 10); assert.equal(g.length, 4); assert.equal(g.snake.length, 4); assert.equal(g.speedLevel, 2); assert.equal(g.intervalMs, 150);
});
test("T11 speed cap at 70ms then still eats and scores", () => {
  const g = mk(); g.direction = "right"; g.queue = [];
  for (let i = 0; i < 9; i++) {
    resetLen3(g);
    assert.equal(stepGame(g, g.intervalMs).ate, true);
    assert.equal(g.length, 4); assert.equal(g.snake.length, 4); assert.equal(g.speedLevel, i + 2);
  }
  assert.equal(g.intervalMs, 70);
  resetLen3(g);
  const before = g.score; const lvl = g.speedLevel;
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true); assert.equal(g.length, 4); assert.equal(g.snake.length, 4); assert.equal(g.score, before + 10); assert.equal(g.speedLevel, lvl + 1); assert.equal(g.intervalMs, 70);
});
test("T12 wall collision clears queue and ends", () => {
  const g = mk(); g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }]; g.length = 3; g.direction = "right"; g.queue = [];
  const r = stepGame(g, 160); assert.equal(r.gameOver, true); assert.equal(r.moved, false); assert.equal(g.status, "over"); assert.deepEqual(g.queue, []);
});
test("T13 self collision (non-tail body) ends and clears queue", () => {
  const g = mk(); g.snake = [{ x: 5, y: 5 }, { x: 5, y: 6 }, { x: 6, y: 6 }, { x: 6, y: 5 }, { x: 6, y: 4 }, { x: 5, y: 4 }, { x: 4, y: 4 }, { x: 4, y: 5 }]; g.length = g.snake.length; g.direction = "right"; g.queue = ["up"];
  const r = stepGame(g, 160); assert.equal(r.gameOver, true); assert.equal(r.moved, false); assert.equal(g.status, "over"); assert.deepEqual(g.queue, []);
});
test("T14 pause clears queue, resume keeps direction", () => {
  const g = mk(); g.direction = "right"; queueDirection(g, "up"); queueDirection(g, "left"); assert.deepEqual(g.queue, ["up", "left"]);
  togglePause(g); assert.equal(g.status, "paused"); assert.deepEqual(g.queue, []);
  togglePause(g); assert.equal(g.status, "running"); assert.deepEqual(g.queue, []); const hx = g.snake[0].x;
  stepGame(g, 160); assert.equal(g.direction, "right"); assert.equal(g.snake[0].x, hx + 1);
});
test("T15 resetGame clears everything back to ready", () => {
  const g = mk(); g.score = 50; g.length = 8; g.speedLevel = 6; g.intervalMs = 100; g.queue = ["up"]; g.status = "over";
  resetGame(g);
  assert.equal(g.status, "ready"); assert.equal(g.score, 0); assert.equal(g.length, 3); assert.deepEqual(g.queue, []); assert.equal(g.speedLevel, 1); assert.equal(g.intervalMs, 160); assert.equal(g.direction, "right"); assert.equal(g.snake.length, 3);
});
test("T16 getSnapshot deep copy", () => {
  const g = mk(); g.queue = ["up"]; const s = getSnapshot(g); s.snake[0].x = 999; s.queue.push("down"); s.food.x = 999;
  assert.notEqual(g.snake[0].x, 999); assert.deepEqual(g.queue, ["up"]); assert.notEqual(g.food.x, 999);
});
test("T17 multiple snapshots stable before due tick, one cell after", () => {
  const g = mk(); g.direction = "right"; g.queue = ["up", "left"];
  const s0 = JSON.stringify(getSnapshot(g));
  for (let i = 0; i < 5; i++) { stepGame(g, 60); assert.equal(JSON.stringify(getSnapshot(g)), s0); }
  const hx = g.snake[0].x, hy = g.snake[0].y; stepGame(g, 160); assert.deepEqual(g.snake[0], { x: hx, y: hy - 1 }); assert.equal(g.direction, "up");
});
