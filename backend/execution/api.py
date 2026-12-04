"""工作台的项目级执行绑定和可恢复运行流。"""
import asyncio
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from backend.discussions.errors import ApiError
from backend.planning.api import require_key
from backend.platform.contracts import Contract
from .compiler import EXECUTOR, dump


class BindRequest(Contract):
    plan_revision_id: UUID
    executor: str = Field(default=EXECUTOR, min_length=1, max_length=64)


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
                              request.state.request_id)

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
