# 霓虹贪吃蛇 · NEON SNAKE

零依赖的中文单页网页游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用任何构建工具、外部图片、外部字体或外部音频资源。纯规则逻辑（`src/core.js`）与渲染/输入分离，可脱离浏览器在 Node.js 中独立测试。

> 当前状态：**生成后待外部验收**。本仓库文档与 `acceptance-report.json` 只记录验证方法与待验收结论，不声称任何验收或测试已通过；真实结果由后续工作流在执行测试后回填。

## 启动方式

方式一（最简单）：直接用浏览器打开根目录的 `index.html`。

方式二（推荐，避免部分浏览器对 `file://` 的模块限制）：在项目根目录启动任意静态服务器，例如

```bash
python -m http.server 8000
# 然后访问 http://localhost:8000/index.html
```

也可以使用 `npx serve .` 等任意静态服务器。

## 操作说明

| 输入 | 行为 |
| --- | --- |
| 方向键 ← ↑ → ↓ 或 W A S D | 转向（写入方向队列，禁止直接 180° 反向） |
| 空格 或 P | 暂停 / 继续 |
| R | 重新开始 |
| 屏幕触控方向键（4 个 `data-dir` 按钮） | 与键盘同一方向意图接口 |
| 棋盘滑动（pointer/touch） | 位移至少 24px 且主轴明确占优时触发一次转向 |

触控滑动手势规则：横向位移 `dx`、纵向位移 `dy`，`ax=|dx|`、`ay=|dy|`；当 `ax+ay < 24`（位移不足 24px）或 `max(ax,ay) < 1.5 × min(ax,ay)`（接近对角、主轴不明确占优）时不触发；否则取数值较大的轴作为方向，且同一次滑动手势只上报一次转向。

界面还提供按钮：开始（`btn-start`）、继续（`btn-resume`）、暂停（`btn-pause`）、重新开始（`btn-restart`）、新一局（`btn-new`）、音效开关（`btn-mute`）。音效由 Web Audio API 合成，可静音；最高分与静音开关保存在 `localStorage`（键 `neon-snake-best`、`neon-snake-mute`，静音值为 `1`/`0`）。

## 默认参数（固定口径）

- 棋盘：20×20 网格（`GRID_SIZE = 20`）
- 初始速度：160ms/步（`BASE_INTERVAL_MS = 160`）
- 每吃 1 个食物：分数 +10（`SCORE_PER_FOOD = 10`）、长度 +1、速度等级 +1、间隔 -10ms（`INTERVAL_STEP_MS = 10`）
- 速度下限：70ms/步（`MIN_INTERVAL_MS = 70`）；达到 70ms 后继续吃食物仍正常增长并计分，间隔不再变化
- 方向队列容量：2 条待执行转向（`MAX_DIRECTION_QUEUE = 2`），每个移动节拍最多消费 1 条
- 去重与反向判定：新输入与当前生效方向或队尾待执行方向比较；仅直接 180° 反向才拒绝；队列已满时只丢弃最新输入，不丢弃前两条合法转向
- 队列清空时机：暂停、结束、重新开始时清空

## 自动化测试

逻辑测试不依赖浏览器，要求 Node.js 20+：

```bash
node --test tests/game-core.test.mjs
```

测试使用 `node:test` 与 `node:assert/strict`，覆盖：20×20 与 160ms 默认值、食物只生成在空格、非 running 状态拒绝输入、同向去重、直接反向拒绝、队列容量 2 与满队列丢弃最新输入、按队尾比较反向、每步只消费 1 条、未推进时多次快照不变而一次 `stepGame` 移动一格、进食 +10 / 长度 +1 / 等级 +1 / 间隔 -10、70ms 封顶后仍成长计分、连续进食到 70ms、撞墙结束并清空队列、自撞结束并清空队列、暂停清空队列并保持原方向、重开清空全部状态、`getSnapshot` 深拷贝，以及滑动阈值规则（≥24px、主轴 ≥1.5× 次轴）。尚未在本次生成中执行，状态为 `pending`。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页入口，含 Canvas、HUD、overlay 与触控方向键 |
| `styles.css` | 深色霓虹街机风格样式、扫描线、响应式与 `prefers-reduced-motion` |
| `src/core.js` | 纯规则逻辑（无 DOM 依赖），导出常量与 `createGame` / `queueDirection` / `stepGame` / `togglePause` / `resetGame` / `getSnapshot` |
| `src/input.js` | 键盘、触控按钮与滑动输入，统一转成方向意图并调用 core 函数 |
| `src/app.js` | 调度（`requestAnimationFrame`）、Canvas 霓虹绘制、HUD、overlay、音效与 localStorage |
| `tests/game-core.test.mjs` | 独立 Node.js 逻辑测试（≥17 项） |
| `README.md` | 本文档 |
| `acceptance-report.json` | FR-01 至 FR-10 验收记录骨架（测试状态 pending） |

如需在浏览器中查看验收报告，可在静态服务器下直接请求 `acceptance-report.json`。

## FR-01 至 FR-10 验收清单（待外部验收）

以下每条均标注「待外部验收」，尚未执行或未取得结果，不得视为已通过。

- [ ] **FR-01（待外部验收）** 可在浏览器直接打开 `index.html` 或经静态服务器运行的中文单页游戏，界面不依赖外部图片、字体或音频资源。（见 `index.html`、`styles.css`、`src/app.js`）
- [ ] **FR-02（待外部验收）** 20×20 网格中蛇持续移动，支持方向键/WASD 转向，棋盘与 HUD 实时显示分数、长度与当前速度。（见 `src/core.js`、`src/app.js`、`index.html`）
- [ ] **FR-03（待外部验收）** 吃食物时分数 +10、长度 +1、速度等级 +1 且间隔 -10ms；食物只生成在空格；速度下限 70ms，封顶后继续吃仍成长计分。（见 `src/core.js`、`tests/game-core.test.mjs`）
- [ ] **FR-04（待外部验收）** 撞墙或撞到自身即游戏结束，结束界面显示最终分数并可重新开始；结束与重开时清空方向队列。（见 `src/core.js`、`src/app.js`、`index.html`）
- [ ] **FR-05（待外部验收）** 方向队列容量 2，每移动节拍最多消费 1 条；与当前方向或队尾比较去重、拒绝直接 180° 反向；满队列只丢弃最新输入。（见 `src/core.js`、`tests/game-core.test.mjs`）
- [ ] **FR-06（待外部验收）** 空格或 P 暂停/继续，暂停时清空队列并沿原方向恢复；R 重新开始；开始/暂停/结束三种 overlay 与对应按钮可用。（见 `src/input.js`、`src/app.js`、`index.html`）
- [ ] **FR-07（待外部验收）** 移动端提供触控方向键与滑动手势（位移 ≥24px 且主轴 ≥1.5 倍次轴，单次手势只触发一次转向），窄屏 320px 宽度下无横向滚动。（见 `src/input.js`、`styles.css`、`index.html`）
- [ ] **FR-08（待外部验收）** 深色霓虹街机风格：渐变蛇身与发光蛇头、脉动食物、轻量扫描线、语义化按钮、键盘焦点样式、`prefers-reduced-motion` 下停止动画。（见 `styles.css`、`src/app.js`）
- [ ] **FR-09（待外部验收）** 使用 Web Audio API 合成吃食物、暂停、结束与新纪录音效，音效可静音；最高分与静音开关保存在 `localStorage` 并在存储不可用时降级。（见 `src/app.js`）
- [ ] **FR-10（待外部验收）** 提供可在 Node.js 20+ 运行的逻辑测试 `node --test tests/game-core.test.mjs`，以及包含启动方式、操作说明、测试命令、固定默认参数与验收清单的中文 README。（见 `tests/game-core.test.mjs`、`README.md`）

## 验收结果回填说明

`acceptance-report.json` 中 `tests.status` 当前为 `"pending"`，`tests.command` 为 `"node --test tests/game-core.test.mjs"`。待外部验收实际执行后，由后续工作流文档任务在上述逐条记录与 `verification` 中写入真实结果；在此之前不应将任何一条标记为通过。
