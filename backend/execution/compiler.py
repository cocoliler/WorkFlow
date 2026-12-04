"""将已冻结的旧 PlanRevision 转成 S4.1 支持的执行图。"""
from collections import defaultdict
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
DEEPSEEK_BUDGET = {"model_calls": 6, "tool_calls": 16, "total_tokens": 16000,
                   "output_tokens": 512, "duration_seconds": 90, "max_repairs": 2}


DELEGATION_BUDGET = {**DEEPSEEK_BUDGET, "model_calls": 10, "tool_calls": 28,
                     "total_tokens": 24000, "duration_seconds": 120}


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
