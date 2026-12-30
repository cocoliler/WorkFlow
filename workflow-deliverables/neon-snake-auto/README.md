# 霓虹贪吃蛇 · NEON SNAKE

零依赖的中文单页浏览器游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具或第三方运行时依赖。

> 状态说明：本交付包已生成全部源码、测试与文档，**生成后需执行验收**。下方验收清单中的结果需在下文「验收记录」中手工/自动化核对后填写；本文档不得视为测试已通过。

## 启动方式

方式一（推荐，静态服务器）：

    python -m http.server 8000

然后在浏览器打开 http://localhost:8000/ 。

方式二：直接双击 index.html 也可以在现代浏览器中以 file:// 方式运行（ES Module 需浏览器允许本地模块加载，若被拦截请使用方式一）。

## 操作说明

| 操作 | 按键 / 手势 |
| --- | --- |
| 转向 | 键盘方向键 ↑ ↓ ← → 或 W A S D |
| 暂停 / 继续 | 空格 或 P |
| 重新开始 | R |
| 开始 / 继续 / 重开 | 界面按钮「开始 / 继续 / 重新开始 / 新游戏」 |
| 静音切换 | 界面「静音」按钮 |
| 触控转向 | 屏幕方向键（上/下/左/右） |
| 滑动转向 | 在棋盘区域滑动：位移 ≥ 24px 且主轴明确占优（长短轴比 ≥ 1.5）时触发一次转向；不足 24px 或接近对角（如 24,17 / 30,21）不触发 |

规则：屏幕方向键与滑动/键盘全部转换为同一方向意图接口；不允许直接 180° 反向；方向输入缓冲容量 2 条（按到达顺序去重，与当前生效方向或队尾待执行方向比较），每移动节拍最多消费 1 条；队列满时只丢弃最新输入；暂停、结束、重开后队列清空。

## 默认参数

- 棋盘 20×20 格；初始速度间隔 160ms/步
- 每个食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms
- 速度上限：最低 70ms/步（到达 70ms 后继续吃食物仍正常成长与计分，间隔不再变化）
- 方向队列容量 2 条，每移动节拍最多消费 1 条
- 最高分与静音开关保存于 localStorage（键 neon-snake-best / neon-snake-mute）

## 测试

需要 Node.js 20+。在项目根目录执行：

    node --test tests/game-core.test.mjs

测试覆盖：20×20 与 160ms 默认参数、食物只生成在空格、反向/同向/容量 2/队尾反向/满队列丢弃最新、每步消费 1 条、进食 +10 与等级 +1 与间隔 -10、70ms 封顶后仍成长计分、暂停清空队列后沿原方向继续、重开清空、撞墙与撞自身结束、滑动阈值（≥24px 且主轴占优触发一次、不足 24px 与接近对角不触发）、键盘与触控统一方向意图接口的事件顺序。

**上述测试命令生成后需执行验收，本文档不声称测试已通过。**

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| index.html | 页面结构：Canvas 640×640、HUD、开始/暂停/结束叠层、触控方向键，内联 data favicon |
| styles.css | 深色霓虹街机风样式、响应式（含 320px 窄屏无横向滚动）、focus-visible、prefers-reduced-motion |
| src/core.js | 纯规则逻辑：导出 GRID_SIZE=20、BASE_INTERVAL_MS=160、INTERVAL_STEP_MS=10、MIN_INTERVAL_MS=70、SCORE_PER_FOOD=10、MAX_DIRECTION_QUEUE=2 及 createGame / queueDirection / stepGame / togglePause / resetGame / getSnapshot |
| src/input.js | 键盘、触控按钮、指针滑动与节拍调度：SWIPE_MIN=24、SWIPE_RATIO=1.5、classifySwipe、createTickScheduler、mountInput |
| src/app.js | 渲染与控制器：Canvas 绘制、HUD 同步、叠层切换、localStorage、Web Audio 合成音效、requestAnimationFrame 驱动 |
| tests/game-core.test.mjs | node:test + assert/strict 逻辑测试（至少 15 个测试） |
| README.md | 本文档 |
| acceptance-report.json | FR-01 至 FR-10 验收报告（测试结果字段为 pending） |

## FR-01 至 FR-10 验收清单

- [ ] FR-01 页面与视觉：中文单页游戏可运行，深色霓虹街机风（棋盘、发光蛇头、渐变蛇身、脉动食物、HUD、轻量扫描线），无外部图片/字体/音频资源 —— 文件：index.html、styles.css、src/app.js
- [ ] FR-02 核心规则：20×20 网格蛇持续移动，吃食物分数 +10、长度 +1，食物只生成在空格 —— 文件：src/core.js、tests/game-core.test.mjs
- [ ] FR-03 结束判定：撞墙或撞到自己即结束 —— 文件：src/core.js、tests/game-core.test.mjs
- [ ] FR-04 方向输入与队列：方向键/WASD 转向，禁止 180° 反向，方向输入缓冲容量 2 条，按到达顺序去重，每节拍最多消费 1 条，满队列丢弃最新 —— 文件：src/core.js、src/input.js、tests/game-core.test.mjs
- [ ] FR-05 暂停与重开：空格或 P 暂停/继续，R 重新开始，暂停/结束/重开后清空队列 —— 文件：src/core.js、src/input.js、src/app.js、tests/game-core.test.mjs
- [ ] FR-06 界面状态：开始、暂停、结束界面与重新开始按钮可正确切换 —— 文件：index.html、src/app.js
- [ ] FR-07 持久化与音效：最高分与音效开关保存于 localStorage，Web Audio API 合成音效并允许静音 —— 文件：src/app.js
- [ ] FR-08 速度递增：默认 160ms/步，每食物等级 +1、间隔 -10ms，最低 70ms/步，封顶后仍成长计分 —— 文件：src/core.js、tests/game-core.test.mjs
- [ ] FR-09 移动端与可访问性：触控方向键与滑动手势（位移 ≥ 24px 且主轴明确占优触发一次），窄屏 320px 无横向滚动，语义化按钮、键盘焦点样式、合理对比度、prefers-reduced-motion —— 文件：index.html、styles.css、src/input.js、src/app.js
- [ ] FR-10 文档与测试：可在 Node.js 20+ 执行 node --test tests/game-core.test.mjs 的逻辑测试，中文 README 含启动方式、操作说明、测试命令、默认参数与验收清单 —— 文件：README.md、tests/game-core.test.mjs、acceptance-report.json

## 验收记录

- 记录状态：**pending（待验收）**
- 执行命令：node --test tests/game-core.test.mjs
- 执行结果：待填写（生成后需执行验收，本文件不声明测试已通过）
- 详细逐条结果见 acceptance-report.json。
