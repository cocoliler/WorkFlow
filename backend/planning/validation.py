"""Layered review over the authoritative task and workflow validators."""

from uuid import NAMESPACE_URL, uuid5

from backend.discussions.errors import ApiError
from .contracts import verify_spec
from .orchestration import OrchestrationLimitError, build_plan
from pydantic import ValidationError

from .orchestration.issues import normalize_text
from .runtime_workflow import RuntimeSource, compile_runtime
from .se_contracts import canonical_json, sha256_hex
from .pm.staged_contracts import EngineeringContract, StageIssue, contract_projection
from .task_capabilities import RECOMMENDED_CATEGORIES, RECOMMENDED_STAGES, unsupported_capability
from .ui_requirements import frontend_task_issues
from .workflow_checks import inspect
from .workflow_compiler import compile_frozen_plan


def derive(proposal, spec, policy):
    try:
        result = build_plan(proposal.tasks, spec.content, policy).model_dump(mode="json", by_alias=True)
    except OrchestrationLimitError as error:
        raise ApiError("VALIDATION_FAILED", "依赖图超出编排上限", issues=[
            {"path": "/tasks", "message": f"上限 {error.limit}，实际 {error.actual}"},
        ]) from None
    report = result["validation_report"]
    if report["coverage"]["uncovered_ids"]:
        report["valid"] = False
        report["errors"].append({
            "code": "REQUIREMENT_COVERAGE", "path": "/tasks", "severity": "error",
            "message": "未覆盖需求：" + "、".join(report["coverage"]["uncovered_ids"]),
        })
    findings = [*_target_path_findings(proposal), *_test_independence_findings(proposal),
                *frontend_task_issues(proposal, spec.content)]
    for item in findings:
        if item["severity"] == "error":
            report["valid"] = False
            report["errors"].append(item)
        else:
            report["warnings"].append(item)
    return result


def _is_test_deliverable(item):
    name = (item.target_path or item.id or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return "test" in name


def _test_independence_findings(proposal):
    """同任务既写实现又写测试时，测试无法独立证明实现；只提示，不阻断冻结。"""
    for index, task in enumerate(proposal.tasks):
        tests = [item.id for item in task.deliverables if _is_test_deliverable(item)]
        others = [item.id for item in task.deliverables if not _is_test_deliverable(item)]
        if tests and others:
            yield {"code": "TEST_AUTHOR_NOT_INDEPENDENT", "path": f"/tasks/{index}/deliverables",
                   "severity": "warning",
                   "message": f"任务 {task.task_id} 同时产出实现（{'、'.join(others)}）与测试（{'、'.join(tests)}），"
                              "测试与实现无法互相独立验证",
                   "task_ids": [task.task_id], "edges": [], "suggestion": "把测试拆到依赖实现产物的独立任务"}


def _target_path_findings(proposal):
    """组装依赖唯一的相对路径：非法或重名必须在冻结前拦下，缺失只作提示。"""
    seen = {}
    for index, task in enumerate(proposal.tasks):
        for item in task.deliverables:
            path = f"/tasks/{index}/deliverables/{item.id}"
            value = item.target_path
            if value is None:
                yield {"code": "TARGET_PATH_MISSING", "path": path, "severity": "warning",
                       "message": f"{item.id} 缺少 target_path，组装时按 id 推断文件名",
                       "task_ids": [task.task_id], "edges": [], "suggestion": ""}
                continue
            normalized = value.replace("\\", "/")
            parts = normalized.split("/")
            if (normalized.startswith("/") or ":" in normalized or ".." in parts or "" in parts
                    or any(part in {".", ".."} for part in parts)):
                yield {"code": "TARGET_PATH_INVALID", "path": path + "/target_path", "severity": "error",
                       "message": f"{item.id} 的 target_path 必须是构建目录内的相对路径",
                       "task_ids": [task.task_id], "edges": [], "suggestion": ""}
                continue
            key = normalized.casefold()
            if key in seen:
                yield {"code": "TARGET_PATH_DUPLICATE", "path": path + "/target_path", "severity": "error",
                       "message": f"{item.id} 与 {seen[key]} 使用同一路径 {normalized}",
                       "task_ids": [task.task_id], "edges": [], "suggestion": ""}
                continue
            seen[key] = item.id


_SEMANTIC = {"REQUIRED_UNCOVERED", "REQUIREMENT_COVERAGE", "REQUIRED_CATEGORY", "ORPHAN"}
_CONTRACT = {"INPUT_NOT_DEPENDENCY", "MISSING_INPUT"}
_DELIVERY = {"UNCONFIRMED_ASSUMPTION", "CRITICAL_ASSUMPTION", "SOURCE_MISMATCH",
             "FRONTEND_PAGE_MISSING", "FRONTEND_TASK_MIXED", "FRONTEND_TASK_UNWIRED"}
_LAYER_IDS = ("structure", "engineering_semantics", "engineering_contract", "delivery")


def _finding(code, path, message, *, severity="error", task_ids=()):
    return {"code": code, "path": path, "message": message, "severity": severity, "task_ids": list(task_ids)}


def _semantic_findings(proposal, source, settings):
    seen_modules = set()
    requirements = source.package["traceability"]["requirements"] if source.package else {}
    size_threshold = {"coarse": 12, "standard": 8, "fine": 5}[settings.granularity.value]
    for i, task in enumerate(proposal.tasks):
        path = f"/tasks/{i}"
        modules = {mid for rid in task.source_requirement_ids
                   for mid in requirements.get(rid, {}).get("module_ids", [])}
        seen_modules.update(modules)
        if len(task.source_requirement_ids) > size_threshold or len(modules) > 2:
            yield _finding("TASK_SCOPE_REVIEW", path, "任务覆盖较广，请核对粒度和模块职责",
                           severity="warning", task_ids=[task.task_id])
        criteria = [normalize_text(line) for line in task.acceptance_criteria]
        if len(criteria) != len(set(criteria)) or any(line in {"完成", "通过", "运行正常", "测试通过", "done", "works"} for line in criteria):
            yield _finding("ACCEPTANCE_REVIEW", path + "/acceptance_criteria", "验收条件重复或缺少可观察的结果",
                           severity="warning", task_ids=[task.task_id])
    for module in (source.package or {}).get("modules", []):
        if module["requirement_ids"] and module["id"] not in seen_modules:
            yield _finding("MODULE_RESPONSIBILITY_REVIEW", "/design/modules/" + module["id"],
                           f"模块 {module['id']} 的签收需求没有出现在任务范围内", severity="warning")


def _contract_findings(subject):
    """分阶段真实计划必须携带完整且与工作包一致的冻结工程契约。"""
    staged = subject.get("staged_plan")
    if not staged:
        return []
    row = staged.get("engineering_contract")
    if row is None:
        if subject.get("mode") != "REAL":
            return []
        return [_finding("ENGINEERING_CONTRACT_MISSING", "/staged_plan/engineering_contract",
                         "分阶段真实计划必须冻结统一工程契约后才能进行任务规划与执行")]
    try:
        if not isinstance(row, dict) or not isinstance(row.get("definition"), dict):
            raise ValueError("工程契约投影缺少定义")
        contract = EngineeringContract.model_validate_json(canonical_json(row["definition"]), strict=True)
        if row.get("content_hash") != contract_projection(contract)["content_hash"]:
            raise ValueError("工程契约摘要与定义不一致")
        blueprint = staged.get("blueprint") or {}
        packages = {item["id"]: item for item in blueprint.get("packages", [])}
        contract.check(packages)
    except (ValueError, KeyError, TypeError, ValidationError, StageIssue) as error:
        return [_finding("ENGINEERING_CONTRACT_INVALID", "/staged_plan/engineering_contract",
                         f"工程契约与冻结工作包不一致：{error}")]
    return []


def _capability_findings(proposal):
    """真实计划冻结前核对任务能力是否能被原生执行器承接。"""
    findings = []
    for index, task in enumerate(proposal.tasks):
        capability = unsupported_capability(task)
        if capability is None:
            continue
        findings.append(_finding(
            "EXECUTION_CAPABILITY_UNSUPPORTED", f"/tasks/{index}/category",
            f"任务 {task.task_id} 的类别/阶段被识别为 {capability}，当前原生执行器无法承接；"
            f"请将类别调整为 {'、'.join(RECOMMENDED_CATEGORIES)} 或阶段调整为 "
            f"{'、'.join(RECOMMENDED_STAGES)}（测试任务仅在全部产出 Python 测试源码时按验证能力执行）",
            task_ids=[task.task_id]))
    return findings


def _workflow_findings(subject, source):
    workflow_id = uuid5(NAMESPACE_URL, "flowstudio:layered-validation:" + subject["id"])
    try:
        definition = compile_frozen_plan(subject, source.revision["content"], workflow_id=workflow_id)
    except ValueError:
        try:
            definition = compile_frozen_plan({**subject, "staged_plan": None}, source.revision["content"],
                                             workflow_id=workflow_id)
        except ValueError:
            yield "engineering_contract", _finding("WORKFLOW_PROJECTION_UNAVAILABLE", "/workflow",
                                                   "任务图未能生成节点投影，请使用任务 DAG 审核", severity="warning")
            definition = None
    if definition:
        yield from _inspect_workflow(definition, "/workflow")
    try:
        runtime = RuntimeSource.from_context(source)
        for flow_id in runtime.declarations:
            definition = compile_runtime(runtime, flow_id, workflow_id=workflow_id, project_id=subject["project_id"],
                                         plan_revision_id=subject["id"], spec_revision_id=subject["spec_revision_id"],
                                         revision=0)
            yield from _inspect_workflow(definition, "/design/runtime_workflows/" + flow_id, optional=True)
    except ApiError as error:
        yield "engineering_contract", _finding("RUNTIME_DECLARATION", "/design/runtime_workflows", error.message,
                                               severity="warning")
    except ValueError:
        yield "engineering_contract", _finding("RUNTIME_DECLARATION", "/design/runtime_workflows",
                                               "签收运行期声明超出节点形状或图规模限制", severity="warning")


def _inspect_workflow(definition, prefix, *, optional=False):
    report = inspect(definition)
    for level in ("errors", "warnings"):
        for issue in report[level]:
            layer = "engineering_contract" if issue["code"].startswith(("BINDING_", "RESOURCE_", "OUTPUT_")) else "structure"
            severity = "warning" if optional or level == "warnings" else "error"
            yield layer, _finding(issue["code"], prefix + issue["path"], issue["message"], severity=severity)
    for resource in report["required_resources"]:
        yield "engineering_contract", _finding(
            "RESOURCE_BINDING_PENDING", prefix + "/nodes/" + resource["node_id"],
            f"需要下游绑定 {resource['kind']} · {resource['ref']}", severity="pending")


def layered_report(subject, proposal, derivation, source, settings, *, frozen, current, reviewed, source_matches=True,
                   superseded=False, archived=False):
    legacy = derivation["validation_report"]
    layers = {name: [] for name in _LAYER_IDS}
    for issue in [*legacy["errors"], *legacy["warnings"]]:
        code = issue["code"]
        if code in _SEMANTIC or (code == "POSSIBLE_DUPLICATE" and "/deliverables/" not in issue["path"]):
            layer = "engineering_semantics"
        elif code in _CONTRACT or code == "POSSIBLE_DUPLICATE":
            layer = "engineering_contract"
        elif code in _DELIVERY:
            layer = "delivery"
        else:
            layer = "structure"
        layers[layer].append(issue)
    layers["engineering_semantics"].extend(_semantic_findings(proposal, source, settings))
    for issue in verify_spec(source.revision["content"])["issues"]:
        layers["engineering_semantics"].append({
            **issue,
            "task_ids": [],
            "edges": [],
            "code": "SPEC_" + issue["code"],
        })
    layers["engineering_contract"].extend(_contract_findings(subject))
    if legacy["valid"] and proposal.tasks:
        for layer, issue in _workflow_findings(subject, source):
            layers[layer].append(issue)
    delivery = layers["delivery"]
    if not current or superseded or archived or not source_matches:
        delivery.append(_finding("SOURCE_VERSION", "/spec_revision_id", "当前项目、签收规格或冻结计划版本已变化"))
    if proposal.blocking_questions:
        delivery.append(_finding("BLOCKING_QUESTIONS", "/blocking_questions", "还有待处理的阻断问题"))
    missing_assumptions = set(proposal.low_assumption_ids) - set(subject.get("confirmed_assumption_ids", []))
    if frozen and missing_assumptions:
        delivery.append(_finding("ASSUMPTIONS_UNREVIEWED", "/confirmed_assumption_ids", "冻结版本的假设确认不完整"))
    if not proposal.tasks:
        delivery.append(_finding("DELIVERY_EMPTY", "/tasks", "交接至少需要一项工程任务及验收产物"))
    elif subject.get("mode") == "REAL":
        delivery.extend(_capability_findings(proposal))
    if not frozen or not reviewed:
        delivery.append(_finding("REVIEW_PENDING", "/review", "等待冻结审核或确认最新版本差异", severity="pending"))
    if proposal.tasks:
        delivery.append(_finding("EXECUTION_BINDING_PENDING", "/execution_binding",
                                 "执行能力和资源由第三部分绑定，将继续检查其可用性", severity="pending"))
    blocked = any(issue["severity"] == "error" for issues in layers.values() for issue in issues)
    result = []
    for name, issues in layers.items():
        levels = {issue["severity"] for issue in issues}
        status = ("blocked" if "error" in levels else "pending" if "pending" in levels
                  else "warnings" if levels else "passed")
        if name in {"structure", "engineering_contract"} and not legacy["valid"] and status == "passed":
            status = "pending"
        result.append({"id": name, "status": status, "issues": issues})
    return {"version": "planning-validation-1", "layers": result, "can_freeze": current and not frozen and not blocked,
            "handoff_ready": frozen and reviewed and not blocked and subject["mode"] == "REAL",
            "execution_ready": False}
