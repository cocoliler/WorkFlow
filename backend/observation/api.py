"""项目级 Run 读契约路由。

路径挂在项目下，使每次读取都先验证 Project → Run 归属：

* ``GET  /api/v1/projects/{project_id}/runs``                    Run 列表（含冻结规格与计划版本）
* ``POST /api/v1/projects/{project_id}/runs``                    登记冻结计划与 Run 的引用
* ``GET  /api/v1/projects/{project_id}/runs/{run_id}``           Run 快照（可选 ``at_seq`` 回放）
* ``GET  /api/v1/projects/{project_id}/runs/{run_id}/events``    增量事件
* ``GET  /api/v1/projects/{project_id}/runs/{run_id}/report``    复盘报告
"""

from __future__ import annotations

import re
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from backend.discussions.errors import ApiError
from backend.platform.contracts import Contract, RunId

from .service import ObservationService

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}\Z")


def require_run_id(value: str) -> str:
    if not _RUN_ID.fullmatch(value):
        raise ApiError("VALIDATION_FAILED", "运行 ID 格式无效")
    return value


class RunLinkRequest(Contract):
    run_id: RunId
    plan_revision_id: UUID


def create_router(observation: ObservationService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/projects", tags=["observation"])

    @router.get("/{project_id}/runs")
    def list_runs(project_id: UUID, request: Request,
                  after: int = Query(default=0, ge=0, le=2**63 - 1), limit: int = Query(default=50, ge=1, le=100)):
        request.state.project_id = str(project_id)
        return observation.list_runs(str(project_id), limit, after)

    @router.post("/{project_id}/runs", status_code=201)
    def register_run(project_id: UUID, body: RunLinkRequest, request: Request,
                     key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        if key is None:
            raise ApiError("VALIDATION_FAILED", "登记运行必须携带 UUID 幂等键")
        request.state.project_id = str(project_id)
        return observation.register(str(project_id), body.run_id, body.plan_revision_id,
                                    str(key), request.state.request_id)

    @router.get("/{project_id}/runs/{run_id}")
    def run_snapshot(project_id: UUID, run_id: str, request: Request,
                     at_seq: int | None = Query(default=None, ge=1, le=2**63 - 1)):
        request.state.project_id = str(project_id)
        return observation.snapshot(str(project_id), require_run_id(run_id), at_seq)

    @router.get("/{project_id}/runs/{run_id}/events")
    def run_events(project_id: UUID, run_id: str, request: Request,
                   after_seq: int = Query(default=0, ge=0, le=2**63 - 1),
                   limit: int = Query(default=200, ge=1, le=500)):
        request.state.project_id = str(project_id)
        return observation.events(str(project_id), require_run_id(run_id), after_seq, limit)

    @router.get("/{project_id}/runs/{run_id}/report")
    def run_report(project_id: UUID, run_id: str, request: Request):
        request.state.project_id = str(project_id)
        return observation.report(str(project_id), require_run_id(run_id))

    @router.get("/{project_id}/runs/{run_id}/evidence")
    def run_evidence(project_id: UUID, run_id: str, request: Request,
                     at_seq: int | None = Query(default=None, ge=1, le=2**63 - 1)):
        request.state.project_id = str(project_id)
        return observation.evidence(str(project_id), require_run_id(run_id), at_seq)

    return router
