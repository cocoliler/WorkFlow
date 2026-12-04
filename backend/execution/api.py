"""工作台的项目级执行绑定和可恢复运行流。"""
import asyncio
import keyword
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator

from backend.discussions.errors import ApiError
from backend.planning.api import require_key
from backend.platform.contracts import Contract
from .compiler import EXECUTOR, dump
from .workflow import WorkflowDefinition


class StaticCheck(Contract):
    kind: Literal["python", "json"]
    required_names: list[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")]] = Field(
        default_factory=list, max_length=16,
    )

    @model_validator(mode="after")
    def validate_names(self):
        if len(set(self.required_names)) != len(self.required_names):
            raise ValueError("验收名称不能重复")
        if self.kind == "python" and any(not name.isidentifier() or keyword.iskeyword(name) for name in self.required_names):
            raise ValueError("Python 验收名称必须是有效标识符")
        return self


class BindRequest(Contract):
    plan_revision_id: UUID
    executor: str = Field(default=EXECUTOR, min_length=1, max_length=64)
    mode: Literal["FIXTURE", "DEEPSEEK"] = "FIXTURE"
    check: StaticCheck | None = None
    allow_delegation: bool = Field(default=False, strict=True)
    workflow: WorkflowDefinition | None = None

    @model_validator(mode="after")
    def validate_mode(self):
        if (self.mode == "DEEPSEEK") != (self.check is not None):
            raise ValueError("DeepSeek 运行必须明确选择静态校验")
        if self.mode == "FIXTURE" and self.allow_delegation:
            raise ValueError("本地替身模式不支持委派")
        return self


class StartRequest(Contract):
    binding_id: UUID


def create_router(execution):
    router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["execution"])

    def scope(request, project_id):
        request.state.project_id = str(project_id)
        return request.state.project_id

    @router.post("/execution-bindings")
    def bind(project_id: UUID, body: BindRequest, request: Request):
        return execution.bind(scope(request, project_id), str(body.plan_revision_id), body.executor,
                              request.state.request_id, mode=body.mode,
                              check=body.check.model_dump() if body.check else None,
                              allow_delegation=body.allow_delegation, workflow=body.workflow)

    @router.post("/execution-runs", status_code=202)
    def start(project_id: UUID, body: StartRequest, request: Request,
              key: UUID | None = Header(default=None, alias="Idempotency-Key")):
        return execution.enqueue(scope(request, project_id), str(body.binding_id), require_key(key),
                                 request.state.request_id)

    @router.get("/execution-runs")
    def runs(project_id: UUID, request: Request, limit: int = Query(default=20, ge=1, le=50)):
        return execution.list(scope(request, project_id), limit)

    @router.get("/execution-runs/{run_id}")
    def run(project_id: UUID, run_id: UUID, request: Request):
        return execution.get(scope(request, project_id), str(run_id))

    @router.post("/execution-runs/{run_id}/cancel")
    def cancel(project_id: UUID, run_id: UUID, request: Request):
        return execution.cancel(scope(request, project_id), str(run_id))

    @router.get("/execution-runs/{run_id}/events", response_class=StreamingResponse)
    async def run_events(project_id: UUID, run_id: UUID, request: Request, follow: bool = True,
                         after_seq: int = Query(default=0, ge=0, le=2**63 - 1),
                         last_event: int | None = Header(default=None, alias="Last-Event-ID", ge=0, le=2**63 - 1)):
        pid, rid = scope(request, project_id), str(run_id)
        after = max(after_seq, last_event or 0)
        # 首次读取在发送 HTTP 头前完成项目归属与游标校验。
        initial = await asyncio.to_thread(execution.event_page, pid, rid, after)

        async def stream():
            cursor = after
            batch, head, terminal = initial
            snapshot_head = head
            loop = asyncio.get_running_loop()
            heartbeat = loop.time()
            while not await request.is_disconnected():
                for event in batch:
                    if not follow and event["seq"] > snapshot_head:
                        return
                    cursor = event["seq"]
                    yield f"id: {cursor}\ndata: {dump(event)}\n\n"
                if (not follow and cursor >= snapshot_head) or (terminal and cursor >= head):
                    return
                if cursor >= head:
                    if loop.time() - heartbeat >= 10:
                        yield ": heartbeat\n\n"
                        heartbeat = loop.time()
                    await asyncio.sleep(0.25)
                batch, head, terminal = await asyncio.to_thread(execution.event_page, pid, rid, cursor)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return router
