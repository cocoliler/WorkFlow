# 霓虹贪吃蛇 · NEON SNAKE

零依赖的原生 HTML5 Canvas + CSS + JavaScript ES Modules 单页游戏。

## 启动方式

- 直接双击打开 `index.html`（现代浏览器允许 `file:` 下 ES Module 由 `file:` 同源加载；若浏览器拦截，改用静态服务器）。
- 或使用任意静态服务器，在本目录执行：

```
python -m http.server 8000
```

然后访问 http://localhost:8000/ 。

## 操作方式

- 方向：方向键 ↑↓←→ 或 WASD；禁止直接 180° 反向。
- 暂停/继续：空格或 P。
- 重新开始：R。
- 移动端：触控方向键按钮（#pad 内 4 个 `data-dir` 按钮）或棋盘区域滑动手势。
- 滑动规则：位移至少 24px 且主轴位移 ≥ 次轴位移 × 1.5 时触发一次转向；同一次手势只上报一次，不足 24px 或接近对角不触发。
- 方向输入缓冲：队列容量 2，每个移动节拍最多消费 1 条；与当前方向或队尾去重，仅直接反向被拒绝，满队列丢弃最新输入；暂停、结束、重开清空队列。

## 默认参数

- 网格 20×20，初始步进间隔 160ms/步。
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms。
- 最低间隔 70ms/步；达到下限后继续吃食物仍正常增长与计分，间隔不再变化。
- 最高分与音效开关保存在 localStorage（键 `neon-snake-best`、`neon-snake-mute`）。

## 测试

需 Node.js 20 或更高版本：

```
node --test tests/game-core.test.mjs
```

测试覆盖：网格 20×20 与 160ms 初始参数、食物只生成在空格、非 running 状态拒绝转向、同向 duplicate、直接反向 reversal、队列容量 2 与满队列 queue-full、队尾反向、每步消费 1 条、未推进时快照不变与一次 stepGame 移动一格、进食 +10/长度 +1/等级 +1/间隔 -10、70ms 封顶后仍成长计分、撞墙结束清队列、自撞结束清队列、暂停清队列并沿原方向、重开清空全部状态、getSnapshot 深拷贝。

## 交付文件清单

- `index.html`：中文单页界面、Canvas #board、HUD、三个 overlay 与触控方向键。
- `styles.css`：深色霓虹街机风、扫描线、响应式、focus-visible、prefers-reduced-motion。
- `src/core.js`：纯规则逻辑（createGame/queueDirection/stepGame/togglePause/resetGame/getSnapshot 与常量）。
- `src/input.js`：键盘、指针滑动、触控按钮输入，统一方向意图；导出 SWIPE_MIN、SWIPE_RATIO、classifySwipe、createTickScheduler、mountInput。
- `src/app.js`：调度、Canvas 霓虹渲染、HUD、overlay、Web Audio 合成音效与 localStorage 持久化。
- `tests/game-core.test.mjs`：Node.js 内置测试运行器逻辑测试。
- `README.md`：本文件。
- `acceptance-report.json`：FR-01 至 FR-10 验收记录与待验收状态。

## 验收清单（生成后待外部验收）

以下条目仅为验收项与验证方法，**当前状态为待外部验收，本文档不声称已执行或已通过**。

- [ ] FR-01 直接打开 index.html 或静态服务器可运行中文单页游戏，无外部图片/字体/音频请求，控制台无错误。验证：浏览器打开并查看 DevTools Network/Console。
- [ ] FR-02 20×20 网格中蛇持续移动，方向键/WASD 控制，禁止 180° 反向。验证：人工操作 + `node --test`。
- [ ] FR-03 食物只生成在空格；吃食物分数 +10、长度 +1。验证：人工观察 + 单元测试。
- [ ] FR-04 方向输入缓冲队列容量 2、每节拍消费 1 条、去重、满队列丢最新。验证：单元测试。
- [ ] FR-05 撞墙或撞到自己即结束并显示结束界面。验证：人工操作 + 单元测试。
- [ ] FR-06 速度逐级提升并设 70ms 下限，封顶后仍成长计分。验证：单元测试。
- [ ] FR-07 空格或 P 暂停/继续，暂停清队列并沿原方向；开始/暂停/结束界面与重新开始按钮，R 重开。验证：人工操作 + 单元测试。
- [ ] FR-08 最高分与音效开关经 localStorage 保存，静音可用。验证：浏览器 Application 面板 + 人工操作。
- [ ] FR-09 移动端触控方向键与滑动（≥24px 且主轴 ≥ 1.5× 次轴、单次手势一次触发），桌面与 320px 窄屏无横向滚动。验证：设备模拟 + 人工操作。
- [ ] FR-10 Node.js 20+ 执行 `node --test tests/game-core.test.mjs` 全部通过；README 含启动方式、操作、测试命令、默认参数与验收清单。验证：运行命令并核对本文件。

## 当前状态

生成后待外部验收：自动化测试尚未在验收环境执行，`acceptance-report.json` 中 `tests.status` 为 `pending`；真实结果由后续 WorkFlow 文档修订任务在验收通过后回填。
