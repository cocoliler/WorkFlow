# 霓虹贪吃蛇 · NEON SNAKE

中文单页浏览器游戏，原生 HTML5 Canvas + CSS + JavaScript ES Modules 实现，零第三方运行时依赖，不加载任何外部图片、字体或音频资源（所有音效由 Web Audio API 实时合成）。

## 启动方式（仅静态服务器）

本游戏使用原生 ES Modules（`<script type="module" src="app.js">` 与 `import ... from "./core.js"`）。浏览器在 `file://` 协议下会按 CORS 规则拦截模块脚本的加载（`Origin: null` 的跨源模块请求被拒绝），因此**不能通过双击 index.html 直接运行**，必须通过 HTTP 静态服务器访问：

```
python -m http.server 8000
```

1. 在终端 `cd` 到交付目录（含 index.html、styles.css、app.js、core.js、input.js、tests/ 的目录）。
2. 执行上一条命令启动静态服务器。
3. 在浏览器打开 http://localhost:8000/ 。

任意其它静态服务器（如 `npx serve`、`nginx`、VS Code Live Server）同样可用。

## 项目简介

- 20×20 网格中，蛇沿当前方向持续移动；吃食物成长并累计分数；撞墙或撞到自己即结束。
- 支持开始、暂停、结束三种界面与重新开始按钮；方向键与 WASD 转向；空格或 P 暂停/继续；R 重新开始。
- 方向输入缓冲（容量 2 条待执行转向）；禁止直接 180° 反向；暂停/结束/重开清空队列。
- 最高分与音效开关保存在 localStorage（键 `neon-snake-best` 与 `neon-snake-mute`，开关值 1/0），读写均带 try/catch 降级。
- 视觉为深色霓虹街机风：棋盘、发光蛇头、渐变蛇身、脉动食物、HUD、轻量扫描线；支持 `prefers-reduced-motion` 停止动画；桌面与 320px 窄屏均无横向滚动；语义化按钮与 `focus-visible` 焦点样式。

## 默认参数

| 参数 | 值 |
| --- | --- |
| 网格 | 20×20 |
| 初始速度间隔 | 160ms/步 |
| 每吃 1 个食物 | 分数 +10、长度 +1、速度等级 +1、间隔 -10ms |
| 速度上限 | 最低 70ms/步（达到 70ms 后仍正常成长与计分，间隔不再变化） |

## 操作说明

- 桌面键盘：方向键 / WASD 转向；空格或 P 暂停/继续；R 重新开始。
- 开始/暂停/结束界面均有对应语义化按钮（开始游戏、继续、重新开始、暂停、新游戏、音效开关）。
- 触控：棋盘下方四向方向键按钮；或在棋盘区域滑动手势——滑动位移至少 24px 且主轴明确占优（长轴 ≥ 1.5 × 短轴）时只触发一次转向，不足 24px 或接近对角不触发。
- 键盘与触控统一转换为同一方向意图接口，遵守同一方向队列规则：容量 2、每移动节拍最多消费 1 条、按到达顺序去重、与当前生效方向或队尾待执行方向比较、仅直接 180° 反向拒绝、队列满丢弃最新输入。

## 交付文件清单（8 个文件）

1. `index.html` — 页面骨架：中文界面、HUD、三个 overlay、触控方向键、640×640 Canvas、内联 data favicon。
2. `styles.css` — 深色霓虹街机风样式、扫描线、响应式与 reduced-motion 支持。
3. `core.js` — 纯规则逻辑：常量（GRID_SIZE、BASE_INTERVAL_MS=160、INTERVAL_STEP_MS=10、MIN_INTERVAL_MS=70、SCORE_PER_FOOD=10、MAX_DIRECTION_QUEUE=2）、createGame、queueDirection、stepGame、togglePause、resetGame、getSnapshot。
4. `input.js` — 输入层：SWIPE_MIN=24、SWIPE_RATIO=1.5、classifySwipe、createTickScheduler、mountInput，统一键盘、触控按钮与 pointer 滑动到方向意图接口。
5. `app.js` — 控制器：requestAnimationFrame 按 game.intervalMs 调用 stepGame、Canvas 霓虹绘制、HUD 与 overlay 同步、Web Audio 合成音效、localStorage 持久化。
6. `tests/game-core.test.mjs` — Node.js 自动化逻辑测试（node:test + assert/strict）。
7. `README.md` — 本文件。
8. `acceptance-report.json` — 验收报告。

## 测试命令

需要 Node.js 20+（实测环境 Node.js v26.13.0）。在交付目录执行：

```
node --check core.js
node --check input.js
node --check app.js
node --test tests/game-core.test.mjs
```

实测结果：三个 `node --check` 语法检查全部通过；`node --test tests/game-core.test.mjs` 输出 24 tests / 24 pass / 0 fail。测试覆盖 20×20 与 160ms 默认参数、食物只生成在空格、非 running 状态拒绝输入、同向去重、直接反向拒绝、队列容量 2 与满队列丢弃最新输入、与队尾比较反向、每步最多消费 1 条、进食 +10/长度 +1/等级 +1/间隔 -10、70ms 封顶后仍成长计分、撞墙与自撞结束并清空队列、暂停清队列并沿原方向、重开清空全部状态、getSnapshot 深拷贝，以及滑动阈值（≥24px 且主轴占优触发一次、不足 24px 与接近对角不触发）与键盘/触控统一方向意图接口。

## 浏览器实测记录

使用 Edge 159 headless CDP 实测完整流程：

- 全页 `duplicateIds=0`；`#final-score` 与 `#final-score-inline` 各唯一且各出现 1 次。
- `#btn-start` 可启动游戏并驱动蛇移动；暂停/恢复、键盘转向、触控方向键、pointer 滑动（实测向下滑动）、重新开始均正常。
- 320px 视口下 `clientWidth === scrollWidth`，无横向溢出。
- 进食 1 个食物后：game 状态 score=10、length=4、speedLevel=2、intervalMs=150；HUD `#score`=10、HUD `#final-score`=10、结束弹窗 `#final-score-inline`=10，结束弹窗实际可见文本包含 10。
- 新纪录/最高分持久化、静音 localStorage 值 1/0 与 `aria-pressed` 同步通过。
- Web Audio 桩计数：eatOsc=2、overOsc=7，静音后再进食仍为 7（静音不产生新振荡器）。
- console errors=0、external requests=0。

## 验收清单

- FR-01 已通过：中文单页游戏，经静态服务器运行，控制台零错误，无外部图片/字体/音频请求。
- FR-02 已通过：20×20 网格蛇持续移动，方向键/WASD 转向，禁止直接 180° 反向，方向输入缓冲容量 2、每步最多消费 1 条、满队列丢弃最新输入。
- FR-03 已通过：食物只生成在空格，吃食物分数 +10、长度 +1。
- FR-04 已通过：撞墙或撞到自己即结束，并显示结束弹窗与实际得分 10。
- FR-05 已通过：空格或 P 暂停/继续，暂停清空队列并保持原方向，R 重新开始并清空全部状态。
- FR-06 已通过：开始、暂停、结束界面及重新开始按钮齐备可用。
- FR-07 已通过：速度逐级提升，间隔 -10ms，最低 70ms/步，达到上限后仍正常成长计分；最高分与静音开关以 1/0 持久化到 localStorage。
- FR-08 已通过：移动端触控方向键与滑动（≥24px 且主轴占优只触发一次）、320px 无横向溢出、深色霓虹街机视觉与扫描线、发光蛇头、渐变蛇身、脉动食物、HUD 齐全。
- FR-09 已通过：语义化按钮、focus-visible 焦点样式、合理对比度、prefers-reduced-motion 停止动画、Web Audio 合成音效且可静音（静音后不再产生振荡器）。
- FR-10 已通过：Node.js 执行 `node --test tests/game-core.test.mjs` 为 24/24 通过 0 失败；README 记录启动方式、操作说明、测试命令、默认参数和验收清单；逻辑测试覆盖方向队列、去重、反向拒绝、满队列、状态清空与滑动阈值规则。

完整证据与字段见 `acceptance-report.json`。
