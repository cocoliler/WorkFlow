# 霓虹贪吃蛇 · NEON SNAKE

零依赖的网页游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具，不引用任何外部图片、字体或音频资源（音效由 Web Audio API 实时合成）。纯规则逻辑放在 `src/core.js`，与渲染、输入完全分离，可在独立 Node.js 环境中测试。

> 当前状态：**生成后待外部验收**。本 README 只描述验证方法，不代表任何用例已通过；真实结果由后续工作流在执行测试后回填。

## 快速开始

方式一（直接打开）：用浏览器打开根目录的 `index.html`。

方式二（静态服务器，推荐，可避免个别浏览器的 ES Modules 本地文件限制）：

```bash
python -m http.server 8000
```

然后在浏览器访问 `http://localhost:8000/index.html`。

## 操作说明

| 操作 | 按键 / 手势 |
| --- | --- |
| 转向 | 方向键 ↑ ↓ ← → 或 W A S D，或移动端触控方向键，或滑动 |
| 暂停 / 继续 | 空格 或 P（也可点界面上的暂停 / 继续按钮） |
| 重新开始 | R（也可点“重新开始 / 重新开始游戏 / 新游戏”按钮） |
| 开始 | 点击“开始游戏”，或按方向键 / 触控方向键出发 |
| 静音 | “音效：开/关”按钮（状态保存在 localStorage） |

滑动规则：滑动位移至少 **24px**，且主轴位移至少为次轴的 **1.5 倍**（主轴明确占优）时才触发一次转向；同一次滑动手势只上报一次；不足 24px 或接近对角（不满足 1.5 倍）不触发。

方向队列：容量 **2** 条待执行转向，每个移动节拍最多消费 1 条；按到达顺序与「当前生效方向或队尾待执行方向」比较，仅直接 180° 反向才拒绝；队列已满时丢弃最新输入，不丢弃前两条合法转向；暂停、结束、重开清空队列。

## 默认参数

- 初始速度间隔：**160ms / 步**
- 每吃 1 个食物：分数 **+10**、长度 **+1**、速度等级 **+1**、间隔 **-10ms**
- 间隔下限与上限：**70ms / 步**（达到 70ms 后继续吃食物仍正常成长与计分，间隔不再变化）
- 网格：20 × 20；蛇初始长度 3
- 食物只生成在空格；撞墙或撞到自身即结束
- localStorage：最高分 `neon-snake-best`，静音开关 `neon-snake-mute`（`1` = 开启音效，`0` = 静音），读写均带 try/catch 降级

## 测试

要求 Node.js 20+，在项目根目录执行：

```bash
node --test tests/game-core.test.mjs
```

测试覆盖：网格与默认间隔、只会生成在空格的食物、非 running 状态拒绝输入、同向去重、直接反向拒绝、队列容量 2 与满队列丢弃最新输入、与队尾比较反向、每节拍只消费 1 条、未推进时快照不变而一次 stepGame 移动一格、进食计分与加速、70ms 封顶后继续成长计分、连续进食到 70ms、撞墙结束后清空队列、自撞结束后清空队列、暂停清空队列并保持方向、重开清空全部状态、getSnapshot 深拷贝，以及滑动手势阈值（24px / 1.5 倍）与同手势只上报一次。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 中文单页界面、Canvas、HUD、三块覆盖层与触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式与 `prefers-reduced-motion` |
| `src/core.js` | 纯规则逻辑（20×20 网格、方向队列、步进、计分、快照） |
| `src/input.js` | 键盘、触控按钮与滑动手势统一转换为方向意图 |
| `src/app.js` | 调度、渲染、HUD、覆盖层、Web Audio 音效与 localStorage |
| `tests/game-core.test.mjs` | Node.js 20+ 可独立运行的逻辑测试 |
| `README.md` | 本文档 |
| `acceptance-report.json` | 逐条验收记录（测试状态为 pending） |

除以上文件外无任何第三方运行时依赖、构建产物或外部资源。

## 功能需求验收清单（FR-01 至 FR-10）

状态统一为「待外部验收」，请在验收时逐条勾选并在 `acceptance-report.json` 中回填真实结果。

- [ ] **FR-01 浏览器可运行与零外部资源**：直接打开 `index.html` 或用 `python -m http.server 8000` 访问，显示中文界面与开始入口；控制台无错误；DevTools Network 中无外部图片 / 字体 / 音频请求。对应文件：`index.html`、`styles.css`、`src/core.js`、`src/input.js`、`src/app.js`。
- [ ] **FR-02 网格与持续移动**：20×20 网格，蛇按固定节拍持续前进，每节拍移动一格。对应文件：`src/core.js`、`src/app.js`。
- [ ] **FR-03 食物与成长计分**：食物只出现在空格；吃到后分数 +10、长度 +1、速度等级 +1。对应文件：`src/core.js`。
- [ ] **FR-04 速度提升与上限**：初始 160ms/步，每食物 -10ms，最低 70ms/步；封顶后仍正常成长计分。对应文件：`src/core.js`。
- [ ] **FR-05 碰撞判定与结束**：撞墙、撞到自身立即结束，显示结束界面与重新开始入口。对应文件：`src/core.js`、`src/app.js`、`index.html`。
- [ ] **FR-06 方向输入与队列**：方向键 / WASD 输入进入容量 2 的队列；与当前方向或队尾比较，拒绝直接 180° 反向；每节拍只消费 1 条；满队列丢弃最新输入。对应文件：`src/core.js`、`src/input.js`。
- [ ] **FR-07 暂停、继续与重新开始**：空格或 P 暂停 / 继续，R 重新开始；暂停、结束、重开后清空方向队列。对应文件：`src/core.js`、`src/input.js`、`src/app.js`。
- [ ] **FR-08 界面、覆盖层与响应式**：开始 / 暂停 / 结束三块覆盖层、HUD（分数、最高分、长度、速度等级）与按钮完整；320px 宽度下无横向滚动。对应文件：`index.html`、`styles.css`、`src/app.js`。
- [ ] **FR-09 视觉、音效与持久化**：深色霓虹街机风、扫描线、发光蛇头与渐变蛇身、脉动食物；Web Audio 合成音效并允许静音；最高分与静音状态保存于 localStorage。对应文件：`styles.css`、`src/app.js`。
- [ ] **FR-10 自动化测试与文档**：`node --test tests/game-core.test.mjs` 全部通过；README 含启动方式、操作说明、测试命令、默认参数与验收清单，并覆盖方向队列与滑动阈值规则。对应文件：`tests/game-core.test.mjs`、`README.md`、`src/core.js`、`src/input.js`。

## 可访问性与兼容性

- 语义化 `<button>`、`aria-pressed` / `aria-hidden` 状态同步、可见 `:focus-visible` 焦点样式。
- 支持 `prefers-reduced-motion`：减少动态效果并停止装饰性动画。
- 目标环境：最近两个主版本的 Chrome、Edge、Firefox、Safari，以及 iOS Safari、Android Chrome。

## 验收后回填说明

本任务只产出文档与待验收报告。测试执行结果、浏览器实测结论与截图证据由后续工作流在执行后写入 `acceptance-report.json` 的 `tests` 与各条 `status` 字段；在此之前所有条目标记为 `pending`。
