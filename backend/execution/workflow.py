"""S4.4 显式工作流定义，绑定时编译为与冻结计划共用的执行 IR。"""
from collections import defaultdict
from copy import deepcopy
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal

from pydantic import Field

from backend.discussions.errors import ApiError
from backend.planning.se_contracts.base import Identifier, ShortText
from backend.planning.se_contracts.constants import MAX_TASK_INPUTS
from backend.platform.contracts import Contract
from .compiler import RESOURCE, compile_ir, digest, invalid_graph
from .graph_runner import stage_predecessors
from .delivery_profile import DeliveryDefinition
from .runtime import NODE_DEADLINE_SECONDS


WORKFLOW_SCHEMA = "workflow-definition/v1"
MAX_WORKFLOW_NODES = 128
MAX_WORKFLOW_EDGES = 512
CHECKABLE_INPUT_NODES = {"review", "tool", "build"}
BUILTIN_OUTPUTS = {"review": "report", "tool": "report", "build": "package", "llm": "result"}
WORKFLOW_RESOURCES = {
    kind: {
        "binding_id": f"builtin.{kind}/v1",
        "executor": f"workflow.{kind}",
        "profile_revision": f"workflow.{kind}/v1",
        "budget": {"model_calls": 0, "tool_calls": 1, "total_tokens": 0, "duration_seconds": NODE_DEADLINE_SECONDS},
    }
    for kind in ("start", "end", "review", "condition", "tool", "build", "human", "llm")
}
WORKFLOW_RESOURCES["llm"]["budget"] = {"model_calls": 2, "tool_calls": 0, "total_tokens": 10000,
                                        "duration_seconds": 45, "output_tokens": 512, "max_repairs": 1}
CheckName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")]


class WorkflowNode(Contract):
    node_id: Identifier
    kind: Identifier
    title: ShortText | None = None
    source_task_id: Identifier | None = None
    join: Literal["all", "any"] = "all"
    required_names: list[CheckName] = Field(default_factory=list, max_length=16)
    prompt: str | None = Field(default=None, min_length=1, max_length=1600, pattern=r"\S")
    review_mode: Literal["semantic"] | None = None
    review_resolves: Identifier | None = None


class WorkflowStage(Contract):
    stage_id: Identifier
    node_ids: list[Identifier] = Field(min_length=1, max_length=MAX_WORKFLOW_NODES)
    gate: Literal["all_required_succeeded"] | None = None


class ControlEdge(Contract):
    source: Identifier = Field(alias="from")
    target: Identifier = Field(alias="to")
    on: Literal["success", "pass", "changes_required"] = "success"


class DataBinding(Contract):
    from_node: Identifier
    from_port: Identifier
    to_node: Identifier
    to_port: Identifier


class WorkflowDefinition(Contract):
    schema_version: Literal["workflow-definition/v1"]
    nodes: list[WorkflowNode] = Field(min_length=3, max_length=MAX_WORKFLOW_NODES)
    stages: list[WorkflowStage] = Field(min_length=1, max_length=MAX_WORKFLOW_NODES)
    control_edges: list[ControlEdge] = Field(min_length=2, max_length=MAX_WORKFLOW_EDGES)
    data_bindings: list[DataBinding] = Field(default_factory=list, max_length=MAX_WORKFLOW_EDGES)
    delivery: DeliveryDefinition | None = None


def workflow_resources(kinds, agent_resource):
    """每个执行绑定独立持有服务端资源快照，外部定义不能指定执行器。"""
    return deepcopy([agent_resource, *(WORKFLOW_RESOURCES[kind] for kind in sorted(set(kinds) - {"agent"}))])


def _stage_rows(definition, node_ids):
    stages = [{"stage_id": row.stage_id, "node_ids": sorted(row.node_ids), "gate": row.gate}
              for row in definition.stages]
    membership = [node_id for row in stages for node_id in row["node_ids"]]
    if len({row["stage_id"] for row in stages}) != len(stages):
        raise invalid_graph("阶段 ID 不能重复")
    if len(membership) != len(node_ids) or set(membership) != node_ids:
        raise invalid_graph("每个节点必须且只能属于一个已定义的阶段")
    return stages


def _ancestors(parents, error_message):
    try:
        order = tuple(TopologicalSorter(parents).static_order())
    except CycleError:
        raise invalid_graph(error_message) from None
    ancestors = {}
    for node_id in order:
        direct = parents[node_id]
        ancestors[node_id] = set(direct).union(*(ancestors[parent] for parent in direct))
    return ancestors


def _control_graph(definition, nodes, stages):
    kinds = {node_id: node.kind for node_id, node in nodes.items()}
    start = [node_id for node_id, kind in kinds.items() if kind == "start"]
    finish = [node_id for node_id, kind in kinds.items() if kind == "end"]
    if len(start) != 1 or len(finish) != 1:
        raise invalid_graph("工作流必须有且只有一个开始节点和一个结束节点")

    edges = sorted((edge.model_dump(by_alias=True) for edge in definition.control_edges),
                   key=lambda row: (row["from"], row["to"], row["on"]))
    parents = {node_id: set() for node_id in nodes}
    outcomes = defaultdict(set)
    for edge in edges:
        source, target, outcome = edge["from"], edge["to"], edge["on"]
        if source not in nodes or target not in nodes:
            raise invalid_graph("控制边包含未知节点")
        if source == finish[0] or target == start[0]:
            raise invalid_graph("开始节点不能有入边，结束节点不能有出边")
        if source in parents[target]:
            raise invalid_graph("同一对节点之间不能有重复控制边")
        allowed = {"success"}
        if kinds[source] in {"review", "condition"}:
            allowed.update(("pass", "changes_required"))
        if kinds[source] == "condition":
            allowed.remove("success")
        if outcome not in allowed:
            raise invalid_graph("控制边结果与源节点类型不符")
        parents[target].add(source)
        outcomes[source].add(outcome)

    for node_id, kind in kinds.items():
        if nodes[node_id].join == "any" and len(parents[node_id]) < 2:
            raise invalid_graph("任选汇合只用于有多个入边的节点")
        if kind == "condition" and outcomes[node_id] != {"pass", "changes_required"}:
            raise invalid_graph("条件节点必须定义通过与需修改两条分支")

    ancestors = _ancestors(parents, "工作流控制边存在环")
    if any(start[0] not in ancestors[node_id] for node_id in nodes if node_id != start[0]):
        raise invalid_graph("工作流有从开始节点无法到达的节点")
    if any(node_id not in ancestors[finish[0]] for node_id in nodes if node_id != finish[0]):
        raise invalid_graph("工作流有无法到达结束节点的节点")

    gates = stage_predecessors({"stages": stages})
    _ancestors({node_id: parents[node_id] | set(gates.get(node_id, ())) for node_id in nodes},
               "阶段门禁与控制边共同形成环")
    return edges, ancestors


def _nodes_and_tasks(definition, legacy_nodes):
    rows, task_nodes = {}, {}
    for node in definition.nodes:
        if node.node_id in rows:
            raise invalid_graph("节点 ID 不能重复")
        if node.kind != "agent" and node.kind not in WORKFLOW_RESOURCES:
            raise ApiError("UNSUPPORTED_NODE_TYPE", f"当前无法执行 {node.kind} 节点", status=422)
        if node.kind == "agent":
            task_id = node.source_task_id
            if task_id not in legacy_nodes or task_id in task_nodes:
                raise invalid_graph("每个 Agent 节点必须引用不同的已冻结任务")
            task_nodes[task_id] = node.node_id
        elif node.source_task_id is not None:
            raise invalid_graph("仅 Agent 节点可绑定冻结任务")
        if node.required_names and node.kind not in {"review", "tool", "llm"}:
            raise invalid_graph("当前节点不可指定检查名称")
        if (node.review_mode or node.review_resolves) and node.kind != "review":
            raise invalid_graph("仅 Review 节点可使用语义评审或复审")
        if node.prompt and node.kind != "llm" and not node.review_mode:
            raise invalid_graph("仅直接模型与语义评审节点可填写模型任务")
        if len(set(node.required_names)) != len(node.required_names):
            raise invalid_graph("检查名称不能重复")
        rows[node.node_id] = node
    if task_nodes.keys() != legacy_nodes.keys():
        raise invalid_graph("工作流必须覆盖每项已冻结任务")
    return rows, task_nodes


def _builtin_node(row):
    output = BUILTIN_OUTPUTS.get(row.kind)
    title = row.title or row.node_id
    return {
        "node_id": row.node_id,
        "source_task_id": None,
        "kind": row.kind,
        "title": title,
        "join": row.join,
        "objective": title,
        "requirement_refs": [],
        "acceptance_criteria": [],
        "input_ports": [],
        "output_ports": [{"id": output, "type": "artifact_ref", "required": True}] if output else [],
        "resource_binding_id": WORKFLOW_RESOURCES[row.kind]["binding_id"],
        "policy": {"max_attempts": 1, "approval": "user" if row.kind == "human" else "explicit_start",
                   "workspace_access": "scoped_write" if output else "none"},
        **({"required_names": sorted(row.required_names)} if row.kind in {"review", "tool", "llm"} else {}),
        **({"prompt": row.prompt} if row.prompt else {}),
        **({"review_mode": row.review_mode, "model_budget": WORKFLOW_RESOURCES["llm"]["budget"]} if row.review_mode else {}),
        **({"review_resolves": row.review_resolves} if row.review_resolves else {}),
    }


def _compile_nodes(definitions, task_nodes, legacy, ancestors):
    frozen_predecessors = defaultdict(list)
    for edge in legacy["control_edges"]:
        origin, target = task_nodes[edge["from"]], task_nodes[edge["to"]]
        if origin not in ancestors[target]:
            raise invalid_graph("控制图必须保留冻结任务的依赖关系")
        frozen_predecessors[target].append(origin)

    legacy_nodes = {node["node_id"]: node for node in legacy["nodes"]}
    nodes = {}
    for node_id, row in sorted(definitions.items()):
        if row.kind != "agent":
            nodes[node_id] = _builtin_node(row)
            continue
        task = legacy_nodes[row.source_task_id]
        nodes[node_id] = {
            **task, "node_id": node_id, "title": row.title or task["title"], "join": row.join,
            "required_predecessors": sorted(frozen_predecessors[node_id]),
        }
    return nodes


def _compile_data(definition, nodes, task_nodes, legacy, ancestors):
    bindings = []
    occupied = defaultdict(set)
    artifact_inputs = defaultdict(list)
    for original in legacy["data_bindings"]:
        mapped = {**original, "to_node": task_nodes[original["to_node"]]}
        destination, port = mapped["to_node"], mapped["to_port"]
        occupied[destination].add(port)
        if mapped["type"] == "artifact_ref":
            mapped["from_node"] = task_nodes[mapped["from_node"]]
            artifact_inputs[destination].append(mapped)
        bindings.append(mapped)
    outputs = {node_id: {port["id"] for port in node["output_ports"]} for node_id, node in nodes.items()}
    for binding in definition.data_bindings:
        source, target, port = binding.from_node, binding.to_node, binding.to_port
        if source not in nodes or target not in nodes or binding.from_port not in outputs[source]:
            raise invalid_graph("数据绑定引用了不存在的节点或产物端口")
        if nodes[source]["kind"] == "build":
            raise invalid_graph("构建包是终点产物，不能绑定到文本输入")
        if source not in ancestors[target]:
            raise invalid_graph("数据生产节点必须是接收节点的控制前驱")
        if nodes[target]["kind"] in {"start", "end"}:
            raise invalid_graph("开始和结束节点不能接收输入产物")
        if port in occupied[target]:
            raise invalid_graph("输入端口不能被重复绑定，冻结输入无需显式重绑")
        occupied[target].add(port)
        row = {**binding.model_dump(), "type": "artifact_ref"}
        artifact_inputs[target].append(row)
        bindings.append(row)
        node = nodes[target]
        node["input_ports"] = [*node["input_ports"], {"id": port, "type": "artifact_ref", "required": True}]

    for node_id, node in nodes.items():
        inputs = artifact_inputs[node_id]
        if len(node["input_ports"]) > MAX_TASK_INPUTS:
            raise invalid_graph("节点输入端口数量超过上限")
        if node["kind"] in CHECKABLE_INPUT_NODES and not inputs:
            raise invalid_graph("审查、检查和构建节点必须消费已验证产物")
        if node["kind"] == "condition" and (len(inputs) != 1 or nodes[inputs[0]["from_node"]]["kind"] != "review"):
            raise invalid_graph("条件节点只接受一项审查报告")
        node["input_ports"] = sorted(node["input_ports"], key=lambda port: port["id"])
    return sorted(bindings, key=lambda row: (row["to_node"], row["to_port"], row.get("from_node", ""), row.get("from_port", "")))


def _validate_review_repairs(nodes, edges, data, ancestors):
    reviews = [node for node in nodes.values() if node.get("review_resolves")]
    if not reviews:
        return
    inputs = defaultdict(dict)
    for binding in data:
        if binding["type"] == "artifact_ref":
            inputs[binding["to_node"]][binding["to_port"]] = (binding["from_node"], binding["from_port"])
    targets = set()
    for node in reviews:
        node_id, target = node["node_id"], node["review_resolves"]
        original = nodes.get(target)
        if (target not in ancestors[node_id] or original["kind"] != "review"
                or original.get("review_resolves") or target in targets):
            raise invalid_graph("每项原始评审仅支持一条前向复审路径")
        targets.add(target)
        if (node.get("review_mode") != original.get("review_mode")
                or node["required_names"] != original["required_names"] or inputs[node_id].keys() != inputs[target].keys()):
            raise invalid_graph("复审必须沿用原评审模式、检查项和输入端口")
        if node.get("review_mode"):
            objective = original.get("prompt") or original["objective"]
            if node.get("prompt", objective) != objective:
                raise invalid_graph("语义复审必须沿用原评审目标")
            node["prompt"] = objective

        routers = {key for key, value in nodes.items() if value["kind"] == "condition"
                   and list(inputs[key].values()) == [(target, "report")]}
        rework = {edge["to"] for edge in edges if edge["on"] == "changes_required"
                  and edge["from"] in routers | {target}}
        changed = [source for port, (source, from_port) in inputs[node_id].items()
                   if (source, from_port) != inputs[target][port]]
        if not changed or any(nodes[source]["kind"] not in {"agent", "llm"}
                              or target not in ancestors[source] or not rework & (ancestors[source] | {source})
                              for source in changed):
            raise invalid_graph("复审须消费需修改分支产出的修订内容")


def compile_workflow(package, definition: WorkflowDefinition, resource=RESOURCE):
    """以冻结任务为唯一来源，校验显式编排并生成稳定的执行绑定内容。"""
    legacy = compile_ir(package, resource)
    legacy_nodes = {node["node_id"]: node for node in legacy["nodes"]}
    definitions, task_nodes = _nodes_and_tasks(definition, legacy_nodes)
    stages = _stage_rows(definition, set(definitions))
    edges, ancestors = _control_graph(definition, definitions, stages)
    nodes = _compile_nodes(definitions, task_nodes, legacy, ancestors)
    data = _compile_data(definition, nodes, task_nodes, legacy, ancestors)
    _validate_review_repairs(nodes, edges, data, ancestors)
    revision = {
        "schema_version": definition.schema_version,
        **({"delivery": definition.delivery.model_dump(mode="json", exclude_none=True)} if definition.delivery else {}),
        "nodes": [{**row.model_dump(exclude={key for key in ("prompt", "review_mode", "review_resolves") if getattr(row, key) is None}),
                   "required_names": sorted(row.required_names)}
                  for _, row in sorted(definitions.items())],
        "stages": stages,
        "control_edges": edges,
        "data_bindings": sorted((row.model_dump() for row in definition.data_bindings),
                                key=lambda row: (row["to_node"], row["to_port"], row["from_node"], row["from_port"])),
    }
    return {
        "schema_version": legacy["schema_version"],
        "source": {**legacy["source"], "workflow_revision_id": f"sha256:{digest(revision)}"},
        "nodes": list(nodes.values()),
        "stages": stages,
        "control_edges": edges,
        "data_bindings": data,
        "resource_bindings": workflow_resources((row.kind for row in definitions.values()), resource),
    }
