"""将已冻结的旧 PlanRevision 转成 S4.1 支持的执行图。"""
from collections import Counter, defaultdict
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import re

from backend.discussions.errors import ApiError
from backend.planning.se_contracts.constants import MAX_NODE_DELIVERABLES, MAX_TASK_DELIVERABLES
from backend.planning.ui_requirements import ui_design_context
from .runtime import NODE_DEADLINE_SECONDS


PROFILE = "engineering.native.fixture/v1"
EXECUTOR = "engineering.native"
RESOURCE = {
    "binding_id": "native-fixture",
    "executor": EXECUTOR,
    "profile_revision": PROFILE,
    "model_ref": "deterministic.fixture/v1",
    "tool_registry_version": "scoped-file/v1",
    "permission_policy_ref": "trusted-run-directory/v1",
    "verification_profile_ref": "fixture-evidence/v1",
    "budget": {"model_calls": 2, "tool_calls": 1 + MAX_TASK_DELIVERABLES, "total_tokens": 0, "duration_seconds": NODE_DEADLINE_SECONDS},
}


DEEPSEEK_PROFILE = "engineering.native.deepseek/v1"
DELEGATION_PROFILE = "engineering.native.deepseek.delegation/v1"
# 每次模型调用都会重发累计上下文；实测单轮 8k–12k token（读过上游产物、写大文件时最高）。
# 按 9k 标定时，19 次调用就吃掉 204k，24 次调用授权 (216k) 会先于调用次数耗尽。
# 调用次数已经授权，token 额度就必须覆盖这些调用，否则节点会在调用次数还没用完时先耗尽额度。
TOKENS_PER_MODEL_CALL = 12_000
DEEPSEEK_BUDGET = {"model_calls": 6, "tool_calls": 16, "total_tokens": 6 * TOKENS_PER_MODEL_CALL,
                   "output_tokens": 8192, "duration_seconds": 90, "max_repairs": 2,
                   "token_budget_mode": "soft"}


DELEGATION_BUDGET = {**DEEPSEEK_BUDGET, "model_calls": 16, "tool_calls": 44,
                     "total_tokens": 16 * TOKENS_PER_MODEL_CALL, "duration_seconds": 150}
DOCUMENTATION_MIN_DURATION_SECONDS = 180
DOCUMENTATION_EXTRA_CALLS = 4
DOCUMENTATION_EXTRA_TOOLS = 10

MODEL_CALLS_PER_EXTRA_OUTPUT = 8
TOOL_CALLS_PER_EXTRA_OUTPUT = 10
TOKENS_PER_EXTRA_OUTPUT = 32_000
TOKENS_PER_INPUT_ARTIFACT = 8_000


#: 前端页面任务需要读取上游逻辑、分块写入较长 HTML 并可能修复验收问题，额度和时长单独放宽。
FRONTEND_MODEL_CALLS = 14
FRONTEND_TOOL_CALLS = 48
FRONTEND_TOKENS_PER_CALL = 18_000
FRONTEND_DURATION_SECONDS = 180


def node_budget(output_count, input_count=0, *, allow_delegation=False, frontend=False):
    """按节点产物数与输入数派生预算：多一个产物就要多几轮读写、修复与复验。

    固定预算会让「产物越多、越容易撞调用上限」的节点必然失败；预算必须跟着
    任务粒度走，否则规划层无论怎么拆都无法在执行器里收敛。

    委派模式下父子会话各自持有上下文，同一产物会被处理两遍（子代理写、父代理
    合并与复验），额度必须同时覆盖子会话预留和父会话等待/合并的轮次。

    汇总类任务（如验收演示）要读完所有上游产物，每份都会进入上下文并随轮次累积；
    只按产物数给额度会让它在最后一轮前耗尽。调用次数一旦授权，token 额度必须够
    这些轮次全部执行，否则会出现「还有调用次数、却连一次完整输出都发不出」的失败。

    ``frontend`` 表示该节点交付交互式前端页面：需要更多模型回合、工具调用（读取
    上游逻辑、分块写入、静态/功能验收修复）以及更宽的上下文与输出 token 空间。
    """
    base = DELEGATION_BUDGET if allow_delegation else DEEPSEEK_BUDGET
    extra = max(0, int(output_count) - 1)
    inputs = max(0, int(input_count))
    calls = base["model_calls"] + MODEL_CALLS_PER_EXTRA_OUTPUT * extra
    total_tokens = max(base["total_tokens"] + TOKENS_PER_EXTRA_OUTPUT * extra,
                       calls * TOKENS_PER_MODEL_CALL) + TOKENS_PER_INPUT_ARTIFACT * inputs
    tool_calls = base["tool_calls"] + TOOL_CALLS_PER_EXTRA_OUTPUT * extra
    duration = base["duration_seconds"]
    if frontend:
        calls = max(calls, FRONTEND_MODEL_CALLS)
        tool_calls = max(tool_calls, FRONTEND_TOOL_CALLS)
        total_tokens = max(total_tokens, calls * FRONTEND_TOKENS_PER_CALL)
        duration = max(duration, FRONTEND_DURATION_SECONDS)
    return {**base,
            "model_calls": calls,
            "tool_calls": tool_calls,
            # 追加产物与输入带来的读写开销之外，再按已授权的调用数兜底每次调用的上下文成本；
            # 输入额度单独叠加，避免按调用数兜底后把「读更多上游产物」的增量吃掉。
            "total_tokens": total_tokens,
            "duration_seconds": duration}


RUN_MODEL_CALLS_FLOOR = 28
RUN_TOKENS_FLOOR = 96_000


def inferred_target_path(deliverable_id):
    """旧计划没有 target_path 时的兜底文件名。

    只是可用的唯一名字，不保证与模型代码里的 import 一致；清单会标记 inferred，
    提醒重新规划时补上真实路径。
    """
    stem = re.sub(r"[^a-z0-9]+", "_", str(deliverable_id).casefold()).strip("_")
    return (stem or "artifact") + ".py"


def run_budget_limits(ir, attempts=1):
    """整轮上限取各节点预算之和，并保留原有下限。

    每个节点已受 model_budget 限制，总和才是这笔 run 真正被授权的上界。固定上限会
    先于节点预算耗尽（单节点 4 个产物就要 30 次调用），把合法计划在中途拦下。返工
    会重跑生产节点，每次尝试都各自持有一份节点预算，整轮上限必须按尝试次数放大，
    否则第二次尝试会被整轮额度提前拦下。
    """
    budgets = [node["model_budget"] for node in ir.get("nodes", ())
               if isinstance(node.get("model_budget"), dict)]
    rounds = max(1, int(attempts))
    return {"model_calls": max(RUN_MODEL_CALLS_FLOOR, sum(item["model_calls"] for item in budgets)) * rounds,
            "total_tokens": max(RUN_TOKENS_FLOOR, sum(item["total_tokens"] for item in budgets)) * rounds}


def granularity_issues(tasks):
    """单节点产物数量必须落在预算覆盖的范围内。"""
    return [{"path": f"/tasks/{task_id}/deliverables", "task_id": task_id,
             "message": f"{task_id} 声明了 {len(task.deliverables)} 个产物，超过单节点预算 {MAX_NODE_DELIVERABLES}"}
            for task_id, task in sorted(tasks.items()) if len(task.deliverables) > MAX_NODE_DELIVERABLES]


def deepseek_resource(model, allow_delegation=False):
    return {
        **RESOURCE, "binding_id": "native-deepseek",
        "profile_revision": DELEGATION_PROFILE if allow_delegation else DEEPSEEK_PROFILE,
        "model_ref": model,
        "tool_registry_version": "scoped-delegation/v1" if allow_delegation else "scoped-artifact/v1",
        "verification_profile_ref": "static-source/v1",
        "budget": DELEGATION_BUDGET if allow_delegation else DEEPSEEK_BUDGET,
    }


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(dump(value).encode("utf-8")).hexdigest()


def invalid_graph(message):
    return ApiError("INVALID_EXECUTION_GRAPH", message, status=422)


def validate_executor(executor):
    if executor.casefold() in {"coding.codex", "coding.claude", "coding.opencode"}:
        raise ApiError("EXTERNAL_AGENT_EXECUTOR_REMOVED", "外部 Coding Agent 执行器已停用", status=422)
    if executor != EXECUTOR:
        raise ApiError("UNSUPPORTED_EXECUTOR", "执行器未在服务端注册", status=422)


def ordered_nodes(graph):
    """拓扑顺序只依赖显式边，阶段顺序和视觉布局不影响调度。"""
    parents = {node["node_id"]: [] for node in graph["nodes"]}
    for edge in graph["control_edges"]:
        parents[edge["to"]].append(edge["from"])
    try:
        return tuple(TopologicalSorter(parents).static_order())
    except CycleError:
        raise invalid_graph("任务控制依赖存在环") from None


def compile_ir(package, resource=RESOURCE):
    tasks = {task["task_id"]: task for task in package["tasks"]}
    if not tasks or len(tasks) != len(package["tasks"]):
        raise invalid_graph("需要非空且身份唯一的冻结任务")

    requirements = package["requirement_sources"]
    stages = defaultdict(list)
    graph = {"schema_version": "execution-ir/v1", "source": {
        **{key: package[key] for key in ("project_id", "spec_revision_id", "spec_hash", "plan_revision_id",
                                        "plan_hash", "origin_mode")},
        "workflow_revision_id": None,
    }, "nodes": [], "control_edges": [], "data_bindings": [], "resource_bindings": [resource]}

    for task_id, task in sorted(tasks.items()):
        dependencies = task["dependencies"]
        deliverables = {item["id"]: item["text"] for item in task["deliverables"]}
        outputs = sorted(deliverables)
        if len(set(dependencies)) != len(dependencies) or any(dep not in tasks for dep in dependencies):
            raise invalid_graph("任务包含重复或未知的控制依赖")
        if not outputs or len(deliverables) != len(task["deliverables"]) or not task["acceptance_criteria"]:
            raise invalid_graph("任务缺失有效的产物或验收条件")
        if set(task["source_requirement_ids"]) - requirements.keys():
            raise invalid_graph("节点引用了未知的签收需求")
        stages[task["stage"]].append(task_id)
        graph["control_edges"].extend({"from": source, "to": task_id, "on": "success"} for source in dependencies)
        graph["nodes"].append({
            "node_id": task_id, "source_task_id": task_id, "title": task["name"], "objective": task["description"],
            "kind": "agent", "requirement_refs": sorted(task["source_requirement_ids"]),
            "acceptance_criteria": task["acceptance_criteria"], "input_ports": [],
            "output_ports": [
                {"id": output, "type": "artifact_ref", "required": True,
                 **({"description": deliverables[output]} if resource["profile_revision"] in {DEEPSEEK_PROFILE, DELEGATION_PROFILE} else {})}
                for output in outputs
            ],
            "resource_binding_id": resource["binding_id"],
            "policy": {"max_attempts": 1, "approval": "explicit_start", "workspace_access": "scoped_write"},
        })
    graph["stages"] = [{"stage_id": stage_id, "node_ids": ids, "gate": None} for stage_id, ids in sorted(stages.items())]
    graph["control_edges"].sort(key=lambda edge: (edge["from"], edge["to"], edge["on"]))

    ancestors = {}
    for task_id in ordered_nodes(graph):
        direct = tasks[task_id]["dependencies"]
        ancestors[task_id] = set(direct).union(*(ancestors[parent] for parent in direct))
    for node in graph["nodes"]:
        task_id = node["node_id"]
        for i, ref in enumerate(tasks[task_id]["inputs"], 1):
            port = f"in-{i}"
            binding = {"to_node": task_id, "to_port": port}
            if ref["kind"] == "spec" and ref["requirement_id"] in requirements:
                binding.update(type="spec_ref", requirement_id=ref["requirement_id"])
            elif ref["kind"] == "task" and ref["task_id"] in ancestors[task_id] and any(
                item["id"] == ref["deliverable_id"] for item in tasks[ref["task_id"]]["deliverables"]
            ):
                binding.update(type="artifact_ref", from_node=ref["task_id"], from_port=ref["deliverable_id"])
            else:
                raise invalid_graph("数据输入缺少有效的规格、前置任务或产物端口")
            graph["data_bindings"].append(binding)
            node["input_ports"].append({"id": port, "type": binding["type"], "required": True})
    graph["data_bindings"].sort(key=lambda ref: (ref.get("from_node", ""), ref.get("from_port", ""),
                                                ref["to_node"], ref["to_port"], ref["type"]))
    return graph

def capability_issues(content):
    """与规划侧共用同一任务能力映射，避免规划产出执行器无法识别的类别。"""
    from backend.planning.task_capabilities import capability_issues as engineering_issues

    return engineering_issues(content.capability_requirements.engineering, content.tasks)


def _package_graph(content):
    from backend.planning.engineering_package import _projected_edges
    from backend.planning.se_contracts.generated import NodeType, WorkflowType, workflow_hash
    from backend.planning.workflow_checks import inspect
    from backend.planning.workflow_compiler import (
        ENGINEERING_PROJECTIONS, PACKAGE_PROJECTION, _task_bindings, task_node,
    )

    tasks = {task.task_id: task for task in content.tasks}
    projection = content.engineering_workflow
    if projection is None or len(tasks) != len(content.tasks):
        raise invalid_graph("缺少完整的工程工作流或存在重复任务")
    definition = projection.definition
    identities = (definition.project_id, definition.spec_revision_id, definition.plan_revision_id)
    expected = (content.project_id, content.source_spec.revision_id, content.frozen_plan.revision_id)
    policy = definition.execution_policy
    if (definition.workflow_type != WorkflowType.SOFTWARE_DEVELOPMENT or identities != expected
            or workflow_hash(definition) != projection.content_hash
            or policy.get("plan_projection") not in ENGINEERING_PROJECTIONS):
        raise invalid_graph("工程工作流来源、版本或摘要不匹配")
    if not inspect(definition)["valid"]:
        raise invalid_graph("工程图含未通过的结构或数据契约校验")
    if set(policy) - {"max_parallel", "fail_fast", "budget_tokens", "plan_projection", "work_packages",
                      "blueprint", "module_edges", "boundary_edges"}:
        raise invalid_graph("工程投影包含未知执行策略")
    if (policy.get("fail_fast", True) is not True or policy.get("budget_tokens") is not None
            or policy.get("max_parallel", 3) != 3):
        raise invalid_graph("工程投影包含未知执行策略")
    if any(node.type not in {NodeType.START, NodeType.END, NodeType.TASK, NodeType.SUBFLOW}
           for scope in (definition, *definition.modules) for node in scope.nodes):
        raise invalid_graph("工程投影包含未支持节点")
    task_nodes = [node for scope in (definition, *definition.modules) for node in scope.nodes
                  if node.type == NodeType.TASK]
    if (len(task_nodes) != len(tasks) or any(node.node_id not in tasks or node != task_node(tasks[node.node_id])
                                            for node in task_nodes)):
        raise invalid_graph("工程投影的任务契约与冻结任务不一致")
    expected_edges = {(parent, task.task_id) for task in tasks.values() for parent in task.dependencies}
    frozen_edges = [(edge.source, edge.target) for edge in content.derivation.edges]
    try:
        _, projected_edges = _projected_edges(definition)
    except (KeyError, TypeError, ValueError):
        raise invalid_graph("工程投影的边界契约无效") from None
    if projected_edges != expected_edges or Counter(frozen_edges) != Counter(expected_edges):
        raise invalid_graph("工程投影与冻结任务的控制依赖不一致")

    positions = {item.id: index for index, item in enumerate(content.source_spec.content.requirements)}
    def data_key(binding):
        return (binding.target.node_id, binding.target.field, dump(binding.source.model_dump(mode="json")))

    projected_data = (binding for scope in (definition, *definition.modules) for binding in scope.data_bindings
                      if binding.target.node_id in tasks)
    if Counter(map(data_key, projected_data)) != Counter(map(data_key, _task_bindings(content.tasks, positions))):
        raise invalid_graph("工程投影与冻结任务的数据输入不一致")

    packages = {row.id: row for row in content.modules}
    if len(packages) != len(content.modules) or any(set(row.task_ids) - tasks.keys() for row in packages.values()):
        raise invalid_graph("工作包或设计模块含重复标识或未知任务")
    if content.blueprint.basis == "STAGED":
        owners = {task_id: row.id for row in packages.values() for task_id in row.task_ids}
        if (policy.get("plan_projection") != PACKAGE_PROJECTION or policy.get("module_edges") != "overview_only"
                or sum(len(row.task_ids) for row in packages.values()) != len(tasks) or owners.keys() != tasks.keys()
                or any(row.kind != "WORK_PACKAGE" for row in packages.values())):
            raise invalid_graph("分层工程投影缺少唯一的工作包归属")
        aliases = policy.get("work_packages", {})
        if (Counter(aliases.values()) != Counter(packages.keys())
                or set(aliases) != {row.module_id for row in definition.modules}
                or any(set(row.task_refs) != set(packages[aliases[row.module_id]].task_ids)
                       for row in definition.modules)):
            raise invalid_graph("工程投影的工作包成员不一致")
        expected_boundary = {(source, target, owners[source], owners[target])
                             for source, target in expected_edges if owners[source] != owners[target]}
        try:
            boundary = [(edge["source_task_id"], edge["target_task_id"], aliases[edge["source_module_id"]],
                         aliases[edge["target_module_id"]]) for edge in policy["boundary_edges"]]
        except (KeyError, TypeError):
            raise invalid_graph("跨工作包边缺少任务或模块引用") from None
        if Counter(boundary) != Counter(expected_boundary):
            raise invalid_graph("跨工作包控制依赖与冻结任务不一致")
        declared = {(row.id, output.id) for row in packages.values() for output in row.outputs}
        exports = [(row.package_id, row.output_id) for row in content.work_package_artifacts]
        if (Counter(exports) != Counter(declared)
                or any(owners.get(row.task_id) != row.package_id
                       or row.deliverable_id not in {item.id for item in tasks[row.task_id].deliverables}
                       for row in content.work_package_artifacts)):
            raise invalid_graph("工作包产物没有唯一的冻结生产任务")
        references = [ref for row in packages.values() for ref in row.inputs]
        if content.blueprint.milestones:
            milestones = content.blueprint.milestones
            references.extend((milestones.integration, milestones.verification, milestones.delivery))
        if any((ref.package_id, ref.output_id) not in declared for ref in references):
            raise invalid_graph("工作包输入或里程碑引用了未知的产物")
    if content.engineering_contract is not None:
        from backend.planning.pm.staged_contracts import EngineeringContract, StageIssue, contract_projection
        try:
            contract = EngineeringContract.model_validate(
                content.engineering_contract.definition.model_dump(mode="json"))
            if contract_projection(contract)["content_hash"] != content.engineering_contract.content_hash:
                raise invalid_graph("工程契约摘要与定义不匹配")
            if content.blueprint.basis == "STAGED":
                packages = {row.id: row for row in content.modules if row.kind == "WORK_PACKAGE"}
                contract.check(packages)
        except (ValueError, KeyError, TypeError, StageIssue) as error:
            raise invalid_graph("工程契约与冻结工作包不一致：" + str(error)) from None
    elif content.blueprint.basis == "STAGED" and content.frozen_plan.origin_mode == "REAL":
        raise invalid_graph("分阶段真实计划缺少冻结工程契约")
    return tasks


def derive_batches(dependencies):
    """按冻结依赖重算 Kahn 批次，与规划层 ``kahn_batches`` 同语义。

    每轮冻结当前 frontier 作为一批；处理数小于任务总数说明存在环。
    """
    children = defaultdict(list)
    indegree = {task_id: 0 for task_id in dependencies}
    for task_id, parents in dependencies.items():
        for parent in parents:
            if parent not in dependencies:
                raise invalid_graph("任务依赖引用未知任务")
            children[parent].append(task_id)
            indegree[task_id] += 1
    frontier = sorted(node for node, degree in indegree.items() if degree == 0)
    batches, processed = [], 0
    while frontier:
        batch = list(frontier)
        batches.append(batch)
        processed += len(batch)
        upcoming = []
        for node in batch:
            for target in children.get(node, ()):
                indegree[target] -= 1
                if indegree[target] == 0:
                    upcoming.append(target)
        frontier = sorted(upcoming)
    if processed != len(indegree):
        raise invalid_graph("任务控制依赖存在环")
    return batches


def verify_parallel_batches(declared, dependencies):
    """冻结计划声明的批次必须等于其冻结依赖的重算结果。

    ``parallel_batches`` 是派生字段，不参与计划内容哈希；冻结后一旦任务依赖或
    批次声明被人为改动，这里必须在绑定阶段拦截，而不是等到调度时静默串行。
    """
    if not declared:
        return
    actual = derive_batches(dependencies)
    expected = [sorted(batch) for batch in declared]
    if [sorted(batch) for batch in actual] != expected:
        raise ApiError("EXECUTION_BATCH_MISMATCH", "冻结计划的并行批次与任务依赖不一致", status=409,
                       detail={"declared_batches": expected, "derived_batches": actual})


def compile_package(package, resource, *, workflow=None):
    """Freeze the planning package into the existing internal execution IR."""
    from backend.planning.contracts import artifact_format, compile_task_contract
    from backend.planning.se_contracts import sha256_hex
    from .workflow import compile_workflow

    content = package.content
    if content.schema_version != "1.0" or sha256_hex(content.model_dump(mode="json", by_alias=True)) != package.package_hash:
        raise ApiError("REVISION_CONFLICT", "工程规划交付包版本或摘要不匹配")
    if package.handoff.status != "AWAITING_EXECUTION_BINDING" or any(
            layer.status == "blocked" for layer in content.validation.layers):
        raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "工程规划交付包不可绑定",
                       status=409, detail={"reasons": package.handoff.reasons})
    tasks = _package_graph(content)
    verify_parallel_batches(content.derivation.parallel_batches,
                            {task_id: task.dependencies for task_id, task in tasks.items()})
    if issues := granularity_issues(tasks):
        raise ApiError("EXECUTION_PLAN_GRANULARITY", "任务粒度过大，请按单节点产物预算拆分后重新冻结",
                       status=422, issues=issues)
    spec, plan = content.source_spec, content.frozen_plan
    if (plan.origin_mode != "REAL" or spec.signoff.get("content_hash") != spec.content_hash
            or any(not spec.signoff.get(key) for key in ("draft_id", "review_id", "confirmed_at"))):
        raise invalid_graph("规格签收凭证或规划模式无效")
    requirements = {item.id for item in spec.content.requirements}
    if set(spec.requirement_sources) != requirements:
        raise invalid_graph("需求来源包含未知的需求 ID")
    capabilities = {row.task_id: row.capability for row in content.capability_requirements.engineering}
    if (capabilities.keys() != tasks.keys() or len(capabilities) != len(content.capability_requirements.engineering)
            or set(content.implementation_constraints) - tasks.keys()):
        raise invalid_graph("能力或实施约束与冻结任务不一致")
    approved = set(content.confirmed_assumption_ids)
    assumed = {assumption.id for task in tasks.values() for assumption in task.assumptions}
    if approved != assumed or len(approved) != len(content.confirmed_assumption_ids):
        raise invalid_graph("冻结计划的假设确认与任务不一致")
    if resource["profile_revision"] != PROFILE and (issues := capability_issues(content)):
        raise ApiError("EXECUTION_CAPABILITY_UNSUPPORTED", "当前原生执行器无法承接部分冻结任务",
                       status=422, issues=issues)

    frozen = {"project_id": str(content.project_id), "spec_revision_id": str(spec.revision_id),
              "spec_hash": spec.content_hash, "plan_revision_id": str(plan.revision_id), "plan_hash": plan.content_hash,
              "origin_mode": plan.origin_mode, "requirement_sources": spec.requirement_sources,
              "tasks": [task.model_dump(mode="json") for task in content.tasks]}
    ir = compile_workflow(frozen, workflow, resource) if workflow else compile_ir(frozen, resource)
    template_body = {
        "template_id": "software-development/engineering-native-v1",
        "nodes": [
            {
                "task_id": task.task_id,
                "stage": task.stage,
                "category": task.category,
                "assigned_role": task.assigned_role,
                "capabilities": capabilities[task.task_id],
                "dependencies": sorted(task.dependencies),
            }
            for task in sorted(content.tasks, key=lambda item: item.task_id)
        ],
        "verification_profile_ref": resource.get("verification_profile_ref"),
    }
    ir["template"] = {
        **template_body,
        "template_version": sha256_hex(template_body),
        "parent_workflow_id": (
            str(content.frozen_plan.parent_plan_id)
            if content.frozen_plan.parent_plan_id else None
        ),
        "inheritance": "INCREMENTAL" if content.frozen_plan.parent_plan_id else "ROOT",
    }
    if content.blueprint.basis == "STAGED":
        ir["max_parallel"] = 2
    ir["source"].update(package_hash=package.package_hash, package_schema_version=content.schema_version,
                        engineering_workflow_hash=content.engineering_workflow.content_hash)
    delegation = resource["profile_revision"] == DELEGATION_PROFILE

    def is_frontend_task(task):
        return any((item.target_path or "").casefold() == "frontend.html" for item in task.deliverables)

    for node in ir["nodes"]:
        if node.get("kind") in {"agent", "llm"} and "model_budget" not in node:
            task = tasks.get(node.get("source_task_id"))
            budget = node_budget(
                len(node["output_ports"]), len(node.get("input_ports", ())),
                allow_delegation=delegation,
                frontend=bool(task and is_frontend_task(task)),
            )
            if capabilities.get(node.get("source_task_id")) == "engineering.documentation":
                calls = budget["model_calls"] + DOCUMENTATION_EXTRA_CALLS
                budget = {
                    **budget,
                    "model_calls": calls,
                    "tool_calls": budget["tool_calls"] + DOCUMENTATION_EXTRA_TOOLS,
                    "total_tokens": max(
                        budget["total_tokens"],
                        calls * TOKENS_PER_MODEL_CALL,
                    ),
                    "duration_seconds": max(
                        budget["duration_seconds"], DOCUMENTATION_MIN_DURATION_SECONDS,
                    ),
                }
            node["model_budget"] = budget
    modules_by_task = defaultdict(list)
    ui_design = ui_design_context(spec.content)
    compact_ui_design = {key: ui_design.get(key) for key in ("required", "deliverable", "reason")}
    compact_ui_design["capabilities"] = [item["id"] for item in ui_design.get("capabilities", [])]
    for module in sorted(content.modules, key=lambda row: row.id):
        for task_id in module.task_ids:
            modules_by_task[task_id].append(module)
    contract_projection = (content.engineering_contract.model_dump(mode="json")
                           if content.engineering_contract is not None else None)
    for node in ir["nodes"]:
        if (task_id := node["source_task_id"]) is None:
            continue
        task = tasks[task_id]
        modules = modules_by_task[task_id]
        upstream = sorted({(ref.task_id, ref.deliverable_id) for ref in task.inputs if ref.kind == "task"})
        ports = []
        for port in node["output_ports"]:
            item = next(entry for entry in task.deliverables if entry.id == port["id"])
            fmt = artifact_format(item.model_dump(mode="json"))
            # 推断路径必须全局唯一：不同任务常使用同名交付物（如都为 patch），
            # 只按 deliverable id 推断会把两个任务的产物落到同一路径导致组装冲突。
            default_path = inferred_target_path(f"{task_id}_{port['id']}")
            if fmt == "bundle/tar":
                default_path = default_path.removesuffix(".py") + ".tar"
            elif fmt == "artifact/stream":
                default_path = default_path.removesuffix(".py") + ".md"
            ports.append({**port, "description": item.text,
                          "format": fmt,
                          "target_path": item.target_path or default_path,
                          "target_path_inferred": item.target_path is None})
        node["output_ports"] = ports
        understanding = content.blueprint.understanding
        contract = compile_task_contract(
            task.model_dump(mode="json"),
            spec.content,
            verification_profile=resource.get("verification_profile_ref"),
        )
        owner_package = next((row.id for row in modules
                              if row.kind == "WORK_PACKAGE" and task_id in row.task_ids), None)
        node["task_context"] = {
            "capability": capabilities[task_id],
            **({"package_id": owner_package} if owner_package is not None else {}),
            **({"engineering_contract": contract_projection} if contract_projection is not None else {}),
            "project": {"name": spec.content.product_name,
                        "summary": understanding.summary if understanding else spec.content.background},
            "modules": [{"id": row.id, "name": row.name, "kind": row.kind, "objective": row.objective,
                         "design_module_ids": row.design_module_ids, "interfaces": row.interfaces,
                         "local_constraints": row.local_constraints} for row in modules],
            "ui_design": ui_design if is_frontend_task(task) else compact_ui_design,
            "planning_constraints": content.planning_constraints,
            "implementation_constraints": content.implementation_constraints.get(task_id, []),
            "spec_constraints": {"technical": spec.content.technical_constraints,
                                 "development": spec.content.development_constraints,
                                 "delivery": spec.content.delivery_requirements},
            "confirmed_assumptions": [row.model_dump(mode="json") for row in task.assumptions],
            "input_contract": [row.model_dump(mode="json") for row in task.inputs],
            "upstream_contracts": [
                {"task_id": producer, "deliverable_id": deliverable,
                 "description": next(item.text for item in tasks[producer].deliverables if item.id == deliverable),
                 "interfaces": list(dict.fromkeys(line for row in modules_by_task[producer] for line in row.interfaces))}
                for producer, deliverable in upstream
            ],
            "workspace_access": node["policy"]["workspace_access"],
            "package_artifacts": [row.model_dump(mode="json") for row in content.work_package_artifacts if row.task_id == task_id],
            "contract": contract,
        }
    return ir
