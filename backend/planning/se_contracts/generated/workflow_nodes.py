# AUTO-GENERATED FILE — DO NOT EDIT.
# 真源：SE-lib `tech/flowstudio_contracts/workflow_nodes.py`
# 重新生成：python tech/scripts/export_workflow_contracts.py --target <目录>

"""工作流定义契约（P1）：多类型节点、三类关系与校验报告。

设计边界：

* 本模块只约束"形状与命名"。节点唯一性、端口存在性、环检测属于确定性校验器；
* 控制边（ControlEdge）、数据绑定（DataBinding）、资源绑定（ResourceBinding）三类
  关系分开表达，资源挂载不参与拓扑，也不隐式授予权限；
* 旧任务通过 `task_refs` / `requirement_refs` 引用，保留原 ID、依赖、验收与交付物，
  不在这里猜测一个普通任务应该变成 Agent 或 LLM。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Final, Literal, Union

from pydantic import Field, model_validator

from .base import (
    BodyText,
    Identifier,
    LongText,
    RationaleText,
    RawText,
    ShortText,
    StrictModel,
    Uuid,
    enum_value,
    sha256_hex,
    text,
)
from .constants import (
    MAX_EDGES,
    MAX_ISSUE_REFS,
    MAX_TASK_DELIVERABLES,
    MAX_TASK_REQUIREMENT_REFS,
    MAX_TASKS,
)
from .validation import Coverage, Issue, IssueSeverity
from .tasks import Deliverable, TaskPriority

WORKFLOW_SCHEMA_VERSION = "1.0"


class NodeType(StrEnum):
    START = "start"
    TASK = "task"
    LLM = "llm"
    AGENT = "agent"
    MULTI_AGENT = "multi_agent"
    TOOL = "tool"
    KNOWLEDGE_RETRIEVAL = "knowledge_retrieval"
    CODE = "code"
    HTTP = "http"
    CONDITION = "condition"
    HUMAN = "human"
    MERGE = "merge"
    LOOP = "loop"
    SUBFLOW = "subflow"
    END = "end"


class WorkflowType(StrEnum):
    """构建期主线与运行期视图；类型由创建请求显式选择，并参与 workflow_id 身份。"""

    SOFTWARE_DEVELOPMENT = "software_development"
    APPLICATION_RUNTIME = "application_runtime"


class ExecutionSupport(StrEnum):
    """builtin 由编排器直接处理；declared 需要第三部分接真实执行器；unsupported 仅占位。"""

    BUILTIN = "builtin"
    DECLARED = "declared"
    UNSUPPORTED = "unsupported"


class MergeStrategy(StrEnum):
    ALL = "all"
    ANY = "any"
    FIRST_SUCCESS = "first_success"


class LoopMode(StrEnum):
    """有界迭代的两种驱动方式：固定次数，或按输入集合逐项执行。"""

    TIMES = "times"
    FOR_EACH = "for_each"


class Port(StrictModel):
    port: Identifier
    fields: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    # 字段类型是可选注解：字段名 → 类型（见 constants.FIELD_TYPES）。
    # 只有上下游都声明了类型，校验器才比较两者是否相容；缺省表示不约束。
    field_types: dict[str, Identifier] = Field(default_factory=dict)


class ExecutionPolicy(StrictModel):
    """节点级执行策略；预算与权限显式声明，不从结构推断。"""

    timeout_s: Annotated[float, Field(gt=0)] | None = None
    retry: Annotated[int, Field(ge=0, le=5)] = 0
    permission: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    budget_tokens: Annotated[int, Field(gt=0)] | None = None


class WorkflowInput(StrictModel):
    id: Identifier
    name: ShortText
    kind: Literal["spec_revision", "parameter"]
    required: bool = True


class WorkflowOutput(StrictModel):
    id: Identifier
    name: ShortText
    source_node_id: Identifier
    source_field: Identifier


class StartConfig(StrictModel):
    inputs: Annotated[list[WorkflowInput], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)


class TaskConfig(StrictModel):
    """兼容现有 Task 的工程语义；assigned_role 只是建议角色，不等于真实执行器。"""

    description: LongText
    assigned_role: Identifier
    priority: enum_value(TaskPriority)
    deliverables: Annotated[list[Deliverable], Field(min_length=1, max_length=MAX_TASK_DELIVERABLES)]
    acceptance_criteria: Annotated[list[BodyText], Field(min_length=1, max_length=MAX_TASK_DELIVERABLES)]


class LLMConfig(StrictModel):
    """单次或明确限定的模型推理，不承担自主工具选择。"""

    model_ref: Identifier
    system_prompt: RawText = ""
    prompt_template: BodyText
    output_schema: dict[str, Any] | None = None
    generation_parameters: dict[str, Any] = Field(default_factory=dict)
    timeout_s: Annotated[float, Field(gt=0)] | None = None


class AgentConfig(StrictModel):
    """多步自主决策的声明；本阶段不实现 Agent Runtime，只保留执行契约。"""

    agent_ref: Identifier
    model_ref: Identifier | None = None
    instruction: BodyText
    tool_refs: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    max_iterations: Annotated[int, Field(ge=1, le=50)] = 10
    token_budget: Annotated[int, Field(gt=0)] | None = None
    timeout_s: Annotated[float, Field(gt=0)] | None = None
    permission_policy: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    expected_outputs: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)


class MultiAgentConfig(StrictModel):
    """多角色协同任务：由协调者把目标分派给一组已登记 Agent。

    本阶段只定义执行契约；实际调度、轮次与预算约束由第三部分执行器负责。
    """

    instruction: BodyText
    agent_refs: Annotated[list[Identifier], Field(min_length=1, max_length=MAX_ISSUE_REFS)]
    coordinator_ref: Identifier | None = None
    max_rounds: Annotated[int, Field(ge=1, le=20)] = 3
    token_budget: Annotated[int, Field(gt=0)] | None = None
    expected_outputs: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)


class ToolConfig(StrictModel):
    """确定性工具调用；tool_ref 必须指向注册中心里的能力。"""

    tool_ref: Identifier
    argument_bindings: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    timeout_s: Annotated[float, Field(gt=0)] | None = None
    retry_policy: dict[str, Any] | None = None


class KnowledgeRetrievalConfig(StrictModel):
    """知识库检索：只声明检索目标、查询模板与返回条数。

    知识库本身通过稳定引用指向已登记能力；凭证与索引细节不写进工作流 JSON。
    """

    knowledge_ref: Identifier
    query_template: BodyText
    top_k: Annotated[int, Field(ge=1, le=50)] = 5
    output_schema: dict[str, Any] | None = None
    timeout_s: Annotated[float, Field(gt=0)] | None = None


class CodeConfig(StrictModel):
    """受控代码执行：只登记语言与源码，执行由执行器在沙箱内完成。

    这里只声明"跑什么"，不引入插件框架；源码不进入工作流 JSON 的凭证面，
    超时与权限仍由节点执行策略约束。
    """

    language: Literal["python", "javascript"]
    source: BodyText
    timeout_s: Annotated[float, Field(gt=0)] | None = None


class HttpConfig(StrictModel):
    """调用外部 API：方法、地址与模板化请求体。

    凭证不写进工作流：需要鉴权时由执行器按引用解析，
    这里只声明结构与超时。
    """

    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    url: BodyText
    headers: dict[str, ShortText] = Field(default_factory=dict)
    body_template: BodyText | None = None
    timeout_s: Annotated[float, Field(gt=0)] | None = None


class ConditionConfig(StrictModel):
    """受限条件表达式；校验器拒绝不支持的写法，不执行任何用户或模型生成的代码。"""

    expression: text(1, 500)
    label: ShortText | None = None


class HumanConfig(StrictModel):
    prompt: BodyText
    options: Annotated[list[ShortText], Field(max_length=10)] = Field(default_factory=list)


class MergeConfig(StrictModel):
    strategy: enum_value(MergeStrategy)


class LoopConfig(StrictModel):
    """有界循环：循环体是一个模块，节点自身不产生回边。

    `times` 按固定次数执行；`for_each` 从输入字段读取集合逐项执行。
    轮次上限与模块引用由校验器检查，实际调度属于第三部分执行器。
    """

    module_id: Identifier
    mode: enum_value(LoopMode) = LoopMode.TIMES
    iterations: Annotated[int, Field(ge=1, le=50)] = 3
    item_field: ShortText | None = None


class EndConfig(StrictModel):
    outputs: Annotated[list[WorkflowOutput], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)


class SubflowConfig(StrictModel):
    """主工作流里的模块入口；展开后是 `WorkflowDefinition.modules` 中的子工作流。"""

    module_id: Identifier
    name: ShortText
    summary: RationaleText = ""
    task_count: Annotated[int, Field(ge=0)] = 0


class _NodeBase(StrictModel):
    node_id: Identifier
    type: NodeType
    name: ShortText
    task_refs: Annotated[list[Identifier], Field(max_length=MAX_TASKS)] = Field(default_factory=list)
    requirement_refs: Annotated[list[Identifier], Field(max_length=MAX_TASK_REQUIREMENT_REFS)] = Field(default_factory=list)
    inputs: Annotated[list[Port], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    outputs: Annotated[list[Port], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    # 锁定是节点级编辑保护：画布上不可拖动/删除，检查器不可改配置，补丁也不能改。
    locked: bool = False
    # 字段级保护：AI 补丁不能改这些字段；`name`、`config` 或 `config.<key>`。
    locked_fields: Annotated[list[ShortText], Field(max_length=64)] = Field(default_factory=list)


class StartNode(_NodeBase):
    type: Literal[NodeType.START] = NodeType.START
    config: StartConfig


class TaskNode(_NodeBase):
    type: Literal[NodeType.TASK] = NodeType.TASK
    config: TaskConfig


class LLMNode(_NodeBase):
    type: Literal[NodeType.LLM] = NodeType.LLM
    config: LLMConfig


class AgentNode(_NodeBase):
    type: Literal[NodeType.AGENT] = NodeType.AGENT
    config: AgentConfig


class MultiAgentNode(_NodeBase):
    type: Literal[NodeType.MULTI_AGENT] = NodeType.MULTI_AGENT
    config: MultiAgentConfig


class ToolNode(_NodeBase):
    type: Literal[NodeType.TOOL] = NodeType.TOOL
    config: ToolConfig


class KnowledgeRetrievalNode(_NodeBase):
    type: Literal[NodeType.KNOWLEDGE_RETRIEVAL] = NodeType.KNOWLEDGE_RETRIEVAL
    config: KnowledgeRetrievalConfig


class CodeNode(_NodeBase):
    type: Literal[NodeType.CODE] = NodeType.CODE
    config: CodeConfig


class HttpNode(_NodeBase):
    type: Literal[NodeType.HTTP] = NodeType.HTTP
    config: HttpConfig


class ConditionNode(_NodeBase):
    type: Literal[NodeType.CONDITION] = NodeType.CONDITION
    config: ConditionConfig


class HumanNode(_NodeBase):
    type: Literal[NodeType.HUMAN] = NodeType.HUMAN
    config: HumanConfig


class MergeNode(_NodeBase):
    type: Literal[NodeType.MERGE] = NodeType.MERGE
    config: MergeConfig


class LoopNode(_NodeBase):
    """有界循环节点：循环体引用 `modules` 中的一个模块，不是图上的回边。"""

    type: Literal[NodeType.LOOP] = NodeType.LOOP
    config: LoopConfig


class SubflowNode(_NodeBase):
    """模块折叠节点：主画布上是单个节点，点击后展开对应子工作流。"""

    type: Literal[NodeType.SUBFLOW] = NodeType.SUBFLOW
    config: SubflowConfig


class EndNode(_NodeBase):
    type: Literal[NodeType.END] = NodeType.END
    config: EndConfig


WorkflowNode = Annotated[
    Union[StartNode, TaskNode, LLMNode, AgentNode, MultiAgentNode, ToolNode, KnowledgeRetrievalNode,
          CodeNode, HttpNode, ConditionNode, HumanNode, MergeNode, LoopNode, SubflowNode, EndNode],
    Field(discriminator="type"),
]

NODE_MODELS: dict[NodeType, type[_NodeBase]] = {
    NodeType.START: StartNode,
    NodeType.TASK: TaskNode,
    NodeType.LLM: LLMNode,
    NodeType.AGENT: AgentNode,
    NodeType.MULTI_AGENT: MultiAgentNode,
    NodeType.TOOL: ToolNode,
    NodeType.KNOWLEDGE_RETRIEVAL: KnowledgeRetrievalNode,
    NodeType.CODE: CodeNode,
    NodeType.HTTP: HttpNode,
    NodeType.CONDITION: ConditionNode,
    NodeType.HUMAN: HumanNode,
    NodeType.MERGE: MergeNode,
    NodeType.LOOP: LoopNode,
    NodeType.SUBFLOW: SubflowNode,
    NodeType.END: EndNode,
}


class ControlEdge(StrictModel):
    """执行顺序与控制流；source_port/target_port 必须出现在节点注册的端口里。"""

    source_node_id: Identifier
    target_node_id: Identifier
    source_port: Identifier
    target_port: Identifier


class NodeOutputSource(StrictModel):
    kind: Literal["node_output"] = "node_output"
    node_id: Identifier
    field: Identifier


class SpecFieldSource(StrictModel):
    kind: Literal["spec_field"] = "spec_field"
    pointer: text(1, 200)


class WorkflowInputSource(StrictModel):
    kind: Literal["workflow_input"] = "workflow_input"
    input_id: Identifier


class ConstantSource(StrictModel):
    kind: Literal["constant"] = "constant"
    value: RawText


DataSourceRef = Annotated[
    Union[NodeOutputSource, SpecFieldSource, WorkflowInputSource, ConstantSource],
    Field(discriminator="kind"),
]


class DataTarget(StrictModel):
    node_id: Identifier
    field: Identifier


class DataBinding(StrictModel):
    """数据传递：上游产物 → 下游输入字段；不参与拓扑排序。"""

    binding_id: Identifier
    source: DataSourceRef
    target: DataTarget


class ResourceBinding(StrictModel):
    """模型、工具、Agent 或知识库能力挂载；不参与拓扑，也不隐式授予权限。"""

    binding_id: Identifier
    node_id: Identifier
    kind: Literal["model", "tool", "agent", "knowledge"]
    ref: Identifier


class WorkflowModule(StrictModel):
    """主工作流上的一个模块（子工作流）。

    模块自带 start/end 与内部依赖，画布点击 `subflow` 节点即可下钻查看；
    P1 只允许一层模块，模块内部再嵌模块由校验器拒绝，避免一次展开成上百个节点。
    """

    module_id: Identifier
    name: ShortText
    summary: RationaleText = ""
    nodes: Annotated[list[WorkflowNode], Field(min_length=1, max_length=MAX_TASKS)]
    edges: Annotated[list[ControlEdge], Field(max_length=MAX_EDGES)]
    data_bindings: Annotated[list[DataBinding], Field(max_length=MAX_EDGES)] = Field(default_factory=list)
    resource_bindings: Annotated[list[ResourceBinding], Field(max_length=MAX_EDGES)] = Field(default_factory=list)
    task_refs: Annotated[list[Identifier], Field(max_length=MAX_TASKS)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> WorkflowModule:
        node_ids = [node.node_id for node in self.nodes]
        repeated = {item for item in node_ids if node_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"模块 {self.module_id} 的 node_id 重复：{sorted(repeated)}")
        binding_ids = [item.binding_id for item in (*self.data_bindings, *self.resource_bindings)]
        repeated = {item for item in binding_ids if binding_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"模块 {self.module_id} 的 binding_id 重复：{sorted(repeated)}")
        return self


class WorkflowDefinition(StrictModel):
    """工作流草稿或冻结版本；业务内容与画布布局分开保存。"""

    workflow_id: Uuid
    schema_version: Literal["1.0"] = WORKFLOW_SCHEMA_VERSION
    project_id: Uuid | None = None
    spec_revision_id: Uuid | None = None
    plan_revision_id: Uuid | None = None
    workflow_type: enum_value(WorkflowType)
    nodes: Annotated[list[WorkflowNode], Field(min_length=1, max_length=MAX_TASKS)]
    edges: Annotated[list[ControlEdge], Field(max_length=MAX_EDGES)]
    data_bindings: Annotated[list[DataBinding], Field(max_length=MAX_EDGES)] = Field(default_factory=list)
    resource_bindings: Annotated[list[ResourceBinding], Field(max_length=MAX_EDGES)] = Field(default_factory=list)
    modules: Annotated[list[WorkflowModule], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    inputs: Annotated[list[WorkflowInput], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    outputs: Annotated[list[WorkflowOutput], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    execution_policy: dict[str, Any] = Field(default_factory=dict)
    revision: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def _unique_local_ids(self) -> WorkflowDefinition:
        node_ids = [node.node_id for node in self.nodes]
        repeated = {item for item in node_ids if node_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"node_id 存在重复：{sorted(repeated)}")
        binding_ids = [item.binding_id for item in (*self.data_bindings, *self.resource_bindings)]
        repeated = {item for item in binding_ids if binding_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"binding_id 存在重复：{sorted(repeated)}")
        module_ids = [module.module_id for module in self.modules]
        repeated = {item for item in module_ids if module_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"module_id 存在重复：{sorted(repeated)}")
        referenced = [node.config.module_id for node in self.nodes if node.type is NodeType.SUBFLOW]
        missing = sorted(set(referenced) - set(module_ids))
        if missing:
            raise ValueError(f"subflow 节点引用了不存在的模块：{missing}")
        return self


# 身份与版本字段不参与内容哈希：同一份图换个 id 或升一次 revision 仍是同一份内容
WORKFLOW_IDENTITY_FIELDS: Final[tuple[str, ...]] = (
    "workflow_id",
    "revision",
    "schema_version",
    "project_id",
    "spec_revision_id",
    "plan_revision_id",
)


def workflow_hash(definition: WorkflowDefinition) -> str:
    """业务内容指纹：节点、边、绑定、模块、输入输出与执行策略的规范化哈希。

    身份与版本字段不参与，画布布局另行存放，因此"内容没变"和"存过一次"是两件事。
    两端仓库共用这一个实现，版本哈希才可比。
    """

    payload = definition.model_dump(mode="json", by_alias=True)
    for field in WORKFLOW_IDENTITY_FIELDS:
        payload.pop(field, None)
    return sha256_hex(payload)


class WorkflowReadiness(StrictModel):
    """三态：结构有效 → 配置完整 → 执行就绪；后者是前者的必要条件。"""

    structure_valid: bool
    config_complete: bool
    execution_ready: bool

    @model_validator(mode="after")
    def _monotonic(self) -> WorkflowReadiness:
        if self.execution_ready and not self.config_complete:
            raise ValueError("execution_ready 必须同时满足 config_complete")
        if self.config_complete and not self.structure_valid:
            raise ValueError("config_complete 必须同时满足 structure_valid")
        return self


class WorkflowValidationReport(StrictModel):
    """工作流校验报告：valid 仅表示没有硬错误，执行就绪单独表达。"""

    valid: bool
    errors: list[Issue]
    warnings: list[Issue]
    readiness: WorkflowReadiness
    coverage: Coverage
    rules_version: Literal["1.0"]
    input_hash: text(1, 64)

    @model_validator(mode="after")
    def _consistent(self) -> WorkflowValidationReport:
        if self.valid != (not self.errors):
            raise ValueError("valid 必须等于 errors 为空")
        if any(item.severity is not IssueSeverity.ERROR for item in self.errors):
            raise ValueError("errors 只能包含 error 级缺陷")
        if any(item.severity is not IssueSeverity.WARNING for item in self.warnings):
            raise ValueError("warnings 只能包含 warning 级缺陷")
        return self


__all__ = [
    "AgentConfig",
    "AgentNode",
    "CodeConfig",
    "CodeNode",
    "ConditionConfig",
    "ConditionNode",
    "ConstantSource",
    "ControlEdge",
    "DataBinding",
    "DataSourceRef",
    "DataTarget",
    "EndConfig",
    "EndNode",
    "ExecutionPolicy",
    "ExecutionSupport",
    "HttpConfig",
    "HttpNode",
    "HumanConfig",
    "HumanNode",
    "KnowledgeRetrievalConfig",
    "KnowledgeRetrievalNode",
    "LLMConfig",
    "LLMNode",
    "LoopConfig",
    "LoopMode",
    "LoopNode",
    "MergeConfig",
    "MergeNode",
    "MergeStrategy",
    "MultiAgentConfig",
    "MultiAgentNode",
    "NODE_MODELS",
    "NodeOutputSource",
    "NodeType",
    "Port",
    "ResourceBinding",
    "SpecFieldSource",
    "StartConfig",
    "StartNode",
    "SubflowConfig",
    "SubflowNode",
    "TaskConfig",
    "TaskNode",
    "ToolConfig",
    "ToolNode",
    "WORKFLOW_IDENTITY_FIELDS",
    "WORKFLOW_SCHEMA_VERSION",
    "WorkflowDefinition",
    "WorkflowInput",
    "WorkflowInputSource",
    "WorkflowModule",
    "WorkflowNode",
    "WorkflowOutput",
    "WorkflowReadiness",
    "WorkflowType",
    "WorkflowValidationReport",
    "workflow_hash",
]
