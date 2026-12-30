# 霓虹贪吃蛇 · NEON SNAKE

零依赖、纯原生 HTML5 Canvas + CSS + JavaScript 的单页网页游戏，中文界面，深色霓虹街机风格，桌面与移动端均可游玩。

> 交付状态：**生成后待外部验收**。本 README 与 `acceptance-report.json` 描述验证方法与验收清单，所有条目的验证结果由后续 WorkFlow 文档任务在实际执行后回填，当前**未**声称已通过。

## 运行方式

方式一：直接用浏览器打开根目录的 `index.html`（Chrome / Edge / Firefox / Safari 最近两个主版本，以及 iOS Safari、Android Chrome）。

方式二：在项目根目录启动任意静态服务器，例如：

```bash
python3 -m http.server 8000
# 或 python -m http.server 8000
```

然后访问 http://localhost:8000/ ，点击「开始游戏」。页面不请求任何外部图片、字体或音频资源，音效全部由 Web Audio API 合成。

## 操作说明

| 动作 | 键盘 | 触控 |
| --- | --- | --- |
| 转向 | 方向键 ↑ ↓ ← →，或 W A S D | 屏幕方向键按钮；或在棋盘上滑动手势 |
| 暂停 / 继续 | 空格 或 P | 点击「暂停」按钮与暂停界面中的「继续」 |
| 重新开始 | R | 点击「重新开始」/「新游戏」按钮 |
| 静音切换 | 点击「音效」按钮 | 点击「音效」按钮 |

- 禁止直接 180° 反向（例如向右行进时按 ← 会被拒绝，其他输入仍可后续生效）。
- 方向输入缓冲队列容量为 **2** 条待执行转向，每个移动节拍最多消费 **1** 条，按到达顺序消费；去重/反向判定基于当前生效方向或队尾待执行方向；队列满时丢弃最新输入，不影响已排队的前两条合法转向；暂停、结束、重开都会清空队列。
- 滑动判定：位移至少 **24px** 且主轴分量不小于 1.5 倍次轴分量（主轴明确占优）时触发一次转向；同一滑动手势只上报一次；不足 24px 或接近对角线不触发。

## 默认参数

- 初始移动间隔：**160ms/步**（`BASE_INTERVAL_MS`）
- 每吃 1 个食物：分数 **+10**、长度 **+1**、速度等级 **+1**、移动间隔 **-10ms**
- 移动间隔下限：**70ms/步**（`MIN_INTERVAL_MS`）；达到下限后继续吃食物仍正常增长、计分，但间隔不再变化
- 棋盘：20×20 网格（`GRID_SIZE`）
- 最高分与静音开关保存在 `localStorage`：`neon-snake-best`、`neon-snake-mute`（`1`/`0`）

## 自动化测试

环境要求：Node.js 20+（使用内置 `node:test` 与 `node:assert/strict`，无第三方依赖）。

```bash
node --test tests/game-core.test.mjs
```

测试覆盖：20×20 网格与 160ms 初始间隔、食物仅生成在空格、非 running 状态拒绝转向、同向去重、直接反向拒绝、容量 2 与满队列丢弃最新输入、队尾反向判定、每步最多消费 1 条、进食 +10/长度+1/等级+1/间隔-10、70ms 封顶后仍成长计分、连续进食至 70ms、撞墙/自撞 end 并清空队列、暂停清空队列并沿原方向继续、重开清空全部状态、`getSnapshot` 深拷贝不变性，以及 `classifySwipe` 的 ≥24px 与主轴 1.5 倍规则。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页入口：标题「霓虹贪吃蛇 · NEON SNAKE」、内联 data favicon、Canvas 棋盘（640×640）、HUD、三个 overlay（开始/暂停/结束）、控制按钮与触控方向键 |
| `styles.css` | 深色霓虹街机风格样式、扫描线、响应式布局（320px 无横向滚动）、focus-visible 焦点样式、prefers-reduced-motion 降级 |
| `src/core.js` | 纯规则逻辑模块：常量、`createGame`、`queueDirection`、`stepGame`、`togglePause`、`resetGame`、`getSnapshot` |
| `src/input.js` | 输入模块：`SWIPE_MIN=24`、`SWIPE_RATIO=1.5`、`classifySwipe`、`createTickScheduler`、`mountInput`（键盘 / 触控键 / 滑动 / 空格与 P / R） |
| `src/app.js` | 应用控制器：requestAnimationFrame 调度、Canvas 霓虹渲染、HUD 与 overlay 更新、Web Audio 合成音效、localStorage 持久化 |
| `tests/game-core.test.mjs` | Node.js 逻辑测试（node:test + assert/strict） |
| `README.md` | 本文档 |
| `acceptance-report.json` | 逐条 FR-01 至 FR-10 的验收记录与待验收测试状态 |

## FR-01 至 FR-10 验收清单（待外部验收）

- [ ] **FR-01 可运行与零外部资源**：直接打开 `index.html` 或经静态服务器访问，页面显示中文界面与开始入口，控制台无错误，无外部图片/字体/音频请求。
- [ ] **FR-02 棋盘与持续移动**：20×20 网格，蛇按固定节拍持续移动；初始间隔 160ms/步。
- [ ] **FR-03 食物、成长与计分**：食物只生成在空格；吃到食物后长度 +1、分数 +10、速度等级 +1、间隔 -10ms。
- [ ] **FR-04 碰撞判定**：撞墙或撞到自己即结束，并显示结束界面与最终分数。
- [ ] **FR-05 速度上限**：移动间隔最低 70ms/步，达到上限后继续正常成长与计分。
- [ ] **FR-06 键盘操作**：方向键与 WASD 转向；禁止直接 180° 反向；空格或 P 暂停/继续；R 重新开始。
- [ ] **FR-07 方向输入队列**：容量 2 条待执行转向，每节拍最多消费 1 条，按到达顺序去重，与当前方向或队尾比较反向，满队列丢弃最新输入，暂停/结束/重开清空队列。
- [ ] **FR-08 触控与滑动**：触控方向键可用；滑动位移 ≥24px 且主轴占优时仅触发一次转向；不足 24px 或接近对角不触发；窄屏（320px）无横向滚动。
- [ ] **FR-09 视觉与反馈**：深色霓虹街机风、发光蛇头与渐变蛇身、脉动食物、HUD、扫描线、开始/暂停/结束界面、新纪录提示、Web Audio 合成音效可静音、最高分与静音状态持久化、语义化按钮与键盘焦点样式、支持 prefers-reduced-motion。
- [ ] **FR-10 自动化测试与文档**：Node.js 20+ 运行 `node --test tests/game-core.test.mjs` 全部通过；README 包含启动方式、操作说明、测试命令、默认参数与验收清单。

以上全部框选状态保持未勾选，直到外部验收实际执行并回填真实结果。
