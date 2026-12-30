# 霓虹贪吃蛇

零依赖的深色霓虹街机风单页网页游戏。原生 HTML5 Canvas + CSS + JavaScript ES Modules 实现，不使用构建工具、第三方运行时依赖，也不请求任何外部图片、字体或音频资源。纯规则逻辑（src/core.js）与渲染 / 输入（src/app.js、src/input.js）分离，逻辑可在独立 Node.js 环境测试。

## 启动

方式一：直接双击打开 index.html（Chrome 支持 file:// 下的 ES Module；若浏览器限制，请改用方式二）。

方式二：在项目根目录启动静态服务器：

```
python -m http.server 8000
```

然后访问 http://localhost:8000/ 。

## 操作说明

- 方向键 / WASD：转向（上↑ 下↓ 左← 右→），禁止直接 180° 反向。
- 空格 / P：暂停与继续。
- R：重新开始。
- 触控：移动端方向键区提供四个方向按钮，并支持在棋盘上手势滑动转向。
- 滑动阈值：手势位移合计 ≥24px（|dx|+|dy| ≥ 24）且主轴明显占优（最大轴投影 ≥ 1.5 倍最小轴投影）时，才触发一次转向；不足 24px 或接近对角时不触发。
- 界面按钮：开始、继续、重新开始、暂停 / 继续、新局、音效开关。
- 最高分与音效开关保存在 localStorage（键：neon-snake-best、neon-snake-mute），存储不可用时静默降级。

## 默认参数

- 网格 20×20，初始速度 160ms/步。
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、步进间隔 -10ms，下限 70ms/步（达到 70ms 后继续吃食物照常计分与增长，间隔不再变化）。
- 方向队列容量 2，每个移动节拍最多消费 1 条，按到达顺序去重，仅拒绝直接反向，满队列时丢弃最新输入；暂停、结束、重开后清空队列。

## 测试命令

需要 Node.js 20+（使用内置 node:test 与 node:assert，无第三方依赖）：

```
node --test tests/game-core.test.mjs
```

## 文件清单

- index.html — 单页结构：HUD、640×640 canvas#board、三个覆盖层（开始 / 暂停 / 结束）、控制按钮与触控方向键，内联 data 图标，无外部资源。
- styles.css — 深色霓虹街机风样式、扫描线、响应式窄屏（320px 无横向滚动）、focus-visible 焦点样式、prefers-reduced-motion 降级。
- src/core.js — 纯规则逻辑：GRID_SIZE=20、BASE_INTERVAL_MS=160、INTERVAL_STEP_MS=10、MIN_INTERVAL_MS=70、SCORE_PER_FOOD=10、MAX_DIRECTION_QUEUE=2，以及 createGame、queueDirection、stepGame、togglePause、resetGame、getSnapshot。
- src/input.js — 输入适配：SWIPE_MIN=24、SWIPE_RATIO=1.5、classifySwipe、createTickScheduler、mountInput（方向键 / WASD、触控按钮、滑动手势、空格 / P、R）。
- src/app.js — 应用控制器：接入规则、Canvas 霓虹渲染、HUD、三个覆盖层、按钮、Web Audio 合成音效、localStorage 持久化、requestAnimationFrame 主循环。
- tests/game-core.test.mjs — Node.js 逻辑测试（node:test）
- README.md — 本文件

## 验收清单（FR-01 至 FR-10）

当前状态：生成后待外部验收。以下各项由外部验收方按“验收方式”逐条核验；本项目不预先声明任何条目已通过。

- FR-01 启动与单页运行（直接打开 index.html 或任意静态服务器可运行，零外部依赖、无外部网络请求）
  - 文件：index.html、styles.css、src/app.js
  - 验收：本地启动静态服务器打开页面，DevTools Network 无外部域名请求，游戏可正常开始与进行。
- FR-02 网格与蛇移动规则（20×20 网格，蛇持续移动，方向队列容量 2、每节拍最多消费 1 条、去重、禁止直接 180° 反向、满队列丢弃最新输入）
  - 文件：src/core.js、tests/game-core.test.mjs
  - 验收：执行 node --test tests/game-core.test.mjs，并阅读 queueDirection / stepGame 实现核对队列口径。
- FR-03 食物与成长计分（食物只生成在空格；吃食物分数 +10、长度 +1、速度等级 +1、间隔 -10ms，下限 70ms）
  - 文件：src/core.js、tests/game-core.test.mjs
  - 验收：测试覆盖进食后 score/length/speedLevel/intervalMs 边界，并核对食物坐标不与蛇身重叠。
- FR-04 结束判定（撞墙或撞到自己即结束并清空方向队列）
  - 文件：src/core.js、tests/game-core.test.mjs、src/app.js
  - 验收：测试断言撞墙、自撞后 status 为 over 且 queue 为空；页面出现结束覆盖层。
- FR-05 键盘与触控操作（方向键 / WASD、空格 / P 暂停继续、R 重新开始；触控方向按钮与滑动手势 ≥24px 且主轴 ≥1.5 倍触发一次；窄屏可用）
  - 文件：src/input.js、src/app.js、styles.css
  - 验收：桌面端逐键验证方向、暂停、重开；移动端与窄窗口下验证方向按钮、滑动阈值与无横向滚动。
- FR-06 开始 / 暂停 / 结束界面（三个覆盖层与开始、继续、重新开始、暂停、新局按钮行为正确）
  - 文件：index.html、styles.css、src/app.js
  - 验收：依次触发 ready / running / paused / over 状态，核对覆盖层显隐与按钮文案、可点击性。
- FR-07 视觉呈现（深色霓虹街机风、棋盘网格、发光蛇头与渐变蛇身、脉动食物、HUD、扫描线）
  - 文件：index.html、styles.css、src/app.js
  - 验收：目视核对配色、发光、渐变、脉动与扫描线效果，确认无外部图片/字体资源。
- FR-08 反馈与音效（吃食物、暂停、结束、新纪录视觉提示；Web Audio 合成音效，可静音）
  - 文件：src/app.js、src/input.js、index.html
  - 验收：触发吃食物、暂停、结束、刷新纪录，核对视觉提示与合成音效；点击音效按钮确认静音生效。
- FR-09 持久化与可访问性（最高分与音效开关存 localStorage；语义化按钮、focus-visible 焦点样式、合理对比度、prefers-reduced-motion、桌面与移动端无横向滚动）
  - 文件：src/app.js、styles.css、index.html
  - 验收：刷新页面后最高分与静音状态保持；Tab 键验证焦点样式；开启系统减少动态效果后确认动效降级；320px 宽度无横向滚动。
- FR-10 逻辑测试与 README（可在独立 Node.js 环境运行 node --test tests/game-core.test.mjs，测试覆盖方向队列、去重、反向拒绝、满队列、状态清空与滑动阈值规则；README 含启动方式、操作说明、测试命令、默认参数与验收清单）
  - 文件：tests/game-core.test.mjs、README.md、src/core.js、src/input.js
  - 验收：在 Node.js 20+ 执行 node --test tests/game-core.test.mjs 确认全部通过、无失败项；通读本 README 核对上述必备内容。
