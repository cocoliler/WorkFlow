# 霓虹贪吃蛇 · NEON SNAKE

零依赖的纯前端单页游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具，不引用任何外部图片、字体或音频资源（音效由 Web Audio API 合成）。

## 快速开始

方式一：直接用浏览器打开根目录的 `index.html`。

方式二：在项目根目录启动静态服务器后访问 `http://localhost:8000/`：

```bash
python -m http.server 8000
```

## 操作说明

- 转向：方向键 `↑ ↓ ← →` 或 `W A S D`。
- 暂停 / 继续：`空格` 或 `P`；界面上的「暂停 / 继续」按钮等效。
- 重新开始：`R`；界面上的「重新开始 / 新游戏」按钮等效。
- 移动端：屏幕下方的触控方向键（`#pad` 四个方向按钮），或在棋盘区域滑动。
- 滑动手势规则：位移向量 `dx/dy`，记 `ax=|dx|`、`ay=|dy|`；当 `ax+ay < 24px` 时忽略，当 `max(ax,ay) < 1.5 × min(ax,ay)` 时视为斜向、忽略；否则取较大轴的方向，并且同一次滑动手势只上报一次转向。
- 空方向键（进入游戏或暂停时的先手按键）按方向意图队列规则处理：与当前生效方向或队尾待执行方向重复则不重复入队，直接 180° 反向被拒绝，队列容量 2，满队列时只丢弃最新输入。

## 默认参数

| 参数 | 默认值 |
| --- | --- |
| 网格 | 20 × 20 |
| 初始速度间隔 | 160ms / 步 |
| 每吃 1 个食物 | 分数 +10、长度 +1、速度等级 +1 |
| 每次升级间隔变化 | -10ms |
| 最低间隔（速度上限） | 70ms / 步 |
| 达到 70ms 后 | 继续成长与计分，间隔不再变化 |
| 待执行转向队列容量 | 2，每个移动节拍最多消费 1 条 |
| 滑动阈值 | 位移 ≥ 24px 且主轴 ≥ 次轴 × 1.5 |

## 运行测试（Node.js 20+）

```bash
node --test tests/game-core.test.mjs
```

测试使用内置 `node:test` 与 `assert/strict`，无需安装任何依赖。

逻辑测试覆盖：20×20 网格与 160ms 初始间隔、食物只生成在空格、非 running 状态拒绝方向输入、同向去重与直接反向拒绝、队列容量 2 与满队列只丢最新输入、与队尾比较的反向拒绝、每步最多消费 1 条、未推进时快照稳定、进食后 +10/长度+1/等级+1/间隔-10、70ms 封顶后仍成长计分、撞墙与自撞结束并清空队列、暂停清空队列并沿原方向继续、重开清空全部状态、快照深拷贝；输入层覆盖 ≥24px 滑动阈值与主轴 1.5 倍判据。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页游戏入口：Canvas、HUD、开始/暂停/结束浮层、按钮与触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式与 `prefers-reduced-motion` 适配 |
| `src/core.js` | 纯规则逻辑：常量、`createGame`、`queueDirection`、`stepGame`、`togglePause`、`resetGame`、`getSnapshot` |
| `src/input.js` | 输入层：键盘、指针滑动、触控方向键，统一转换为方向意图 |
| `src/app.js` | 控制器：调度、Canvas 渲染、HUD、浮层、Web Audio 音效、localStorage 持久化 |
| `tests/game-core.test.mjs` | 可在独立 Node.js 环境运行的逻辑与输入规则测试 |
| `README.md` | 本说明文档 |
| `acceptance-report.json` | 逐条 FR-01 至 FR-10 的验收记录（当前测试状态为 pending） |

## 状态说明

> **当前状态：生成后待外部验收。** 本文档与 `acceptance-report.json` 只描述验证方法，不声称任何条目已通过；自动化测试的真实结果由后续验收流程执行后回填。

## 验收清单（FR-01 ~ FR-10，待外部验收）

- [ ] **FR-01** 直接打开 `index.html` 或经任意静态服务器访问时显示中文界面与开始入口，控制台无错误，无外部图片/字体/音频请求。验证：`index.html`、`styles.css`、`src/app.js`；浏览器打开并观察 Network 面板。
- [ ] **FR-02** 20×20 网格中蛇持续移动，吃食物后分数 +10、长度 +1，食物只生成在空格。验证：`src/core.js`、`tests/game-core.test.mjs`；`node --test`。
- [ ] **FR-03** 撞墙或撞到自己即结束，结束界面显示最终分数并可重新开始。验证：`src/core.js`、`src/app.js`；`node --test` 与浏览器试玩。
- [ ] **FR-04** 方向键与 WASD 可转向，禁止直接 180° 反向；方向输入缓冲容量为 2，每个移动节拍最多消费 1 条，满队列只丢弃最新输入。验证：`src/core.js`、`src/input.js`、测试。
- [ ] **FR-05** 空格或 P 暂停/继续，暂停期间清空队列并在继续后沿原方向前进；R 重新开始并清空全部状态。验证：`src/core.js`、`src/input.js`、`src/app.js`、测试。
- [ ] **FR-06** 速度逐级提升：每吃 1 个食物速度等级 +1、间隔 -10ms，最低 70ms/步；到达 70ms 后继续成长与计分。验证：`src/core.js`、测试。
- [ ] **FR-07** 最高分与音效开关保存在 localStorage（键 `neon-snake-best`、`neon-snake-mute`），隐私模式或写入失败时降级不报错。验证：`src/app.js`；浏览器开发者工具检查。
- [ ] **FR-08** 视觉为深色霓虹街机风：棋盘、发光蛇头与渐变蛇身、脉动食物、HUD、轻量扫描线；不使用外部图片/字体/音频。验证：`index.html`、`styles.css`、`src/app.js`；浏览器目视。
- [ ] **FR-09** 移动端提供触控方向键与滑动手势（位移 ≥24px 且主轴 ≥ 次轴 ×1.5 时触发一次转向）；窄屏（320px）无横向滚动；语义化按钮、`focus-visible` 焦点样式、`prefers-reduced-motion` 停止动画。验证：`index.html`、`styles.css`、`src/input.js`；浏览器设备模拟。
- [ ] **FR-10** 独立 Node.js 环境可运行逻辑测试，README 含启动方式、操作说明、测试命令与验收清单及固定默认参数。验证：`tests/game-core.test.mjs`、`README.md`；`node --test tests/game-core.test.mjs`。
