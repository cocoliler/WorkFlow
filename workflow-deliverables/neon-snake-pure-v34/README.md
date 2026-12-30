# 霓虹贪吃蛇 · NEON SNAKE

零依赖中文单页网页游戏，原生 HTML5 Canvas + CSS + JavaScript ES Modules，无构建工具、无第三方运行时依赖、无外部图片/字体/音频资源。

> 状态说明：本仓库文档为**生成后待外部验收**状态。README 与 acceptance-report.json 只描述验收方法与待办状态，不声称任何验收项已通过；真实测试结果与验收结论由后续 WorkFlow 文档任务在外部执行后回填。

## 一、启动方式

1. 直接打开方式：用浏览器双击或在地址栏打开根目录的 `index.html`（file:// 亦可运行，全部脚本为本地 ES Modules，无外部请求）。
2. 静态服务器方式（推荐，避免个别浏览器对 file:// 模块的限制）：

```bash
python -m http.server 8000
# 然后浏览器访问 http://localhost:8000/index.html
```

### 交付文件清单

| 路径 | 说明 |
| --- | --- |
| `index.html` | 中文单页游戏入口，Canvas#board 640×640、HUD、开始/暂停/结束浮层、触控方向键、内联 data favicon |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式与无障碍（focus-visible、prefers-reduced-motion） |
| `src/core.js` | 纯规则逻辑：常量、createGame、queueDirection、stepGame、togglePause、resetGame、getSnapshot |
| `src/input.js` | 输入层：SWIPE_MIN=24、SWIPE_RATIO=1.5、classifySwipe、createTickScheduler、mountInput（键盘/触控/滑动统一为方向意图） |
| `src/app.js` | 控制器：requestAnimationFrame 调度、640×640 Canvas 霓虹绘制、HUD、三个浮层、Web Audio 合成音效、localStorage 持久化 |
| `tests/game-core.test.mjs` | 可独立运行的 Node.js 逻辑测试（node:test + assert/strict） |
| `README.md` | 本中文说明文档 |
| `acceptance-report.json` | 逐条 FR-01 至 FR-10 的待验收记录（tests.status 为 pending） |

## 二、操作说明

- 移动方向：`↑ ↓ ← →` 方向键或 `W A S D`（大小写均可，忽略长按重复事件）。
- 暂停/继续：`空格` 或 `P`。
- 重新开始：`R`。
- 触控：屏幕方向键 `#pad` 内四个按钮（上/下/左/右，`data-dir`）；设备支持时用 `touch-action:none` 防止滚动。
- 滑动规则：在棋盘区域滑动，位移**至少 24px** 且主轴明显占优（`max(|dx|,|dy|) >= 1.5 × min(|dx|,|dy|)`）时触发一次转向；不足 24px 或接近对角线不触发；同一手势只上报一次。
- 方向队列口径：容量 2 条待执行转向；每个移动节拍最多消费 1 条；按到达顺序去重（与当前生效方向相同即忽略）；每条新输入与“当前方向或队尾待执行方向”比较，仅直接 180° 反向才拒绝（reason=reversal）；队列满时丢弃最新输入（reason=queue-full），保留前两条合法转向；暂停、结束、重开会清空队列。

## 三、默认参数（固定口径）

| 参数 | 值 |
| --- | --- |
| 网格 | 20 × 20（`GRID_SIZE = 20`） |
| 初始移动间隔 | 160ms/步（`BASE_INTERVAL_MS = 160`） |
| 每个食物 | 分数 +10、长度 +1、速度等级 +1、间隔 −10ms |
| 间隔下限 | 70ms/步（`MIN_INTERVAL_MS = 70`） |
| 达到上限后 | 继续吃食物仍正常增长与计分（+10、长度 +1、等级 +1），间隔保持 70ms 不再变化 |
| 持久化 | localStorage 键 `neon-snake-best`（最高分）、`neon-snake-mute`（1/0），try/catch 降级 |

## 四、测试命令

环境要求：Node.js 20 及以上（使用内置 `node:test` 与 `node --test`，无需 npm install）。

```bash
node --test tests/game-core.test.mjs
```

测试文件覆盖：20×20 与 160ms 初始值、食物只生成空格、非 running 状态拒绝输入、同向去重、直接反向后队列不变、容量 2 与满队列 queue-full、队尾反向判定、每移动节拍最多消费 1 条、未推进时快照不变、单步移动一格、进食 +10/长度+1/等级+1/间隔 −10、70ms 封顶后继续成长计分、连续进食到达 70ms、撞墙结束清空队列、自撞结束清空队列、暂停清空队列并沿原方向继续、重开清空全部状态、getSnapshot 深拷贝、滑动阈值 24px 与 1.5 比例判定（含接近对角不触发）、同一手势只触发一次、键盘与触控统一方向意图接口的事件顺序。

## 五、验收清单（生成后待外部验收 · 尚未执行验证）

下表为待办清单，**不代表已通过**；外部验收人按“验证方法”逐条执行并回填结论。

| 编号 | 验收项 | 验证方法（待执行） |
| --- | --- | --- |
| FR-01 | 可直接打开 index.html 或经静态服务器运行的中文单页游戏，无外部图片/字体/音频依赖 | 用 file:// 与 `python -m http.server 8000` 打开页面，确认中文界面与开始入口显示；打开 DevTools 控制台与 Network 面板，确认零报错且无外部资源请求 |
| FR-02 | 20×20 网格中蛇持续移动，吃食物成长并累计分数 | 开始游戏观察节拍移动；吃食物后核对 HUD 分数 +10、长度 +1 |
| FR-03 | 撞墙或撞到自己即结束，结束界面可重开 | 分别制造撞墙与自撞，确认进入结束浮层、显示最终分数、R 与“重新开始”按钮可用 |
| FR-04 | 食物只生成在空格 | 多局游戏观察食物不与蛇身重叠；可辅以代码走查 core 中随机空位选取 |
| FR-05 | 方向键/WASD 生效，禁止直接 180° 反向，方向输入缓冲 | 快速连按同向、反向、三连转向，核对仅合法转向在后续节拍依次执行且反向输入被拒绝 |
| FR-06 | 空格或 P 暂停/继续，R 重开，开始/暂停/结束界面与按钮完整可用 | 逐一触发空格、P、R 及 #btn-start/#btn-resume/#btn-pause/#btn-restart/#btn-new/#btn-mute |
| FR-07 | 最高分与音效开关保存到 localStorage 并降级容错，Web Audio 合成音效可静音 | 刷新后核对 neon-snake-best 与 neon-snake-mute 生效；切换静音确认无报错 |
| FR-08 | 速度逐级提升并设上限：每食物等级 +1、间隔 −10ms、最低 70ms，封顶后仍成长计分 | 连续进食核对 HUD #speed 与间隔变化归零至 70ms，之后仍 +10 分与长度增长 |
| FR-09 | 移动端触控方向键与滑动（≥24px 且主轴≥1.5 倍）、深色霓虹风、HUD、扫描线、prefers-reduced-motion | 桌面窄窗口至 320px 检查无横向滚动；移动端模拟器验证触控键与滑动；开启减弱动效后动画停止 |
| FR-10 | Node.js 逻辑测试全通过；README 含启动、操作、测试命令、默认参数与验收清单 | 在 Node.js 20+ 执行 `node --test tests/game-core.test.mjs`，确认无失败项并逐项对照本 README |

外部验收执行后，请由后续 WorkFlow 文档修订任务把每条结论与 tests.status 回填到 acceptance-report.json。
