# FlowStudio

**多智能体软件工程工作台，把需求讨论、任务规划和软件交付放在同一个项目里。**

FlowStudio 面向需要和 AI 一起设计、开发并验收软件的个人与团队。你可以从一句需求开始，让不同角色找出分歧、补齐验收条件，再审核任务依赖、跟踪执行。交付时，可以从一条需求查到对应的任务、运行记录和验证结果。

[快速开始](#快速开始) · [项目流程](#项目流程) · [运行模式](#运行模式) · [使用指南](docs/usage.md) · [开发文档](#开发文档)

![器材台账的任务依赖图，从输入校验、借还业务到中文页面与场景验收](docs/assets/flowstudio/workflow.png)

## 快速开始

在 Windows PowerShell 中使用 **Python 3.11+** 和 **Node.js 22.12+**。已有仓库时，直接从项目根目录的创建虚拟环境步骤开始。

```powershell
git clone https://github.com/cocoliler/WorkFlow.git
cd WorkFlow
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

**首次体验无需模型密钥。** 在同一个终端启动本地模拟讨论。

```powershell
$env:DISCUSSION_AGENT_MODE = 'simulation'
$env:DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT = '0'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 [工作台](http://127.0.0.1:8000/)，点击「新建项目」。FastAPI 同时提供编译后的前端和 [API 文档](http://127.0.0.1:8000/docs)。

- **想先看讨论**，输入下方需求，打开「查看完整结构」，检查工作草稿后点击「开始完善」。
- **想离线体验规划和执行**，按 [离线样例](docs/usage.md#离线样例) 启动，使用内置待办项目。
- **想看完整案例记录**，运行 `.\scripts\start-neon-snake-case.ps1`，在独立案例库中打开「霓虹贪吃蛇 · WorkFlow 全流程案例」；说明见 [可携带案例](workflow-cases/README.md)。
- **想开发自己的项目**，按 [真实模型配置](docs/usage.md#真实模型配置) 启用在线讨论、规划与执行。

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

## 运行模式

| 目标 | 需要模型密钥 | 适用范围 |
| --- | --- | --- |
| 本地模拟讨论 | 否 | 熟悉草稿、讨论和规格审核 |
| 离线规划与执行 | 否 | 用匹配的固定输入验证工作流，不能替任意项目生成计划 |
| 在线开发 | 是 | 用 DeepSeek 处理自己的需求、生成计划并执行任务 |

> **计划能否执行？** 常规「固定样例」生成 `TEST` 计划，仅供预览。执行入口要求当前签收规格对应的最新有效 `REAL` 冻结计划。离线样例脚本会为指定样例提供本地响应，因此 `REAL` 标记本身不能证明发生过在线调用。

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
| 全生命周期优化 | [执行闭环优化实施记录](docs/reports/workflow-optimization-implementation.md) · [一键纯交付实施记录](docs/reports/pure-workflow-one-click-delivery-implementation.md) · [完整贪吃蛇基准](docs/reports/workflow-optimization-benchmark.md) · [后续优化路线](docs/reports/workflow-optimization-next-steps.md) · [模板核心实施记录](docs/reports/workflow-template-core-implementation.md) · [模板完整方案](docs/reports/workflow-template-complete-solution.md) · [模板体系设计](docs/reports/workflow-template-system-design.md) · [问题与目标](docs/reports/workflow-full-lifecycle-issues-and-optimizations.md) |
| 如何调试工作台 | [前端开发](frontend/README.md) · [运行观测](frontend/src/observation/README.md) · [验证命令](docs/usage.md#开发验证) |

发现问题时，可在 [Issues](https://github.com/cocoliler/WorkFlow/issues) 附上复现步骤、运行模式、预期结果和实际表现。请先移除密钥、私人需求及敏感日志。

## 项目来源说明

本项目由团队自主研发。团队在前期完成的多智能体需求讨论、软件工程任务规划和工作流可观测性三个阶段性成果的基础上，统一了系统架构，整合了各模块，并扩展了工作流执行、验证与交付功能。各阶段的源码版本和模块迁移情况见[源码与测试基线](docs/integration/BASELINE.md)和[模块迁移矩阵](docs/integration/MIGRATION_MATRIX.md)。
