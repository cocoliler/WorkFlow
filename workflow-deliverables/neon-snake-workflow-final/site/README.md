# 霓虹贪吃蛇 · NEON SNAKE

## 项目简介

零依赖中文单页浏览器游戏：原生 HTML5 Canvas + CSS + JavaScript ES Modules，不使用构建工具、无第三方运行时依赖、无外部图片/字体/音频资源。纯规则逻辑（src/core.js）与渲染/输入（src/app.js、src/input.js）分离，逻辑可在 Node.js 中独立测试。

## 交付与启动

交付归档为 assembly.zip，归档「直接」包含可运行目录 site/，无需解析任何 JSON 工件（requires_json_extraction=false）。site/ 下共 8 个文件：index.html、styles.css、src/core.js、src/input.js、src/app.js、tests/game-core.test.mjs、README.md、acceptance-report.json。

启动方式（仅静态服务器；ES Module 在 file:// 下会被浏览器 CORS 拦截，请勿双击 index.html）：

```
unzip assembly.zip
cd site
python -m http.server 8000
# 浏览器访问 http://localhost:8000/
```

## 操作说明

- 方向：方向键 ↑↓←→ 或 W A S D。
- 暂停/继续：空格 或 P；重新开始：R。
- 移动端：屏幕触控方向键，或在棋盘区域滑动。滑动位移至少 24px 且主轴明确占优（max ≥ 1.5×min）才触发一次转向；不足 24px 不触发，接近对角不触发；同一手势只上报一次。
- 键盘与触控统一转换为同一「方向意图」接口，遵循同一方向队列规则：队列容量 2，每个移动节拍最多消费 1 条，按到达顺序去重，仅与当前生效方向或队尾待执行方向成 180° 才拒绝；队列满只丢弃最新输入；暂停、结束、重开后清空队列。
- 撞墙或撞到自己即结束，显示结束弹窗与重新开始入口。

## 默认参数

- 初始每步间隔 160ms；每吃 1 个食物：分数 +10、长度 +1、速度等级 +1、间隔 -10ms；最低 70ms/步，达到下限后继续吃食物仍正常增长与计分但间隔不变。
- 最高分与静音开关保存在 localStorage（neon-snake-best / neon-snake-mute）。

## 测试

Node.js 20+（实测 Node.js v26.13.0）：

```
cd site
node --test tests/game-core.test.mjs
```

真实结果：23 tests / 23 pass / 0 fail。三个 JS 文件 node --check 全部通过。

## 验收结果（v37 直接组装实测）

- 浏览器：Edge 159 headless CDP，duplicateIds=0（#final-score 与 #final-score-inline 各唯一），控制台错误 0，外部请求 0。
- 开始移动、暂停恢复、键盘、触控方向键、pointer 滑动均通过；进食后 score=10、length=4、speedLevel=2、intervalMs=150；HUD #score=10、结束弹窗分数 10，最高分持久化正常。
- 320px 视口 clientWidth===scrollWidth，无横向溢出。

FR-01 至 FR-10 全部已通过（见 acceptance-report.json）。
