import test from "node:test";
import assert from "node:assert/strict";
import { GRID_SIZE, BASE_INTERVAL_MS, INTERVAL_STEP_MS, MIN_INTERVAL_MS, SCORE_PER_FOOD, MAX_DIRECTION_QUEUE, createGame, queueDirection, stepGame, togglePause, resetGame, getSnapshot } from "../src/core.js";
const rnd = () => 0;
function resetLen3(g, opts = {}) {
  g.snake = [{ x: 5, y: 10 }, { x: 4, y: 10 }, { x: 3, y: 10 }];
  g.length = 3; g.direction = "right"; g.queue = [];
  g.food = opts.food || { x: 6, y: 10 };
}
function running(extra = {}) { const g = createGame({ random: rnd }); resetLen3(g); g.status = "running"; Object.assign(g, extra); return g; }
test("constants", () => { assert.equal(GRID_SIZE, 20); assert.equal(BASE_INTERVAL_MS, 160); assert.equal(INTERVAL_STEP_MS, 10); assert.equal(MIN_INTERVAL_MS, 70); assert.equal(SCORE_PER_FOOD, 10); assert.equal(MAX_DIRECTION_QUEUE, 2); assert.equal(typeof createGame, "function"); assert.equal(typeof stepGame, "function"); });
test("20x20 grid and 160ms base", () => { const g = createGame({ random: rnd }); assert.equal(g.gridSize, 20); assert.equal(g.intervalMs, 160); assert.equal(g.speedLevel, 1); assert.equal(g.snake.length, 3); assert.equal(g.status, "ready"); });
test("food never on snake body", () => {
  for (let i = 0; i < 200; i++) {
    const g = createGame({ random: () => i / 200 });
    assert.ok(g.food, "food must exist");
    assert.ok(g.food.x >= 0 && g.food.x < 20 && g.food.y >= 0 && g.food.y < 20);
    for (let y = 0; y < 20; y++) for (let x = 0; x < 20; x++) { const occupied = g.snake.some((s) => s.x === x && s.y === y); assert.ok(!occupied || g.food === null || g.food.x !== x || g.food.y !== y); }
    assert.ok(!g.snake.some((s) => s.x === g.food.x && s.y === g.food.y));
  }
});
test("non running refuses to advance", () => { for (const st of ["ready", "paused", "over"]) { const g = createGame({ random: rnd }); g.status = st; const b = getSnapshot(g); const r = stepGame(g, 500); assert.equal(r.moved, false); assert.deepEqual(getSnapshot(g), b); } });
test("same direction duplicate", () => { const g = running(); assert.equal(queueDirection(g, "right"), "duplicate"); assert.deepEqual(g.queue, []); });
test("direct reversal rejected", () => { const g = running(); assert.equal(queueDirection(g, "left"), "reversal"); assert.deepEqual(g.queue, []); });
test("capacity 2 and queue-full after two valid turns", () => { const g = running(); assert.equal(queueDirection(g, "up"), "queued"); assert.equal(queueDirection(g, "left"), "queued"); assert.deepEqual(g.queue, ["up", "left"]); assert.equal(queueDirection(g, "down"), "queue-full"); assert.deepEqual(g.queue, ["up", "left"]); });
test("T7 reversal against queue tail on full queue", () => { const g = running(); resetLen3(g); g.status = "running"; assert.equal(queueDirection(g, "up"), "queued"); assert.equal(queueDirection(g, "left"), "queued"); assert.equal(queueDirection(g, "down"), "queue-full"); assert.equal(queueDirection(g, "right"), "reversal"); assert.deepEqual(g.queue, ["up", "left"]); });
test("reversal against queue tail", () => { const g = running(); assert.equal(queueDirection(g, "up"), "queued"); assert.equal(queueDirection(g, "down"), "reversal"); assert.deepEqual(g.queue, ["up"]); });
test("duplicate against queue tail", () => { const g = running(); assert.equal(queueDirection(g, "up"), "queued"); assert.equal(queueDirection(g, "up"), "duplicate"); assert.deepEqual(g.queue, ["up"]); });
test("T8 one queued turn consumed per tick", () => { const g = running(); queueDirection(g, "up"); queueDirection(g, "left"); stepGame(g, 160); assert.deepEqual(g.queue, ["left"]); assert.deepEqual(g.snake[0], { x: 5, y: 9 }); assert.equal(g.direction, "up"); stepGame(g, g.intervalMs); assert.deepEqual(g.queue, []); assert.deepEqual(g.snake[0], { x: 4, y: 9 }); assert.equal(g.direction, "left"); });
test("T9 sub-interval ticks do not accumulate", () => { const g = running(); queueDirection(g, "up"); queueDirection(g, "left"); const b = getSnapshot(g); for (let i = 0; i < 5; i++) { const r = stepGame(g, 60); assert.equal(r.moved, false); assert.deepEqual(getSnapshot(g), b); } const head = { ...g.snake[0] }; stepGame(g, 160); assert.deepEqual(g.snake[0], { x: head.x, y: head.y - 1 }); assert.equal(g.direction, "up"); assert.deepEqual(g.queue, ["left"]); });
test("eat food: score +10, length +1, level +1, interval -10", () => { const g = running(); const r = stepGame(g, 160); assert.equal(r.moved, true); assert.equal(r.ate, true); assert.equal(g.score, 10); assert.equal(g.length, 4); assert.equal(g.speedLevel, 2); assert.equal(g.intervalMs, 150); });
test("speed caps at 70ms but growth and score continue", () => {
  const g = running();
  for (let i = 0; i < 9; i++) { resetLen3(g); g.status = "running"; stepGame(g, g.intervalMs); }
  assert.equal(g.intervalMs, 70); assert.equal(g.speedLevel, 10);
  resetLen3(g); g.status = "running"; const scoreBefore = g.score;
  const r = stepGame(g, g.intervalMs);
  assert.equal(r.ate, true); assert.equal(g.length, 4); assert.equal(g.snake.length, 4);
  assert.equal(g.score, scoreBefore + 10); assert.equal(g.speedLevel, 11); assert.equal(g.intervalMs, 70);
});
test("continuous eating reaches 70ms cap", () => { const g = running(); let n = 0; while (g.intervalMs > 70 && n < 20) { resetLen3(g); g.status = "running"; const r = stepGame(g, g.intervalMs); if (!r.ate) break; n++; } assert.equal(g.intervalMs, 70); assert.equal(g.speedLevel, 10); });
test("wall collision ends game and clears queue", () => { const g = createGame({ random: rnd }); g.snake = [{ x: 19, y: 5 }, { x: 18, y: 5 }, { x: 17, y: 5 }]; g.length = 3; g.direction = "right"; g.status = "running"; g.queue = []; const r = stepGame(g, 160); assert.equal(r.gameOver, true); assert.equal(r.moved, false); assert.equal(g.status, "over"); assert.deepEqual(g.queue, []); });
test("self collision ends game and clears queue", () => { const g = createGame({ random: rnd }); g.snake = [{ x: 5, y: 5 }, { x: 5, y: 6 }, { x: 6, y: 6 }, { x: 6, y: 5 }, { x: 6, y: 4 }, { x: 5, y: 4 }, { x: 4, y: 4 }, { x: 4, y: 5 }]; g.length = g.snake.length; g.direction = "right"; g.queue = ["up"]; g.status = "running"; const r = stepGame(g, 160); assert.equal(r.gameOver, true); assert.equal(r.moved, false); assert.equal(g.status, "over"); assert.deepEqual(g.queue, []); });
test("pause clears queue and resumes in original direction", () => { const g = running(); queueDirection(g, "up"); queueDirection(g, "left"); togglePause(g); assert.equal(g.status, "paused"); assert.deepEqual(g.queue, []); togglePause(g); assert.equal(g.status, "running"); const h = { ...g.snake[0] }; stepGame(g, g.intervalMs); assert.equal(g.direction, "right"); assert.deepEqual(g.snake[0], { x: h.x + 1, y: h.y }); });
test("reset clears all state", () => { const g = running(); queueDirection(g, "up"); g.score = 40; g.speedLevel = 5; g.intervalMs = 120; resetGame(g, { random: rnd }); assert.equal(g.status, "ready"); assert.deepEqual(g.queue, []); assert.equal(g.score, 0); assert.equal(g.length, 3); assert.equal(g.speedLevel, 1); assert.equal(g.intervalMs, 160); assert.equal(g.direction, "right"); });
test("getSnapshot is a deep copy", () => { const g = createGame({ random: rnd }); const s = getSnapshot(g); s.snake[0].x = 99; s.queue.push("up"); s.food.x = 99; assert.notEqual(g.snake[0].x, 99); assert.equal(g.queue.length, 0); assert.notEqual(g.food.x, 99); });
