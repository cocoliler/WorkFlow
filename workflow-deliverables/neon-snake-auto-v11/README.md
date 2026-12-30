# 霓虹贪吃蛇 · NEON SNAKE

零依赖单页浏览器游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，纯规则逻辑与渲染/输入分离，无构建工具、无第三方运行时依赖、无外部图片/字体/音频资源。

## 启动方式

- 方式一：在交付目录直接双击打开 `index.html`（现代浏览器支持 file:// 下的 ES Module，若被拦截请用方式二）。
- 方式二（推荐，静态服务器）：

```bash
python -m http.server 8000
# 然后访问 http://localhost:8000/index.html
```

## 操作说明

| 操作 | 桌面 | 移动端 |
| --- | --- | --- |
| 转向 | 方向键 或 W/A/S/D | 触控方向键（#pad 四个按钮）或画布滑动手势 |
| 暂停 / 继续 | 空格 或 P | 界面上的「暂停 / 继续」按钮 |
| 重新开始 | R | 「重新开始」按钮 |
| 音效开关 | 「音效」按钮（状态存入 localStorage） | 同左 |

滑动规则：一次手势的总位移必须 ≥ 24px，且主轴明确占优——主轴位移至少是次轴的 1.5 倍（`max >= 1.5 * min`），否则本次手势被忽略（阈值判据为位移平方和轴向比较，等价于 `ax + ay < 24` 或 `max < 1.5 * min` 返回 null）。同一手势只上报一次转向；键盘与触控统一转换成同一方向意图接口（`queueDirection`），事件顺序遵循同一队列规则。

## 默认参数

- 网格 20×20，`GRID_SIZE = 20`。
- 初始速度间隔 160ms/步（`BASE_INTERVAL_MS = 160`）。
- 每个食物：分数 +10（`SCORE_PER_FOOD = 10`）、长度 +1、速度等级 +1、速度间隔 -10ms（`INTERVAL_STEP_MS = 10`）。
- 速度下限 70ms/步（`MIN_INTERVAL_MS = 70`）；到达 70ms 后继续吃食物仍正常增长与计分，间隔不再变化。
- 方向队列容量 2（`MAX_DIRECTION_QUEUE = 2`）：每个移动节拍最多消费 1 条；新输入先与当前生效方向比较，再按到达顺序与队列内已有方向比较，已存在则不重复入队；仅直接 180° 反向被拒绝；队列已满时丢最新输入，保留前两条合法转向；暂停、结束、重开清空队列。
- 结束条件：撞墙或撞到自身。
- 持久化：最高分 `localStorage` 键 `neon-snake-best`，静音开关键 `neon-snake-mute`（值 `1` / `0`）。

## 运行逻辑测试

需要 Node.js 20+：

```bash
node --test tests/game-core.test.mjs
```

## 交付文件清单

- `index.html` — 单页结构：标题「霓虹贪吃蛇 · NEON SNAKE」、内联 data favicon、`canvas#board`(640×640)、HUD（#score/#best/#len/#speed/#record/#tip/#final-score）、三个界面遮罩（#ov-start/#ov-pause/#ov-over）、按钮（#btn-start/#btn-resume/#btn-restart/#btn-pause/#btn-new/#btn-mute）与触控方向键组 `#pad`（四个 `[data-dir]` 按钮）。
- `styles.css` — 深色霓虹街机风、扫描线、320px 无横向滚动、focus-visible 焦点样式、prefers-reduced-motion 停止动画。
- `src/core.js` — 纯规则逻辑，导出 `GRID_SIZE`、`BASE_INTERVAL_MS`、`INTERVAL_STEP_MS`、`MIN_INTERVAL_MS`、`SCORE_PER_FOOD`、`MAX_DIRECTION_QUEUE`、`createGame`、`queueDirection`、`stepGame`、`togglePause`、`resetGame`、`getSnapshot`。
- `src/input.js` — 输入层，导出 `SWIPE_MIN`、`SWIPE_RATIO`、`classifySwipe`、`createTickScheduler`、`mountInput`；键盘（方向键/WASD/空格/P/R）、pointer 滑动、触控按钮统一接入 `queueDirection`/`togglePause`/`resetGame`。
- `src/app.js` — 调度、640×640 Canvas 霓虹绘制、HUD、overlay、Web Audio 合成音效、localStorage 持久化，仅经 `mountInput` 接入输入。
- `tests/game-core.test.mjs` — `node:test` + `node:assert/strict` 自动化逻辑测试。
- `README.md` — 本文档。
- `acceptance-report.json` — 逐条 FR-01 至 FR-10 的验收记录与验证方法（含当前执行状态）。

## 验收清单（FR-01 至 FR-10）

状态说明：本清单为验收条目与验证方法，**当前状态为「生成后待外部验收」**，尚未执行浏览器人工验收与自动化测试的真实运行，不代表已通过。真实结果将由后续工作流在执行验证后回填。

| 编号 | 要求摘要 | 对应文件 | 验证方法 |
| --- | --- | --- | --- |
| FR-01 | 中文单页游戏，直接打开 index.html 或静态服务器可运行，无外部图片/字体/音频请求 | `index.html`、`styles.css`、`src/app.js` | 浏览器打开 index.html 与 `python -m http.server 8000` 两种方式，检查界面显示、开始入口、控制台无错误、Network 无外部资源请求 |
| FR-02 | 20×20 网格，蛇持续按节拍移动，可吃食物成长计分 | `src/core.js`、`src/app.js` | `node --test` 中网格/步进/进食用例；浏览器观察蛇移动与长度分数变化 |
| FR-03 | 食物只生成在空格，蛇满盘时合理处理 | `src/core.js`、`tests/game-core.test.mjs` | 运行食物空格用例；观察长时间游玩食物不落在蛇身上 |
| FR-04 | 撞墙或撞到自己即结束并显示结束界面 | `src/core.js`、`src/app.js`、`index.html` | 运行撞墙/自撞用例；浏览器故意撞墙观察 #ov-over 与最终分数 |
| FR-05 | 方向键/WASD 转向，禁止直接 180° 反向，方向输入缓冲容量 2、每节拍最多消费 1 条、按到达顺序去重、满队列丢最新、队列满只在队尾反向时注明 | `src/core.js`、`src/input.js` | 运行去重/反向/容量 2/队尾反向/满队列/每步消费 1 条用例；浏览器快速连按转向观察不反向、不卡死 |
| FR-06 | 空格或 P 暂停/继续，R 重开；暂停或结束时清空队列并保持原方向 | `src/core.js`、`src/input.js`、`src/app.js` | 运行暂停清队列、重开清空全部状态用例；浏览器按空格/P/R 验证遮罩切换 |
| FR-07 | 开始/暂停/结束三个界面与重新开始按钮，语义化按钮与 focus-visible 焦点样式 | `index.html`、`styles.css`、`src/app.js` | 浏览器 Tab 遍历按钮检查焦点可见；验证 #ov-start/#ov-pause/#ov-over 显隐与 #btn-restart 功能 |
| FR-08 | 最高分与音效开关持久化到 localStorage，音效使用 Web Audio 合成并可静音 | `src/app.js` | 浏览器刷新后检查 `neon-snake-best` 与 `neon-snake-mute`；点击音效开关验证静音与恢复 |
| FR-09 | 速度逐级提升设上限（160ms → -10ms/级 → 70ms 封顶），深色霓虹街机风、640×640 棋盘、发光蛇头与渐变蛇身、脉动食物、HUD 与扫描线、prefers-reduced-motion、窄屏 320px 无横向滚动 | `src/core.js`、`src/app.js`、`styles.css` | 运行间隔/等级用例（含 70ms 封顶后仍计分）；浏览器 320px 宽度检查无横向滚动、开启减少动态效果后动画静止 |
| FR-10 | 独立 Node.js 逻辑测试 + 中文 README（启动、操作、测试命令、验收清单与固定默认参数），测试覆盖方向队列与滑动阈值规则 | `tests/game-core.test.mjs`、`README.md`、`acceptance-report.json` | 执行 `node --test tests/game-core.test.mjs`，核对测试项覆盖队列容量 2、每节拍消费 1 条、去重、反向拒绝、满队列丢最新、状态清空、滑动 ≥24px 与 1.5 倍主轴占优与对角忽略 |

## 当前验收状态

- 代码与文档：**已生成，待外部验收**。
- 自动化测试：**待执行**（`node --test tests/game-core.test.mjs`，尚未在本轮运行，结果字段为 `pending`）。
- 浏览器功能/视觉/无障碍/移动端检查：**待外部验收**。
- 后续验收通过后，由工作流文档任务将真实结果回填到 `acceptance-report.json` 与本 README。
