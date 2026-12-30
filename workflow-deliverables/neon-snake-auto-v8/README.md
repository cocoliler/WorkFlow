# 霓虹贪吃蛇 · NEON SNAKE

中文单页网页游戏，原生 HTML5 Canvas + CSS + JavaScript ES Modules，零第三方运行时依赖、零构建步骤、无外部图片/字体/音频资源。

## 启动方式

- 直接双击打开 `index.html`（现代浏览器支持 file:// 下加载 ES Module 时可用）。
- 或使用任意静态服务器，例如：

  ```bash
  python -m http.server 8000
  ```

  然后在浏览器访问 `http://localhost:8000/`。

## 操作说明

- 方向键 或 W A S D：改变蛇的移动方向（禁止直接 180° 反向）。
- 空格 或 P：暂停 / 继续。
- R：重新开始一局。
- 触控：点击界面下方方向键盘 `#pad` 的四个方向按钮。
- 滑动手势：在棋盘区域滑动，位移至少 24px 且主轴位移不小于次轴的 1.5 倍时触发一次转向；同一手势只触发一次。
- 方向输入缓冲：最多缓存 2 条待执行转向，每个移动节拍最多消费 1 条；按到达顺序去重；与当前生效方向或队尾比较，仅直接 180° 反向被拒绝；队列满时只丢弃最新输入；暂停、结束、重开清空队列。

## 默认参数

- 网格：20 × 20。
- 初始移动间隔：160ms / 步。
- 每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、移动间隔 -10ms。
- 移动间隔下限：70ms / 步。
- 达到 70ms 后继续吃食物仍正常计分与成长，间隔不再变化。

## 测试

在 Node.js 20+ 环境执行：

```bash
node --test tests/game-core.test.mjs
```

测试覆盖：默认网格与 160ms 间隔、食物只生成在空格、非 running 状态拒绝转向、同向去重 duplicate、直接反向 reversal、队列容量 2 与满队列 queue-full、队尾反向判定、每步消费 1 条、快照不变与单步移动一格、进食 +10/长度 +1/等级 +1/间隔 -10、70ms 封顶后继续成长计分、连续进食到 70ms、撞墙结束清队列、自撞结束清队列、暂停清队列并沿原方向、重开清空全部状态、getSnapshot 深拷贝。

## 交付文件清单

- `index.html`
- `styles.css`
- `src/core.js`
- `src/input.js`
- `src/app.js`
- `tests/game-core.test.mjs`
- `README.md`
- `acceptance-report.json`

## FR-01 至 FR-10 验收清单

当前状态：**生成后待外部验收**（本文件仅描述验证方法与验收条目，不代表已通过）。

- [ ] FR-01 浏览器直接打开 index.html 或经静态服务器运行中文单页游戏，无外部图片/字体/音频请求，控制台无错误。验证方法：静态服务器启动后在浏览器手动打开检查 Network 与控制台。
- [ ] FR-02 页面入口、HUD 与开始/暂停/结束覆盖层齐备。验证方法：手动核对 `index.html` 中的 `#score/#best/#len/#speed/#record/#tip/#final-score` 与 `#ov-start/#ov-pause/#ov-over`。
- [ ] FR-03 20×20 网格与 160ms 移动节拍。验证方法：`node --test tests/game-core.test.mjs` 及浏览器观察。
- [ ] FR-04 食物只生成在空格。验证方法：`node --test tests/game-core.test.mjs`。
- [ ] FR-05 方向输入支持并禁止直接 180° 反向。验证方法：`node --test tests/game-core.test.mjs` 及浏览器操作。
- [ ] FR-06 方向队列容量 2、按到达顺序去重、满队列丢弃最新输入、每步消费 1 条。验证方法：`node --test tests/game-core.test.mjs`。
- [ ] FR-07 撞墙、自撞结束并清空队列；空格/P 暂停与继续，R 重开。验证方法：`node --test tests/game-core.test.mjs` 与浏览器操作。
- [ ] FR-08 进食计分 +10、长度 +1、速度等级 +1、间隔 -10ms，最低 70ms 后继续成长计分。验证方法：`node --test tests/game-core.test.mjs`。
- [ ] FR-09 触控方向键与滑动手势（位移 ≥24px 且主轴 ≥1.5 倍次轴，单手势只触发一次），最高分与静音写入 localStorage。验证方法：`node --test tests/game-core.test.mjs` 与移动端手动验证。
- [ ] FR-10 独立 Node.js 逻辑测试全部通过且无失败项；README 含启动方式、操作说明、测试命令与验收清单及默认参数。验证方法：执行 `node --test tests/game-core.test.mjs` 并审阅 README。

客观结果以 `acceptance-report.json` 的 `tests.status` 与外部验收为准；在外部验收执行前，本清单全部保持未勾选。
