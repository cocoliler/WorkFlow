"""工作流草稿、版本与画布布局的路由。

契约层（`se_contracts.generated`）负责节点形状，这里只负责 HTTP 形状：请求体、
路径参数与项目作用域。任何身份字段都不接受客户端输入。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import Field, FiniteFloat

from backend.platform.contracts import Contract
from .se_contracts.generated import NODE_SPECS, WorkflowType
from .se_contracts.generated.base import Identifier
from .workflow_checks import RULES_VERSION
from .workflow_node_policy import WORKFLOW_NODES
from .workflow_service import WorkflowGraph

NODE_KEY = r"^[A-Za-z][A-Za-z0-9_:-]{0,95}$"


class WorkflowCreate(Contract):
    workflow_type: WorkflowType = WorkflowType.SOFTWARE_DEVELOPMENT
    plan_revision_id: UUID | None = None
    spec_revision_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=80)
    definition: WorkflowGraph


class FromPlanRequest(Contract):
    plan_revision_id: UUID
    workflow_type: WorkflowType = WorkflowType.SOFTWARE_DEVELOPMENT
    name: str | None = Field(default=None, min_length=1, max_length=80)
    flow_id: Identifier | None = None


class WorkflowSave(Contract):
    expected_revision: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=80)
    definition: WorkflowGraph


class FreezeRequest(Contract):
    expected_revision: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=80)


class LayoutPoint(Contract):
    x: FiniteFloat = Field(ge=-100000, le=100000)
    y: FiniteFloat = Field(ge=-100000, le=100000)


class LayoutViewport(LayoutPoint):
    zoom: FiniteFloat = Field(ge=0.25, le=2)


class LayoutRequest(Contract):
    expected_revision: int = Field(ge=0, strict=True)
    positions: dict[Annotated[str, Field(pattern=NODE_KEY)], LayoutPoint] = Field(max_length=2000)
    viewport: LayoutViewport | None = None


def create_router(workflows):
    router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["workflow"])

    def scope(request, project_id):
        request.state.project_id = str(project_id)
        return request.state.project_id

    @router.get("/workflow-drafts")
    def list_drafts(project_id: UUID, request: Request, workflow_type: WorkflowType | None = None,
                    limit: int = Query(default=30, ge=1, le=50), plan_revision_id: UUID | None = None):
        return workflows.list(scope(request, project_id),
                              str(workflow_type) if workflow_type else None, limit,
                              str(plan_revision_id) if plan_revision_id else None)

    @router.post("/workflow-drafts")
    def create(project_id: UUID, body: WorkflowCreate, request: Request):
        return workflows.create(scope(request, project_id), body.definition, workflow_type=body.workflow_type,
                                plan_revision_id=str(body.plan_revision_id) if body.plan_revision_id else None,
                                spec_revision_id=str(body.spec_revision_id) if body.spec_revision_id else None,
                                name=body.name, request_id=request.state.request_id)

    @router.post("/workflow-drafts/from-plan")
    def from_plan(project_id: UUID, body: FromPlanRequest, request: Request):
        # 必须声明在 /workflow-drafts/{workflow_id} 之前：否则 "from-plan" 会被当成 UUID。
        return workflows.from_plan(scope(request, project_id), str(body.plan_revision_id),
                                   workflow_type=body.workflow_type, flow_id=body.flow_id, name=body.name,
                                   request_id=request.state.request_id)

    @router.get("/planning-plans/{plan_id}/runtime-flows")
    def runtime_flows(project_id: UUID, plan_id: UUID, request: Request):
        return workflows.runtime_flows(scope(request, project_id), str(plan_id))

    @router.get("/workflow-drafts/{workflow_id}")
    def get_draft(project_id: UUID, workflow_id: UUID, request: Request):
        return workflows.get(scope(request, project_id), str(workflow_id))

    @router.post("/workflow-drafts/{workflow_id}")
    def save(project_id: UUID, workflow_id: UUID, body: WorkflowSave, request: Request):
        return workflows.save(scope(request, project_id), str(workflow_id), body.definition,
                              body.expected_revision, name=body.name, request_id=request.state.request_id)

    @router.post("/workflow-drafts/{workflow_id}/versions")
    def freeze(project_id: UUID, workflow_id: UUID, body: FreezeRequest, request: Request):
        return workflows.freeze(scope(request, project_id), str(workflow_id), body.expected_revision,
                                name=body.name, request_id=request.state.request_id)

    @router.get("/workflow-drafts/{workflow_id}/versions")
    def versions(project_id: UUID, workflow_id: UUID, request: Request, limit: int = Query(default=50, ge=1, le=100)):
        return workflows.versions(scope(request, project_id), str(workflow_id), limit)

    @router.get("/workflow-drafts/{workflow_id}/versions/{version_id}")
    def version(project_id: UUID, workflow_id: UUID, version_id: UUID, request: Request):
        return workflows.version(scope(request, project_id), str(workflow_id), str(version_id))

    @router.get("/workflow-layouts/{workflow_id}")
    def layout(project_id: UUID, workflow_id: UUID, request: Request):
        return workflows.layout(scope(request, project_id), str(workflow_id))

    @router.post("/workflow-layouts/{workflow_id}")
    def save_layout(project_id: UUID, workflow_id: UUID, body: LayoutRequest, request: Request):
        payload = body.model_dump(mode="json")
        return workflows.save_layout(scope(request, project_id), str(workflow_id),
                                     positions=payload["positions"], viewport=payload["viewport"],
                                     expected_revision=body.expected_revision,
                                     request_id=request.state.request_id)

    return router


def create_spec_router():
    """节点类型目录：前端节点面板与检查器从这里读，不在前端复制一份类型表。"""

    router = APIRouter(prefix="/api/v1", tags=["workflow"])

    @router.get("/workflow-node-specs")
    def specs():
        return {"rules_version": RULES_VERSION, "items": [
            {"type": str(spec.type), "display_name": spec.display_name, "category": spec.category,
             "description": spec.description, "icon_key": spec.icon_key,
             "input_ports": list(spec.input_ports), "output_ports": list(spec.output_ports),
             "workflow_types": [kind.value for kind, nodes in WORKFLOW_NODES.items() if spec.type in nodes],
             "config_schema": spec.config_schema, "validation_rules": list(spec.validation_rules),
             "execution_support": str(spec.execution_support)}
            for spec in NODE_SPECS.values()
        ]}

    return router
