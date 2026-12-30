# 霓虹贪吃蛇 · NEON SNAKE

零依赖的原生 HTML5 Canvas + CSS + JavaScript ES Modules 单页游戏，所有逻辑/渲染/输入分离，无任何外部图片、字体或音频请求。

## 启动方式（仅静态服务器）

本项目的脚本以 ES Module 形式加载，浏览器对 `file://` 协议下的 ES Module 会触发 CORS 拦截，因此**不能直接双击 index.html 运行**。请使用任意静态服务器：

```bash
cd 交付目录
python -m http.server 8000
# 打开 http://localhost:8000/
```

## 操作说明

- 方向键 / WASD：控制方向（禁止直接 180° 反向）
- 空格 或 P：暂停 / 继续
- R：重新开始
- 触控：屏幕方向键 `#pad`（四个 `[data-dir]` 按钮）与滑动手势
- 滑动规则：位移 ≥ 24px 且主轴明确占优（max ≥ 1.5×min）才触发一次转向，不足或接近对角忽略

## 默认参数

- 初始速度：160ms / 步
- 每吃 1 个食物：分数 +10，长度 +1，速度等级 +1，间隔 -10ms
- 最低间隔：70ms / 步（封顶后仍正常计分与成长）
- 方向队列容量 2，每移动节拍最多消费 1 条；满队列只丢弃最新输入；暂停/结束/重开清空队列

## 交付文件清单

1. `index.html`
2. `styles.css`
3. `src/core.js`
4. `src/input.js`
5. `src/app.js`
6. `tests/game-core.test.mjs`
7. `README.md`
8. `acceptance-report.json`

## 测试命令

要求 Node.js 20+：

```bash
node --test tests/game-core.test.mjs
```

## 验收结果（实测）

- 语法检查：`node --check src/core.js`、`src/input.js`、`src/app.js` 全部通过
- 逻辑测试：Node.js v26.13.0，`24 tests / 24 pass / 0 fail`
- 浏览器实测（Edge 159 headless CDP）：
  - 全页 `duplicateIds=0`，`#final-score` 与 `#final-score-inline` 各唯一出现 1 次
  - `#btn-start` 启动并移动，暂停/恢复、键盘、触控、pointer 滑动（实测向下）、重开均通过
  - 320px 视口 `clientWidth === scrollWidth`，无横向溢出
  - 进食后 score=10、length=4、speedLevel=2、intervalMs=150；HUD `#score=10`、`#final-score=10`、结束弹窗 `#final-score-inline=10`
  - 新纪录/最高分持久化、静音 localStorage 1/0 与 aria-pressed 同步通过
  - Web Audio 桩：eatOsc=2、overOsc=7，静音后再进食仍为 7
  - console errors=0，external requests=0

## FR-01 至 FR-10 验收清单

- FR-01 中文单页/零外部资源：已通过
- FR-02 20×20 网格持续移动：已通过
- FR-03 空格食物与进食 +10/+1：已通过
- FR-04 撞墙/自撞结束清队列：已通过
- FR-05 速度逐级提升与 70ms 封顶：已通过
- FR-06 反向拒绝与队列容量 2：已通过
- FR-07 暂停/重开：已通过
- FR-08 霓虹风格与 320px 无溢出：已通过
- FR-09 持久化与合成音效：已通过
- FR-10 逻辑测试与 README：已通过（24/24）
