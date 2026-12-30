from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import Field, model_validator

from backend.discussions.errors import ApiError
from backend.platform.contracts import Contract
from .se_contracts import Granularity
from .se_contracts.base import BodyText
from .se_contracts.constants import MAX_SPEC_CONSTRAINTS


class PlanningRequest(Contract):
    spec_revision_id: UUID
    mode: Literal["REAL", "TEST"] = "REAL"
    fixture_id: str | None = None
    strategy: Literal["auto", "direct", "staged"] = "auto"
    granularity: Granularity = Granularity.STANDARD
    planning_constraints: list[BodyText] = Field(default_factory=list, max_length=MAX_SPEC_CONSTRAINTS)

    @model_validator(mode="after")
    def explicit_fixture(self):
        if (self.mode == "TEST") != bool(self.fixture_id):
            raise ValueError("TEST 需要显式 fixture_id，REAL 禁止使用 fixture")
        return self


class ApplyRequest(Contract):
    expected_revision: int = Field(ge=0, strict=True)
    confirmed_assumption_ids: list[str] = Field(default_factory=list, max_length=1000)


def require_key(key):
    if key is None:
        raise ApiError("VALIDATION_FAILED", "写命令需要 UUID Idempotency-Key")
    return str(key)


def create_router(planning):
    router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["planning"])

    @router.get("/planning-options")
    def options(project_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return planning.options(str(project_id))

    @router.get("/spec-revisions/{spec_id}/verifiability")
    def spec_verifiability(project_id: UUID, spec_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return planning.spec_verifiability(str(project_id), str(spec_id))

    @router.get("/planning-runs")
    def list_runs(project_id: UUID, request: Request, limit: int = Query(default=15, ge=1, le=50)):
        request.state.project_id = str(project_id)
        return planning.list(str(project_id), limit)

    @router.post("/planning-runs", status_code=202)
    def start(project_id: UUID, body: PlanningRequest, request: Request,
              key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        request.state.project_id = str(project_id)
        return planning.create(str(project_id), str(body.spec_revision_id), body.mode, body.fixture_id,
                               body.granularity, require_key(key), request.state.request_id, body.planning_constraints,
                               strategy=body.strategy)

    @router.get("/planning-runs/{run_id}")
    def get_run(project_id: UUID, run_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return planning.get(str(project_id), str(run_id))

    @router.get("/planning-runs/{run_id}/activity")
    def activity(project_id: UUID, run_id: UUID, request: Request, after: int = Query(default=0, ge=0),
                 limit: int = Query(default=50, ge=1, le=100)):
        request.state.project_id = str(project_id)
        return planning.repo.activity(str(project_id), str(run_id), after, limit)

    @router.post("/planning-runs/{run_id}/cancel")
    def cancel(project_id: UUID, run_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return planning.cancel(str(project_id), str(run_id), request.state.request_id)

    @router.post("/planning-runs/{run_id}/retry", status_code=202)
    def retry(project_id: UUID, run_id: UUID, request: Request,
              key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        request.state.project_id = str(project_id)
        return planning.retry(str(project_id), str(run_id), require_key(key), request.state.request_id)

    @router.post("/planning-runs/{run_id}/apply")
    def apply(project_id: UUID, run_id: UUID, body: ApplyRequest, request: Request):
        request.state.project_id = str(project_id)
        return planning.apply(str(project_id), str(run_id), body.expected_revision,
                              body.confirmed_assumption_ids, request.state.request_id)

    @router.get("/planning-plans")
    def plans(project_id: UUID, request: Request, mode: Literal["REAL", "TEST"] = "REAL",
              limit: int = Query(default=15, ge=1, le=50)):
        request.state.project_id = str(project_id)
        return planning.plans(str(project_id), mode, limit)

    @router.get("/planning-plans/{plan_id}/task-contracts")
    def task_contracts(project_id: UUID, plan_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return planning.task_contracts(str(project_id), str(plan_id))

    return router
