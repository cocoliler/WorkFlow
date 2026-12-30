import { queueDirection, togglePause, resetGame } from "./core.js";

export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;

const DIRS = ["up", "down", "left", "right"];
const KEY_MAP = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right"
};

function keyOf(event) {
  const k = event && event.key ? event.key : "";
  return k.length === 1 ? k.toLowerCase() : k;
}

export function classifySwipe(dx, dy) {
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  if (ax + ay < SWIPE_MIN) return null;
  if (Math.max(ax, ay) < SWIPE_RATIO * Math.min(ax, ay)) return null;
  if (ax >= ay) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

export function createTickScheduler() {
  let timer = null;
  let raf = null;
  let current = 0;

  function stop() {
    if (timer !== null) { clearInterval(timer); timer = null; }
    if (raf !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(raf); raf = null;
    }
    current = 0;
  }

  function schedule(game) {
    const interval = Math.max(1, game && game.intervalMs ? game.intervalMs : 160);
    if (timer !== null && current === interval) return;
    stop();
    current = interval;
    if (typeof requestAnimationFrame === "function") {
      const frame = () => {
        if (raf === null) return;
        raf = requestAnimationFrame(frame);
      };
      raf = requestAnimationFrame(frame);
    }
    timer = setInterval(() => {
      if (!game || game.status !== "running") return;
      if (typeof game.onTick === "function") {
        game.onTick(interval);
      } else if (typeof game.step === "function") {
        game.step(interval);
      }
    }, interval);
  }

  return { schedule, stop, reset: stop };
}

export function mountInput(game, options = {}) {
  const { target, root, touchRoot, onChange, onStatus } = options;
  const win = target || (typeof window !== "undefined" ? window : null);
  const cleanups = [];
  let ptr = null;

  function submit(dir, source) {
    if (!DIRS.includes(dir)) return "ignored";
    const result = queueDirection(game, dir);
    if (typeof onChange === "function") {
      onChange({ type: "direction", dir, source, result, game });
    }
    return result;
  }

  function onKeyDown(event) {
    if (!event || event.repeat) return;
    const key = keyOf(event);
    const dir = KEY_MAP[key];
    if (dir) {
      if (typeof event.preventDefault === "function") event.preventDefault();
      submit(dir, "keyboard");
      return;
    }
    if (key === " " || key === "Spacebar" || key === "p") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      const status = togglePause(game);
      if (typeof onStatus === "function") onStatus(status, game);
      return;
    }
    if (key === "r") {
      if (typeof event.preventDefault === "function") event.preventDefault();
      const status = resetGame(game);
      if (typeof onStatus === "function") onStatus(status, game);
    }
  }

  function onPointerDown(event) {
    ptr = { id: event.pointerId, x: event.clientX, y: event.clientY, fired: false };
  }

  function onPointerMove(event) {
    if (!ptr || ptr.fired) return;
    if (ptr.id != null && event.pointerId != null && ptr.id !== event.pointerId) return;
    const dir = classifySwipe(event.clientX - ptr.x, event.clientY - ptr.y);
    if (!dir) return;
    ptr.fired = true;
    submit(dir, "swipe");
  }

  function onPointerEnd() { ptr = null; }

  function makeTouchClick(btn) {
    return function onClick() {
      const dir = btn.getAttribute ? btn.getAttribute("data-dir") : null;
      if (dir && DIRS.includes(dir)) submit(dir, "touch");
    };
  }

  if (win && typeof win.addEventListener === "function") {
    win.addEventListener("keydown", onKeyDown);
    cleanups.push(() => win.removeEventListener("keydown", onKeyDown));
  }

  if (root && typeof root.addEventListener === "function") {
    root.addEventListener("pointerdown", onPointerDown);
    root.addEventListener("pointermove", onPointerMove);
    root.addEventListener("pointerup", onPointerEnd);
    root.addEventListener("pointercancel", onPointerEnd);
    cleanups.push(() => {
      root.removeEventListener("pointerdown", onPointerDown);
      root.removeEventListener("pointermove", onPointerMove);
      root.removeEventListener("pointerup", onPointerEnd);
      root.removeEventListener("pointercancel", onPointerEnd);
    });
  }

  if (touchRoot && typeof touchRoot.querySelectorAll === "function") {
    const buttons = Array.from(touchRoot.querySelectorAll("[data-dir]"));
    buttons.forEach((btn) => {
      const handler = makeTouchClick(btn);
      if (typeof btn.addEventListener === "function") btn.addEventListener("click", handler);
      cleanups.push(() => {
        if (typeof btn.removeEventListener === "function") btn.removeEventListener("click", handler);
      });
    });
  }

  return {
    classifySwipe,
    submit,
    submitDirection: submit,
    handleSwipe: classifySwipe,
    teardown() {
      cleanups.forEach((fn) => fn());
      cleanups.length = 0;
      ptr = null;
    }
  };
}
