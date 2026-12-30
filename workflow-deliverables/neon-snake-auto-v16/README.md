# 霓虹贪吃蛇 · NEON SNAKE

零依赖的中文单页浏览器贪吃蛇游戏。原生 HTML5 Canvas + CSS + JavaScript ES Modules，无构建工具、无第三方运行时依赖、无外部图片/字体/音频请求。

## 启动方式

- 直接双击打开 `index.html`，或
- 启动静态服务器：

```bash
python -m http.server 8000
# 浏览器访问 http://localhost:8000/
```

## 操作说明

| 操作 | 按键 |
| --- | --- |
| 转向 | 方向键 ↑ ↓ ← → 或 W A S D |
| 暂停 / 继续 | 空格 或 P |
| 重新开始 | R |
| 触控 | 屏幕方向键（#pad 内 4 个按钮） |
| 滑动手势 | 位移 ≥ 24px 且主轴明确占优（主轴 ≥ 次轴 × 1.5）时触发一次转向 |

- 禁止直接 180° 反向：新输入与当前生效方向或队尾待执行方向比较，仅直接反向才被拒绝。
- 方向队列容量为 2，按到达顺序去重，每个移动节拍最多消费 1 条；满队列只丢弃最新输入。
- 暂停、结束、重开后清空队列。

## 默认参数

- 初始移动间隔：160ms/步
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms
- 最低间隔：70ms/步（到达后继续吃食物仍正常增长、计分，但间隔不再变化）

## 自动化测试

需 Node.js 20+：

```bash
node --test tests/game-core.test.mjs
```

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 页面结构、HUD、overlay、触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式 |
| `src/core.js` | 纯规则逻辑（网格、队列、步进、计分、状态） |
| `src/input.js` | 键盘/WASD/触控/滑动输入统一为方向意图 |
| `src/app.js` | 调度、渲染、HUD、overlay、Web Audio 音效、localStorage |
| `tests/game-core.test.mjs` | Node.js 逻辑测试（node:test + assert/strict） |
| `README.md` | 本说明文档 |
| `acceptance-report.json` | 验收报告（待外部验收） |

## 验收状态

当前状态：**生成后待外部验收**。以下 FR-01 至 FR-10 仅列出验收方法与检查项，不代表已通过；真实结果将在外部验收执行后由工作流文档任务回填。

## FR-01 至 FR-10 验收清单

| 编号 | 验收项 | 验证方法 |
| --- | --- | --- |
| FR-01 | 浏览器直接打开或静态服务器运行的中文单页游戏，无外部图片/字体/音频请求 | 打开 index.html，检查中文界面与开始入口，DevTools Network 无外部请求、Console 无错误 |
| FR-02 | 20×20 网格中蛇持续移动，吃食物成长并计分 | 手动游玩观察移动、成长、+10 分；core 测试验证 GRID_SIZE=20 与计分 |
| FR-03 | 撞墙或撞到自己即结束 | 手动分别触发撞墙、自撞；core 测试断言 status=over、queue 清空 |
| FR-04 | 食物只生成在空格 | 手动观察；core 测试验证 food 不在蛇身坐标内 |
| FR-05 | 方向键/WASD、禁止直接 180°、方向输入缓冲（容量 2、每节拍消费 1 条、满队列丢弃最新） | 手动快速连按；game-core 测试验证 duplicate/reversal/queue-full/队尾反向 |
| FR-06 | 空格或 P 暂停/继续、R 重开；开始/暂停/结束界面与重新开始按钮 | 手动点击各按钮与按键，检查三套 overlay 与状态切换 |
| FR-07 | 最高分与音效开关保存于 localStorage，支持静音 | 手动刷新页面检查最高分保留、静音状态保留；检查 `neon-snake-best`、`neon-snake-mute` 键，try/catch 降级 |
| FR-08 | 速度逐级提升并设 70ms 上限 | 手动连续进食观察加速；测试验证 160→150…→70 封顶后仍成长计分 |
| FR-09 | 移动端触控方向键与滑动手势；深色霓虹街机风、扫描线、脉动食物、发光蛇头、HUD、音效与视觉反馈、prefers-reduced-motion、320px 无横向滚动 | 移动端/窄屏（320px）实测、开启减少动态效果系统选项，检查样式与音效反馈 |
| FR-10 | 独立 Node.js 逻辑测试与中文 README；队列规则与滑动阈值（≥24px 且主轴占优）均被覆盖 | 执行 `node --test tests/game-core.test.mjs` 全部通过；核对 README 参数与操作说明 |

> 注：FR-02 至 FR-09 的具体条目以 acceptance-report.json 中逐条记录为准。
