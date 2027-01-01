<h1 align="center">FlowStudio</h1>

<p align="center"><strong>多智能体软件工程工作台</strong></p>
<p align="center">从一句需求出发，让不同角色讨论方案，把签收的规格拆成任务，沿着任务依赖图追踪代码和验收结果。</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square" />
  <img alt="Node.js 22.12+" src="https://img.shields.io/badge/Node.js-22.12%2B-43853D?style=flat-square" />
  <img alt="React 和 FastAPI" src="https://img.shields.io/badge/React-FastAPI-087F8C?style=flat-square" />
  <img alt="SQLite 本地存储" src="https://img.shields.io/badge/SQLite-Local-475569?style=flat-square" />
</p>

<p align="center">
  <a href="#案例展示">案例展示</a> ·
  <a href="#核心功能">核心功能</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#项目流程">工作台实览</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#开发文档">开发文档</a>
</p>

[![实验室器材台账的任务依赖图，展示输入校验、借还业务、中文页面与场景验收之间的依赖](docs/assets/flowstudio/workflow.png)](#项目流程)

<p align="center"><sub>实验室器材台账 · 选中一个任务，查看它依赖哪些上游工作，以及如何验收。</sub></p>

## 案例展示

| 想看什么 | 从这里进入 |
| --- | --- |
| **产品界面** · 实验室器材台账 | [需求讨论](#1-讨论需求明确验收条件) → [任务规划](#2-审核任务确认哪些工作可以并行) → [执行与验收](#3-跟踪执行核对交付结果) |
| **交付成品** · 霓虹贪吃蛇 | [游戏源码](workflow-deliverables/neon-snake-workflow-final/site/) · [核心测试](workflow-deliverables/neon-snake-workflow-final/site/tests/game-core.test.mjs) · [验收报告](workflow-deliverables/neon-snake-workflow-final/site/acceptance-report.json) |
| **完整开发记录** · 霓虹贪吃蛇 | [案例包](workflow-cases/neon-snake-workflow.zip) · [在工作台回看](#快速开始) · [案例导入与导出](workflow-cases/README.md) |
| **工程验证** · 执行与缓存 | [对照实验与测量边界](docs/reports/workflow-optimization-benchmark.md) · [交付实现](docs/reports/pure-workflow-one-click-delivery-implementation.md) |

**只想试玩成品？** 下载或克隆仓库后，在仓库根目录运行下面的命令，打开 [霓虹贪吃蛇](http://127.0.0.1:8765/)。只需 Python，无需启动工作台或配置模型密钥。

```powershell
python -m http.server 8765 --bind 127.0.0.1 --directory workflow-deliverables/neon-snake-workflow-final/site
```

## 核心功能

<table>
<tr>
<td width="50%" valign="top">

**多角色讨论**

输入需求，查看各角色提出的方案与分歧。你可以点名追问，把尚未决定的业务规则留给团队确认。

[角色与消息如何协作](docs/agent-message-interactions.md)

</td>
<td width="50%" valign="top">

**规格评审与签收**

独立评审检查候选规格。用户签收后固定设计包，后续规划引用这一版本，便于追查需求变更。

[设计包内容](architecture/PROJECT_DESIGN_PACKAGE.md)

</td>
</tr>
<tr>
<td valign="top">

**任务拆分与并行规划**

在有向无环图（DAG）上检查前置依赖、并行批次和需求覆盖。复杂项目可以先分工作包，再细化任务。

[规划器实现](backend/planning/)

</td>
<td valign="top">

**执行与人工审批**

按冻结计划执行任务。遇到需要确认的操作，可查看工具调用、输入文件和上游结果，再决定是否继续。

[查看执行逻辑](backend/execution/graph_runner.py)

</td>
</tr>
<tr>
<td valign="top">

**运行观测与复盘**

按事件顺序回看执行过程，定位哪个节点失败、重试了几次，以及每次尝试留下了哪些记录。

[观测工作台](frontend/src/observation/README.md)

</td>
<td valign="top">

**验证与交付**

对照验收条件检查源码、测试报告和交付文件。导出项目案例后，还可以在独立数据库中回看开发过程。

[软件交付指南](docs/usage.md#软件交付)

</td>
</tr>
</table>

## 快速开始

### 安装工作台

在 Windows PowerShell 中使用 **Python 3.11+** 和 **Node.js 22.12+**。已有仓库时，直接从项目根目录的创建虚拟环境步骤开始。

```powershell
git clone https://github.com/cocoliler/WorkFlow.git
cd WorkFlow
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

### 选择启动方式

**回看完整案例** · 在仓库根目录运行以下脚本。它会把案例导入独立数据库，默认工作库保持不变。查看已有记录无需模型密钥。

```powershell
.\scripts\start-neon-snake-case.ps1
```

服务启动后，打开 [工作台](http://127.0.0.1:8000/)，选择「霓虹贪吃蛇 · WorkFlow 全流程案例」。也可以直接进入 [讨论记录](http://127.0.0.1:8000/projects/12b2d2a9-b197-4b1d-b4c0-00c54a68b8a4/discussion)、[执行记录](http://127.0.0.1:8000/projects/12b2d2a9-b197-4b1d-b4c0-00c54a68b8a4/execution) 或 [交付记录](http://127.0.0.1:8000/projects/12b2d2a9-b197-4b1d-b4c0-00c54a68b8a4/delivery)。

**自己发起讨论** · 若已启动案例服务，先按 `Ctrl+C` 停止，再打开新的 PowerShell 窗口，回到仓库根目录运行以下命令。

```powershell
$env:DISCUSSION_AGENT_MODE = 'simulation'
$env:DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT = '0'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 [工作台](http://127.0.0.1:8000/)，点击「新建项目」。FastAPI 同时提供编译后的前端和 [API 文档](http://127.0.0.1:8000/docs)。

输入[器材台账示例](#项目流程)中的需求，打开「查看完整结构」，检查工作草稿后点击「开始完善」。

## 运行模式

| 目标 | 模型密钥 | 操作入口 |
| --- | --- | --- |
| 熟悉讨论与规格审核 | 无需 | [本地模拟讨论](#选择启动方式) |
| 体验计划冻结和执行 | 无需 | [离线待办清单](docs/usage.md#离线样例)，仅适用于配套的固定输入 |
| 用自己的需求生成计划并执行 | 需要 | [配置 DeepSeek](docs/usage.md#真实模型配置)，在线调用可能产生费用 |

> **计划能否执行？** 常规「固定样例」生成 `TEST` 计划，仅供预览。执行入口要求当前签收规格对应的最新有效 `REAL` 冻结计划。离线样例脚本会为指定样例提供本地响应，因此 `REAL` 标记本身不能证明发生过在线调用。

## 项目流程

> 我想在实验室电脑上登记器材，能看库存，点一下就能借出和归还。断网也要能用。

这句话描述了使用场景，但还没有回答一个关键问题。如果只剩两台设备，管理员要借三台，系统应该怎么处理？

### 1. 讨论需求，明确验收条件

会话保留完整记录。编排器根据当前议题，为每个角色选择任务说明、相关发言和引用材料。主持人可以点名请某个角色回应，也可以把需要用户决定的问题交还给你。独立评审检查候选规格，最终由你签收。

例如，你可以确认「库存不足时整笔拒绝，原库存保持不变」。这样，后续开发和验证都有了明确依据。签收会固定设计包，工程交接检查通过后，规划器才能读取对应版本。

![器材台账的需求讨论，展示用户开场、主持人和技术架构师的回应](docs/assets/flowstudio/discussion.png)

### 2. 审核任务，确认哪些工作可以并行

规划器支持直接规划和渐进式规划。复杂需求可以先划分工作包，再细化任务。编排器检查依赖是否存在、是否成环、需求是否被覆盖，并计算拓扑顺序和并行批次。

以台账为例，借出操作依赖器材查询和数量校验。你可以在画布上检查这些依赖，查看任务读写的文件和验收条件，修改局部方案后再冻结计划。新规格签收后，旧计划保留供追溯，执行前需要重新确认版本。

![规划工作台选中借出与归还任务，右侧列出关联的需求和验收条件](docs/assets/flowstudio/planning.png)

### 3. 跟踪执行，核对交付结果

执行器依据冻结计划调度任务，检查上游结果、分支条件和输入文件。运行中可以查看工具调用、审批请求与重试记录。遇到失败时，在「观测」中按事件顺序定位出错的任务和尝试次数。

对于已配置的 Python Web 项目，构建前需审核源码和验证证据。下载交付包后，可以独立启动应用，再用「库存剩两台、尝试借三台」检查页面提示和库存是否符合签收规格。

![器材台账运行详情，16 个工程任务已完成，活动记录显示构建、验证与用户验收](docs/assets/flowstudio/execution.png)

> **验收时请分别核对任务状态、交付文件和测试结果。** 重试后若运行显示成功，但仍有待执行节点或验收失败记录，请按未通过处理，检查事件日志并独立复测。

## 系统架构

```mermaid
flowchart LR
    U[用户] -->|提出需求| D[多角色讨论]
    D -->|澄清问题| U
    D --> R[独立评审]
    R -->|需要修订| D
    R -->|用户签收| S[版本化规格]
    S -->|工程交接| P[任务规划]
    P -->|审核与冻结| G[任务依赖图]
    G --> X[开发执行]
    X -->|事件与证据| O[运行观测]
    X -->|验证与审批| B[软件交付]
```

React 工作台通过 FastAPI 访问项目数据。同一项目内，规划器按版本读取签收规格，执行器读取冻结计划。SQLite 保存项目记录，运行目录保存文件产物。[备份和迁移](docs/usage.md#数据备份)时需要一并保留两者。

## 开发文档

| 关注点 | 源码与说明 |
| --- | --- |
| 角色怎样交换消息 | [消息交互](docs/agent-message-interactions.md) · [讨论编排](discussion_orchestration/README.md) · [角色配置](backend/roles/README.md) |
| 如何传递需求版本 | [项目设计包](architecture/PROJECT_DESIGN_PACKAGE.md) · [规格导出](spec_handoff/README.md) · [规格 Schema](tech/artifacts/schema/design-spec.schema.json) |
| 如何生成和运行任务 | [规划器](backend/planning/) · [图执行器](backend/execution/graph_runner.py) · [构建逻辑](backend/execution/delivery_build.py) |
| 如何调试工作台 | [前端开发](frontend/README.md) · [运行观测](frontend/src/observation/README.md) · [验证命令](docs/usage.md#开发验证) |

<details>
<summary>模板设计、交付实现与优化记录</summary>

- **模板设计** · [体系设计](docs/reports/workflow-template-system-design.md) · [完整方案](docs/reports/workflow-template-complete-solution.md) · [核心实施记录](docs/reports/workflow-template-core-implementation.md)
- **执行与交付** · [问题与目标](docs/reports/workflow-full-lifecycle-issues-and-optimizations.md) · [执行优化](docs/reports/workflow-optimization-implementation.md) · [一键交付](docs/reports/pure-workflow-one-click-delivery-implementation.md)
- **评估与规划** · [贪吃蛇基准](docs/reports/workflow-optimization-benchmark.md) · [后续优化路线](docs/reports/workflow-optimization-next-steps.md)

</details>

[使用指南](docs/usage.md) · [常见问题](docs/usage.md#常见问题) · [数据备份](docs/usage.md#数据备份)

发现问题时，可在 [Issues](https://github.com/cocoliler/WorkFlow/issues) 附上复现步骤、运行模式、预期结果和实际表现。请先移除密钥、私人需求及敏感日志。

## 项目来源说明

本项目由团队自主研发。团队在前期完成的多智能体需求讨论、软件工程任务规划和工作流可观测性三个阶段性成果的基础上，统一了系统架构，整合了各模块，并扩展了工作流执行、验证与交付功能。各阶段的源码版本和模块迁移情况见[源码与测试基线](docs/integration/BASELINE.md)和[模块迁移矩阵](docs/integration/MIGRATION_MATRIX.md)。
