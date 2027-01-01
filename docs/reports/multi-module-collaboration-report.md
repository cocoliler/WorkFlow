# 多模块协同开发能力补齐报告

日期：2027-01-01

## 改进目标

对照“多模块协同开发”评估标准，补齐以下缺口：

1. 工作包归属错位：执行上下文曾把所有任务都标成第一个工作包，导致契约静态检查判断错包。
2. 模块接口只有名称级声明：缺少参数、返回字段、错误码等可执行契约，无法自动验证生产者实现。
3. 跨模块导出冲突缺少规划期硬校验：多个工作包声明同名导出符号时无法在冻结前拦截。
4. 契约验证只停留在规划提示与静态扫描：缺少宿主自动生成并执行的跨模块契约测试。
5. 增量重规划未携带冻结工程契约，可能改坏既有接口。
6. 契约声明未进入归档与冷启动复验证据链。

## 已完成改动

### 1. 修复任务所属工作包映射
- `backend/execution/compiler.py`：按 `task_ids` 精确查找任务所属 `WORK_PACKAGE`，把正确 `package_id` 注入任务上下文；执行节点契约检查（建表归属、导出符号归属）与前端/交付继承关系不再错包。

### 2. 可执行模块接口契约（ExportContract）
- `backend/planning/pm/staged_contracts.py`
  - 新增 `InterfaceField` 与 `ExportContract`：`name/kind(function|class|module)/description/parameters/returns/errors`，字段类型限定 `any/string/number/integer/boolean/object/array`。
  - `ModuleInterface` 新增 `export_contracts`。
  - 契约校验新增：
    - 每个工作包的 `export_contracts` 必须逐一且恰好覆盖 `exports`；一旦有任一工作包声明契约，其他工作包不得缺失；
    - 参数名、返回字段名、错误码不得重复；
    - 同一导出符号不得在多个工作包重复声明（必须由唯一模块导出）。
  - 契约大小上限从 16KB 提高到 24KB，容纳完整接口签名。
- `backend/planning/pm/staged.py`：契约阶段提示词要求生成 `export_contracts`，并补充模型校验错误字段路径。
- `backend/execution/real_runtime.py`：执行契约指导明确要求按 `export_contracts` 实现导出函数的参数名顺序、返回字段与错误码。

### 3. 节点提交期静态签名检查
- `backend/execution/contract_check.py`
  - 本模块导出的函数符号若在本地产物中定义，必须匹配契约声明的参数名与顺序（`CONTRACT_INTERFACE_SIGNATURE`）；
  - 函数/类导出类型不一致会被拦截；
  - 保留并强化原有重复建表、重复导出其他模块符号、时间格式检查。

### 4. 宿主自动生成并执行跨模块契约测试
- 新增 `backend/execution/contract_verify.py`
  - 根据冻结契约和 IR 中工作包实际 Python 产物生成 `verification/test_module_contracts.py`；
  - 静态解析（AST）验证：文件存在、导出符号在所属工作包只定义一次、函数参数名/顺序一致、导出符号跨工作包全局唯一；
  - 兼容没有 `export_contracts` 的历史契约，仍检查导出符号存在性与归属；
  - 生成的测试文件进入组装归档并参与冷启动复验，失败证据进入既有返工闭环。
- `backend/execution/service.py`
  - 组装验证阶段调用契约测试，进度事件 `assembly.contract.completed`，验收记录 origin=`CONTRACT`，组装事件载荷记录契约检查结果；
  - 契约测试结果计入宿主通过判定与验证代理归因，并写入归档路径参与冷验证。

### 5. 增量重规划保持契约一致
- `backend/planning/incremental.py`
  - 增量重规划模型输入加入冻结的 `engineering_contract`，系统提示要求沿用数据表、字段、API、状态、模块导出与 `export_contracts`，不得另建表、另定状态或重复导出。

### 6. 使用文档与测试
- `docs/usage.md` 补充多模块契约、跨模块契约测试与增量约束说明。
- 新增/更新测试：
  - `tests/test_module_collaboration.py`：生成契约测试并运行，覆盖正常通过、缺失导出、参数名不符、同包重复定义、历史契约兼容、无契约跳过；
  - `tests/test_engineering_contract.py`：契约覆盖/重复参数/跨包重复导出/节点签名检查；
  - `tests/test_staged_planning.py`：冻结契约包含 `export_contracts`，每个任务节点准确归属对应工作包；
  - `tests/test_incremental_planning.py`：增量重规划输入携带冻结契约。

## 验证结果

- 核心组合测试（多模块协同、工程契约、前端设计、工作流编译、执行修复）：**105 passed**
- 分阶段契约冻结集成测试：单独运行通过
- 增量重规划核心用例（含契约上下文断言）：单独运行通过
- 编译检查：所有改动模块通过

已知环境问题（与改动前基线一致）：Windows 下 SQLite 偶发 `attempt to write a readonly database` 导致部分整套测试随机失败，单独复跑通过；`tests/test_real_execution_runtime.py` 8 项既有失败与历史 `execution-preparation.schema.json` 缺少 `target_path` 基线失败未在本次范围内修改。

## 未完成 / 后续可继续

1. 尚未实现契约变更的自动重生成与影响分析（当前增量重规划沿用冻结契约；契约变化需要新计划或后续专门契约升级流程）。
2. 尚未实现工作包级动态并行度与大规模分层规划（当前并行度上限仍为 2）。
3. 契约测试目前覆盖导出符号、归属、唯一性与函数参数签名，不执行函数业务行为；行为验证仍由冻结验收用例、独立验证代理与返工闭环承担。
4. 共享公共层/重复工具函数治理与冲突自动合并仍未实现。
