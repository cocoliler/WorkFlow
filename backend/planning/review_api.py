from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response
from pydantic import Field, FiniteFloat, model_validator

from backend.platform.contracts import Contract
from .api import ApplyRequest, require_key
from .changes import ChangeRequest, PlanningChanges
from .package_contracts import EngineeringPlanPackage, RegisterPackage
from .se_contracts import TaskProposal
from .se_contracts.base import Identifier


class DraftSource(Contract):
    run_id: UUID | None = None
    parent_plan_id: UUID | None = None

    @model_validator(mode="after")
    def one_source(self):
        if (self.run_id is None) == (self.parent_plan_id is None):
            raise ValueError("应提供一个规划运行或冻结计划")
        return self


class DraftUpdate(Contract):
    expected_revision: int = Field(ge=1)
    proposal: TaskProposal
    package_id: Identifier | None = None


class FreezeRequest(ApplyRequest):
    expected_draft_revision: int = Field(ge=1)
    expected_diff_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ReplanRequest(Contract):
    spec_revision_id: UUID


class ConfirmChange(Contract):
    expected_revision: int = Field(ge=1, strict=True)


class Point(Contract):
    x: FiniteFloat = Field(ge=-100000, le=100000)
    y: FiniteFloat = Field(ge=-100000, le=100000)


class Viewport(Point):
    zoom: FiniteFloat = Field(ge=0.25, le=2)


class Note(Contract):
    id: str = Field(pattern=r"^note_[a-zA-Z0-9_-]{1,80}$")
    text: str = Field(max_length=500)
    position: Point


class LayoutRequest(Contract):
    expected_revision: int = Field(ge=0)
    positions: dict[Annotated[str, Field(max_length=64)], Point] = Field(max_length=128)
    notes: list[Note] = Field(max_length=64)
    viewport: Viewport | None = None


def create_router(review, engineering_packages):
    router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["planning-review"])
    changes = PlanningChanges(review)

    def scope(request, project_id):
        request.state.project_id = str(project_id)
        return request.state.project_id

    @router.get("/planning-drafts")
    def drafts(project_id: UUID, request: Request):
        return review.list(scope(request, project_id))

    @router.post("/planning-drafts")
    def create(project_id: UUID, body: DraftSource, request: Request):
        return review.create(scope(request, project_id), str(body.run_id) if body.run_id else None,
                             str(body.parent_plan_id) if body.parent_plan_id else None, request.state.request_id)

    @router.get("/planning-drafts/{draft_id}")
    def get(project_id: UUID, draft_id: UUID, request: Request):
        return review.get(scope(request, project_id), str(draft_id))

    @router.post("/planning-drafts/{draft_id}/tasks")
    def save(project_id: UUID, draft_id: UUID, body: DraftUpdate, request: Request):
        return review.save(scope(request, project_id), str(draft_id), body.expected_revision,
                           body.proposal, request.state.request_id, package_id=body.package_id)

    @router.get("/planning-drafts/{draft_id}/workflow-preview")
    def workflow_preview(project_id: UUID, draft_id: UUID, request: Request):
        return review.workflow_preview(scope(request, project_id), str(draft_id))

    @router.get("/planning-drafts/{draft_id}/validation")
    def draft_validation(project_id: UUID, draft_id: UUID, request: Request):
        return review.validation(scope(request, project_id), str(draft_id))

    @router.get("/planning-drafts/{draft_id}/task-contracts")
    def draft_task_contracts(project_id: UUID, draft_id: UUID, request: Request):
        return review.task_contracts(scope(request, project_id), str(draft_id))

    @router.get("/planning-drafts/{draft_id}/version-diff")
    def draft_diff(project_id: UUID, draft_id: UUID, request: Request):
        return review.diff(scope(request, project_id), str(draft_id))

    @router.post("/planning-drafts/{draft_id}/change-previews")
    async def preview_change(project_id: UUID, draft_id: UUID, body: ChangeRequest, request: Request):
        return await changes.preview(scope(request, project_id), str(draft_id), body, request.state.request_id)

    @router.post("/planning-drafts/{draft_id}/change-previews/{change_id}/apply")
    def apply_change(project_id: UUID, draft_id: UUID, change_id: UUID, body: ConfirmChange, request: Request):
        return changes.apply(scope(request, project_id), str(draft_id), str(change_id), body.expected_revision,
                             request.state.request_id)

    @router.post("/planning-drafts/{draft_id}/freeze")
    def freeze(project_id: UUID, draft_id: UUID, body: FreezeRequest, request: Request):
        return review.freeze(scope(request, project_id), str(draft_id), body.expected_draft_revision,
                             body.expected_revision, body.confirmed_assumption_ids, request.state.request_id,
                             expected_diff_hash=body.expected_diff_hash)

    @router.get("/planning-plans/{plan_id}")
    def get_plan(project_id: UUID, plan_id: UUID, request: Request):
        return review.repo.get_plan(scope(request, project_id), str(plan_id))

    @router.get("/planning-plans/{plan_id}/impact")
    def impact(project_id: UUID, plan_id: UUID, request: Request):
        return review.impact(scope(request, project_id), str(plan_id))

    @router.post("/planning-plans/{plan_id}/incremental-replans", status_code=202)
    def replan(project_id: UUID, plan_id: UUID, body: ReplanRequest, request: Request,
               key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        return review.planning.start_incremental(scope(request, project_id), str(plan_id), str(body.spec_revision_id),
                                                 require_key(key), request.state.request_id)

    @router.get("/planning-plans/{plan_id}/validation")
    def plan_validation(project_id: UUID, plan_id: UUID, request: Request):
        return review.validation(scope(request, project_id), str(plan_id), frozen=True)

    @router.get("/planning-plans/{plan_id}/version-diff")
    def plan_diff(project_id: UUID, plan_id: UUID, request: Request):
        return review.diff(scope(request, project_id), str(plan_id), frozen=True)

    @router.get("/planning-layouts/{subject_id}")
    def layout(project_id: UUID, subject_id: UUID, request: Request):
        return review.layout(scope(request, project_id), str(subject_id))

    @router.post("/planning-layouts/{subject_id}")
    def save_layout(project_id: UUID, subject_id: UUID, body: LayoutRequest, request: Request):
        return review.save_layout(scope(request, project_id), str(subject_id), body.expected_revision,
                                  body.model_dump(mode="json", exclude={"expected_revision"}))

    @router.get("/planning-plans/{plan_id}/execution-preparation")
    def preview_preparation(project_id: UUID, plan_id: UUID, request: Request):
        return review.preparation(scope(request, project_id), str(plan_id), request.state.request_id)

    @router.post("/planning-plans/{plan_id}/execution-preparation")
    def prepare(project_id: UUID, plan_id: UUID, request: Request):
        return review.preparation(scope(request, project_id), str(plan_id), request.state.request_id, record=True)

    @router.get("/planning-plans/{plan_id}/engineering-plan-package", response_model=EngineeringPlanPackage)
    def get_package(project_id: UUID, plan_id: UUID, request: Request, response: Response, download: bool = False):
        response.headers["Cache-Control"] = "no-store"
        package = engineering_packages.get(scope(request, project_id), str(plan_id), request.state.request_id)
        if download:
            revision = package.content.frozen_plan.revision
            response.headers["Content-Disposition"] = f'attachment; filename="engineering-plan-v{revision}.json"'
        return package

    @router.post("/planning-plans/{plan_id}/engineering-plan-package", response_model=EngineeringPlanPackage)
    def register_package(project_id: UUID, plan_id: UUID, body: RegisterPackage, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return engineering_packages.get(scope(request, project_id), str(plan_id), request.state.request_id,
                                        expected_hash=body.expected_package_hash)

    return router
