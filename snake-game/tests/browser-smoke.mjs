import { spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const browserPath = process.argv[2];
const outputDirectory = process.argv[3] ? resolve(process.argv[3]) : null;

if (!browserPath) {
  throw new Error("请传入 Chrome 或 Edge 的可执行文件路径。");
}

const testDirectory = dirname(fileURLToPath(import.meta.url));
const gameUrl = pathToFileURL(resolve(testDirectory, "..", "index.html")).href;
const profileDirectory = await mkdtemp(join(tmpdir(), "snake-browser-"));
const browser = spawn(
  browserPath,
  [
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--remote-debugging-port=0",
    "--remote-allow-origins=*",
    `--user-data-dir=${profileDirectory}`,
    "about:blank",
  ],
  { stdio: "ignore", windowsHide: true },
);

let socket;

function expect(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

async function waitFor(action, timeout = 20000) {
  const deadline = Date.now() + timeout;
  let lastError;

  while (Date.now() < deadline) {
    try {
      const value = await action();
      if (value) {
        return value;
      }
    } catch (error) {
      lastError = error;
    }
    await delay(40);
  }

  throw new Error("等待浏览器状态超时", { cause: lastError });
}

try {
  const portFile = join(profileDirectory, "DevToolsActivePort");
  const port = await waitFor(async () => {
    try {
      const [value] = (await readFile(portFile, "utf8")).trim().split(/\r?\n/);
      return value;
    } catch {
      return null;
    }
  });

  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {
    method: "PUT",
  })).json();
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolveSocket, reject) => {
    socket.addEventListener("open", resolveSocket, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });

  let sequence = 0;
  const inflight = new Map();
  const pageErrors = [];

  socket.addEventListener("message", ({ data }) => {
    const message = JSON.parse(data);

    if (message.method === "Runtime.exceptionThrown") {
      pageErrors.push(
        message.params.exceptionDetails.exception?.description
          || message.params.exceptionDetails.text
          || "Unknown page exception",
      );
      return;
    }

    const callback = inflight.get(message.id);
    if (!callback) {
      return;
    }

    inflight.delete(message.id);
    if (message.error) {
      callback.reject(new Error(message.error.message));
    } else {
      callback.resolve(message.result);
    }
  });

  function command(method, params = {}) {
    return new Promise((resolveCommand, reject) => {
      inflight.set(++sequence, { resolve: resolveCommand, reject });
      socket.send(JSON.stringify({ id: sequence, method, params }));
    });
  }

  async function evaluate(expression) {
    const reply = await command("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });

    if (reply.exceptionDetails) {
      throw new Error(reply.exceptionDetails.exception?.description || "页面脚本执行失败");
    }

    return reply.result?.value;
  }

  async function setViewport(width, height, mobile) {
    await command("Emulation.setDeviceMetricsOverride", {
      width,
      height,
      deviceScaleFactor: 1,
      mobile,
    });
    await evaluate(
      "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))",
    );
  }

  async function capture(filename) {
    if (!outputDirectory) {
      return;
    }
    await mkdir(outputDirectory, { recursive: true });
    const { data } = await command("Page.captureScreenshot", { format: "png" });
    await writeFile(join(outputDirectory, filename), Buffer.from(data, "base64"));
  }

  const collectMetrics = `(() => {
    const bounds = (selector) => {
      const rect = document.querySelector(selector).getBoundingClientRect();
      return {
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      };
    };
    return {
      viewport: { width: innerWidth, height: innerHeight },
      documentWidth: document.documentElement.scrollWidth,
      bodyWidth: document.body.scrollWidth,
      shell: bounds(".page-shell"),
      boardCard: bounds(".board-card"),
      canvas: bounds(".canvas-wrap"),
      canvasElement: bounds("#game-canvas"),
      soundButton: bounds("#sound-toggle"),
      canvasBacking: {
        width: document.querySelector("#game-canvas").width,
        height: document.querySelector("#game-canvas").height
      }
    };
  })()`;

  await command("Page.enable");
  await command("Runtime.enable");
  await setViewport(1440, 1100, false);
  await command("Page.navigate", { url: gameUrl });
  await waitFor(() => evaluate(
    `document.readyState === 'complete'
      && !!window.SnakeCore
      && document.querySelector('#game-canvas').width > 300
      && document.querySelector('#game-canvas').height > 300`,
  ));

  const desktop = await evaluate(collectMetrics);
  expect(desktop.documentWidth <= desktop.viewport.width, "桌面页面出现横向溢出");
  expect(desktop.canvas.width > 500, "桌面棋盘宽度异常");
  expect(
    desktop.canvasBacking.width >= desktop.canvasElement.width,
    `棋盘画布分辨率小于显示尺寸：${JSON.stringify({
      display: desktop.canvasElement,
      backing: desktop.canvasBacking,
    })}`,
  );
  expect(
    desktop.canvasBacking.width === desktop.canvasBacking.height,
    "棋盘画布没有保持正方形比例",
  );
  await capture("desktop-cdp.png");

  await setViewport(390, 844, true);
  const mobile = await evaluate(collectMetrics);
  expect(mobile.documentWidth <= mobile.viewport.width, "移动页面出现横向溢出");
  expect(mobile.bodyWidth <= mobile.viewport.width, "移动页面正文宽于视口");
  expect(mobile.soundButton.right <= mobile.viewport.width, "移动端音效按钮超出视口");
  expect(mobile.boardCard.right <= mobile.viewport.width, "移动端棋盘卡片超出视口");
  await capture("mobile-cdp.png");

  await evaluate(`(() => {
    const button = document.querySelector("#overlay-action");
    button.focus();
    button.click();
  })()`);
  await delay(230);

  const started = await evaluate(`(() => ({
    score: document.querySelector("#score-value").textContent,
    length: document.querySelector("#length-value").textContent,
    status: document.querySelector("#status-label").textContent,
    overlayHidden: document.querySelector("#game-overlay").hidden,
    activeTag: document.activeElement.tagName
  }))()`);
  expect(started.status === "游戏进行中", "点击开始后游戏没有进入运行状态");
  expect(started.overlayHidden, "开始后遮罩仍然显示");
  expect(Number(started.score) >= 1, "开始后没有吃到初始果实");
  expect(Number(started.length) >= 4, "吃到果实后蛇身没有增长");

  await evaluate(`(() => {
    const canvas = document.querySelector("#game-canvas");
    const rect = canvas.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    canvas.dispatchEvent(new PointerEvent("pointerdown", {
      pointerId: 7,
      pointerType: "touch",
      clientX: x,
      clientY: rect.top + rect.height * 0.72,
      bubbles: true
    }));
    canvas.dispatchEvent(new PointerEvent("pointerup", {
      pointerId: 7,
      pointerType: "touch",
      clientX: x,
      clientY: rect.top + rect.height * 0.25,
      bubbles: true
    }));
  })()`);
  await delay(200);
  await capture("mobile-playing.png");

  await command("Input.dispatchKeyEvent", {
    type: "keyDown",
    key: " ",
    code: "Space",
    windowsVirtualKeyCode: 32,
  });
  await command("Input.dispatchKeyEvent", {
    type: "keyUp",
    key: " ",
    code: "Space",
    windowsVirtualKeyCode: 32,
  });
  await delay(40);
  expect(
    await evaluate("document.querySelector('#status-label').textContent === '游戏已暂停'"),
    "按空格键没有暂停游戏",
  );
  expect(
    await evaluate("!document.querySelector('#game-overlay').hidden"),
    "暂停后没有显示暂停遮罩",
  );

  await command("Input.dispatchKeyEvent", {
    type: "keyDown",
    key: " ",
    code: "Space",
    windowsVirtualKeyCode: 32,
  });
  await command("Input.dispatchKeyEvent", {
    type: "keyUp",
    key: " ",
    code: "Space",
    windowsVirtualKeyCode: 32,
  });
  await delay(40);
  expect(
    await evaluate("document.querySelector('#status-label').textContent === '游戏进行中'"),
    "再次按空格键没有继续游戏",
  );
  expect(pageErrors.length === 0, `页面产生异常：${pageErrors.join("；")}`);

  console.log(JSON.stringify({
    desktop: {
      viewport: desktop.viewport,
      documentWidth: desktop.documentWidth,
      canvas: desktop.canvas,
    },
    mobile: {
      viewport: mobile.viewport,
      documentWidth: mobile.documentWidth,
      boardCard: mobile.boardCard,
    },
    interaction: started,
    pausedAndResumed: true,
  }, null, 2));
} finally {
  if (socket && socket.readyState < WebSocket.CLOSING) {
    socket.close();
  }
  browser.kill();
  await delay(120);
  await rm(profileDirectory, { recursive: true, force: true });
}
