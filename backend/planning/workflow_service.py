"""工作流草稿的业务规则：作用域身份、结构校验与冻结门槛。

草稿身份由作用域决定，不由客户端决定：同一 `(项目, 工作流类型, 计划版本)` 永远得到
同一个 `workflow_id`，因此"再次生成本计划的工作流"是原地覆盖，不会堆积一堆同名草稿。
构建期与运行期可以各有一份，因为 `workflow_type` 参与身份。
"""

from typing import Any
from uuid import UUID, uuid5

from pydantic import Field, ValidationError

from backend.discussions.errors import ApiError
from backend.platform.contracts import Contract
from .se_contracts.generated import (
    ControlEdge,
    DataBinding,
    ResourceBinding,
    WorkflowDefinition,
    WorkflowInput,
    WorkflowModule,
    WorkflowNode,
    WorkflowOutput,
    WorkflowType,
    workflow_hash,
)
from .workflow_checks import inspect
from .workflow_compiler import compile_frozen_plan
from .runtime_workflow import RUNTIME_DESIGN_VERSION, RuntimeSource, compile_runtime

# 作用域命名空间；换掉它会让所有既有草稿变成"另一份草稿"
_NAMESPACE = UUID("2f7f1b1a-8c4e-5c67-9a3e-6d0f4b2c1a90")


class WorkflowGraph(Contract):
    """节点图本体：身份、版本与关联由服务端注入，客户端不能自称。"""

    nodes: list[WorkflowNode]
    edges: list[ControlEdge] = Field(default_factory=list)
    data_bindings: list[DataBinding] = Field(default_factory=list)
    resource_bindings: list[ResourceBinding] = Field(default_factory=list)
    modules: list[WorkflowModule] = Field(default_factory=list)
    inputs: list[WorkflowInput] = Field(default_factory=list)
    outputs: list[WorkflowOutput] = Field(default_factory=list)
    execution_policy: dict[str, Any] = Field(default_factory=dict)


def scope_id(project_id, workflow_type, plan_revision_id=None, flow_id=None):
    name = f"{project_id}:{workflow_type}:{plan_revision_id or ''}"
    return str(uuid5(_NAMESPACE, f"{name}:{flow_id}" if flow_id else name))


class WorkflowService:
    def __init__(self, repo, spec_handoff):
        self.repo = repo
        self.spec_handoff = spec_handoff

    @staticmethod
    def _definition(graph, *, project_id, workflow_id, revision, workflow_type, plan_revision_id, spec_revision_id):
        payload = {
            "workflow_id": workflow_id,
            "project_id": project_id,
            "revision": revision,
            "workflow_type": workflow_type,
            "spec_revision_id": spec_revision_id,
            "plan_revision_id": plan_revision_id,
            **graph.model_dump(mode="json"),
        }
        try:
            return WorkflowDefinition.model_validate(payload)
        except ValidationError as error:
            # 请求体形状由 FastAPI 把关；这里拦的是"形状对但违反契约不变量"的定义，
            # 例如 node_id 重复、subflow 指向不存在的模块。
            raise ApiError("VALIDATION_FAILED", "工作流定义不满足契约约束", issues=[
                {"path": "/" + "/".join(str(part) for part in item["loc"]), "message": item["msg"]}
                for item in error.errors()
            ]) from None

    def list(self, pid, workflow_type=None, limit=30, plan_revision_id=None):
        return self.repo.list(pid, workflow_type, limit, plan_revision_id)

    def get(self, pid, wid):
        return self.repo.get(pid, wid)

    def create(self, pid, graph, *, workflow_type=WorkflowType.SOFTWARE_DEVELOPMENT, plan_revision_id=None,
               spec_revision_id=None, name=None, request_id=None):
        """同作用域已有草稿时原地覆盖：沿用 `workflow_id`，版本号递增，历史版本不受影响。"""

        wid = scope_id(pid, workflow_type, plan_revision_id)
        self.repo.require_refs(pid, plan_revision_id, spec_revision_id)
        if plan_revision_id:
            raise ApiError("VALIDATION_FAILED", "计划关联的工作流请使用派生接口")
        self._require_unclaimed_projection(graph)
        current = self.repo.current(pid, wid)
        expected = current["revision"] if current else 0
        definition = self._definition(graph, project_id=pid, workflow_id=wid, revision=expected + 1, workflow_type=workflow_type,
                                      plan_revision_id=plan_revision_id, spec_revision_id=spec_revision_id)
        return self.repo.put(pid, workflow_id=wid, definition=definition, report=inspect(definition),
                             expected_revision=expected, name=name, request_id=request_id)

    def save(self, pid, wid, graph, expected_revision, *, name=None, request_id=None):
        current = self.repo.get(pid, wid)
        definition = self._definition(graph, project_id=pid, workflow_id=wid, revision=expected_revision + 1,
                                      workflow_type=current["workflow_type"],
                                      plan_revision_id=current["plan_revision_id"],
                                      spec_revision_id=current["spec_revision_id"])
        if current["plan_revision_id"]:
            if workflow_hash(definition) != current["content_hash"]:
                message = ("请在任务草稿修改工程任务与依赖，再冻结并重新生成工作流"
                           if current["workflow_type"] == WorkflowType.SOFTWARE_DEVELOPMENT
                           else "请通过签收设计流程生成新的运行期工作流")
                raise ApiError("REVISION_CONFLICT", message)
        else:
            self._require_unclaimed_projection(graph)
        return self.repo.put(pid, workflow_id=wid, definition=definition, report=inspect(definition),
                             expected_revision=expected_revision, name=name, request_id=request_id)

    @staticmethod
    def _require_unclaimed_projection(graph):
        reserved = {"plan_projection", "runtime_design", "module_edges", "boundary_edges", "work_packages", "blueprint"}
        if reserved & graph.execution_policy.keys():
            raise ApiError("VALIDATION_FAILED", "工作流的来源和派生标识由服务端生成")

    def from_plan(self, pid, plan_revision_id, *, workflow_type=WorkflowType.SOFTWARE_DEVELOPMENT, flow_id=None, name=None,
                  request_id=None):
        """从冻结计划确定性地生成工作流；同一计划重复生成是原地覆盖。"""

        if workflow_type == WorkflowType.APPLICATION_RUNTIME:
            return self.from_design(pid, plan_revision_id, flow_id=flow_id, name=name, request_id=request_id)
        if flow_id is not None:
            raise ApiError("VALIDATION_FAILED", "业务流程 ID 仅用于生成运行期工作流")
        plan, content, _ = self.repo.plan_source(pid, plan_revision_id)
        if not plan["proposal"]["tasks"]:
            raise ApiError("RESULT_NOT_READY", "该计划没有任务，无法生成工作流", status=409)
        wid = scope_id(pid, workflow_type, plan_revision_id)
        current = self.repo.current(pid, wid)
        expected = current["revision"] if current else 0
        try:
            definition = compile_frozen_plan(plan, content, workflow_id=wid, revision=expected + 1)
        except (KeyError, ValueError) as error:
            raise ApiError("RESULT_NOT_READY", "无法从该冻结计划生成完整工作流", status=409,
                           issues=[{"path": "/plan_revision_id", "message": str(error)}]) from None
        return self.repo.put(pid, workflow_id=wid, definition=definition, report=inspect(definition),
                             expected_revision=expected, name=name, request_id=request_id)

    def _runtime_source(self, pid, plan_revision_id):
        plan, _, state = self.repo.plan_source(pid, plan_revision_id)
        if not state["source_matches"]:
            raise ApiError("REVISION_CONFLICT", "冻结计划与签收规格的来源或摘要不一致")
        context = self.spec_handoff.planning_source(pid, plan["spec_revision_id"])
        if plan.get("planning_context") is not None and plan["planning_context"] != context.provenance:
            raise ApiError("REVISION_CONFLICT", "冻结计划与签收设计包的来源摘要不一致")
        return plan, RuntimeSource.from_context(context)

    def runtime_flows(self, pid, plan_revision_id):
        _, source = self._runtime_source(pid, plan_revision_id)
        return {"items": source.catalog(), "design_package_hash": source.design_package_hash or None}

    def from_design(self, pid, plan_revision_id, *, flow_id=None, name=None, request_id=None):
        plan, source = self._runtime_source(pid, plan_revision_id)
        selected = source.flow_id(flow_id)
        wid = scope_id(pid, WorkflowType.APPLICATION_RUNTIME, plan_revision_id, selected)
        current = self.repo.current(pid, wid)
        expected = current["revision"] if current else 0
        definition = compile_runtime(source, selected, workflow_id=wid, project_id=pid,
                                     plan_revision_id=plan_revision_id, spec_revision_id=plan["spec_revision_id"],
                                     revision=expected + 1)
        report = inspect(definition)
        if not report["valid"]:
            raise ApiError("VALIDATION_FAILED", "运行期设计未通过节点校验", issues=[
                {"path": item["path"], "message": item["message"]} for item in report["errors"]
            ])
        return self.repo.put(pid, workflow_id=wid, definition=definition, report=report, expected_revision=expected,
                             name=name, request_id=request_id)

    def freeze(self, pid, wid, expected_revision, *, name=None, request_id=None):
        current = self.repo.get(pid, wid)
        if current["workflow_type"] == WorkflowType.APPLICATION_RUNTIME:
            if not current["plan_revision_id"] or not current["spec_revision_id"]:
                raise ApiError("RESULT_NOT_READY", "请从冻结工程计划对应的签收设计生成运行期版本", status=409)
            if current["revision"] != expected_revision:
                raise ApiError("REVISION_CONFLICT", "工作流草稿已变化，请刷新后重试")
            provenance = current["definition"]["execution_policy"].get("runtime_design", {})
            if not isinstance(provenance, dict) or provenance.get("version") != RUNTIME_DESIGN_VERSION:
                raise ApiError("REVISION_CONFLICT", "历史运行期草稿需要从签收设计重新生成")
            plan, source = self._runtime_source(pid, current["plan_revision_id"])
            selected = source.flow_id(provenance["flow_id"])
            canonical = compile_runtime(source, selected, workflow_id=wid, project_id=pid,
                                        plan_revision_id=plan["id"], spec_revision_id=plan["spec_revision_id"],
                                        revision=expected_revision)
            if workflow_hash(canonical) != current["content_hash"]:
                raise ApiError("REVISION_CONFLICT", "运行期工作流与签收设计不一致，请重新生成")
        return self.repo.freeze(pid, wid, expected_revision, name=name, request_id=request_id)

    def versions(self, pid, wid, limit=50):
        return self.repo.versions(pid, wid, limit)

    def version(self, pid, wid, version_id):
        return self.repo.version(pid, wid, version_id)

    def layout(self, pid, wid):
        return self.repo.layout(pid, wid)

    def save_layout(self, pid, wid, *, positions, viewport, expected_revision, request_id=None):
        return self.repo.put_layout(pid, wid, positions=positions, viewport=viewport,
                                    expected_revision=expected_revision, request_id=request_id)


__all__ = ["WorkflowGraph", "WorkflowService", "scope_id"]
