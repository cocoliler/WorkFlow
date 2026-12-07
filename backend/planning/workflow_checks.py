"""工作流结构校验（P1）：判断图是否自洽，不判断能否被真实执行。

节点级的完整校验（端口类型相容、数据绑定可达、执行准备）在 SE-lib 的
`workflow_validation` 里，尚未移植过来。这里先保证三点：存进库的草稿内部自洽、
错误定位到节点或边、以及把"能否执行"如实标成未就绪，而不是给一个好看的 True。

`WorkflowReadiness` 是单调的：执行就绪必须同时满足配置完整，配置完整必须同时满足
结构有效。本模块据此给出三态，`execution_ready` 在 P5 之前恒为 False。
"""

from urllib.parse import urlsplit

from .se_contracts.generated import NODE_SPECS, NodeType, WorkflowDefinition, WorkflowReadiness, WorkflowType
from .workflow_compiler import ENGINEERING_PROJECTIONS
from .workflow_node_policy import WORKFLOW_NODES

RULES_VERSION = "structure-3"


def _issue(code, path, message):
    return {"code": code, "path": path, "message": message}


def _scopes(definition):
    yield "main", definition.nodes, definition.edges
    for module in definition.modules:
        yield module.module_id, module.nodes, module.edges


def _ports(node):
    """节点端口：既有声明与注册表取并集，避免自定义端口被误判成错误。"""

    spec = NODE_SPECS.get(node.type)
    outs = {port.port for port in node.outputs} | (set(spec.output_ports) if spec else set())
    ins = {port.port for port in node.inputs} | (set(spec.input_ports) if spec else set())
    return ins, outs


def _cycle(nodes, edges):
    """返回一个环上的节点 id 序列；无环返回空列表。"""

    outgoing = {node.node_id: [] for node in nodes}
    for edge in edges:
        if edge.source_node_id in outgoing:
            outgoing[edge.source_node_id].append(edge.target_node_id)
    state, stack = {}, []

    def walk(node_id):
        if state.get(node_id) == "done":
            return []
        if state.get(node_id) == "open":
            return stack[stack.index(node_id):] + [node_id]
        state[node_id] = "open"
        stack.append(node_id)
        for target in outgoing.get(node_id, ()):
            found = walk(target)
            if found:
                return found
        stack.pop()
        state[node_id] = "done"
        return []

    for node_id in outgoing:
        found = walk(node_id)
        if found:
            return found
    return []


def _unreachable(nodes, edges):
    starts = [node.node_id for node in nodes if node.type is NodeType.START]
    if len(starts) != 1:
        return []
    outgoing = {node.node_id: [] for node in nodes}
    for edge in edges:
        if edge.source_node_id in outgoing:
            outgoing[edge.source_node_id].append(edge.target_node_id)
    seen, pending = {starts[0]}, [starts[0]]
    while pending:
        for target in outgoing.get(pending.pop(), ()):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return [node.node_id for node in nodes if node.node_id not in seen]


def _scope_report(scope, nodes, edges):
    errors, warnings = [], []
    if scope == "main":
        path = "/nodes"
    else:
        path = f"/modules/{scope}/nodes"
    ids = {node.node_id for node in nodes}
    by_id = {node.node_id: node for node in nodes}
    starts = [node for node in nodes if node.type is NodeType.START]
    ends = [node for node in nodes if node.type is NodeType.END]
    if len(starts) != 1:
        errors.append(_issue("START_COUNT", path, f"{scope} 必须恰好有一个 start 节点，实际 {len(starts)} 个"))
    if not ends:
        errors.append(_issue("END_MISSING", path, f"{scope} 缺少 end 节点"))

    for index, edge in enumerate(edges):
        where = f"/edges/{index}" if scope == "main" else f"/modules/{scope}/edges/{index}"
        if edge.source_node_id not in ids:
            errors.append(_issue("EDGE_UNKNOWN_SOURCE", where, f"边的起点节点不存在：{edge.source_node_id}"))
            continue
        if edge.target_node_id not in ids:
            errors.append(_issue("EDGE_UNKNOWN_TARGET", where, f"边的终点节点不存在：{edge.target_node_id}"))
            continue
        _, source_out = _ports(by_id[edge.source_node_id])
        target_in, _ = _ports(by_id[edge.target_node_id])
        if source_out and edge.source_port not in source_out:
            errors.append(_issue("EDGE_UNKNOWN_SOURCE_PORT", where,
                                 f"节点 {edge.source_node_id} 没有输出端口 {edge.source_port}"))
        if target_in and edge.target_port not in target_in:
            errors.append(_issue("EDGE_UNKNOWN_TARGET_PORT", where,
                                 f"节点 {edge.target_node_id} 没有输入端口 {edge.target_port}"))

    found = _cycle(nodes, edges)
    if found:
        errors.append(_issue("CYCLE", path, "存在环：" + " → ".join(found)))
    for node_id in _unreachable(nodes, edges):
        warnings.append(_issue("UNREACHABLE_NODE", path, f"节点 {node_id} 从 start 不可达"))
    return errors, warnings


def _projected_bindings(definition):
    scopes = [("/data_bindings", definition.nodes, definition.data_bindings)]
    scopes.extend((f"/modules/{module.module_id}/data_bindings", module.nodes, module.data_bindings)
                  for module in definition.modules)
    task_nodes = {node.node_id: node for _, nodes, _ in scopes for node in nodes if node.type is NodeType.TASK}
    for prefix, nodes, bindings in scopes:
        targets = {node.node_id: {field for port in node.inputs for field in port.fields}
                   for node in nodes if node.type is NodeType.TASK}
        slots = set()
        for index, binding in enumerate(bindings):
            path = f"{prefix}/{index}"
            target = binding.target
            key = (target.node_id, target.field)
            if target.field not in targets.get(target.node_id, ()) or key in slots:
                yield _issue("BINDING_TARGET", f"{path}/target", "消费任务的输入槽位不存在或重复")
            slots.add(key)
            source = binding.source
            if source.kind == "node_output":
                producer = task_nodes.get(source.node_id)
                if producer is None or source.field not in {item.id for item in producer.config.deliverables}:
                    yield _issue("BINDING_OUTPUT", f"{path}/source", "找不到生产任务或该任务的交付物")


def _node_types(definition):
    allowed = WORKFLOW_NODES[definition.workflow_type]
    for scope, nodes, _ in _scopes(definition):
        prefix = "/nodes" if scope == "main" else f"/modules/{scope}/nodes"
        for index, node in enumerate(nodes):
            path = f"{prefix}/{index}"
            if node.type not in allowed:
                yield _issue("NODE_WORKFLOW_TYPE", f"{path}/type", "此节点类型不适用于当前工作流")
            if definition.workflow_type == WorkflowType.APPLICATION_RUNTIME and node.task_refs:
                yield _issue("RUNTIME_TASK_REFERENCE", f"{path}/task_refs", "运行期节点应引用设计步骤或需求")
            if node.type == NodeType.HTTP:
                sensitive = {"authorization", "proxy-authorization", "cookie", "x-api-key", "api-key", "x-auth-token"}
                try:
                    address = urlsplit(node.config.url)
                    unsafe = address.username is not None or address.password is not None
                except ValueError:
                    unsafe = True
                if unsafe or any(header.lower().strip() in sensitive for header in node.config.headers):
                    yield _issue("HTTP_AUTH_MATERIAL", f"{path}/config", "HTTP 节点配置应通过运行器绑定鉴权")


def inspect(definition: WorkflowDefinition) -> dict:
    """结构错误与就绪状态；`valid` 只表示没有硬错误。"""

    errors, warnings = [], []
    for scope, nodes, edges in _scopes(definition):
        scope_errors, scope_warnings = _scope_report(scope, nodes, edges)
        errors.extend(scope_errors)
        warnings.extend(scope_warnings)
    errors.extend(_node_types(definition))
    if definition.execution_policy.get("plan_projection") in ENGINEERING_PROJECTIONS:
        errors.extend(_projected_bindings(definition))

    referenced = {node.config.module_id for node in definition.nodes if node.type is NodeType.SUBFLOW}
    for module in definition.modules:
        if module.module_id not in referenced:
            warnings.append(_issue("ORPHAN_MODULE", f"/modules/{module.module_id}",
                                   f"模块 {module.module_id} 没有被任何 subflow 节点引用"))

    structure_valid = not errors
    nodes = [*definition.nodes, *(node for module in definition.modules for node in module.nodes)]
    builtin_only = all(
        (spec := NODE_SPECS.get(node.type)) is not None and spec.execution_support == "builtin"
        for node in nodes
    )
    readiness = WorkflowReadiness(
        structure_valid=structure_valid,
        config_complete=structure_valid and builtin_only,
        # 执行运行时属于第三部分；在没有真实执行器之前不宣称可执行
        execution_ready=False,
    )
    return {
        "valid": structure_valid,
        "errors": errors,
        "warnings": warnings,
        "readiness": readiness.model_dump(mode="json"),
        "rules_version": RULES_VERSION,
    }


__all__ = ["RULES_VERSION", "inspect"]
