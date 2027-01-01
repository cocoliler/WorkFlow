"""Compute impact from signed inputs and reconcile a scoped proposal with a frozen parent."""

from collections import defaultdict

from pydantic import Field, ValidationError

from backend.discussions.errors import ApiError
from .changes import request_scoped
from .repository import plan_content_hash
from .se_contracts import Task, TaskProposal, sha256_hex
from .se_contracts.base import BodyText, Identifier, StrictModel
from .se_contracts.constants import MAX_BLOCKING_QUESTIONS, MAX_TASKS
from .validation import derive
from .workflow_compiler import compile_frozen_plan


class ReplanReply(StrictModel):
    upserts: list[Task] = Field(max_length=MAX_TASKS)
    keep_task_ids: list[Identifier] = Field(max_length=MAX_TASKS)
    remove_task_ids: list[Identifier] = Field(max_length=MAX_TASKS)
    blocking_questions: list[BodyText] = Field(max_length=MAX_BLOCKING_QUESTIONS)


_SYSTEM = (
    "根据新签收规格重新规划指定范围。输入是项目数据，只返回符合 response_schema 的 JSON。"
    "只处理 affected_tasks 和新需求。每项受影响任务必须显式保留、用原 ID 更新、或因规格变化确需删除时标记删除。"
    "更新必须提供完整任务。新增任务使用未使用的新 ID，不得通过删除和新增改换既有任务 ID。"
    "维护依赖和输入交付契约，保留稳定的交付物 ID，保护范围外任务。"
    "必须复用输入中的冻结 engineering_contract：沿用其数据表、字段、API、状态值、模块导出与 export_contracts 参数/错误码，"
    "不得另建表、另定状态或重复导出其他模块符号。"
    "如无法确定实施方案，按原 ID 保留待确认任务并填写 blocking_questions。"
)


def _by_id(rows):
    return {row["id"]: row for row in rows}


def _changed(previous, latest):
    return {key for key in previous.keys() | latest.keys() if previous.get(key) != latest.get(key)}


def _semantic(value):
    if isinstance(value, dict):
        return {key: _semantic(item) for key, item in value.items() if key != "source_seqs"}
    if isinstance(value, list):
        return [_semantic(item) for item in value]
    return value


def _design_scope(source):
    package = source.package if source else None
    if not package:
        return {}, {}, {}
    modules = _by_id(_semantic(package["modules"]))
    design = _semantic(package["design"])
    scoped = {key: {} for key in modules}
    global_items = {}
    for name, value in design.items():
        if name not in {"business_flows", "scenarios", "open_questions", "risks", "boundaries", "external_dependencies"}:
            global_items[name] = value
            continue
        for index, row in enumerate(value):
            identity = row.get("id", str(index))
            refs = {step["module_id"] for step in row.get("steps", [])} | set(row.get("affected_modules", []))
            refs.update(mid for mid, module in modules.items()
                        if row.get("id") in module.get({"business_flows": "flow_ids", "scenarios": "scenario_ids",
                                                   "risks": "risk_ids", "boundaries": "boundary_ids",
                                                   "external_dependencies": "external_dependency_ids"}.get(name, ""), []))
            for mid in refs & modules.keys():
                scoped[mid][(name, identity)] = row
            if not refs:
                global_items[(name, identity)] = row
    trace = _semantic(package["traceability"]["requirements"])
    derived_refs = defaultdict(list)
    for mid, module in modules.items():
        for rid in module["requirement_ids"]:
            derived_refs[rid].append(mid)
    for rid, item in trace.items():
        if not item.get("module_ids") and rid in derived_refs:
            item["module_ids"] = derived_refs[rid]
    for row in _semantic(package["decisions"]):
        if row["status"] != "accepted":
            continue
        refs = set(row.get("module_ids", [])) | {mid for rid in row.get("requirement_ids", [])
                                                for mid in trace.get(rid, {}).get("module_ids", [])}
        for mid in refs & modules.keys():
            scoped[mid][("decision", row["id"])] = row
        if not refs:
            global_items[("decision", row["id"])] = row
    return {key: (item, scoped[key]) for key, item in modules.items()}, trace, global_items


def impact_scope(plan, previous, latest, old_source, new_source):
    old, new = (_by_id(row["content"]["requirements"]) for row in (previous, latest))
    old_modules, old_trace, old_global = _design_scope(old_source)
    new_modules, new_trace, new_global = _design_scope(new_source)
    changed = _changed(old, new)
    modules_changed = set()
    if new_source:
        changed |= _changed(old_trace, new_trace)
        modules_changed = _changed(old_modules, new_modules)
    global_fields = sorted(name for name in _changed(previous["content"], latest["content"]) if name != "requirements")
    global_change = bool(global_fields or (new_source and old_global != new_global) or any(
        scope.get(rid, {}).get("scope") == "global" for scope in (old_trace, new_trace) for rid in changed))
    refs = {rid: set(old_trace.get(rid, {}).get("module_ids", [])) | set(new_trace.get(rid, {}).get("module_ids", []))
            for rid in old.keys() | new.keys()}
    staged = plan.get("staged_plan") or {}
    packages = _by_id(staged.get("blueprint", {}).get("packages", []))
    owners = staged.get("task_packages", {})
    task_modules, direct, children = {}, set(), defaultdict(set)
    tasks = plan["proposal"]["tasks"]
    for task in tasks:
        tid = task["task_id"]
        task_reqs = set(task["source_requirement_ids"]) | {item["requirement_id"] for item in task["inputs"] if item["kind"] == "spec"}
        task_modules[tid] = set(packages.get(owners.get(tid), {}).get("design_module_ids", [])) | {
            mid for rid in task_reqs for mid in refs.get(rid, ())}
        if global_change or changed & task_reqs or modules_changed & task_modules[tid]:
            direct.add(tid)
        for upstream in set(task["dependencies"]) | {item["task_id"] for item in task["inputs"] if item["kind"] == "task"}:
            children[upstream].add(tid)
    affected, pending = set(direct), list(direct)
    while pending:
        downstream = children[pending.pop()] - affected
        affected.update(downstream)
        pending.extend(downstream)
    impacted = modules_changed | {mid for rid in changed for mid in refs.get(rid, ())} | {
        mid for tid in affected for mid in task_modules[tid]}
    if global_change:
        impacted.update(old_modules.keys() | new_modules.keys())
    return {
        "current_spec_revision_id": latest["id"], "current_spec_revision": latest["revision"],
        "previous_spec_revision_id": previous["id"], "stale": previous["id"] != latest["id"],
        "changed_requirement_ids": sorted(changed), "added_requirement_ids": sorted(new.keys() - old.keys()),
        "removed_requirement_ids": sorted(old.keys() - new.keys()), "global_change": global_change,
        "changed_global_fields": global_fields, "changed_module_ids": sorted(modules_changed),
        "affected_module_ids": sorted(impacted), "direct_task_ids": sorted(direct),
        "affected_task_ids": sorted(affected),
        "preserved_task_ids": sorted(set(task_modules) - affected),
        "needs_model": bool(affected or changed or modules_changed or global_change),
    }


def read_impact(planning, pid, plan, *, require_handoff=False):
    if plan_content_hash(plan) != plan["plan_hash"]:
        raise ApiError("REVISION_CONFLICT", "冻结计划摘要不一致")
    old = planning._source(plan)
    latest = planning.spec_handoff.specs.latest(pid)
    try:
        new = old if latest["id"] == old.revision["id"] else planning.spec_handoff.planning_source(pid, latest["id"])
    except ApiError as error:
        if require_handoff or error.code not in {"ENGINEERING_NOT_READY", "PLANNING_HANDOFF_REQUIRED"}:
            raise
        new = None
    result = impact_scope(plan, old.revision, latest, old, new)
    reason = ("LATEST_HANDOFF_PENDING" if new is None else "SAME_SPEC" if not result["stale"] else
              "TEST_BASE_REQUIRES_REAL_PLAN" if result["needs_model"] and plan["mode"] != "REAL" else
              "MODEL_NOT_CONFIGURED" if result["needs_model"] and not planning.settings.api_key else None)
    return {**result, "replan_available": reason is None, "replan_unavailable_reason": reason}, new


def _merge(original, scope, reply):
    old = {task["task_id"]: task for task in original["tasks"]}
    updates = {task.task_id: task.model_dump(mode="json") for task in reply.upserts}
    keep, removed = set(reply.keep_task_ids), set(reply.remove_task_ids)
    affected = set(scope["affected_task_ids"])
    touched = updates.keys() & old.keys()
    if (len(updates) != len(reply.upserts) or len(keep) != len(reply.keep_task_ids)
            or len(removed) != len(reply.remove_task_ids) or keep & removed or touched & (keep | removed)
            or (touched | keep | removed) != affected):
        raise ApiError("MODEL_SCHEMA", "模型操作重复、越出增量范围或未处理全部受影响任务")
    allowed_requirements = set(scope["allowed_requirements"])
    for task in reply.upserts:
        refs = set(task.source_requirement_ids) | {item.requirement_id for item in task.inputs if item.kind == "spec"}
        if refs - allowed_requirements:
            raise ApiError("MODEL_SCHEMA", "模型在受影响任务中引用了范围外需求")
    rows = [updates.get(key, task) for key, task in old.items() if key not in removed]
    rows.extend(task for key, task in updates.items() if key not in old)
    try:
        return TaskProposal.model_validate({**original, "tasks": rows, "blocking_questions": reply.blocking_questions})
    except ValidationError:
        raise ApiError("MODEL_SCHEMA", "合并后的增量候选超出任务契约") from None


def _updated_packages(plan, proposal, source):
    staged = plan.get("staged_plan")
    if not staged:
        return None
    owners = staged["task_packages"]
    blueprint = staged["blueprint"]
    packages = _by_id(blueprint["packages"])
    tasks = {task.task_id: task for task in proposal.tasks}
    known_requirements = set(_by_id(source.revision["content"]["requirements"]))
    module_ids = set(_by_id((source.package or {}).get("modules", [])))
    assignments = {tid: owners[tid] for tid in tasks if tid in owners}
    for tid in tasks.keys() - assignments.keys():
        refs = set(tasks[tid].source_requirement_ids)
        choices = [key for key, row in packages.items() if refs and refs <= set(row["requirement_ids"])]
        if len(choices) == 1:
            assignments[tid] = choices[0]
    if set(assignments) != set(tasks) or set(assignments.values()) != set(packages):
        return None
    for exported in staged["exports"]:
        task = tasks.get(exported["task_id"])
        if not task or exported["deliverable_id"] not in {item.id for item in task.deliverables}:
            return None
    projected = [{**row, "design_module_ids": [mid for mid in row["design_module_ids"] if mid in module_ids],
                  "requirement_ids": sorted((set(row["requirement_ids"]) & known_requirements) |
                                            {rid for tid, task in tasks.items() if assignments[tid] == key
                                             for rid in task.source_requirement_ids if rid in known_requirements})}
                 for key, row in packages.items()]
    original = {task["task_id"]: task for task in plan["proposal"]["tasks"]}
    candidate = {**staged, "blueprint": {**blueprint, "packages": projected}, "task_packages": assignments,
                 "implementation_constraints": {tid: values for tid, values in staged["implementation_constraints"].items()
                                                if tid in tasks and tasks[tid].model_dump(mode="json") == original.get(tid)}}
    subject = {**plan, "spec_revision_id": source.revision["id"], "proposal": proposal.model_dump(mode="json"),
               "staged_plan": candidate}
    try:
        compile_frozen_plan(subject, source.revision["content"], workflow_id=plan["id"])
    except ValueError:
        return None
    return candidate


def version_diff(parent, proposal, impact):
    before = {task["task_id"]: task for task in parent["proposal"]["tasks"]}
    after = {task["task_id"]: task for task in proposal["tasks"]}
    entries = []
    for tid in dict.fromkeys([*before, *after]):
        old, new = before.get(tid), after.get(tid)
        if old == new:
            continue
        fields = sorted(_changed(old, new)) if old is not None and new is not None else []
        entries.append({"task_id": tid, "kind": "added" if old is None else "removed" if new is None else "updated",
                        "fields": fields, "before": old, "after": new})
    result = {"parent_plan_id": parent["id"], "parent_revision": parent["revision"], "parent_plan_hash": parent["plan_hash"],
              "impact": impact, "changes": entries, "unchanged_task_ids": [tid for tid in before if before[tid] == after.get(tid)],
              "blocking_questions": proposal["blocking_questions"]}
    return {**result, "diff_hash": sha256_hex(result)}


async def replan(parent, impact, source, spec, config, provider, *, secret):
    original = parent["proposal"]
    proposal = TaskProposal.model_validate(original)
    usage = None
    if impact["needs_model"]:
        affected = set(impact["affected_task_ids"])
        selected = [task for task in original["tasks"] if task["task_id"] in affected]
        upstream = {ref for task in selected for ref in task["dependencies"]} - affected
        modules = [source.module_context(row["id"]) for row in (source.package or {}).get("modules", [])
                   if row["id"] in impact["affected_module_ids"]]
        allowed = {rid for task in selected for rid in task["source_requirement_ids"]}
        allowed.update(item["requirement_id"] for task in selected for item in task["inputs"] if item["kind"] == "spec")
        allowed.update(item["id"] for module in modules for item in module["requirements"])
        allowed.update(impact["changed_requirement_ids"])
        requirements = [item for item in source.revision["content"]["requirements"] if impact["global_change"] or item["id"] in allowed]
        scope = {**impact, "allowed_requirements": [item["id"] for item in requirements]}
        material = {"incremental": True, "affected_tasks": selected,
                    "boundary_contracts": [{key: task[key] for key in ("task_id", "name", "deliverables")}
                                           for task in original["tasks"] if task["task_id"] in upstream],
                    "existing_task_ids": [task["task_id"] for task in original["tasks"]],
                    "impact": impact, "requirements": requirements, "modules": modules,
                    "constraints": [*spec.content.technical_constraints, *spec.content.development_constraints,
                                    *config.planning_constraints],
                    "engineering_contract": (parent.get("staged_plan") or {}).get("engineering_contract"),
                    "global_design": source.global_context() if impact["global_change"] else None,
                    "response_schema": ReplanReply.model_json_schema()}
        reply, usage = await request_scoped(provider, config.model, secret, material, _SYSTEM, ReplanReply, output_limit=8192)
        proposal = _merge(original, scope, reply)
    report = derive(proposal, spec, config.policy)["validation_report"]
    return ("SUCCEEDED" if report["valid"] and not proposal.is_blocked else "NEEDS_INPUT"), {
        "proposal": proposal.model_dump(mode="json"), "validation_report": report,
        "uncovered_requirement_ids": report["coverage"]["uncovered_ids"],
        "staged_plan": _updated_packages(parent, proposal, source) if report["valid"] else None,
        "usage": usage.model_dump(mode="json") if usage else None,
        "model_requested": impact["needs_model"],
    }
