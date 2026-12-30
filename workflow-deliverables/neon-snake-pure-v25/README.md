# 霓虹贪吃蛇 · NEON SNAKE

零依赖、纯前端的单页贪吃蛇游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具或第三方运行时依赖，不引用任何外部图片、字体或音频资源。

> 状态说明：本交付包为**生成后待外部验收**状态。逻辑测试命令已写明，但尚未在本工作流中实际执行；文档中的测试结果不由本任务虚构，真实执行结果由后续 WorkFlow 文档任务在验收后回填。

## 启动方式

- 方式一：直接双击打开 `index.html`（浏览器需允许 file:// 下的 ES Module，或直接使用下方静态服务器）。
- 方式二：在项目根目录启动静态服务器后访问 http://localhost:8000/ ：

```bash
python -m http.server 8000
```

## 操作说明

| 操作 | 按键 / 手势 |
| --- | --- |
| 转向 | 方向键 ↑ ↓ ← → 或 W A S D |
| 暂停 / 继续 | 空格 或 P |
| 重新开始 | R |
| 开始 / 暂停 / 重开 | 界面按钮（开始、继续、暂停、重新开始、新局、静音） |
| 触控 | 触控方向键（上/下/左/右）或棋盘滑动手势 |

滑动规则：位移至少 24px 且主轴明确占优（主轴 ≥ 次轴 1.5 倍，即 max(ax, ay) ≥ 1.5 × min(ax, ay)）时判定方向；同一滑动手势只触发一次转向；不足 24px 或接近对角时不触发。

方向队列口径：容量 2 条待执行转向，每个移动节拍最多消费 1 条；按到达顺序去重，新输入与当前生效方向或队尾待执行方向比较，仅直接 180° 反向才拒绝；队列满时只丢弃最新输入；暂停、结束、重开清空队列。

## 默认参数（固定）

- 网格：20 × 20
- 初始速度：160ms / 步
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、步进间隔 -10ms
- 最低间隔：70ms / 步（达到上限后继续吃食物仍正常成长与计分，间隔不再变化）
- 最高分与静音开关保存在 localStorage（键：`neon-snake-best`、`neon-snake-mute`）

## 自动化测试

环境要求：Node.js 20+。在项目根目录执行：

```bash
node --test tests/game-core.test.mjs
```

测试覆盖：20×20 与 160ms 初始参数、食物只生成在空格、非 running 状态拒绝输入、同向去重、直接反向拒绝、队列容量 2 与满队列丢弃最新输入、队尾方向比较、每节拍最多消费 1 条、快照不变性、进食计分/成长/提速、70ms 封顶后继续成长计分、撞墙与自撞结束并清空队列、暂停清空队列、重开清空状态、getSnapshot 深拷贝，以及滑动阈值与方向意图接口。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 中文单页界面、Canvas 棋盘、HUD、开始/暂停/结束遮罩、触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式与无障碍（focus-visible、prefers-reduced-motion） |
| `src/core.js` | 纯规则逻辑：常量、createGame、queueDirection、stepGame、togglePause、resetGame、getSnapshot |
| `src/input.js` | 输入层：键盘、指针滑动、触控方向键、滑动判定与节拍调度 |
| `src/app.js` | 控制器：调度、Canvas 渲染、HUD、遮罩、Web Audio 合成音效、localStorage 持久化 |
| `tests/game-core.test.mjs` | Node.js 内置 test runner 的逻辑测试 |
| `README.md` | 本说明文档 |
| `acceptance-report.json` | FR-01 至 FR-10 验收记录（tests.status 为 pending，待外部验收回填） |

## 验收清单（FR-01 至 FR-10）

以下各项均为**待外部验收**：请在浏览器与 Node.js 环境中实际验证后回填结果。

- [ ] **FR-01** 可直接打开 `index.html` 或经静态服务器运行的中文单页游戏，无外部图片/字体/音频依赖；对应 `index.html`、`styles.css`、`src/app.js`。
- [ ] **FR-02** 20×20 网格中蛇持续按节拍移动，撞墙即结束并显示结束界面；对应 `src/core.js`、`src/app.js`。
- [ ] **FR-03** 食物只生成在空格；吃到食物分数 +10、长度 +1、速度等级 +1、间隔 -10ms，最低 70ms；对应 `src/core.js`、`tests/game-core.test.mjs`。
- [ ] **FR-04** 蛇头撞到自身即结束，结束界面提供重新开始；对应 `src/core.js`、`index.html`、`src/app.js`。
- [ ] **FR-05** 方向键/WASD 与触控方向键、滑动手势均通过同一方向意图接口转向；禁止直接 180° 反向；滑动需位移 ≥24px 且主轴 ≥次轴 1.5 倍、同一手势只触发一次；对应 `src/input.js`、`src/app.js`。
- [ ] **FR-06** 方向队列容量 2，每节拍最多消费 1 条，按到达顺序去重并与当前方向或队尾比较反向，满队列只丢弃最新输入；暂停、结束、重开清空队列；对应 `src/core.js`、`tests/game-core.test.mjs`。
- [ ] **FR-07** 空格或 P 暂停/继续，R 重新开始；开始、暂停、结束界面与对应按钮可操作；对应 `src/input.js`、`src/app.js`、`index.html`。
- [ ] **FR-08** 最高分与静音开关保存在 localStorage，Web Audio 合成吃食物/暂停/结束/新纪录音效并可静音；对应 `src/app.js`。
- [ ] **FR-09** 深色霓虹街机视觉（棋盘、发光蛇头、渐变蛇身、脉动食物、HUD、扫描线），语义化按钮与键盘焦点样式，支持 prefers-reduced-motion，320px 宽度与移动端无横向滚动；对应 `index.html`、`styles.css`、`src/app.js`。
- [ ] **FR-10** Node.js 20+ 执行 `node --test tests/game-core.test.mjs` 全部通过；README 含启动方式、操作说明、测试命令、默认参数与验收清单，并覆盖队列、去重、反向拒绝、满队列、状态清空与滑动阈值规则；对应 `tests/game-core.test.mjs`、`README.md`。

验收回填约定：验收后在 `acceptance-report.json` 的 `tests` 中写入实际 `status`、`passed`、`failed` 与执行时间，并逐条更新本节勾选状态。
