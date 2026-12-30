# 霓虹贪吃蛇 · NEON SNAKE

零依赖的原生 HTML5 Canvas 单页游戏，纯规则逻辑与渲染/输入分离，无构建工具、无第三方运行时依赖、无外部图片/字体/音频资源。

> 当前状态：**生成后待外部验收**。本仓库产物由 WorkFlow 流程自动生成，尚未在真实浏览器与 Node.js 环境中执行验证；本文档不声称任何测试已通过。

## 启动方式

- 方式一：直接双击打开 `index.html`。
- 方式二（推荐）：在项目根目录启动静态服务器：

```bash
python -m http.server 8000
# 然后访问 http://localhost:8000/
```

（亦可使用 `npx serve .` 等任意静态服务器。）

## 操作说明

| 操作 | 按键 / 手势 |
| --- | --- |
| 转向 | 方向键 ↑ ↓ ← → 或 WASD |
| 暂停 / 继续 | 空格 或 P |
| 重新开始 | R |
| 触控转向 | 屏幕下方触控方向键（#pad 内四个按钮） |
| 滑动手势 | 在棋盘区域滑动：位移 ≥ 24px 且主轴 ≥ 次轴 × 1.5 时触发一次转向 |

- 禁止直接 180° 反向；方向输入进入容量 2 的待执行队列，按到达顺序去重，每个移动节拍最多消费 1 条，队列满时丢弃最新输入。
- 暂停、结束、重开均清空方向队列。
- 滑动位移不足 24px 或接近对角（主轴未达次轴 1.5 倍）不触发任何转向；同一手势只上报一次。

## 默认参数（固定）

| 参数 | 值 |
| --- | --- |
| 网格 | 20 × 20 |
| 初始移动间隔 | 160ms / 步 |
| 每吃 1 个食物 | 分数 +10、长度 +1、速度等级 +1、间隔 -10ms |
| 最低移动间隔 | 70ms / 步（到达后继续正常成长与计分，间隔不再变化） |
| 方向队列容量 | 2 条待执行转向，每节拍最多消费 1 条 |

## 测试命令

需要 Node.js 20+，在项目根目录执行：

```bash
node --test tests/game-core.test.mjs
```

测试文件 `tests/game-core.test.mjs` 使用 `node:test` 与 `node:assert/strict`，覆盖：20×20 网格与 160ms 初始间隔、食物只生成在空格、非 running 状态拒绝转向、同向去重、直接反向拒绝、队列容量 2 与满队列丢弃最新输入（queue-full）、与队尾方向比较反向（reversal）、每步消费 1 条、暂停/结束/重开后队列清空、进食 +10 分/长度 +1/等级 +1/间隔 -10ms、70ms 封顶后仍成长计分、撞墙与自撞结束、getSnapshot 深拷贝。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页游戏入口，含 canvas#board（640×640）、HUD、三套 overlay、触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式布局、focus-visible、prefers-reduced-motion |
| `src/core.js` | 纯规则逻辑：createGame / queueDirection / stepGame / togglePause / resetGame / getSnapshot |
| `src/input.js` | 输入层：键盘、pointer 滑动（SWIPE_MIN=24、SWIPE_RATIO=1.5）、触控方向键，统一调用 queueDirection |
| `src/app.js` | 调度（requestAnimationFrame 按 intervalMs 推进）、Canvas 霓虹绘制、HUD、overlay、Web Audio 合成音效、localStorage 持久化 |
| `tests/game-core.test.mjs` | Node.js 逻辑测试（node:test + node:assert/strict） |
| `README.md` | 本文档 |
| `acceptance-report.json` | 验收追踪报告（当前为 pending，待外部回填） |

## FR-01 至 FR-10 验收清单

以下均为**待外部验收**条目，状态统一为「待验收」，不代表已通过。

- [ ] **FR-01** 单页游戏可运行：直接打开 `index.html` 或经静态服务器访问出现中文界面与开始入口，控制台无错误、无外部资源请求（文件：`index.html`、`styles.css`、`src/app.js`）。
- [ ] **FR-02** 棋盘与移动：20×20 网格，160ms/步持续移动，蛇头发光、渐变蛇身、脉动食物（文件：`src/core.js`、`src/app.js`）。
- [ ] **FR-03** 食物与成长：食物只生成在空格；吃食物后长度 +1、分数 +10 并生成新食物（文件：`src/core.js`）。
- [ ] **FR-04** 方向输入与队列：方向键/WASD 与触控/滑动统一为方向意图；禁止直接 180° 反向；容量 2、按到达顺序去重、每节拍最多消费 1 条、满队列丢弃最新输入（文件：`src/core.js`、`src/input.js`）。
- [ ] **FR-05** 碰撞与结束：撞墙或撞到自己即结束并清空方向队列，显示结束界面（文件：`src/core.js`、`src/app.js`）。
- [ ] **FR-06** 速度递增与上限：每食物 speedLevel +1、间隔 -10ms，最低 70ms，达上限后继续正常成长计分（文件：`src/core.js`）。
- [ ] **FR-07** 暂停与重开：空格/P 暂停与继续（暂停清空队列并按原方向恢复），R 与按钮重新开始并清空全部状态（文件：`src/core.js`、`src/input.js`、`src/app.js`）。
- [ ] **FR-08** 界面与反馈：HUD（分数/最高分/长度/速度）、开始/暂停/结束 overlay、吃食物/暂停/结束/新纪录视觉提示，音效可静音，最高分与静音设置经 localStorage（键 `neon-snake-best`、`neon-snake-mute`）持久化（文件：`src/app.js`、`styles.css`）。
- [ ] **FR-09** 移动端与无障碍：窄屏（≥320px）无横向滚动，触控方向键与 ≥24px 且主轴 ≥ 次轴 1.5 倍的滑动触发转向，语义化按钮、focus-visible 焦点样式、prefers-reduced-motion 关闭动画（文件：`src/input.js`、`styles.css`、`index.html`）。
- [ ] **FR-10** 自动化测试与文档：`node --test tests/game-core.test.mjs` 在 Node.js 20+ 全部通过；README 含启动方式、操作说明、测试命令、默认参数与验收清单（文件：`tests/game-core.test.mjs`、`README.md`）。

## 待外部验收

本交付处于**生成后待外部验收**阶段：逻辑测试尚未在外部环境执行，浏览器交互、音效与 localStorage 行为尚未人工或自动化验证。`acceptance-report.json` 中 `tests.status` 为 `pending`，真实执行结果由后续 WorkFlow 文档修订任务写入；在此之前不得将任何条目视为已通过。
