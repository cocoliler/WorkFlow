# 霓虹贪吃蛇 · NEON SNAKE

零依赖单页浏览器游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具、第三方运行时依赖以及任何外部图片/字体/音频资源。

> 状态说明：本交付为「生成后待外部验收」。README 与 acceptance-report.json 只描述验证方法与本轮固定参数，所有条目均尚未由外部验收执行；逻辑测试的真实结果由后续 WorkFlow 文档修订任务在执行 `node --test tests/game-core.test.mjs` 后回填。

## 启动方式

- 方式一：直接用浏览器打开根目录的 `index.html`（使用 file:// 亦可运行）。
- 方式二：在交付包根目录执行静态服务器：

```bash
python -m http.server 8000
# 然后访问 http://localhost:8000/index.html
```

## 操作说明

| 操作 | 键位 / 手势 |
| --- | --- |
| 转向 | 方向键 ↑↓←→ 或 W A S D；移动端触控方向键；在棋盘区域滑动手势 |
| 暂停 / 继续 | 空格 或 P |
| 重新开始 | R |
| 滑动手势规则 | 指针总位移 ≥ 24px 且主轴位移 ≥ 次轴的 1.5 倍才触发一次转向；不足 24px 或接近对角不触发 |

补充规则：禁止直接 180° 反向；同一方向重复输入忽略；待执行方向队列容量 2 条，每个移动节拍最多消费 1 条；队列满时丢弃最新输入，不丢弃已排队的前两条合法转向；暂停、结束、重开均清空队列。键盘与触控统一转换为同一方向意图接口（`queueDirection`）。

## 固定默认参数

- 初始移动间隔：160ms / 步
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms
- 间隔下限：70ms / 步（达到 70ms 后继续吃食物仍正常增长与计分，间隔不再变化）
- 棋盘：20 × 20 网格；食物仅生成在空格
- 队列容量：2 条；每节拍最多消费 1 条
- 滑动阈值：位移 ≥ 24px 且主轴 ≥ 次轴 × 1.5

## 测试

要求 Node.js 20+，无需安装依赖，在交付包根目录执行：

```bash
node --test tests/game-core.test.mjs
```

测试使用 `node:test` 与 `node:assert/strict`，覆盖面：20×20/160ms 初始参数、食物只落空格、非 running 拒绝输入、同向 duplicate、直接反向 reversal、容量 2 与满队列 queue-full、队尾反向、每步消费 1 条、未推进时快照稳定而一次 stepGame 移动一格、进食 +10/长度 +1/等级 +1/间隔 -10、70ms 封顶后仍计分成长、墙结束清队列、自撞结束清队列、暂停清队列并沿原方向、重开清空全部状态、getSnapshot 深拷贝、滑动阈值与合成方向意图顺序。

当前测试状态：**pending（尚未执行）**，详见 `acceptance-report.json`。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页入口：Canvas#board(640×640)、HUD、三个 overlay、控制按钮与触控方向键 #pad |
| `styles.css` | 深色霓虹街机风样式、扫描线、focus-visible、prefers-reduced-motion、320px 无横向滚动 |
| `src/core.js` | 纯规则逻辑：网格、方向队列、步进、暂停、重开、快照（导出 createGame、queueDirection、stepGame、togglePause、resetGame、getSnapshot 及常量） |
| `src/input.js` | 输入层：键盘/触控/滑动统一为方向意图，导出 SWIPE_MIN、SWIPE_RATIO、classifySwipe、createTickScheduler、mountInput |
| `src/app.js` | 调度、渲染、HUD、overlay、Web Audio 合成音效与 localStorage 持久化（neon-snake-best、neon-snake-mute） |
| `tests/game-core.test.mjs` | Node.js 独立逻辑测试 |
| `README.md` | 本中文文档 |
| `acceptance-report.json` | 逐条 FR-01 至 FR-10 的验收待办报告（tests.status = pending） |

## FR-01 至 FR-10 验收清单（待外部验收）

- [ ] FR-01 可直接打开 index.html 或经静态服务器运行的中文单页游戏，界面不依赖外部图片、字体、音频资源；控制台无错误 — 文件：index.html、styles.css、src/core.js、src/input.js、src/app.js；验证：启动后检查界面、Network 面板与 Console。
- [ ] FR-02 20×20 网格中蛇持续自动移动并吃食物成长、累计分数，食物只生成在空格；初始 160ms/步 — 文件：src/core.js、tests/game-core.test.mjs；验证：`node --test tests/game-core.test.mjs` 与浏览器试玩。
- [ ] FR-03 方向键与 WASD 控制转向，禁止直接 180° 反向，重复同向输入忽略，待执行方向队列容量 2、每节拍最多消费 1 条、按到达顺序比较当前方向或队尾 — 文件：src/core.js、src/input.js、tests/game-core.test.mjs；验证：逻辑测试 + 键盘试玩。
- [ ] FR-04 空格或 P 暂停/继续，R 重新开始；暂停、结束、重开清空方向队列 — 文件：src/core.js、src/input.js、src/app.js、tests/game-core.test.mjs；验证：逻辑测试 + 按键试玩。
- [ ] FR-05 撞墙或撞到自己即结束；结束清空队列 — 文件：src/core.js、tests/game-core.test.mjs；验证：逻辑测试。
- [ ] FR-06 速度逐级提升：每食物分数 +10、长度 +1、速度等级 +1、间隔 -10ms，下限 70ms，封顶后仍成长计分 — 文件：src/core.js、tests/game-core.test.mjs；验证：逻辑测试。
- [ ] FR-07 开始/暂停/结束界面与重新开始按钮，HUD 显示分数、最高分、长度、速度等级 — 文件：index.html、styles.css、src/app.js；验证：浏览器试玩。
- [ ] FR-08 最高分与音效开关保存到 localStorage，Web Audio API 合成音效且可静音，含新纪录反馈 — 文件：src/app.js；验证：浏览器试玩并检查 localStorage 键 neon-snake-best / neon-snake-mute。
- [ ] FR-09 深色霓虹街机视觉（棋盘、发光蛇头、渐变蛇身、脉动食物、扫描线）、语义化按钮、focus-visible、支持 prefers-reduced-motion，桌面与移动端（320px 起）无横向滚动 — 文件：index.html、styles.css、src/app.js；验证：浏览器检查视觉与窄屏布局。
- [ ] FR-10 可在独立 Node.js 环境运行的逻辑测试与包含启动方式、操作说明、测试命令、验收清单的中文 README，固定默认参数 160ms / +10 / +1 / +1 / -10ms / 最低 70ms，测试覆盖队列规则与滑动阈值规则 — 文件：tests/game-core.test.mjs、README.md、acceptance-report.json；验证：`node --test tests/game-core.test.mjs` 并核对本文档。

以上清单全部为待外部验收项，当前交付不声称任何条目已通过。
