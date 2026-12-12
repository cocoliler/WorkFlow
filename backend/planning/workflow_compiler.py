"""从冻结任务 DAG 派生工作流，保证折叠不会改变任务依赖。"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from graphlib import CycleError, TopologicalSorter

from .se_contracts.generated.base import sha256_hex
from .se_contracts.generated.constants import MAX_TASKS
from .se_contracts.generated.tasks import Task, TaskProposal
from .se_contracts.generated.workflow_nodes import (
    ControlEdge, DataBinding, DataTarget, EndConfig, EndNode, NodeOutputSource,
    Port, SpecFieldSource, StartConfig, StartNode, SubflowConfig, SubflowNode,
    TaskConfig, TaskNode, WorkflowDefinition, WorkflowInput, WorkflowModule,
    WorkflowNode, WorkflowOutput, WorkflowType,
)

DEFAULT_MAX_PARALLEL = 3
DEFAULT_MAX_INLINE_TASKS = 8
DEFAULT_MAX_MODULE_TASKS = 12
PROJECTION_VERSION = "plan-dag-2"
PACKAGE_PROJECTION = "work-packages-1"
ENGINEERING_PROJECTIONS = {PROJECTION_VERSION, PACKAGE_PROJECTION}

_SPEC_INPUT = WorkflowInput(id="input-spec", name="设计规格", kind="spec_revision")


def task_node(task: Task) -> TaskNode:
    return TaskNode(
        node_id=task.task_id, name=task.name, task_refs=[task.task_id],
        requirement_refs=list(task.source_requirement_ids),
        config=TaskConfig(
            description=task.description, assigned_role=task.assigned_role, priority=task.priority,
            deliverables=list(task.deliverables), acceptance_criteria=list(task.acceptance_criteria),
        ),
        inputs=[Port(port="in", fields=[f"input-{index}" for index in range(1, len(task.inputs) + 1)])],
        outputs=[Port(port="result", fields=[item.id for item in task.deliverables])],
    )


def _task_bindings(tasks: Sequence[Task], positions: Mapping[str, int]) -> list[DataBinding]:
    bindings = []
    for task in tasks:
        for slot, item in enumerate(task.inputs, start=1):
            if item.kind == "spec":
                position = positions.get(item.requirement_id)
                # 当历史输入缺少完整规格时，仍保留具体需求 ID，供预览和诊断。
                pointer = (f"/requirements/{position}" if position is not None
                           else f"/requirements-by-id/{item.requirement_id}")
                source = SpecFieldSource(pointer=pointer)
            else:
                source = NodeOutputSource(node_id=item.task_id, field=item.deliverable_id)
            bindings.append(DataBinding(
                binding_id=f"b{len(bindings) + 1:02d}", source=source,
                target=DataTarget(node_id=task.task_id, field=f"input-{slot}"),
            ))
    return bindings


def _unique_id(stem: str, used: set[str]) -> str:
    if len(stem) > 56:
        stem = f"id-{sha256_hex(stem)[:16]}"
    candidate, suffix = stem, 1
    while candidate in used:
        candidate = f"{stem}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _scope(nodes: list[WorkflowNode], dependencies: dict[str, list[str]], *,
           used: set[str], inputs: list[WorkflowInput], label: str = ""):
    start = _unique_id("start", used)
    end = _unique_id("end", used)
    depended = {parent for parents in dependencies.values() for parent in parents}
    leaves = [node_id for node_id in dependencies if node_id not in depended]
    outputs = [WorkflowOutput(id=f"out-{index}", name=f"交付 {node_id}",
                              source_node_id=node_id, source_field="result")
               for index, node_id in enumerate(leaves, start=1)]

    edges = [ControlEdge(source_node_id=parent, target_node_id=node_id,
                         source_port="out" if parent == start else "result", target_port="in")
             for node_id, parents in dependencies.items() for parent in (parents or [start])]
    edges.extend(ControlEdge(source_node_id=node_id, target_node_id=end,
                             source_port="result", target_port="in") for node_id in leaves)
    if not nodes:
        edges.append(ControlEdge(source_node_id=start, target_node_id=end,
                                 source_port="out", target_port="in"))
    return [
        StartNode(node_id=start, name=f"{label}开始", config=StartConfig(inputs=inputs), outputs=[Port(port="out")]),
        *nodes,
        EndNode(node_id=end, name=f"{label}结束", config=EndConfig(outputs=outputs), inputs=[Port(port="in")]),
    ], edges, outputs


def _chunks(tasks: Sequence[Task], limit: int) -> tuple[list[list[Task]], bool]:
    by_stage = defaultdict(list)
    for task in tasks:
        by_stage[task.stage].append(task)
    chunks = []
    for members in by_stage.values():
        parts = (len(members) + limit - 1) // limit
        for part in range(parts):
            start = (len(members) * part + parts - 1) // parts
            end = (len(members) * (part + 1) + parts - 1) // parts
            chunks.append(members[start:end])
    group = {task.task_id: index for index, chunk in enumerate(chunks) for task in chunk}
    crossing = Counter()
    followers = defaultdict(set)
    for task in tasks:
        target = group[task.task_id]
        for dependency in set(task.dependencies):
            followers[dependency].add(task.task_id)
            source = group[dependency]
            if source != target:
                crossing[source, target] += 1
    # 模块边代表两组任务间的全连接。只在原 DAG 已有全部这些边时才收缩。
    if all(count == len(chunks[source]) * len(chunks[target])
           for (source, target), count in crossing.items()):
        return chunks, False

    # 前驱、后继均相同的任务可以一起展示。其余任务保持独立，避免引入环和额外等待。
    refined = []
    for chunk in chunks:
        peers = defaultdict(list)
        for task in chunk:
            peers[frozenset(task.dependencies), frozenset(followers[task.task_id])].append(task)
        refined.extend(peers.values())
    return refined, True


def _fold_modules(tasks: Sequence[Task], chunks: list[list[Task]], positions: Mapping[str, int], *, refined: bool):
    task_ids = {task.task_id for task in tasks}
    used = set(task_ids)
    totals = Counter(chunk[0].stage for chunk in chunks)
    sequence = Counter()
    groups = {}
    names = {}
    for chunk in chunks:
        stage = chunk[0].stage
        sequence[stage] += 1
        if len(chunk) == 1 and refined:
            groups[chunk[0].task_id] = chunk
            continue
        label = stage if totals[stage] == 1 else f"{stage} ({sequence[stage]}/{totals[stage]})"
        if refined:
            stem = f"mod-{stage}-{sha256_hex([task.task_id for task in chunk])[:12]}"
        else:
            stem = f"mod-{stage}" if totals[stage] == 1 else f"mod-{stage}-{sequence[stage]}"
        module_id = _unique_id(stem, used)
        groups[module_id] = chunk
        names[module_id] = label

    group_of = {task.task_id: module_id for module_id, chunk in groups.items() for task in chunk}
    nodes, modules, dependencies, inline = [], [], {}, []
    for module_id, chunk in groups.items():
        dependencies[module_id] = list(dict.fromkeys(
            group_of[parent] for task in chunk for parent in task.dependencies
            if group_of[parent] != module_id
        ))
        if module_id not in names:
            inline.append(chunk[0])
            nodes.append(task_node(chunk[0]))
            continue
        label = names[module_id]
        members = [task.task_id for task in chunk]
        summary = f"阶段 {chunk[0].stage}，{len(chunk)} 个任务"
        internal = {task.task_id: list(dict.fromkeys(parent for parent in task.dependencies
                                                   if group_of[parent] == module_id))
                    for task in chunk}
        module_nodes, module_edges, _ = _scope(
            [task_node(task) for task in chunk], internal, used=set(used), inputs=[], label=f"{label} ",
        )
        modules.append(WorkflowModule(
            module_id=module_id, name=label, summary=summary, task_refs=members,
            nodes=module_nodes, edges=module_edges, data_bindings=_task_bindings(chunk, positions),
        ))
        nodes.append(SubflowNode(
            node_id=module_id, name=label, task_refs=members,
            requirement_refs=list(dict.fromkeys(ref for task in chunk for ref in task.source_requirement_ids)),
            config=SubflowConfig(module_id=module_id, name=label, summary=summary, task_count=len(chunk)),
            inputs=[Port(port="in")], outputs=[Port(port="result")],
        ))
    nodes, edges, outputs = _scope(nodes, dependencies, used=used, inputs=[_SPEC_INPUT])
    return nodes, edges, outputs, modules, _task_bindings(inline, positions)


def compile_workflow(
    proposal: TaskProposal, *, workflow_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None, spec_revision_id: uuid.UUID | None = None,
    plan_revision_id: uuid.UUID | None = None,
    workflow_type: WorkflowType = WorkflowType.SOFTWARE_DEVELOPMENT,
    revision: int = 0, max_inline_tasks: int = DEFAULT_MAX_INLINE_TASKS,
    max_module_tasks: int = DEFAULT_MAX_MODULE_TASKS,
    requirement_positions: Mapping[str, int] | None = None,
) -> WorkflowDefinition:
    if max_inline_tasks < 1 or max_module_tasks < 1:
        raise ValueError("工作流分组上限必须为正整数")
    if workflow_type != WorkflowType.SOFTWARE_DEVELOPMENT:
        raise ValueError("工程任务编译器只接受工程工作流类型")
    tasks = proposal.tasks
    positions = requirement_positions or {}
    chunks, refined = _chunks(tasks, max_module_tasks) if len(tasks) > max_inline_tasks else ([], False)
    # 合同的节点限额包含边界节点。极长且不可收缩的 DAG 需通过分段视图支持。
    if min(len(tasks), len(chunks) or len(tasks)) + 2 > MAX_TASKS:
        raise ValueError("在当前画布节点上限内无法完整展示任务依赖")
    if chunks and any(len(chunk) > 1 for chunk in chunks):
        nodes, edges, outputs, modules, bindings = _fold_modules(tasks, chunks, positions, refined=refined)
    else:
        dependencies = {task.task_id: list(dict.fromkeys(task.dependencies)) for task in tasks}
        nodes, edges, outputs = _scope([task_node(task) for task in tasks], dependencies,
                                       used=set(dependencies), inputs=[_SPEC_INPUT])
        bindings, modules = _task_bindings(tasks, positions), []
    if workflow_id is None:
        digest = sha256_hex({
            "projection": PROJECTION_VERSION, "tasks": [task.model_dump(mode="json") for task in tasks],
            "spec_revision_id": str(spec_revision_id) if spec_revision_id else None,
            "workflow_type": str(workflow_type), "max_inline_tasks": max_inline_tasks,
            "max_module_tasks": max_module_tasks, "requirement_positions": positions,
        })
        workflow_id = uuid.uuid5(uuid.NAMESPACE_URL, f"flowstudio-workflow:{digest}")
    return WorkflowDefinition(
        workflow_id=workflow_id, project_id=project_id, spec_revision_id=spec_revision_id,
        plan_revision_id=plan_revision_id, workflow_type=workflow_type, revision=revision,
        nodes=nodes, edges=edges, data_bindings=bindings, modules=modules, inputs=[_SPEC_INPUT], outputs=outputs,
        execution_policy={"max_parallel": DEFAULT_MAX_PARALLEL, "fail_fast": True, "budget_tokens": None,
                          "plan_projection": PROJECTION_VERSION},
    )


def compile_plan_tasks(tasks: Sequence[Task], **kwargs) -> WorkflowDefinition:
    questions = [] if tasks else ["该计划没有任务，无法生成工作流"]
    return compile_workflow(TaskProposal(schema_version="1.0", tasks=list(tasks), blocking_questions=questions), **kwargs)


def compile_frozen_plan(plan, content, **kwargs) -> WorkflowDefinition:
    positions = {item["id"]: index for index, item in enumerate(content.get("requirements", []))}
    proposal = TaskProposal.model_validate(plan["proposal"])
    source = {"spec_revision_id": plan["spec_revision_id"], "plan_revision_id": plan["id"],
              "project_id": plan["project_id"]}
    if staged := plan.get("staged_plan"):
        return _compile_packages(proposal.tasks, staged, positions, **source, **kwargs)
    return compile_workflow(proposal, requirement_positions=positions, **source, **kwargs)


def plan_projection(plan):
    return PACKAGE_PROJECTION if plan.get("staged_plan") else PROJECTION_VERSION


def _compile_packages(tasks, staged, positions, *, workflow_id, project_id, spec_revision_id, plan_revision_id,
                      revision=0):
    """L0 展示工作包关系，L1 中的实际任务控制边和跨包边保留在各自的契约里。"""
    blueprint = staged["blueprint"]
    packages = {item["id"]: item for item in blueprint["packages"]}
    owners = staged["task_packages"]
    used = {task.task_id for task in tasks}
    if set(owners) != used or set(owners.values()) != set(packages):
        raise ValueError("工作包与冻结任务的归属不一致")
    ids = {key: _unique_id(f"package-{key}", used) for key in packages}
    groups = defaultdict(list)
    for task in tasks:
        groups[owners[task.task_id]].append(task)

    nodes, modules, dependencies, boundary_edges = [], [], {}, []
    for key, package in packages.items():
        module_id = ids[key]
        members = groups[key]
        internal = {}
        upstream = set()
        for task in members:
            internal[task.task_id] = []
            for parent in task.dependencies:
                if owners[parent] == key:
                    internal[task.task_id].append(parent)
                    continue
                source_module = ids[owners[parent]]
                upstream.add(source_module)
                boundary_edges.append({
                    "source_module_id": source_module, "source_task_id": parent,
                    "target_module_id": module_id, "target_task_id": task.task_id,
                })
        dependencies[module_id] = sorted(upstream)
        name, summary = package["name"], package["objective"][:2000]
        refs = list(internal)
        scope_nodes, scope_edges, _ = _scope([task_node(task) for task in members], internal,
                                              used=set(used), inputs=[])
        modules.append(WorkflowModule(
            module_id=module_id, name=name, summary=summary, task_refs=refs,
            nodes=scope_nodes, edges=scope_edges, data_bindings=_task_bindings(members, positions),
        ))
        nodes.append(SubflowNode(
            node_id=module_id, name=name, task_refs=refs,
            requirement_refs=list(dict.fromkeys(ref for task in members for ref in task.source_requirement_ids)),
            config=SubflowConfig(module_id=module_id, name=name, summary=summary, task_count=len(refs)),
            inputs=[Port(port="in")], outputs=[Port(port="result")],
        ))
    try:
        tuple(TopologicalSorter(dependencies).static_order())
    except CycleError:
        raise ValueError("冻结工作包之间存在循环，无法生成实施骨架") from None
    nodes, edges, outputs = _scope(nodes, dependencies, used=used, inputs=[_SPEC_INPUT])
    return WorkflowDefinition(
        workflow_id=workflow_id, project_id=project_id, plan_revision_id=plan_revision_id,
        spec_revision_id=spec_revision_id, workflow_type=WorkflowType.SOFTWARE_DEVELOPMENT, revision=revision,
        nodes=nodes, edges=edges, modules=modules, inputs=[_SPEC_INPUT], outputs=outputs,
        execution_policy={
            "plan_projection": PACKAGE_PROJECTION, "module_edges": "overview_only",
            "boundary_edges": boundary_edges, "blueprint": {
                "integration_strategy": blueprint["integration_strategy"],
                "delivery_strategy": blueprint["delivery_strategy"],
            },
            "work_packages": {ids[key]: key for key in packages},
        },
    )
