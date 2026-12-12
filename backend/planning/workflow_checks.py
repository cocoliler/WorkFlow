"""检查工作流图、数据契约与声明的能力。执行能力由下游绑定。"""

from urllib.parse import urlsplit

from .se_contracts.generated import NODE_SPECS, NodeType, WorkflowDefinition, WorkflowReadiness, WorkflowType
from .se_contracts.generated.constants import FIELD_TYPES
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
            for direction in ("inputs", "outputs"):
                for port_index, port in enumerate(getattr(node, direction)):
                    if port.field_types.keys() - set(port.fields) or set(port.field_types.values()) - set(FIELD_TYPES):
                        yield _issue("BINDING_PORT_TYPES", f"{path}/{direction}/{port_index}/field_types",
                                     "字段类型需使用已登记的类型并绑定到已声明的端口字段")
            if node.type == NodeType.HTTP:
                sensitive = {"authorization", "proxy-authorization", "cookie", "x-api-key", "api-key", "x-auth-token"}
                try:
                    address = urlsplit(node.config.url)
                    unsafe = address.username is not None or address.password is not None
                except ValueError:
                    unsafe = True
                if unsafe or any(header.lower().strip() in sensitive for header in node.config.headers):
                    yield _issue("HTTP_AUTH_MATERIAL", f"{path}/config", "HTTP 节点配置应通过运行器绑定鉴权")


def _node_resources(node):
    config = node.config
    for kind, fields in (("model", ("model_ref",)), ("agent", ("agent_ref", "agent_refs", "coordinator_ref")),
                         ("tool", ("tool_ref", "tool_refs")), ("knowledge", ("knowledge_ref",))):
        for field in fields:
            value = getattr(config, field, None)
            for ref in (value if isinstance(value, list) else [value] if value else []):
                yield kind, ref


def _ports_by_field(ports):
    return {field: port.field_types.get(field) for port in ports for field in port.fields}


def _contract_checks(definition, *, projected):
    scopes = [("", definition), *((f"/modules/{module.module_id}", module) for module in definition.modules)]
    inputs = {item.id for item in definition.inputs}
    if len(inputs) != len(definition.inputs):
        yield _issue("BINDING_INPUT_ID", "/inputs", "工作流输入 ID 重复")
    main_nodes = {node.node_id: node for node in definition.nodes}
    outputs = set()
    for i, output in enumerate(definition.outputs):
        producer = main_nodes.get(output.source_node_id)
        if (output.id in outputs or not producer or output.source_field not in
                (_ports_by_field(producer.outputs).keys() | {port.port for port in producer.outputs})):
            yield _issue("OUTPUT_CONTRACT", f"/outputs/{i}", "交付输出重复或未引用有效的节点输出")
        outputs.add(output.id)

    for prefix, scope in scopes:
        nodes = {node.node_id: node for node in scope.nodes}
        parents = {node_id: set() for node_id in nodes}
        for edge in scope.edges:
            if edge.target_node_id in parents and edge.source_node_id in nodes:
                parents[edge.target_node_id].add(edge.source_node_id)
        targets = set()
        for i, binding in enumerate(scope.data_bindings):
            path = f"{prefix}/data_bindings/{i}"
            source, target = binding.source, binding.target
            consumer = nodes.get(target.node_id)
            key = (target.node_id, target.field)
            target_fields = _ports_by_field(consumer.inputs) if consumer else {}
            if not projected and (target.field not in target_fields or key in targets):
                yield _issue("BINDING_TARGET", path, "数据绑定的目标输入不存在或已有绑定")
            targets.add(key)
            if source.kind == "workflow_input" and source.input_id not in inputs:
                yield _issue("BINDING_INPUT", path, "数据绑定引用了未声明的工作流输入")
            if source.kind != "node_output" or projected:
                continue
            producer = nodes.get(source.node_id)
            source_fields = _ports_by_field(producer.outputs) if producer else {}
            if source.field not in source_fields:
                yield _issue("BINDING_OUTPUT", path, "数据绑定引用了未声明的上游字段")
                continue
            seen, queue = set(), list(parents.get(target.node_id, ()))
            while queue:
                parent = queue.pop()
                if parent not in seen:
                    seen.add(parent)
                    queue.extend(parents[parent] - seen)
            if source.node_id == target.node_id or source.node_id not in seen:
                yield _issue("BINDING_ORDER", path, "数据来源必须先于消费节点可达")
            left, right = source_fields[source.field], target_fields.get(target.field)
            if left and right and left != right and "any" not in (left, right):
                yield _issue("BINDING_TYPE", path, f"数据字段类型不兼容：{left} → {right}")

        resources = set()
        for i, binding in enumerate(scope.resource_bindings):
            node = nodes.get(binding.node_id)
            key = binding.node_id, binding.kind, binding.ref
            if node is None or key in resources or (binding.kind, binding.ref) not in set(_node_resources(node)):
                yield _issue("RESOURCE_DECLARATION", f"{prefix}/resource_bindings/{i}", "节点资源重复或与节点配置声明不一致")
            resources.add(key)


def inspect(definition: WorkflowDefinition) -> dict:
    """结构错误与就绪状态；`valid` 只表示没有硬错误。"""

    errors, warnings = [], []
    for scope, nodes, edges in _scopes(definition):
        scope_errors, scope_warnings = _scope_report(scope, nodes, edges)
        errors.extend(scope_errors)
        warnings.extend(scope_warnings)
    errors.extend(_node_types(definition))
    projected = definition.execution_policy.get("plan_projection") in ENGINEERING_PROJECTIONS
    if projected:
        errors.extend(_projected_bindings(definition))
    errors.extend(_contract_checks(definition, projected=projected))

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
    capabilities = sorted({(node.node_id, kind, ref)
                           for node in nodes for kind, ref in _node_resources(node)})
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
        "required_resources": [{"node_id": node_id, "kind": kind, "ref": ref} for node_id, kind, ref in capabilities],
        "rules_version": RULES_VERSION,
    }


__all__ = ["RULES_VERSION", "inspect"]
