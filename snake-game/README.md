# 贪吃蛇小游戏

一个零依赖、可直接在浏览器中运行的 12×12 贪吃蛇案例。

## 运行

直接用浏览器打开 `index.html` 即可，无需安装依赖或启动服务。

如果想通过本地 HTTP 服务访问，也可以在项目根目录执行：

```powershell
python -m http.server 8080 --directory snake-game
```

然后打开 `http://localhost:8080`。

## 操作

- `方向键` 或 `W / A / S / D`：转向
- `Space`：开始、暂停或继续
- `R`：重新开始
- 页面中的方向键：支持鼠标和触屏
- 在棋盘上滑动：触屏设备快速转向

## 规则

- 棋盘为 12×12。
- 吃到果实后蛇身增长一节，得 1 分。
- 每得 1 分，移动速度会略微提升。
- 撞到墙壁或自己的身体时游戏结束。
- 最高分保存在浏览器的本地存储中。

核心规则位于 `game-core.js`，且与界面代码分离，便于复用和测试。

## 测试

```powershell
node --test snake-game/tests/game-core.test.js
```

若本机已安装 Chrome 或 Edge，还可以运行无依赖的浏览器冒烟测试，检查桌面/移动端布局和开始、暂停、继续交互：

```powershell
node snake-game/tests/browser-smoke.mjs "C:\Program Files\Google\Chrome\Application\chrome.exe" ".tmp\snake-game-browser"
```
