# 霓虹贪吃蛇 · NEON SNAKE

零依赖的静态单页贪吃蛇游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，无构建工具、无第三方运行时依赖、无任何外部图片/字体/音频资源。

> 当前状态：**生成后待外部验收**。本仓库内的逻辑测试命令已写好但尚未由后续 WorkFlow 验收流程执行，README 与 acceptance-report.json 不声称任何测试已通过。

## 启动方式

1. 直接双击打开 `index.html`（现代浏览器支持以 file:// 加载 ES Modules；若浏览器策略拦截，请用方式 2）。
2. 或在项目根目录启动静态服务器：

```bash
python -m http.server 8000
# 然后访问 http://localhost:8000/
```

任何等价静态服务器（如 `npx serve`）亦可。

## 操作说明

| 操作 | 键位 / 手势 |
| --- | --- |
| 转向 | 方向键 ↑ ↓ ← → 或 W A S D |
| 暂停 / 继续 | 空格 或 P |
| 重新开始 | R |
| 触控转向 | 界面内 4 个触控方向键按钮 |
| 滑动手势 | 在棋盘区滑动，位移 ≥ 24px 且主轴位移 ≥ 次轴的 1.5 倍，单次手势只触发一次转向 |
| 开始 / 继续 / 重开 / 静音 | 界面按钮（#btn-start、#btn-resume、#btn-restart、#btn-new、#btn-mute） |

## 默认参数（固定）

- 棋盘：20×20 网格
- 初始速度：160ms / 步
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、移动间隔 −10ms
- 移动间隔下限：70ms / 步（达到下限后继续吃食物仍正常增长与计分，间隔不再变化）
- 方向队列：容量 2 条待执行转向，每个移动节拍最多消费 1 条；与当前生效方向或队尾待执行方向比较，仅直接 180° 反向才拒绝；队列满时只丢弃最新输入；暂停、结束、重开后清空队列
- 滑动手势：位移 ≥ 24px 且主轴明确占优（≥ 1.5 倍）才触发

## 自动化测试（Node.js 20+）

```bash
node --test tests/game-core.test.mjs
```

测试使用 `node:test` 与 `node:assert/strict`，覆盖 20×20 网格与 160ms 初始间隔、食物只生成在空格、非 running 状态拒绝方向输入、同向去重、直接反向拒绝、队列容量 2 与满队列丢弃最新输入、按队尾判定反向、每个移动节拍最多消费 1 条、快照深拷贝、进食 +10 / +1 / 等级 +1 / 间隔 −10、连续进食到 70ms 封顶后仍成长计分、撞墙结束清队列、自撞结束清队列、暂停清队列并保持原方向、重开清空全部状态。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页入口：Canvas#board（640×640）、HUD、三态 overlay、按钮与触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式（320px 无横向滚动）、focus-visible、prefers-reduced-motion |
| `src/core.js` | 纯规则逻辑：20×20、160ms/−10ms/70ms、方向队列、计分、状态机（可在 Node.js 导入） |
| `src/input.js` | 输入层：键盘方向键/WASD、空格/P、R、指针滑动（≥24px、主轴 ≥1.5 倍）、触控方向键，统一转入 core 的方向意图接口 |
| `src/app.js` | 控制器与渲染：调度、Canvas 霓虹绘制、HUD、overlay、Web Audio 合成音效、localStorage（neon-snake-best、neon-snake-mute） |
| `tests/game-core.test.mjs` | 逻辑自动化测试（node:test + node:assert/strict） |
| `README.md` | 本文件 |
| `acceptance-report.json` | 逐条 FR-01 至 FR-10 验收记录（当前为 pending） |

## 验收清单（FR-01 至 FR-10，当前状态：待外部验收）

以下条目均为**待外部验收**，不代表已经通过；实际结论由后续 WorkFlow 验收流程执行后回填。

- [ ] FR-01 直接打开 index.html 或经任意静态服务器访问，显示中文单页游戏与开始入口；控制台无错误；无外部图片/字体/音频请求。
- [ ] FR-02 游戏在 20×20 网格中持续移动；吃食物成长并累计分数；食物只出现在空格。
- [ ] FR-03 撞墙或撞到自身立即结束，进入结束界面并可通过按钮重新开始。
- [ ] FR-04 支持方向键与 WASD、禁止直接 180° 反向、方向输入缓冲（队列容量 2、每节拍最多消费 1 条、满队列丢弃最新输入）。
- [ ] FR-05 空格或 P 暂停/继续，暂停时清空队列并保持原方向；存在开始/暂停/结束三套界面与重开按钮。
- [ ] FR-06 速度逐级提升：每食物间隔 −10ms 至最低 70ms；达上限后仍成长与计分。
- [ ] FR-07 最高分与音效开关保存于 localStorage（neon-snake-best、neon-snake-mute），音效用 Web Audio API 合成并可静音。
- [ ] FR-08 移动端提供触控方向键与滑动手势（位移 ≥24px 且主轴 ≥1.5 倍，单次手势只触发一次），窄屏可用。
- [ ] FR-09 深色霓虹街机风：棋盘、发光蛇头与渐变蛇身、脉动食物、HUD、扫描线；进食/暂停/结束/新纪录视觉反馈；语义按钮、focus-visible、prefers-reduced-motion、320px 无横向滚动。
- [ ] FR-10 在 Node.js 20+ 执行 `node --test tests/game-core.test.mjs` 全部通过；本 README 与逻辑测试使用上述固定默认参数并覆盖方向队列、去重、反向拒绝、满队列处理、状态清空与滑动阈值规则。

## 待外部验收说明

- 逻辑测试：`node --test tests/game-core.test.mjs`（本交付包中状态为 pending，尚未运行）。
- 浏览器验收：按 FR-01 至 FR-09 条目在桌面与移动端手动/自动核对。
- 验收结果回填：由后续 WorkFlow 文档修订任务写入 `acceptance-report.json` 与本 README。
