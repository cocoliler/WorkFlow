const test = require("node:test");
const assert = require("node:assert/strict");
const core = require("../game-core.js");

test("initial state matches the 12×12 snake case", () => {
  const state = core.createInitialState();

  assert.equal(state.columns, 12);
  assert.equal(state.rows, 12);
  assert.deepEqual(state.snake, [
    { x: 3, y: 6 },
    { x: 2, y: 6 },
    { x: 1, y: 6 },
  ]);
  assert.deepEqual(state.direction, { x: 1, y: 0, name: "right" });
  assert.deepEqual(state.food, { x: 4, y: 6 });
  assert.equal(state.score, 0);
  assert.equal(state.status, "running");
});

test("eating grows the snake, increases score, and advances food deterministically", () => {
  const state = core.createInitialState();
  const result = core.tick(state);

  assert.equal(result.event, "ate");
  assert.equal(state.snake.length, 4);
  assert.deepEqual(state.snake[0], { x: 4, y: 6 });
  assert.equal(state.score, 1);
  assert.deepEqual(state.food, { x: 0, y: 0 });
});

test("a direct reversal is rejected, including queued turns", () => {
  const state = core.createInitialState();

  assert.deepEqual(core.turn(state, "left"), {
    ok: false,
    reason: "cannot_reverse",
  });
  assert.equal(core.turn(state, "up").ok, true);
  assert.deepEqual(core.turn(state, "down"), {
    ok: false,
    reason: "cannot_reverse",
  });
});

test("queued turns are applied one per tick", () => {
  const state = core.createInitialState();

  assert.equal(core.turn(state, "up").ok, true);
  assert.equal(core.turn(state, "left").ok, true);
  core.tick(state);
  assert.deepEqual(state.snake[0], { x: 3, y: 5 });
  assert.equal(state.direction.name, "up");
  core.tick(state);
  assert.deepEqual(state.snake[0], { x: 2, y: 5 });
  assert.equal(state.direction.name, "left");
});

test("leaving the board ends the game with a wall collision", () => {
  const state = core.createInitialState();
  let result;

  for (let step = 0; step < 9; step += 1) {
    result = core.tick(state);
  }

  assert.equal(result.event, "collision");
  assert.equal(result.collision, "wall");
  assert.equal(state.status, "game_over");
  assert.equal(state.collision, "wall");
  assert.equal(core.tick(state).event, "inactive");
});

test("moving into the snake body ends the game with a self collision", () => {
  const state = core.createInitialState();
  state.snake = [
    { x: 2, y: 2 },
    { x: 1, y: 2 },
    { x: 1, y: 3 },
    { x: 2, y: 3 },
    { x: 3, y: 3 },
  ];
  state.direction = { x: 0, y: 1, name: "down" };
  state.food = { x: 10, y: 10 };

  const result = core.tick(state);

  assert.equal(result.event, "collision");
  assert.equal(result.collision, "self");
  assert.equal(state.status, "game_over");
});

test("reset restores the exact initial state", () => {
  const state = core.createInitialState();
  core.tick(state);
  core.turn(state, "up");
  core.resetState(state);

  assert.deepEqual(state, core.createInitialState());
});
