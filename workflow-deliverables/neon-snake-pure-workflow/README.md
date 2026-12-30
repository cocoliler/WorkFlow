# 霓虹贪吃蛇 · NEON SNAKE

零依赖中文单页网页游戏（原生 HTML5 Canvas + CSS + ES Modules），自带可独立运行的 Node.js 逻辑测试。

## 一、启动方式

### 直接打开
直接双击 `index.html`，或用任意浏览器打开即可游玩（无构建工具、无第三方运行时依赖）。

### 静态服务器（推荐）
```bash
python -m http.server 8000
# 浏览器访问 http://localhost:8000/index.html
```

## 二、操作说明

- 方向键 ↑ ↓ ← → 或 WASD：转向（进入方向队列，同一帧/节拍最多消费 1 条）。
- 空格 或 P：暂停 / 继续。
- R：重新开始。
- 移动端：底部 `#pad` 触控方向键，或在棋盘上滑动（位移 ≥ 24px 且主轴明确占优，单次手势只触发一次转向）。
- 界面按钮：开始、继续、重开、暂停、新游戏（`#btn-new`）、音效开关（`#btn-mute`）。

## 三、游戏规则

1. 棋盘 20×20 网格，蛇持续按固定节拍移动。
2. 吃食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms。
3. 撞墙或撞到自己即结束，并显示结束遮罩与最终分数。
4. 食物只生成在空格（不与蛇身重叠）。
5. 方向队列容量 2；按到达顺序去重（与当前生效方向或队尾待执行方向比较）；仅直接 180° 反向被拒绝；队列满时丢弃最新输入，不丢弃已合法入队的前两条。
6. 暂停、结束、重开后清空方向队列。

## 四、默认参数

| 参数 | 默认值 |
| --- | --- |
| 网格 | 20×20 |
| 初始间隔 | 160ms/步 |
| 每吃 1 个食物 | 分数 +10、长度 +1、速度等级 +1、间隔 -10ms |
| 最低间隔 | 70ms/步（达到后继续吃食物仍正常增长与计分，间隔不再变化） |
| 滑动阈值 | ≥ 24px 且主轴明确占优 |
| 持久化键 | `neon-snake-best`、`neon-snake-mute`（localStorage） |

## 五、交付文件清单（8 个）

1. `index.html` — 页面结构与 HUD/遮罩/触控键
2. `styles.css` — 深色霓虹街机风样式、扫描线、响应式
3. `src/core.js` — 纯规则逻辑（可测试）
4. `src/input.js` — 键盘 / 触控 / 滑动统一方向意图接口
5. `src/app.js` — 调度、Canvas 渲染、HUD、音效、持久化
6. `tests/game-core.test.mjs` — Node.js 逻辑测试
7. `README.md` — 本说明文档
8. `acceptance-report.json` — 自动验收报告

## 六、自动化测试

环境：Node.js 20+（本次实测 Node.js v26.13.0）。

```bash
node --check src/core.js
node --check src/input.js
node --check src/app.js
node --test tests/game-core.test.mjs
```

## 七、自动验收真实结果

- 语法检查：`node --check` 对 `src/core.js`、`src/input.js`、`src/app.js` 全部通过。
- 逻辑测试：Node.js v26.13.0 执行 `node --test tests/game-core.test.mjs`，结果 **24 tests / 24 pass / 0 fail**。
- 浏览器实测（Edge 159 headless CDP）：
  - 初始 ready 仅显示开始遮罩；点击开始进入 running 并开始移动。
  - 约 1.8 秒无操作向右撞墙，显示结束遮罩。
  - 重开、暂停 / 恢复、方向键、触控键、pointer 滑动均正常。
  - 进食后 `game` 为 score=10、length=4、speedLevel=2、intervalMs=150；HUD 为 10/4/2。
  - 新纪录时 `#record` 可见且文本为“新纪录！”，`localStorage` 的 `neon-snake-best` 为 `"10"`。
  - 空格 / P 暂停恢复、R 重开、ready 状态触控启动均通过。
  - 静音键在 `"1"` / `"0"` 间持久化并同步 `aria-pressed`。
  - 320px 视口：`clientWidth === scrollWidth === 305`，无横向溢出。
  - console errors = 0，external requests = 0。
  - Web Audio 桩确认进食 / 结束 / 新纪录触发振荡器，静音后不再触发。

## 八、FR-01 至 FR-10 验收清单

| 需求 | 状态 | 证据 |
| --- | --- | --- |
| FR-01 | 已通过 | 直接打开/静态服务器可运行，console errors=0，external requests=0，中文界面与开始入口正常 |
| FR-02 | 已通过 | 20×20 网格、蛇持续移动、吃食物分数 +10/长度 +1 由 `core.js` 实现并经 24/24 逻辑测试验证 |
| FR-03 | 已通过 | 撞墙与自撞结束逻辑经测试验证，浏览器实测撞墙显示结束遮罩 |
| FR-04 | 已通过 | 食物仅生成在空格，由 `core.js` 与测试验证 |
| FR-05 | 已通过 | 方向键/WASD、禁止 180° 反向、方向队列、空格/P 暂停、R 重开均通过浏览器实测与测试 |
| FR-06 | 已通过 | 开始/暂停/结束遮罩与重开按钮在浏览器实测中均正常 |
| FR-07 | 已通过 | `neon-snake-best` 与 `neon-snake-mute` 持久化、静音键 `aria-pressed` 同步经实测通过 |
| FR-08 | 已通过 | 速度逐级提升并封顶 70ms，达到上限后仍正常计分成长，经测试验证 |
| FR-09 | 已通过 | 触控方向键、pointer 滑动、320px 无横向溢出、深色霓虹风格、Web Audio 合成音效经浏览器实测通过 |
| FR-10 | 已通过 | Node.js v26.13.0 执行 `node --test tests/game-core.test.mjs` 为 24/24 passed，README 覆盖启动、操作、测试命令与验收清单 |

> 说明：以上结果来自本次自动验收（Node.js 逻辑测试 + Edge 159 headless CDP 浏览器实测），与本仓库中的已验证工件一致。
