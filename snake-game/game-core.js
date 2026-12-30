(function attachSnakeCore(root, factory) {
  const api = factory();

  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }

  if (root) {
    root.SnakeCore = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function createSnakeCore() {
  "use strict";

  const BOARD_SIZE = 12;

  const DIRECTIONS = Object.freeze({
    up: Object.freeze({ x: 0, y: -1, name: "up" }),
    down: Object.freeze({ x: 0, y: 1, name: "down" }),
    left: Object.freeze({ x: -1, y: 0, name: "left" }),
    right: Object.freeze({ x: 1, y: 0, name: "right" }),
  });

  function copyPoint(point) {
    return { x: point.x, y: point.y };
  }

  function copyDirection(direction) {
    return { x: direction.x, y: direction.y, name: direction.name };
  }

  function samePoint(first, second) {
    return first.x === second.x && first.y === second.y;
  }

  function directionFrom(input) {
    if (typeof input === "string") {
      const direction = DIRECTIONS[input.toLowerCase()];
      return direction ? copyDirection(direction) : null;
    }

    if (input && Number.isInteger(input.x) && Number.isInteger(input.y)) {
      return Object.values(DIRECTIONS).find(
        (direction) => direction.x === input.x && direction.y === input.y,
      )
        ? { x: input.x, y: input.y, name: input.name || directionName(input) }
        : null;
    }

    return null;
  }

  function directionName(direction) {
    return Object.values(DIRECTIONS).find(
      (candidate) => candidate.x === direction.x && candidate.y === direction.y,
    ).name;
  }

  function createInitialState() {
    return {
      columns: BOARD_SIZE,
      rows: BOARD_SIZE,
      snake: [
        { x: 3, y: 6 },
        { x: 2, y: 6 },
        { x: 1, y: 6 },
      ],
      direction: copyDirection(DIRECTIONS.right),
      queuedDirections: [],
      food: { x: 4, y: 6 },
      score: 0,
      status: "running",
      collision: null,
      ticks: 0,
    };
  }

  function findNextFood(snake, columns = BOARD_SIZE, rows = BOARD_SIZE) {
    const occupied = new Set(snake.map((segment) => `${segment.x},${segment.y}`));

    for (let y = 0; y < rows; y += 1) {
      for (let x = 0; x < columns; x += 1) {
        if (!occupied.has(`${x},${y}`)) {
          return { x, y };
        }
      }
    }

    return null;
  }

  function resetState(state) {
    const fresh = createInitialState();

    if (!state) {
      return fresh;
    }

    Object.keys(state).forEach((key) => {
      delete state[key];
    });
    Object.assign(state, fresh);
    return state;
  }

  function turn(state, input) {
    const direction = directionFrom(input);

    if (!direction) {
      return { ok: false, reason: "invalid_direction" };
    }

    if (state.status !== "running") {
      return { ok: false, reason: "game_not_running" };
    }

    const reference = state.queuedDirections.length
      ? state.queuedDirections[state.queuedDirections.length - 1]
      : state.direction;

    if (samePoint(reference, direction)) {
      return { ok: true, queued: false };
    }

    if (reference.x + direction.x === 0 && reference.y + direction.y === 0) {
      return { ok: false, reason: "cannot_reverse" };
    }

    if (state.queuedDirections.length >= 2) {
      return { ok: false, reason: "turn_queue_full" };
    }

    state.queuedDirections.push(direction);
    return { ok: true, queued: true };
  }

  function tick(state) {
    if (state.status !== "running") {
      return { event: "inactive", state };
    }

    if (state.queuedDirections.length) {
      state.direction = state.queuedDirections.shift();
    }

    const head = state.snake[0];
    const nextHead = {
      x: head.x + state.direction.x,
      y: head.y + state.direction.y,
    };

    if (
      nextHead.x < 0 ||
      nextHead.x >= state.columns ||
      nextHead.y < 0 ||
      nextHead.y >= state.rows
    ) {
      state.status = "game_over";
      state.collision = "wall";
      return { event: "collision", collision: "wall", state };
    }

    const willEat = samePoint(nextHead, state.food);
    const bodyLengthToCheck = willEat ? state.snake.length : state.snake.length - 1;
    const hitsBody = state.snake
      .slice(0, bodyLengthToCheck)
      .some((segment) => samePoint(segment, nextHead));

    if (hitsBody) {
      state.status = "game_over";
      state.collision = "self";
      return { event: "collision", collision: "self", state };
    }

    state.snake.unshift(nextHead);
    state.ticks += 1;

    if (!willEat) {
      state.snake.pop();
      return { event: "moved", state };
    }

    state.score += 1;
    state.food = findNextFood(state.snake, state.columns, state.rows);

    if (!state.food) {
      state.status = "won";
      return { event: "won", state };
    }

    return { event: "ate", state };
  }

  return Object.freeze({
    BOARD_SIZE,
    DIRECTIONS,
    createInitialState,
    directionFrom,
    findNextFood,
    resetState,
    samePoint,
    tick,
    turn,
  });
});
