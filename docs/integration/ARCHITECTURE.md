# FlowStudio 目标架构

状态：S0 设计。现状和运行证据见 [BASELINE](BASELINE.md)。

## 主工程与模块边界

在 muti-agent-discussion 的固定提交上建立融合分支。沿用其 React/Vite 前端和 FastAPI 应用入口。交付由一个仓库、一个前端构建和一个 ASGI 应用组成。Agent 子进程、Git worktree 和受控检查进程属于执行设施。一个产品实例有一个权威 SQLite 应用数据库和同一数据目录下的产物文件区。

| 模块 | 权威数据与服务 | 允许依赖 |
|---|---|---|
| Projects | Project、用户授权、旧 ID 映射、项目归档 | 存储 |
| Discussion & Design | 会话、初稿、轮次、定向交互、问题、评审、签收、变更与反馈提案 | Projects、模型能力、现有讨论引擎；下游通过 EngineeringModule 端口 |
| Specs | 不可变签收版本和来源证明 | Projects、Discussion 的已签收读取端口 |
| Planning | PlanningRun、PM 生成、图校验、PlanRevision 和布局 | Specs、Projects、模型能力、SE 纯编排器 |
| Execution | 执行绑定、冻结 Run、任务与尝试调度、人工动作、Artifact 注册 | Projects、冻结规格/计划读取端口、Journal、执行适配器 |
| Observability | Event envelope、执行账本、SSE、快照、回放与复盘读模型 | Journal；通过已验证引用读取讨论/规划证据 |
| Application | 路由、配置、鉴权、生命周期、跨模块装配 | 各模块公开端口 |

保留 A 的 DiscussionEngine 状态机及角色策略。B 的 orchestrator 从规格与任务计算 DAG、阶段、顺序和验证结果。C 的 scheduler 根据冻结 DAG、依赖完成、产物、审批和预算派发尝试。三个内核分别决定讨论、图和运行；运行时按物化图重新检查输入和绑定，禁止隐式按 UI 布局或阶段生成依赖。

```mermaid
flowchart LR
  UI[单一 AppShell] --> API[FastAPI]
  API --> D[讨论与设计]
  API --> P[规划与画布]
  API --> X[执行与观测]
  D --> S[签收规格]
  S --> P
  P --> X
  X --> J[运行账本与产物]
  J --> F[证据关联与人工确认反馈]
  F --> D
```

## 存储、并发与迁移

SQLite 初始部署沿用单机语义。S1 让 SQLAlchemy/Alembic 管理统一库迁移，接管现有 A 表时验证 legacy schema 版本，A repository 继续使用 sqlite3，在自己的短事务持有 CAS、消息序号和租约。B repository 由同一文件 URL 创建 Session，C Journal 迁入后接受应用连接工厂并保留批次原子追加。启用 foreign_keys、WAL、可控 busy timeout。禁止嵌套两个独立写事务。规划队列入库后才入队，进程重启沿用中断标记，与讨论租约恢复及工程 attempt 中断归因分别测试。ASGI 单实例负责任务生命周期，启动恢复前取得独占写者锁。模型、执行和流订阅均在短事务外。

签收先使用 A 的原事务落库。提交规划由独立幂等命令读取不可变签收记录，在一次存储事务内登记投递结果与统一规格版本。如果签收后退出，页面能按签收 ID 重试。历史数据库先做只读盘点与备份，在副本执行升级并验证行数、引用、历史读取和摘要，再切换；多源 ID 冲突用显式映射解决。原文件保留用于回退。产物先写临时文件并验证大小/摘要，再原子落位并登记引用，重启清理无引用文件。历史运行 JSONL 作为导入或示例来源，执行状态由数据库事件重放。

## 冲突与决策

| 冲突 | 决策与验证 |
|---|---|
| A 路由接受浏览器生成的 project UUID，B 有服务器 Project 与浏览器 Project 两套，C 凭跨仓引用和 target/binding 注册 | 以服务器 Project 为权威，保留 legacy 映射；目标仓库注册归执行，归档禁新写并保留历史 |
| A/B 同为 FastAPI，但 A 存在 /api/demo 与 /api/v1，B 有独立 App 工厂、错误中间件和实例锁，C 是标准库 HTTP 服务 | 挂载所需 router 和统一 lifespan，沿用现有 API 兼容层，定义统一新命令错误信封与授权；一次迁移和一次恢复 |
| 三种 DeepSeek 用法 | 统一注入配置、角色级模型选择、凭据、超时、取消、用量字段和错误分类。A async 结构化角色输出、B 文本 proposal+修复循环、C 原生 tool calls 与可取消传输继续使用各自能力端口。按角色及 run 归集预算，未回报用量标为未知 |
| A raw sqlite3、B SQLAlchemy、C SQLite journal 加模拟 JSONL 和产物文件 | 单库分域表和版本迁移；按域复用事务语义，跨域命令用稳定引用和幂等回执，持久层测试验证 SQLite 繁忙及重启 |
| A 会话消息、SSE 变更、观测 feed，C Run 权威事件和 Agent session 序号 | 保留域内流与游标，统一 envelope 和关联 ID；历史回放走正确 reducer，投影失败不回退源账本 |
| A 的签收门禁及 B 的规格 schema、C 冻结项 | 把已签收正文与编辑中的候选分开，保留签收摘要与 SE 规范化摘要，保存计划时按原规则重算，执行前验证冻结引用 |
| 前端项目、主题、缓存和样式竞争 | [FRONTEND_FUSION](FRONTEND_FUSION.md) 指定状态所有者及 CSS 范围 |
| 仓库许可和来源 | 三个固定提交的跟踪文件树未见根许可证文件。正式引入源码前确认三方代码复用、第三方依赖及发布授权，保留来源和变更记录 |

运行和复盘的目标能力受可信 target、隔离执行、独立验收及发布证据门禁约束。执行结果只能形成带证据的设计反馈提案，经原讨论流程处理。


## S3.3 规划审核与执行准备

同一个 FastAPI 入口注册 `planning.api` 与 `planning.review_api`。规划复用 S2 项目、SQLite、模型设置及事件账本，通过 S3.1 `SpecHandoffService` 读取已签收规格。图算法留在 `backend/planning/orchestration`，PM 和人工编辑均提交同一 `TaskProposal`。任务草稿持有规划运行、规格和父计划引用，冻结时在事务中校验当前签收规格、草稿版本及同模式计划版本。画布位置、注释和视口走独立版本，业务摘要与依赖图不受布局修改影响。

讨论工作台保留挂载，规划视图使用原项目侧栏、生命周期导航、主题及任务检查器。应用通过本地服务向 S4 提供冻结计划和签收证据。执行权限、运行、工作区及产物由未来执行域负责。详见 [S3 验收](S3_REPORT.md)。


## S3-R2 项目入口与专业工作区

`/` 是全局项目首页。项目路由用同一个服务端 Project UUID，ProjectShell 只组合项目导航、主题和工作区。讨论保留 Workspace 内部的侧栏、阅读区和规格检查器，规划拥有 SE-lib 风格的专业侧栏和计划画布。开发执行、运行观测和软件交付拥有独立路由，打开页面只更新访问偏好。

S2 项目表增加描述、更新时间和归档时间，并在原数据库启动事务中补齐旧行。首页阶段由已有的签收规格、运行和交付引用推导。讨论历史 API 按项目过滤；客户端恢复讨论时再次核对会话归属。历史数据继续由既有表持有。规划原有服务端校验、版本、布局与执行准备接口继续作为唯一数据来源。

[实现说明与验证](PROJECT_WORKSPACE_REDESIGN.md)
