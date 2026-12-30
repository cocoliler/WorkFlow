# 霓虹贪吃蛇 · NEON SNAKE

零依赖的浏览器单页游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具、不使用第三方运行时依赖，也不请求任何外部图片、字体或音频资源（音效由 Web Audio API 合成，最高分与静音开关保存在 localStorage）。

## 启动方式

- 方式 A：直接用浏览器打开 `index.html`。
- 方式 B：在本目录执行静态服务器后访问本地页面：

```
python -m http.server 8000
```

然后访问 `http://localhost:8000/`。

## 操作说明

| 操作 | 效果 |
| --- | --- |
| 方向键 / WASD | 改变方向，进入方向输入队列 |
| 空格 或 P | 暂停 / 继续 |
| R | 重新开始 |
| 屏幕触控方向键（#pad 中的四个按钮） | 与键盘等价的方向意图 |
| 棋盘滑动手势 | 位移至少 24px 且主轴明确占优（主轴 ≥ 次轴 1.5 倍）时触发一次转向 |
| #btn-start / #btn-resume / #btn-pause / #btn-restart / #btn-new / #btn-mute | 开始、继续、暂停、重开、新开一局、静音开关 |

滑动规则：位移不足 24px 不触发；接近对角（主轴不足 1.5 倍）不触发；同一次滑动手势只上报一次方向意图。键盘、触控按钮与滑动统一转换为同一方向意图接口，并遵循同一套方向队列规则。

## 默认参数

- 网格 20×20，初始移动间隔 160ms/步。
- 每吃 1 个食物：分数 +10，长度 +1，速度等级 +1，移动间隔 -10ms。
- 移动间隔下限 70ms/步；达到 70ms 后继续吃食物仍正常成长与计分，但间隔不再变化。
- 食物只生成在空格；撞墙或撞到自己即结束。
- 方向队列容量为 2 条待执行转向，每个移动节拍最多消费 1 条；新输入与当前生效方向或队尾待执行方向比较，仅直接 180° 反向才拒绝；队列已满时只丢弃最新输入，不丢弃已入队的合法转向；暂停、结束、重开后清空队列。
- localStorage 键：`neon-snake-best`（最高分）、`neon-snake-mute`（`1` / `0`）。

## 运行测试

需要 Node.js 20 或更高版本：

```
node --test tests/game-core.test.mjs
```

测试只覆盖纯规则逻辑（`src/core.js`）与滑动判据，不依赖浏览器环境。

## 交付文件清单

| 文件 | 说明 |
| --- | --- |
| `index.html` | 单页入口，含 Canvas、HUD、overlay 与触控方向键 |
| `styles.css` | 深色霓虹街机风样式、扫描线、响应式与 prefers-reduced-motion |
| `src/core.js` | 纯规则逻辑：createGame、queueDirection、stepGame、togglePause、resetGame、getSnapshot 与默认常量 |
| `src/input.js` | 输入层：键盘、pointer 滑动、触控方向键与 SWIPE_MIN/SWIPE_RATIO 判据 |
| `src/app.js` | 控制器与渲染：requestAnimationFrame 调度、Canvas 绘制、HUD、overlay、音效、localStorage |
| `tests/game-core.test.mjs` | Node.js 逻辑测试（node:test + assert/strict） |
| `README.md` | 本文件 |
| `acceptance-report.json` | 验收报告（当前为待外部验收状态） |

## 验收清单（FR-01 至 FR-10）

当前状态：**生成后待外部验收**。以下清单只记录每条的验收方法与对应文件，断言“待验收”，不代表已通过；真实测试与验收结果由后续工作流在外部验收完成后回填到 `acceptance-report.json`。

- [ ] FR-01 直接打开 `index.html` 或经静态服务器访问时显示中文界面与开始入口，控制台无错误，无外部图片/字体/音频请求（文件：index.html、styles.css、src/app.js）。
- [ ] FR-02 20×20 网格内蛇持续移动，吃食物成长并累计分数，食物只生成在空格（文件：src/core.js、tests/game-core.test.mjs）。
- [ ] FR-03 撞墙或撞到自己即游戏结束，结束界面与重新开始入口可用（文件：src/core.js、index.html、src/app.js）。
- [ ] FR-04 支持方向键与 WASD，禁止直接 180° 反向，方向输入缓冲（容量 2、每节拍消费 1 条、按到达顺序去重、按队尾比较反向、满队列丢弃最新输入）（文件：src/core.js、src/input.js、tests/game-core.test.mjs）。
- [ ] FR-05 空格或 P 暂停/继续，R 重新开始；暂停、结束、重开后清空队列（文件：src/core.js、src/input.js、src/app.js、tests/game-core.test.mjs）。
- [ ] FR-06 开始、暂停、结束界面与重新开始按钮齐备且为语义化按钮，含键盘焦点样式（文件：index.html、styles.css、src/app.js）。
- [ ] FR-07 最高分与音效开关保存在 localStorage，读取失败时降级不报错（文件：src/app.js）。
- [ ] FR-08 速度逐级提升并设下限：160ms 起步、每食物 -10ms、最低 70ms，封顶后仍成长计分（文件：src/core.js、tests/game-core.test.mjs、README.md）。
- [ ] FR-09 移动端提供触控方向键与滑动（位移 ≥24px 且主轴 ≥1.5 倍次轴，仅触发一次），窄屏 320px 无横向滚动（文件：src/input.js、index.html、styles.css、tests/game-core.test.mjs）。
- [ ] FR-10 深色霓虹街机风视觉（棋盘、发光蛇头、渐变蛇身、脉动食物、HUD、扫描线）、吃食物/暂停/结束/新纪录反馈与 Web Audio 合成音效（可静音）、prefers-reduced-motion 支持（文件：styles.css、src/app.js）。
- [ ] FR-10（文档与测试）Node.js 20+ 执行 `node --test tests/game-core.test.mjs` 全部通过，README 含启动方式、操作说明、测试命令、默认参数与验收清单（文件：README.md、tests/game-core.test.mjs、acceptance-report.json）。

说明：验收编号映射以 `acceptance-report.json` 的逐条记录为准，那里逐条给出 requirement_id、summary、files 与 verification。
