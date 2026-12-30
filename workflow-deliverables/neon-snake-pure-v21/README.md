# 霓虹贪吃蛇 · NEON SNAKE

零依赖静态网页游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具与第三方运行时依赖，不请求任何外部图片、字体或音频资源（音效由 Web Audio API 合成）。

## 启动方式

- 方式一：直接双击打开 `index.html`。
- 方式二：静态服务器（推荐，ES Modules 更稳定）：

```bash
cd 项目根目录
python -m http.server 8000
# 浏览器访问 http://localhost:8000/
```

## 操作说明

| 输入 | 行为 |
| --- | --- |
| 方向键 ↑ ↓ ← → 或 WASD（W/A/S/D） | 转向（进入 2 格方向缓冲队列，禁止直接 180° 反向） |
| 空格 或 P | 暂停 / 继续（暂停时清空方向队列） |
| R | 重新开始（清空队列与全部对局状态） |
| 触控方向键 | `#pad` 内的 up/down/left/right 四个按钮 |
| 滑动 | 单次位移 ≥ 24px，且主轴 ≥ 次轴 1.5 倍时触发一次转向；不足 24px 或接近对角不触发；同一手势只上报一次 |

## 默认参数（固定口径）

- 网格 20×20，初始移动间隔 160ms/步。
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms。
- 间隔下限 70ms/步；达到 70ms 后继续吃食物仍正常计分与成长，但间隔不再变化。
- 方向队列容量 2，每个移动节拍最多消费 1 条；与当前方向或队尾方向比较，仅直接 180° 反向被拒绝；满队列时丢弃最新输入，不丢弃已入队转向。
- 最高分与音效开关保存于 localStorage（键：`neon-snake-best`、`neon-snake-mute`，值为 `1`/`0`）。

## 测试

需要 Node.js 20 或更高版本（仅使用内置 `node:test` 与 `node:assert/strict`）：

```bash
node --test tests/game-core.test.mjs
```

> 本 README 与 acceptance-report.json 为生成后待外部验收状态：上述测试命令的真实执行结果由后续 WorkFlow 文档修订任务在运行测试后回填，文档本身不声称测试已通过。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页入口：canvas#board(640×640)、HUD、开始/暂停/结束 overlay、按钮组、#pad 触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、320px 无横向滚动、focus-visible、prefers-reduced-motion |
| `src/core.js` | 纯规则逻辑（无 DOM）：GRID_SIZE=20、BASE_INTERVAL_MS=160、INTERVAL_STEP_MS=10、MIN_INTERVAL_MS=70、SCORE_PER_FOOD=10、MAX_DIRECTION_QUEUE=2，导出 createGame / queueDirection / stepGame / togglePause / resetGame / getSnapshot |
| `src/input.js` | 输入层：SWIPE_MIN=24、SWIPE_RATIO=1.5、classifySwipe、createTickScheduler、mountInput；键盘/WASD/pointer 滑动/触控按钮统一转为方向意图并调用 core 的 queueDirection |
| `src/app.js` | 渲染与调度：requestAnimationFrame 按 game.intervalMs 调用 stepGame、Canvas 霓虹绘制、HUD、overlay、Web Audio 音效、localStorage 持久化 |
| `tests/game-core.test.mjs` | Node.js 逻辑自动化测试（≥17 项），覆盖网格/间隔、食物空格、方向队列与去重、反向拒绝、满队列、每步消费 1 条、进食成长与加速、70ms 封顶、撞墙与自撞、暂停与重开清队列、getSnapshot 深拷贝 |
| `README.md` | 本文件 |
| `acceptance-report.json` | 机器可读验收报告（逐条 FR-01 至 FR-10，测试状态 pending） |

## FR-01 至 FR-10 验收清单（待外部验收）

状态说明：所有条目当前均为「生成后待外部验收」，未执行、未判定通过。

- [ ] **FR-01 可运行单页游戏**：直接打开 `index.html` 或经静态服务器访问，显示中文界面与开始入口，控制台无错误，无外部图片/字体/音频请求。相关文件：`index.html`、`styles.css`、`src/app.js`。
- [ ] **FR-02 核心移动与网格**：20×20 网格内蛇按 160ms/步节拍持续移动，方向缓冲队列容量 2、每步最多消费 1 条。相关文件：`src/core.js`、`tests/game-core.test.mjs`。
- [ ] **FR-03 食物与成长**：食物只生成在空格，蛇吃到食物后长度 +1、分数 +10。相关文件：`src/core.js`、`tests/game-core.test.mjs`。
- [ ] **FR-04 碰撞判定**：撞墙或撞到自身即游戏结束，结束状态清空方向队列。相关文件：`src/core.js`、`tests/game-core.test.mjs`。
- [ ] **FR-05 方向输入规则**：禁止直接 180° 反向；与当前方向或队尾比较去重；满队列只丢弃最新输入。相关文件：`src/core.js`、`tests/game-core.test.mjs`。
- [ ] **FR-06 速度与参数**：每食物速度等级 +1、间隔 -10ms，最低 70ms/步；封顶后仍计分与成长。相关文件：`src/core.js`、`tests/game-core.test.mjs`、`README.md`。
- [ ] **FR-07 键盘与触控输入**：方向键/WASD、空格或 P 暂停/继续、R 重开；触控方向键与 ≥24px 且主轴占优 1.5 倍的滑动触发一次；键盘与触控走同一方向意图接口。相关文件：`src/input.js`、`src/app.js`。
- [ ] **FR-08 界面与视觉**：深色霓虹街机风、棋盘、发光蛇头、渐变蛇身、脉动食物、HUD、轻量扫描线；开始/暂停/结束界面与重新开始按钮；无外部资源；prefers-reduced-motion 生效。相关文件：`index.html`、`styles.css`、`src/app.js`。
- [ ] **FR-09 持久化与音效**：最高分与音效开关写入 localStorage（`neon-snake-best`、`neon-snake-mute`），音效由 Web Audio API 合成且可静音，含吃食物/暂停/结束/新纪录反馈。相关文件：`src/app.js`。
- [ ] **FR-10 测试与文档**：Node.js 20+ 执行 `node --test tests/game-core.test.mjs` 全部通过；README 含启动、操作、测试命令、默认参数与验收清单；测试覆盖队列容量/消费/去重/反向/满队列/清空与滑动阈值规则。相关文件：`tests/game-core.test.mjs`、`README.md`、`src/core.js`、`src/input.js`。

验收方式：浏览器手动验收 FR-01/FR-07/FR-08/FR-09；在 Node.js 20+ 执行 `node --test tests/game-core.test.mjs` 验收 FR-02 至 FR-06 与 FR-10；全部通过后由后续任务回填 acceptance-report.json。已固化口径详见正文「默认参数」与「操作说明」。
