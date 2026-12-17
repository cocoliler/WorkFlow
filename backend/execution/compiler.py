"""将已冻结的旧 PlanRevision 转成 S4.1 支持的执行图。"""
from collections import Counter, defaultdict
from graphlib import CycleError, TopologicalSorter
import hashlib
import json

from backend.discussions.errors import ApiError
from backend.planning.se_contracts.constants import MAX_TASK_DELIVERABLES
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
DEEPSEEK_BUDGET = {"model_calls": 6, "tool_calls": 16, "total_tokens": 32000,
                   "output_tokens": 8192, "duration_seconds": 90, "max_repairs": 2}


DELEGATION_BUDGET = {**DEEPSEEK_BUDGET, "model_calls": 10, "tool_calls": 28,
                     "total_tokens": 48000, "duration_seconds": 120}


RUN_MODEL_CALLS_FLOOR = 28
RUN_TOKENS_FLOOR = 96000
EXTRA_DELIVERABLE_MODEL_CALLS = 8
EXTRA_DELIVERABLE_TOOL_CALLS = 10
EXTRA_DELIVERABLE_TOKENS = 24000


def node_budget(deliverables, *, allow_delegation=False):
    """Derive one node budget from the number of independently verified outputs."""
    if type(deliverables) is not int or deliverables < 1:
        raise invalid_graph("节点预算需要至少一个产物端口")
    base = DELEGATION_BUDGET if allow_delegation else DEEPSEEK_BUDGET
    extra = deliverables - 1
    return {
        **base,
        "model_calls": base["model_calls"] + extra * EXTRA_DELIVERABLE_MODEL_CALLS,
        "tool_calls": base["tool_calls"] + extra * EXTRA_DELIVERABLE_TOOL_CALLS,
        "total_tokens": base["total_tokens"] + extra * EXTRA_DELIVERABLE_TOKENS,
    }


def run_budget_limits(ir):
    """Return the whole-run limits implied by the frozen agent-node budgets."""
    resources = {item["binding_id"]: item for item in ir["resource_bindings"]}
    model_calls, total_tokens = 0, 0
    for node in ir["nodes"]:
        if node.get("kind") != "agent":
            continue
        resource = resources[node["resource_binding_id"]]
        if resource["profile_revision"] not in {DEEPSEEK_PROFILE, DELEGATION_PROFILE}:
            continue
        budget = node_budget(
            len(node.get("output_ports", ())),
            allow_delegation=resource["profile_revision"] == DELEGATION_PROFILE,
        )
        model_calls += budget["model_calls"]
        total_tokens += budget["total_tokens"]
    return {
        "model_calls": max(RUN_MODEL_CALLS_FLOOR, model_calls),
        "total_tokens": max(RUN_TOKENS_FLOOR, total_tokens),
    }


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
    """Only implementation tasks have a general native source-output executor."""
    supported = {"engineering.implementation"}
    return [{"path": f"/capability_requirements/engineering/{row.task_id}", "task_id": row.task_id,
             "capability": row.capability, "message": f"{row.task_id} 缺少可执行的能力映射（{row.capability}）"}
            for row in content.capability_requirements.engineering if row.capability not in supported]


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
    return tasks


def compile_package(package, resource, *, workflow=None):
    """Freeze the planning package into the existing internal execution IR."""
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
    if content.blueprint.basis == "STAGED":
        ir["max_parallel"] = 2
    ir["source"].update(package_hash=package.package_hash, package_schema_version=content.schema_version,
                        engineering_workflow_hash=content.engineering_workflow.content_hash)
    modules_by_task = defaultdict(list)
    for module in sorted(content.modules, key=lambda row: row.id):
        for task_id in module.task_ids:
            modules_by_task[task_id].append(module)
    for node in ir["nodes"]:
        if (task_id := node["source_task_id"]) is None:
            continue
        task = tasks[task_id]
        modules = modules_by_task[task_id]
        upstream = sorted({(ref.task_id, ref.deliverable_id) for ref in task.inputs if ref.kind == "task"})
        node["output_ports"] = [{**port, "description": next(item.text for item in task.deliverables if item.id == port["id"])}
                                for port in node["output_ports"]]
        understanding = content.blueprint.understanding
        node["task_context"] = {
            "capability": capabilities[task_id],
            "project": {"name": spec.content.product_name,
                        "summary": understanding.summary if understanding else spec.content.background},
            "modules": [{"id": row.id, "name": row.name, "kind": row.kind, "objective": row.objective,
                         "design_module_ids": row.design_module_ids, "interfaces": row.interfaces,
                         "local_constraints": row.local_constraints} for row in modules],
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
        }
    return ir
