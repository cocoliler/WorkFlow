# AUTO-GENERATED FILE — DO NOT EDIT.
# 真源：SE-lib `tech/flowstudio_contracts/node_registry.py`
# 重新生成：python tech/scripts/export_workflow_contracts.py --target <目录>

"""节点类型注册中心（P1）：规划、画布、校验与执行共享同一份节点定义。

节点类型注册与能力资源注册分开：这里只登记"有什么节点、端口和配置"，
模型/工具/Agent 以稳定引用和非敏感元数据登记，凭证不得进入工作流 JSON。
"""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import Field, model_validator

from .base import BodyText, Identifier, ShortText, StrictModel, enum_value
from .workflow_nodes import ExecutionSupport, NodeType

_SENSITIVE_MARKERS: Final[tuple[str, ...]] = ("key", "token", "secret", "password", "credential")


class NodeSpec(StrictModel):
    """一种节点类型的完整声明；校验器与前端节点选择器都从这里读取。"""

    type: enum_value(NodeType)
    display_name: ShortText
    category: Identifier
    description: BodyText
    icon_key: Identifier
    config_schema: dict[str, Any]
    input_ports: list[Identifier]
    output_ports: list[Identifier]
    default_config: dict[str, Any] = Field(default_factory=dict)
    validation_rules: list[BodyText] = Field(default_factory=list)
    execution_support: enum_value(ExecutionSupport)


class CapabilityRef(StrictModel):
    """能力资源：模型、工具、Agent 或知识库的稳定引用，只携带非敏感元数据。"""

    ref: Identifier
    kind: Literal["model", "tool", "agent", "knowledge"]
    label: ShortText
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _no_secrets(self) -> CapabilityRef:
        offenders = [name for name in self.metadata if any(marker in name.lower() for marker in _SENSITIVE_MARKERS)]
        if offenders:
            raise ValueError(f"能力资源不得携带凭证字段：{sorted(offenders)}")
        return self


class CapabilityRegistry:
    """进程内能力登记表；只保存引用与元数据，执行期凭证由运行侧解析。"""

    def __init__(self, entries: list[CapabilityRef] | None = None) -> None:
        self._entries: dict[tuple[str, str], CapabilityRef] = {}
        for entry in entries or []:
            self.register(entry)

    def register(self, entry: CapabilityRef) -> None:
        self._entries[(entry.kind, entry.ref)] = entry

    def get(self, kind: str, ref: str) -> CapabilityRef | None:
        return self._entries.get((kind, ref))

    def list(self, kind: str | None = None) -> list[CapabilityRef]:
        return [entry for (entry_kind, _), entry in sorted(self._entries.items())
                if kind is None or entry_kind == kind]


def _spec(
    node_type: NodeType,
    display_name: str,
    category: str,
    description: str,
    icon_key: str,
    *,
    input_ports: list[str],
    output_ports: list[str],
    required: list[str],
    properties: dict[str, Any] | None = None,
    default_config: dict[str, Any] | None = None,
    rules: list[str] | None = None,
    support: ExecutionSupport = ExecutionSupport.DECLARED,
) -> NodeSpec:
    return NodeSpec(
        type=node_type,
        display_name=display_name,
        category=category,
        description=description,
        icon_key=icon_key,
        config_schema={"type": "object", "required": required, "properties": properties or {}},
        input_ports=input_ports,
        output_ports=output_ports,
        default_config=default_config or {},
        validation_rules=rules or [],
        execution_support=support,
    )


NODE_SPECS: Final[dict[NodeType, NodeSpec]] = {
    NodeType.START: _spec(
        NodeType.START, "开始", "control", "工作流入口、全局变量与项目输入", "play",
        input_ports=[], output_ports=["out"], required=[],
        properties={"inputs": {"type": "array"}},
        default_config={"inputs": []}, rules=["有且只有一个 start 节点"],
        support=ExecutionSupport.BUILTIN,
    ),
    NodeType.TASK: _spec(
        NodeType.TASK, "工程任务", "operation", "通用软件工程任务，兼容现有 Task 模型", "check-square",
        input_ports=["in"], output_ports=["result"],
        required=["description", "assigned_role", "priority", "deliverables", "acceptance_criteria"],
        properties={"description": {"type": "string"}, "assigned_role": {"type": "string"},
                    "priority": {"enum": ["high", "medium", "low"]},
                    "deliverables": {"type": "array"}, "acceptance_criteria": {"type": "array"}},
        default_config={"deliverables": [], "acceptance_criteria": []},
        rules=["需求追溯与验收条件不可为空", "assigned_role 只是建议角色，不是真实执行器"],
    ),
    NodeType.LLM: _spec(
        NodeType.LLM, "LLM", "intelligent", "单次或明确限定的模型推理，不自主选择工具", "sparkles",
        input_ports=["in"], output_ports=["text"], required=["model_ref", "prompt_template"],
        properties={"model_ref": {"type": "string"}, "system_prompt": {"type": "string"},
                    "prompt_template": {"type": "string"}, "output_schema": {"type": "object"},
                    "generation_parameters": {"type": "object"}, "timeout_s": {"type": "number"}},
        default_config={"system_prompt": "", "generation_parameters": {}},
        rules=["model_ref 必须指向已登记模型"],
    ),
    NodeType.AGENT: _spec(
        NodeType.AGENT, "Agent", "intelligent", "多步自主决策与工具使用", "robot",
        input_ports=["in"], output_ports=["result"], required=["agent_ref", "instruction"],
        properties={"agent_ref": {"type": "string"}, "model_ref": {"type": "string"},
                    "instruction": {"type": "string"}, "tool_refs": {"type": "array"},
                    "max_iterations": {"type": "integer"}, "token_budget": {"type": "integer"},
                    "timeout_s": {"type": "number"}, "permission_policy": {"type": "array"},
                    "expected_outputs": {"type": "array"}},
        default_config={"tool_refs": [], "max_iterations": 10},
        rules=["工具只能引用已登记能力", "权限与预算必须显式声明", "工具挂载不参与拓扑排序"],
    ),
    NodeType.MULTI_AGENT: _spec(
        NodeType.MULTI_AGENT, "多 Agent", "intelligent", "由协调者把目标分派给一组已登记 Agent", "users",
        input_ports=["in"], output_ports=["result"], required=["instruction", "agent_refs"],
        properties={"instruction": {"type": "string"},
                    "agent_refs": {"type": "array", "items": {"type": "string"}},
                    "coordinator_ref": {"type": "string"}, "max_rounds": {"type": "integer"},
                    "token_budget": {"type": "integer"},
                    "expected_outputs": {"type": "array", "items": {"type": "string"}}},
        default_config={"agent_refs": [], "max_rounds": 3},
        rules=["agent_refs 至少要有一个已登记 Agent", "轮次与预算必须有上限"],
    ),
    NodeType.TOOL: _spec(
        NodeType.TOOL, "工具", "operation", "调用已登记的确定性工具", "wrench",
        input_ports=["in"], output_ports=["data"], required=["tool_ref"],
        properties={"tool_ref": {"type": "string"}, "argument_bindings": {"type": "object"},
                    "output_schema": {"type": "object"}, "timeout_s": {"type": "number"},
                    "retry_policy": {"type": "object"}},
        default_config={"argument_bindings": {}},
        rules=["不允许以任意字符串调用未登记工具"],
    ),
    NodeType.KNOWLEDGE_RETRIEVAL: _spec(
        NodeType.KNOWLEDGE_RETRIEVAL, "知识检索", "operation", "按查询模板从已登记知识库取回片段", "book",
        input_ports=["in"], output_ports=["data"], required=["knowledge_ref", "query_template"],
        properties={"knowledge_ref": {"type": "string"}, "query_template": {"type": "string"},
                    "top_k": {"type": "integer"}, "output_schema": {"type": "object"},
                    "timeout_s": {"type": "number"}},
        default_config={"top_k": 5},
        rules=["knowledge_ref 必须指向已登记知识库能力", "top_k 有上限，避免一次取回过多内容"],
    ),
    NodeType.CODE: _spec(
        NodeType.CODE, "代码", "operation", "在执行器沙箱里执行受控代码", "code",
        input_ports=["in"], output_ports=["result"], required=["language", "source"],
        properties={"language": {"enum": ["python", "javascript"]}, "source": {"type": "string"},
                    "timeout_s": {"type": "number"}},
        rules=["代码只在执行器沙箱内执行", "源码不写凭证", "超时与权限由执行策略约束"],
    ),
    NodeType.HTTP: _spec(
        NodeType.HTTP, "HTTP 请求", "operation", "调用外部 API 并取回响应", "globe",
        input_ports=["in"], output_ports=["result"], required=["method", "url"],
        properties={"method": {"enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]}, "url": {"type": "string"},
                    "headers": {"type": "object"}, "body_template": {"type": "string"},
                    "timeout_s": {"type": "number"}},
        rules=["鉴权信息不写进工作流", "只允许声明过的方法", "请求体用模板引用上游字段"],
    ),
    NodeType.CONDITION: _spec(
        NodeType.CONDITION, "条件分支", "control", "受限条件表达式与分支路由", "git-branch",
        input_ports=["in"], output_ports=["true", "false"], required=["expression"],
        properties={"expression": {"type": "string"}, "label": {"type": "string"}},
        rules=["不得使用不受控表达式求值", "true/false 两个分支都要有出口"],
        support=ExecutionSupport.BUILTIN,
    ),
    NodeType.HUMAN: _spec(
        NodeType.HUMAN, "人工节点", "control", "人工审核、确认或输入", "user-check",
        input_ports=["in"], output_ports=["approved", "rejected"], required=["prompt"],
        properties={"prompt": {"type": "string"}, "options": {"type": "array"}},
        rules=["通过和拒绝都要有后续路径"], support=ExecutionSupport.BUILTIN,
    ),
    NodeType.MERGE: _spec(
        NodeType.MERGE, "汇合", "control", "汇合并行分支结果", "merge",
        input_ports=["in"], output_ports=["merged"], required=["strategy"],
        properties={"strategy": {"enum": ["all", "any", "first_success"]}},
        default_config={"strategy": "all"},
        rules=["策略需说明成功、失败与跳过分支的处理方式"], support=ExecutionSupport.BUILTIN,
    ),
    NodeType.LOOP: _spec(
        NodeType.LOOP, "循环", "control", "有界迭代一个模块，不引入回边", "repeat",
        input_ports=["in"], output_ports=["result"], required=["module_id"],
        properties={"module_id": {"type": "string"},
                    "mode": {"enum": ["times", "for_each"]},
                    "iterations": {"type": "integer", "minimum": 1, "maximum": 50},
                    "item_field": {"type": "string"}},
        default_config={"mode": "times", "iterations": 3},
        rules=["循环体必须是已存在的模块", "轮次上限 1–50", "for_each 必须声明 item_field"],
        support=ExecutionSupport.BUILTIN,
    ),
    NodeType.SUBFLOW: _spec(
        NodeType.SUBFLOW, "模块", "control", "折叠的子工作流入口，点击展开查看模块内部节点", "boxes",
        input_ports=["in"], output_ports=["result"], required=["module_id", "name"],
        properties={"module_id": {"type": "string"}, "name": {"type": "string"},
                    "summary": {"type": "string"}, "task_count": {"type": "integer"}},
        default_config={"summary": "", "task_count": 0},
        rules=["module_id 必须指向工作流 modules 中已存在的模块", "模块只允许一层，内部不得再嵌模块"],
        support=ExecutionSupport.BUILTIN,
    ),
    NodeType.END: _spec(
        NodeType.END, "结束", "control", "工作流出口与交付物映射", "flag",
        input_ports=["in"], output_ports=[], required=[],
        properties={"outputs": {"type": "array"}},
        default_config={"outputs": []}, rules=["所有执行路径都能到达 end"],
        support=ExecutionSupport.BUILTIN,
    ),
}


class NodeRegistryDocument(StrictModel):
    """一次下发给规划器与画布的完整注册表；不含任何凭证。"""

    schema_version: Literal["1.0"] = "1.0"
    nodes: list[NodeSpec]
    resources: list[CapabilityRef] = Field(default_factory=list)


def registry_document(capabilities: CapabilityRegistry | None = None) -> NodeRegistryDocument:
    return NodeRegistryDocument(nodes=[NODE_SPECS[key] for key in NodeType],
                                resources=capabilities.list() if capabilities else [])


def node_spec(node_type: NodeType | str) -> NodeSpec | None:
    try:
        return NODE_SPECS[NodeType(node_type)]
    except (KeyError, ValueError):
        return None


def specs_for(category: str) -> list[NodeSpec]:
    return [spec for spec in NODE_SPECS.values() if spec.category == category]


__all__ = [
    "CapabilityRef",
    "CapabilityRegistry",
    "NODE_SPECS",
    "NodeSpec",
    "node_spec",
    "specs_for",
]
