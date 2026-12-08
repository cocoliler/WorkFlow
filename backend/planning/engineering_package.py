"""Compose the execution handoff from verified, immutable planning sources."""

from collections import Counter

from pydantic import ValidationError

from backend.discussions.errors import ApiError
from backend.platform.services import append_event
from .package_contracts import EngineeringPlanContent, EngineeringPlanPackage
from .runtime_workflow import RuntimeSource, compile_runtime
from .se_contracts import PlanningConfig, TaskProposal, sha256_hex
from .se_contracts.generated import NodeType, WorkflowType, workflow_hash
from .validation import derive, layered_report
from .workflow_checks import inspect
from .workflow_compiler import compile_frozen_plan
from .workflow_service import scope_id


_TASK_CAPABILITIES = {
    "design": "engineering.design", "analysis": "engineering.design", "planning": "engineering.design",
    "development": "engineering.implementation", "implementation": "engineering.implementation",
    "build": "engineering.implementation", "review": "engineering.review", "audit": "engineering.review",
    "test": "engineering.verification", "testing": "engineering.verification", "qa": "engineering.verification",
    "verify": "engineering.verification", "verification": "engineering.verification",
    "integration": "engineering.integration", "integrate": "engineering.integration",
    "documentation": "engineering.documentation", "docs": "engineering.documentation",
    "delivery": "engineering.packaging", "package": "engineering.packaging", "packaging": "engineering.packaging",
    "release": "engineering.release", "deploy": "engineering.release", "deployment": "engineering.release",
}
_RUNTIME_CAPABILITIES = {NodeType.CODE: "runtime.code", NodeType.HTTP: "runtime.http", NodeType.HUMAN: "runtime.human"}


def _issue(code, path, message):
    return {"code": code, "path": path, "message": message}


def _module_projection(plan, source, tasks):
    design = {row["id"]: row for row in (source.package or {}).get("modules", [])}
    staged = plan.get("staged_plan")
    if not staged:
        modules = []
        for row in design.values():
            rid = set(row["requirement_ids"])
            modules.append({"id": row["id"], "name": row["name"], "kind": "DESIGN_MODULE",
                            "objective": row.get("objective"), "design_module_ids": [row["id"]],
                            "requirement_ids": row["requirement_ids"],
                            "task_ids": [task.task_id for task in tasks if rid.intersection(task.source_requirement_ids)],
                            "interfaces": row.get("interfaces", []),
                            "local_constraints": row.get("local_constraints", [])})
        return {"basis": "DIRECT"}, modules, [], {}, []
    raw = staged["blueprint"]
    blueprint = {"basis": "STAGED", **{name: raw.get(name) for name in
                 ("understanding", "integration_strategy", "delivery_strategy", "milestones")}}
    owners = staged["task_packages"]
    modules = []
    for package in raw["packages"]:
        module_ids = package.get("design_module_ids", [])
        signed_modules = [design[mid] for mid in module_ids if mid in design]
        interfaces = [*package.get("interfaces", []), *(item for row in signed_modules for item in row.get("interfaces", []))]
        modules.append({**{key: package[key] for key in ("id", "name", "objective", "requirement_ids",
                                                        "inputs", "outputs") if key in package},
                        "kind": "WORK_PACKAGE", "design_module_ids": module_ids,
                        "task_ids": [task.task_id for task in tasks if owners.get(task.task_id) == package["id"]],
                        "interfaces": list(dict.fromkeys(interfaces)),
                        "local_constraints": list(dict.fromkeys(item for row in signed_modules
                                                                for item in row.get("local_constraints", [])))})
    exports = staged.get("exports", [])
    constraints = staged.get("implementation_constraints", {})
    outputs = [(package["id"], item["id"]) for package in modules for item in package.get("outputs", [])]
    exported = [(item["package_id"], item["output_id"]) for item in exports]
    artifacts = {(task.task_id, item.id) for task in tasks for item in task.deliverables}
    issues = []
    if (Counter(outputs) != Counter(exported) or len(set(outputs)) != len(outputs)
            or any((item["task_id"], item["deliverable_id"]) not in artifacts
                   or owners.get(item["task_id"]) != item["package_id"] for item in exports)):
        issues.append(_issue("PACKAGE_OUTPUT_BINDING", "/work_package_artifacts", "工作包产物与生产任务的冻结契约不一致"))
    return blueprint, modules, exports, constraints, issues


def _projected_edges(definition):
    work_nodes = {node.node_id: node.task_refs for node in definition.nodes
                  if node.type in {NodeType.TASK, NodeType.SUBFLOW}}
    tasks = {node.node_id for scope in (definition, *definition.modules) for node in scope.nodes
             if node.type == NodeType.TASK}
    edges = {(edge.source_node_id, edge.target_node_id) for module in definition.modules for edge in module.edges
             if edge.source_node_id in tasks and edge.target_node_id in tasks}
    if definition.execution_policy.get("module_edges") == "overview_only":
        edges.update((row["source_task_id"], row["target_task_id"])
                     for row in definition.execution_policy["boundary_edges"])
    else:
        edges.update((parent, child) for edge in definition.edges for parent in work_nodes.get(edge.source_node_id, ())
                     for child in work_nodes.get(edge.target_node_id, ()))
    return tasks, edges


def _engineering_projection(plan, spec, tasks):
    wid = scope_id(plan["project_id"], WorkflowType.SOFTWARE_DEVELOPMENT, plan["id"])
    try:
        definition = compile_frozen_plan(plan, spec, workflow_id=wid)
    except (ValueError, KeyError):
        try:
            definition = compile_frozen_plan({**plan, "staged_plan": None}, spec, workflow_id=wid)
        except (ValueError, KeyError):
            return None, [_issue("ENGINEERING_PROJECTION", "/engineering_workflow", "冻结任务无法派生完整的工程工作流")]
    report = inspect(definition)
    issues = [{**row, "path": "/engineering_workflow" + row["path"]} for row in report["errors"]]
    task_ids, graph_edges = _projected_edges(definition)
    expected = {(parent, task.task_id) for task in tasks for parent in task.dependencies}
    frozen = {(edge["source"], edge["target"]) for edge in plan["derivation"]["edges"]}
    if task_ids != {task.task_id for task in tasks} or graph_edges != expected or frozen != expected:
        issues.append(_issue("ENGINEERING_DAG_MISMATCH", "/engineering_workflow",
                             "工程工作流与冻结任务的节点或依赖不一致"))
    return {"definition": definition, "content_hash": workflow_hash(definition)}, issues


def _runtime_projections(plan, source):
    try:
        runtime = RuntimeSource.from_context(source)
    except (ApiError, TypeError, ValueError):
        return [], [], [_issue("RUNTIME_DECLARATION", "/runtime_workflows", "签收设计中的可选运行期声明无法解析")]
    flows, requirements = [], []
    for item in runtime.catalog():
        flow_id = item["id"]
        row = {"flow_id": flow_id, "name": item["name"], "status": "UNDECLARED", "workflow": None, "issues": []}
        flows.append(row)
        if not item["configured"]:
            continue
        wid = scope_id(plan["project_id"], WorkflowType.APPLICATION_RUNTIME, plan["id"], flow_id)
        try:
            definition = compile_runtime(runtime, flow_id, workflow_id=wid, project_id=plan["project_id"],
                                         plan_revision_id=plan["id"], spec_revision_id=plan["spec_revision_id"], revision=0)
            report = inspect(definition)
        except (ApiError, KeyError, ValueError):
            row.update(status="INVALID", issues=[_issue("RUNTIME_PROJECTION", "/runtime_workflows/" + flow_id,
                                                       "此签收流程的节点、输入或输出声明无法生成工作流")])
            continue
        if not report["valid"]:
            row.update(status="INVALID", issues=report["errors"])
            continue
        row.update(status="PROJECTED", workflow={"definition": definition, "content_hash": workflow_hash(definition)},
                   issues=report["warnings"])
        requirements.extend({"flow_id": flow_id, "node_id": item["node_id"], "capability": "runtime." + item["kind"],
                             "resource_ref": item["ref"]} for item in report["required_resources"])
        requirements.extend({"flow_id": flow_id, "node_id": node.node_id, "capability": _RUNTIME_CAPABILITIES[node.type],
                             "resource_ref": None} for node in definition.nodes if node.type in _RUNTIME_CAPABILITIES)
    return flows, requirements, []


class EngineeringPlanPackages:
    def __init__(self, review):
        self.review = review
        self.repo = review.repo

    def _content(self, plan):
        planning = self.review.planning
        source = planning._source(plan)
        run = planning.get(plan["project_id"], plan["run_id"])
        config = PlanningConfig.model_validate(run["config"])
        proposal = TaskProposal.model_validate(plan["proposal"])
        spec = planning._revision_model(source.revision)
        current_derivation = derive(proposal, spec, config.policy)
        reviewed = self.review.frozen_approval_matches(plan, run)
        report = layered_report(plan, proposal, current_derivation, source, config, frozen=True, current=True, reviewed=reviewed)
        blueprint, modules, exports, constraints, module_issues = _module_projection(plan, source, proposal.tasks)
        graph, graph_issues = _engineering_projection(plan, source.revision["content"], proposal.tasks)
        runtime_flows, runtime_capabilities, runtime_issues = _runtime_projections(plan, source)
        layers = {layer["id"]: layer for layer in report["layers"]}
        blockers = module_issues + graph_issues
        if blockers:
            layers["engineering_contract"]["status"] = "blocked"
            layers["engineering_contract"]["issues"].extend({**issue, "severity": "error"} for issue in blockers)
        if not reviewed:
            layers["delivery"]["status"] = "blocked"
            layers["delivery"]["issues"].append({**_issue("FROZEN_APPROVAL", "/frozen_plan/incremental_review",
                                                        "冻结计划缺少匹配的版本差异确认"), "severity": "error"})
        # The published digest covers this immutable projection and its contract version.
        manifest = source.handoff["manifest"]
        return EngineeringPlanContent(
            schema_version="1.0", project_id=plan["project_id"],
            source_spec={"revision_id": spec.id, "revision": spec.revision, "content_hash": spec.hash,
                         "bundle_id": manifest["bundle_id"], "engineering_context_hash": manifest["engineering_context_hash"],
                         "design_package_hash": source.package_hash, "signoff": source.handoff["signoff"],
                         "requirement_sources": source.handoff["requirement_sources"], "content": spec.content},
            frozen_plan={"revision_id": plan["id"], "revision": plan["revision"], "content_hash": plan["plan_hash"],
                         "run_id": plan["run_id"], "origin_mode": plan["mode"], "frozen_at": plan["created_at"],
                         "parent_plan_id": plan.get("parent_plan_id"), "incremental_review": plan.get("incremental_review")},
            blueprint=blueprint, modules=modules, tasks=proposal.tasks, derivation=plan["derivation"],
            planning_constraints=config.planning_constraints, implementation_constraints=constraints, work_package_artifacts=exports,
            engineering_workflow=graph, runtime_workflows=runtime_flows, runtime_design_issues=runtime_issues,
            capability_requirements={"engineering": [
                {"task_id": task.task_id, "capability": _TASK_CAPABILITIES.get(task.category.casefold(),
                 _TASK_CAPABILITIES.get(task.stage.casefold(), "engineering.task"))} for task in proposal.tasks],
                "runtime": runtime_capabilities},
            validation={"version": report["version"], "layers": report["layers"]},
            confirmed_assumption_ids=plan["confirmed_assumption_ids"],
        )

    def get(self, pid, plan_id, request_id, *, expected_hash=None):
        store = self.repo.store
        with store.connect() as conn:
            plan, _ = self.repo.require_verified_plan(conn, pid, plan_id)
        try:
            content = self._content(plan)
        except (KeyError, ValidationError):
            raise ApiError("RESULT_NOT_READY", "冻结计划缺少交付包所需的契约字段", status=409) from None
        digest = sha256_hex(content.model_dump(mode="json", by_alias=True))
        register = expected_hash is not None
        if register and expected_hash != digest:
            raise ApiError("REVISION_CONFLICT", "工程规划交付包摘要已变化，请重新读取")
        with (store._write() if register else store.connect()) as conn:
            if not register:
                conn.execute("BEGIN")
            saved, state = self.repo.require_verified_plan(conn, pid, plan_id)
            if saved != plan:
                raise ApiError("REVISION_CONFLICT", "冻结计划已变化，请重新读取交付包")
            project = self.repo.projects.require_in(conn, pid)
            invalid = not state["plan_valid"] or any(layer.status == "blocked" for layer in content.validation.layers)
            reasons = [code for code, failed in (
                ("TEST_PLAN", plan["mode"] == "TEST"), ("STALE_SPEC", state["stale"]),
                ("SUPERSEDED_PLAN", state["superseded"]), ("ARCHIVED_PROJECT", bool(project["archived_at"])),
                ("VALIDATION_BLOCKED", invalid),
            ) if failed]
            if register and reasons:
                changed = any(reason in reasons for reason in ("STALE_SPEC", "SUPERSEDED_PLAN", "ARCHIVED_PROJECT"))
                raise ApiError("REVISION_CONFLICT" if changed else "RESULT_NOT_READY",
                               "工程规划交付包尚不可交接", status=409, detail={"reasons": reasons})
            registered = bool(conn.execute("""SELECT 1 FROM platform_events WHERE project_id=?
                AND json_extract(envelope_json,'$.event_type')='planning.package_prepared'
                AND json_extract(envelope_json,'$.payload.plan_revision_id')=?
                AND json_extract(envelope_json,'$.payload.package_hash')=?""", (pid, plan_id, digest)).fetchone())
            if register and not registered:
                append_event(conn, pid, "planning", "planning.package_prepared",
                             {"plan_revision_id": plan_id, "spec_revision_id": plan["spec_revision_id"],
                              "plan_hash": plan["plan_hash"], "package_hash": digest, "package_schema_version": "1.0"}, request_id)
                registered = True
            status = ("PREVIEW_ONLY" if any(reason != "VALIDATION_BLOCKED" for reason in reasons)
                      else "BLOCKED" if invalid else "AWAITING_EXECUTION_BINDING")
            return EngineeringPlanPackage(
                package_hash=digest, content=content,
                handoff={"status": status, "reasons": reasons, "registered": registered,
                         "execution_preparation_path": f"/api/v1/projects/{pid}/planning-plans/{plan_id}/execution-preparation"},
            )
