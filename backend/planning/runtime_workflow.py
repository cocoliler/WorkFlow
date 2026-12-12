"""从签收业务流程和显式架构声明编译运行期设计图。"""

from dataclasses import dataclass
from typing import Any

from pydantic import Field, ValidationError

from backend.discussions.errors import ApiError
from .se_contracts.generated import NODE_SPECS, NodeType, WorkflowType
from .se_contracts.generated.base import Identifier, StrictModel, canonical_json, enum_value
from .se_contracts.generated.workflow_nodes import (
    NODE_MODELS, ControlEdge, DataBinding, DataTarget, EndConfig, EndNode, NodeOutputSource, Port,
    StartConfig, StartNode, WorkflowDefinition, WorkflowInput, WorkflowInputSource, WorkflowOutput,
)
from .workflow_node_policy import LINEAR_RUNTIME_NODES

RUNTIME_DESIGN_VERSION = "signed-runtime-1"
_DECLARATION_KEY = "runtime_workflows"


class RuntimeInputBinding(StrictModel):
    field: Identifier
    source_step_id: Identifier | None = None
    source_field: Identifier


class RuntimeStep(StrictModel):
    step_id: Identifier
    type: enum_value(NodeType)
    config: dict[str, Any]
    inputs: list[RuntimeInputBinding] = Field(default_factory=list, max_length=32)
    output_fields: list[Identifier] = Field(default_factory=list, max_length=32)


class RuntimeDeclaration(StrictModel):
    flow_id: Identifier
    parameters: list[WorkflowInput] = Field(default_factory=list, max_length=32)
    steps: list[RuntimeStep] = Field(min_length=1, max_length=98)


@dataclass(frozen=True)
class RuntimeSource:
    flows: dict
    declarations: dict
    modules: dict
    design_package_hash: str

    @classmethod
    def from_context(cls, context):
        package = context.package
        if package is None:
            return cls({}, {}, {}, "")
        design = package["design"]
        flows = {flow["id"]: flow for flow in design.get("business_flows", ())}
        modules = {module["id"]: module for module in package["modules"]}
        values = design.get("custom_sections", {}).get(_DECLARATION_KEY, [])
        values = [(value, _DECLARATION_KEY) for value in ([values] if isinstance(values, str) else values)]
        values.extend(
            (item["conclusion"], item["id"]) for item in package["decisions"]
            if item["status"] == "accepted" and item["topic"] in {_DECLARATION_KEY, "运行期工作流"}
        )
        declarations = {}
        for value, evidence in values:
            try:
                declaration = RuntimeDeclaration.model_validate_json(value, strict=True)
            except ValidationError:
                raise ApiError("VALIDATION_FAILED", "签收设计中的运行期声明不符合节点映射契约",
                               issues=[{"path": "/design/runtime_workflows", "message": f"检查来源 {evidence}"}]) from None
            if declaration.flow_id not in flows or declaration.flow_id in declarations:
                raise ApiError("VALIDATION_FAILED", "运行期声明引用未知或重复的签收业务流程")
            declarations[declaration.flow_id] = (declaration, evidence)
        return cls(flows, declarations, modules, context.package_hash)

    def catalog(self):
        return [{
            "id": key, "name": flow["text"], "step_count": len(flow["steps"]),
            "configured": key in self.declarations,
        } for key, flow in self.flows.items()]

    def flow_id(self, selected):
        if selected is None and len(self.declarations) == 1:
            return next(iter(self.declarations))
        if selected and selected not in self.flows:
            raise ApiError("NOT_FOUND", "找不到该签收设计版本的业务流程")
        if selected not in self.declarations:
            raise ApiError("RESULT_NOT_READY", "请选择带有明确节点声明的签收业务流程", status=409)
        return selected


def compile_runtime(source, flow_id, *, workflow_id, project_id, plan_revision_id, spec_revision_id, revision):
    flow = source.flows[flow_id]
    declaration, evidence = source.declarations[flow_id]
    steps = flow["steps"]
    mapping = {item.step_id: item for item in declaration.steps}
    ids = {step["id"] for step in steps}
    if len(ids) != len(steps) or len(mapping) != len(declaration.steps) or set(mapping) != ids:
        raise ApiError("VALIDATION_FAILED", "运行期节点声明必须逐一对应签收流程步骤")
    parameters = {item.id: item for item in declaration.parameters}
    if (len(parameters) != len(declaration.parameters)
            or any(item.kind != "parameter" for item in parameters.values())):
        raise ApiError("VALIDATION_FAILED", "运行期参数必须具有唯一 ID，并使用 parameter 类型")
    nodes = [StartNode(node_id="start", name="开始", config=StartConfig(inputs=declaration.parameters),
                       outputs=[Port(port="out", fields=list(parameters))])]
    edges, bindings, traces = [], [], {}
    previous_port = "out"
    seen = {}
    for index, step in enumerate(steps, start=1):
        step_id = step["id"]
        binding = mapping[step_id]
        node_id = f"step-{index}"
        fields = [item.field for item in binding.inputs]
        if (binding.type not in LINEAR_RUNTIME_NODES or len(fields) != len(set(fields))
                or len(binding.output_fields) != len(set(binding.output_fields))):
            raise ApiError("VALIDATION_FAILED", f"步骤 {step_id} 的节点类型或端口声明无效")
        spec = NODE_SPECS[binding.type]
        in_port, out_port = spec.input_ports[0], spec.output_ports[0]
        try:
            node = NODE_MODELS[binding.type].model_validate_json(canonical_json({
                "node_id": node_id, "name": step["text"][:100], "type": str(binding.type), "config": binding.config,
                "requirement_refs": source.modules[step["module_id"]]["requirement_ids"],
                "inputs": [{"port": in_port, "fields": fields}],
                "outputs": [{"port": out_port, "fields": binding.output_fields}],
            }), strict=True)
        except (ValidationError, KeyError):
            raise ApiError("VALIDATION_FAILED", f"步骤 {step_id} 的节点配置或模块引用不符合契约") from None
        for item in binding.inputs:
            if item.source_step_id is None and item.source_field in parameters:
                ref = WorkflowInputSource(input_id=item.source_field)
            elif item.source_step_id in seen and item.source_field in seen[item.source_step_id][1]:
                ref = NodeOutputSource(node_id=seen[item.source_step_id][0], field=item.source_field)
            else:
                raise ApiError("VALIDATION_FAILED", f"步骤 {step_id} 的数据绑定必须引用参数或前序步骤的输出")
            bindings.append(DataBinding(binding_id=f"runtime-{len(bindings) + 1}", source=ref,
                                        target=DataTarget(node_id=node_id, field=item.field)))
        edges.append(ControlEdge(source_node_id=nodes[-1].node_id, target_node_id=node_id,
                                 source_port=previous_port, target_port=in_port))
        previous_port = out_port
        nodes.append(node)
        seen[step_id] = node_id, binding.output_fields
        traces[node_id] = {key: step[key] for key in ("id", "module_id", "actor_id", "source_seqs", "outcome")}
    last = nodes[-1]
    outputs = [WorkflowOutput(id=field, name=field, source_node_id=last.node_id, source_field=field)
               for field in last.outputs[0].fields]
    if not outputs:
        raise ApiError("VALIDATION_FAILED", "流程的最后一步必须声明可追溯输出")
    nodes.append(EndNode(node_id="end", name="结束", config=EndConfig(outputs=outputs), inputs=[Port(port="in")]))
    edges.append(ControlEdge(source_node_id=last.node_id, target_node_id="end", source_port=previous_port, target_port="in"))
    return WorkflowDefinition(
        workflow_id=workflow_id, project_id=project_id, revision=revision, plan_revision_id=plan_revision_id,
        spec_revision_id=spec_revision_id, workflow_type=WorkflowType.APPLICATION_RUNTIME,
        nodes=nodes, edges=edges, data_bindings=bindings, inputs=declaration.parameters, outputs=outputs,
        execution_policy={"runtime_design": {
            "version": RUNTIME_DESIGN_VERSION, "design_package_hash": source.design_package_hash,
            "flow_id": flow_id, "architecture_evidence": evidence, "step_sources": traces,
        }},
    )
