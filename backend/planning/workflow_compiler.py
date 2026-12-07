"""旧任务规划到工作流定义的确定性转换（P1 兼容层）。

移植自 SE-lib `backend/app/domain/workflow_compiler.py`，行为必须与之一致：两端对同一
任务图编译出的定义会互相比较哈希，逻辑一旦分叉，版本哈希就失去意义。契约来自
`se_contracts.generated`，与 SE-lib 是同一份生成产物。

只做机械映射：任务 → `task` 节点，`start` / `end` 由固定规则补齐，依赖 → 控制边，
任务输入 → 数据绑定。普通任务不会被猜成 Agent 或 LLM；需求追溯、验收条件与交付物
原样保留，因此已冻结的历史计划仍可读、可比较。

规模控制：小计划仍平铺在画布上；任务数超过 `max_inline_tasks` 时按 `stage` 折叠成
`subflow` 模块，单个模块超过 `max_module_tasks` 再按任务顺序分块。主画布因此始终是
`start → 若干模块 → end`，点击模块节点即可下钻到模块内部的子工作流。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from .se_contracts.generated.base import sha256_hex
from .se_contracts.generated.tasks import Task, TaskProposal
from .se_contracts.generated.workflow_nodes import (
    ControlEdge,
    DataBinding,
    DataTarget,
    EndConfig,
    EndNode,
    NodeOutputSource,
    Port,
    SpecFieldSource,
    StartConfig,
    StartNode,
    SubflowConfig,
    SubflowNode,
    TaskConfig,
    TaskNode,
    WorkflowDefinition,
    WorkflowInput,
    WorkflowModule,
    WorkflowNode,
    WorkflowOutput,
    WorkflowType,
)

DEFAULT_MAX_PARALLEL = 3
# 超过该任务数就不再平铺，改为模块化主工作流
DEFAULT_MAX_INLINE_TASKS = 8
# 单个模块内的任务上限；超出后按任务顺序切分成多个模块
DEFAULT_MAX_MODULE_TASKS = 12

_SPEC_INPUT = WorkflowInput(id="input-spec", name="设计规格", kind="spec_revision")


def _binding_id(index: int) -> str:
    return f"b{index:02d}"


def task_node(task: Task) -> TaskNode:
    return TaskNode(
        node_id=task.task_id,
        name=task.name,
        task_refs=[task.task_id],
        requirement_refs=list(task.source_requirement_ids),
        config=TaskConfig(
            description=task.description,
            assigned_role=task.assigned_role,
            priority=task.priority,
            deliverables=list(task.deliverables),
            acceptance_criteria=list(task.acceptance_criteria),
        ),
        inputs=[Port(port="in")],
        outputs=[Port(port="result", fields=[item.id for item in task.deliverables])],
    )


def _leaves(tasks: Sequence[Task]) -> list[str]:
    depended = {dependency for task in tasks for dependency in task.dependencies}
    return [task.task_id for task in tasks if task.task_id not in depended]


def _ordered_unique(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def _module_id(stage: str, part: int | None, used: set[str]) -> str:
    """模块 ID 稳定且满足 Identifier 约束；同名阶段追加分块序号。"""

    stem = f"mod-{stage}" if part is None else f"mod-{stage}-{part}"
    if len(stem) > 56:
        stem = f"mod-{sha256_hex(stem)[:16]}"
    candidate = stem
    suffix = 2
    while candidate in used:
        candidate = f"{stem}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _chunk_evenly(members: Sequence[Task], limit: int) -> list[list[Task]]:
    """按上限切成数量最少、大小尽量均等的若干块；避免出现只剩一两个任务的尾块。"""

    if len(members) <= limit:
        return [list(members)]
    parts = -(-len(members) // limit)
    base, extra = divmod(len(members), parts)
    chunks: list[list[Task]] = []
    cursor = 0
    for index in range(parts):
        size = base + (1 if index < extra else 0)
        chunks.append(list(members[cursor:cursor + size]))
        cursor += size
    return chunks


def _workflow_identity(tasks: Sequence[Task], spec_revision_id: uuid.UUID | None,
                       *, workflow_type: WorkflowType,
                       max_inline_tasks: int, max_module_tasks: int) -> uuid.UUID:
    digest = sha256_hex({
        "tasks": [task.model_dump(mode="json") for task in tasks],
        "spec_revision_id": str(spec_revision_id) if spec_revision_id else None,
        "workflow_type": workflow_type.value,
        "max_inline_tasks": max_inline_tasks,
        "max_module_tasks": max_module_tasks,
    })
    return uuid.uuid5(uuid.NAMESPACE_URL, f"flowstudio-workflow:{digest}")


def _flat_compile(tasks: Sequence[Task]) -> tuple[list[WorkflowNode], list[ControlEdge], list[DataBinding], list[WorkflowOutput]]:
    """小计划的平铺版：start → 任务 → end，信息密度最低、最直观。"""

    nodes: list[WorkflowNode] = [
        StartNode(node_id="start", name="开始", config=StartConfig(inputs=[_SPEC_INPUT]),
                  outputs=[Port(port="out")]),
    ]
    nodes.extend(task_node(task) for task in tasks)

    leaves = _leaves(tasks)
    outputs = [WorkflowOutput(id=f"out-{index}", name=f"交付 {task_id}", source_node_id=task_id, source_field="result")
               for index, task_id in enumerate(leaves, start=1)]
    nodes.append(EndNode(node_id="end", name="结束", config=EndConfig(outputs=outputs), inputs=[Port(port="in")]))

    edges: list[ControlEdge] = []
    for task in tasks:
        if not task.dependencies:
            edges.append(ControlEdge(source_node_id="start", target_node_id=task.task_id,
                                     source_port="out", target_port="in"))
        for dependency in task.dependencies:
            edges.append(ControlEdge(source_node_id=dependency, target_node_id=task.task_id,
                                     source_port="result", target_port="in"))
    for task_id in leaves:
        edges.append(ControlEdge(source_node_id=task_id, target_node_id="end",
                                 source_port="result", target_port="in"))
    if not tasks:
        edges.append(ControlEdge(source_node_id="start", target_node_id="end",
                                 source_port="out", target_port="in"))

    bindings: list[DataBinding] = []
    for task in tasks:
        for item in task.inputs:
            if item.kind == "spec":
                source = SpecFieldSource(pointer="/requirements")
                target = DataTarget(node_id=task.task_id, field="requirements")
            else:
                source = NodeOutputSource(node_id=item.task_id, field=item.deliverable_id)
                target = DataTarget(node_id=task.task_id, field="input")
            bindings.append(DataBinding(binding_id=_binding_id(len(bindings) + 1), source=source, target=target))
    return nodes, edges, bindings, outputs


def _fold_modules(tasks: Sequence[Task], max_module_tasks: int) -> tuple[
        list[WorkflowNode], list[ControlEdge], list[DataBinding], list[WorkflowModule], list[WorkflowOutput]]:
    """大计划折叠版：按阶段分模块，超长阶段再按任务顺序分块，主画布只保留模块。"""

    stage_order: list[str] = []
    for task in tasks:
        if task.stage not in stage_order:
            stage_order.append(task.stage)
    grouped: dict[str, list[Task]] = {stage: [] for stage in stage_order}
    for task in tasks:
        grouped[task.stage].append(task)

    used_ids: set[str] = set()
    chunks: list[tuple[str, int, int, list[Task]]] = []
    for stage in stage_order:
        members = grouped[stage]
        parts = _chunk_evenly(members, max_module_tasks)
        for part_index, part in enumerate(parts, start=1):
            chunks.append((stage, part_index, len(parts), part))

    module_of_chunk: list[str] = []
    module_of_task: dict[str, str] = {}
    for stage, part_index, part_total, members in chunks:
        module_id = _module_id(stage, part_index if part_total > 1 else None, used_ids)
        module_of_chunk.append(module_id)
        for member in members:
            module_of_task[member.task_id] = module_id

    main_nodes: list[WorkflowNode] = [
        StartNode(node_id="start", name="开始", config=StartConfig(inputs=[_SPEC_INPUT]),
                  outputs=[Port(port="out")]),
    ]
    main_edges: list[ControlEdge] = []
    cross_bindings: list[DataBinding] = []
    modules: list[WorkflowModule] = []

    for (stage, part_index, part_total, members), module_id in zip(chunks, module_of_chunk):
        member_ids = [task.task_id for task in members]
        module_name = stage if part_total == 1 else f"{stage} ({part_index}/{part_total})"

        inner_nodes: list[WorkflowNode] = [
            StartNode(node_id="start", name=f"{module_name} 开始", config=StartConfig(inputs=[]),
                      outputs=[Port(port="out")]),
        ]
        inner_nodes.extend(task_node(task) for task in members)

        inner_depended = {dependency for task in members for dependency in task.dependencies
                          if module_of_task.get(dependency) == module_id}
        leaves = [task.task_id for task in members if task.task_id not in inner_depended]
        inner_outputs = [WorkflowOutput(id=f"out-{index}", name=f"交付 {task_id}", source_node_id=task_id,
                                        source_field="result")
                         for index, task_id in enumerate(leaves, start=1)]
        inner_nodes.append(EndNode(node_id="end", name=f"{module_name} 结束",
                                   config=EndConfig(outputs=inner_outputs), inputs=[Port(port="in")]))

        inner_edges: list[ControlEdge] = []
        for task in members:
            internal = [dependency for dependency in task.dependencies
                        if module_of_task.get(dependency) == module_id]
            if not internal:
                inner_edges.append(ControlEdge(source_node_id="start", target_node_id=task.task_id,
                                               source_port="out", target_port="in"))
            for dependency in internal:
                inner_edges.append(ControlEdge(source_node_id=dependency, target_node_id=task.task_id,
                                               source_port="result", target_port="in"))
        for task_id in leaves:
            inner_edges.append(ControlEdge(source_node_id=task_id, target_node_id="end",
                                           source_port="result", target_port="in"))

        inner_bindings: list[DataBinding] = []
        for task in members:
            for item in task.inputs:
                if item.kind == "spec":
                    source = SpecFieldSource(pointer="/requirements")
                    target = DataTarget(node_id=task.task_id, field="requirements")
                    inner_bindings.append(DataBinding(binding_id=_binding_id(len(inner_bindings) + 1),
                                                      source=source, target=target))
                    continue
                producer_module = module_of_task.get(item.task_id)
                if producer_module is None or producer_module == module_id:
                    # 未知上游留在模块内，由校验器定位；跨模块引用才提到主画布
                    inner_bindings.append(DataBinding(
                        binding_id=_binding_id(len(inner_bindings) + 1),
                        source=NodeOutputSource(node_id=item.task_id, field=item.deliverable_id),
                        target=DataTarget(node_id=task.task_id, field="input")))
                    continue
                cross_bindings.append(DataBinding(
                    binding_id=_binding_id(len(cross_bindings) + 1),
                    source=NodeOutputSource(node_id=producer_module, field=item.deliverable_id),
                    target=DataTarget(node_id=module_id, field="input")))

        requirement_refs = _ordered_unique(
            [requirement_id for task in members for requirement_id in task.source_requirement_ids])
        deliverable_fields = _ordered_unique([item.id for task in members for item in task.deliverables])
        summary = f"阶段 {stage}，{len(members)} 个任务"

        main_nodes.append(SubflowNode(
            node_id=module_id,
            name=module_name,
            task_refs=member_ids,
            requirement_refs=requirement_refs,
            config=SubflowConfig(module_id=module_id, name=module_name, summary=summary,
                                 task_count=len(members)),
            inputs=[Port(port="in")],
            outputs=[Port(port="result", fields=deliverable_fields)],
        ))
        modules.append(WorkflowModule(
            module_id=module_id,
            name=module_name,
            summary=summary,
            nodes=inner_nodes,
            edges=inner_edges,
            data_bindings=inner_bindings,
            resource_bindings=[],
            task_refs=member_ids,
        ))

    stage_of = {task.task_id: task.stage for task in tasks}
    for (stage, _, _, members), module_id in zip(chunks, module_of_chunk):
        upstream: list[str] = []
        for task in members:
            for dependency in task.dependencies:
                dependency_stage = stage_of.get(dependency)
                if dependency_stage is None:
                    continue
                dependency_module = module_of_task[dependency]
                if dependency_module != module_id and dependency_module not in upstream:
                    upstream.append(dependency_module)
        if not upstream:
            main_edges.append(ControlEdge(source_node_id="start", target_node_id=module_id,
                                          source_port="out", target_port="in"))
        for dependency_module in upstream:
            main_edges.append(ControlEdge(source_node_id=dependency_module, target_node_id=module_id,
                                          source_port="result", target_port="in"))

    downstream = {edge.source_node_id for edge in main_edges}
    leaf_modules = [module_id for module_id in module_of_chunk if module_id not in downstream]
    outputs = [WorkflowOutput(id=f"out-{index}", name=f"交付 {module_id}", source_node_id=module_id,
                              source_field="result")
               for index, module_id in enumerate(leaf_modules, start=1)]
    main_nodes.append(EndNode(node_id="end", name="结束", config=EndConfig(outputs=outputs),
                              inputs=[Port(port="in")]))
    for module_id in leaf_modules:
        main_edges.append(ControlEdge(source_node_id=module_id, target_node_id="end",
                                      source_port="result", target_port="in"))
    return main_nodes, main_edges, cross_bindings, modules, outputs


def compile_workflow(
    proposal: TaskProposal,
    *,
    workflow_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    spec_revision_id: uuid.UUID | None = None,
    plan_revision_id: uuid.UUID | None = None,
    workflow_type: WorkflowType = WorkflowType.SOFTWARE_DEVELOPMENT,
    revision: int = 0,
    max_inline_tasks: int = DEFAULT_MAX_INLINE_TASKS,
    max_module_tasks: int = DEFAULT_MAX_MODULE_TASKS,
) -> WorkflowDefinition:
    """把一次任务提案转成工作流草稿；同输入必得同一 workflow_id。

    `max_inline_tasks` 决定何时从平铺切换为模块化；`max_module_tasks` 限制单个模块的
    任务数。两者与 `workflow_type` 都参与 identity：同一计划可以为构建期与运行期
    各生成一份草稿，结构不同则 workflow_id 不同，避免同 ID 两种内容。
    """

    if max_inline_tasks < 1 or max_module_tasks < 1:
        raise ValueError("max_inline_tasks 与 max_module_tasks 必须为正整数")

    tasks = list(proposal.tasks)
    if len(tasks) > max_inline_tasks:
        nodes, edges, bindings, modules, outputs = _fold_modules(tasks, max_module_tasks)
    else:
        nodes, edges, bindings, outputs = _flat_compile(tasks)
        modules = []

    return WorkflowDefinition(
        workflow_id=workflow_id or _workflow_identity(
            tasks, spec_revision_id, workflow_type=workflow_type,
            max_inline_tasks=max_inline_tasks, max_module_tasks=max_module_tasks),
        project_id=project_id,
        spec_revision_id=spec_revision_id,
        plan_revision_id=plan_revision_id,
        workflow_type=workflow_type,
        nodes=nodes,
        edges=edges,
        data_bindings=bindings,
        resource_bindings=[],
        modules=modules,
        inputs=[_SPEC_INPUT],
        outputs=outputs,
        execution_policy={"max_parallel": DEFAULT_MAX_PARALLEL, "fail_fast": True, "budget_tokens": None},
        revision=revision,
    )


def compile_plan_tasks(tasks: Sequence[Task], **kwargs) -> WorkflowDefinition:
    """从已保存 PlanRevision 的任务列表生成兼容工作流（不修改原计划）。"""

    questions = [] if tasks else ["该计划没有任务，无法生成工作流"]
    return compile_workflow(TaskProposal(schema_version="1.0", tasks=list(tasks), blocking_questions=questions), **kwargs)


__all__ = [
    "DEFAULT_MAX_INLINE_TASKS",
    "DEFAULT_MAX_MODULE_TASKS",
    "DEFAULT_MAX_PARALLEL",
    "compile_plan_tasks",
    "compile_workflow",
    "task_node",
]
