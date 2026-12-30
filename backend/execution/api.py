"""工作台的项目级执行绑定和可恢复运行流。"""
import asyncio
import keyword
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import Field, JsonValue, model_validator

from backend.discussions.errors import ApiError
from backend.planning.api import require_key
from backend.platform.contracts import Contract
from .compiler import EXECUTOR, dump
from .git_base import GitBase
from .templates import TemplatePackSelection
from .workflow import WorkflowDefinition


class StaticCheck(Contract):
    kind: Literal["python", "json", "javascript"]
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
    expected_package_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    executor: str = Field(default=EXECUTOR, min_length=1, max_length=64)
    mode: Literal["FIXTURE", "DEEPSEEK"] = "FIXTURE"
    check: StaticCheck | None = None
    allow_delegation: bool = Field(default=False, strict=True)
    token_budget_mode: Literal["off", "soft", "hard"] = "soft"
    workflow: WorkflowDefinition | None = None
    git_base: GitBase | None = None
    verification_profile: dict[str, JsonValue] | None = None
    canonical_vectors: list[dict[str, JsonValue]] | None = Field(default=None, max_length=8)
    browser_profiles: list[dict[str, JsonValue]] | None = Field(default=None, max_length=4)
    template_packs: list[TemplatePackSelection] | None = Field(default=None, max_length=8)
    delivery_profile: Literal["static-web/v1"] | None = None

    @model_validator(mode="after")
    def validate_mode(self):
        if (self.mode == "DEEPSEEK") != (self.check is not None):
            raise ValueError("DeepSeek 运行必须明确选择静态校验")
        if self.mode == "FIXTURE" and self.allow_delegation:
            raise ValueError("本地替身模式不支持委派")
        return self


class StartRequest(Contract):
    binding_id: UUID


class CommandRequest(Contract):
    command_id: UUID
    expected_revision: int = Field(ge=0, strict=True)
    action: Literal["pause", "resume", "cancel", "retry"]
    reconciled: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_reconciliation(self):
        if self.reconciled and self.action != "retry":
            raise ValueError("只有重试命令可以确认副作用核对")
        return self


class InstructionRequest(Contract):
    instruction_id: UUID
    scope: Literal["run", "node", "agent"]
    target_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
    text: str = Field(min_length=1, max_length=1500, pattern=r"\S")
    kind: Literal["guidance", "change_request"] = "guidance"

    @model_validator(mode="after")
    def validate_scope(self):
        if (self.scope == "run") != (self.target_id is None):
            raise ValueError("节点和会话范围需要明确目标")
        return self


class DeliveryAcceptance(Contract):
    manifest_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class ReleaseSource(Contract):
    run_id: UUID
    node_ids: list[str] = Field(default_factory=list, max_length=128)
    artifact_ids: list[UUID] = Field(default_factory=list, max_length=512)

    @model_validator(mode="after")
    def unique_filters(self):
        if len(set(self.node_ids)) != len(self.node_ids):
            raise ValueError("发布来源不能重复节点 ID")
        if len(set(self.artifact_ids)) != len(self.artifact_ids):
            raise ValueError("发布来源不能重复产物 ID")
        return self


class ReleaseRequest(Contract):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    source_run_ids: list[UUID] = Field(default_factory=list, max_length=16)
    sources: list[ReleaseSource] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def require_sources(self):
        if bool(self.source_run_ids) == bool(self.sources):
            raise ValueError("请恰好提供 source_run_ids 或 sources 之一")
        if len(set(self.source_run_ids)) != len(self.source_run_ids):
            raise ValueError("发布来源运行不能重复")
        return self


class ApprovalRequest(Contract):
    subject_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    decision: Literal["approve", "deny"]


def create_router(execution):
    router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["execution"])

    def scope(request, project_id):
        request.state.project_id = str(project_id)
        return request.state.project_id

    @router.get("/planning-plans/{plan_id}/execution-compatibility")
    def compatibility(project_id: UUID, plan_id: UUID, request: Request):
        return execution.package_status(scope(request, project_id), str(plan_id), request.state.request_id)

    @router.get("/canonical-vectors")
    def canonical_vectors(project_id: UUID, request: Request):
        return execution.canonical_vectors(scope(request, project_id))

    @router.get("/browser-profiles")
    def browser_profiles(project_id: UUID, request: Request):
        return execution.browser_profiles(scope(request, project_id))

    @router.get("/template-packs")
    def template_packs(project_id: UUID, request: Request):
        return execution.template_packs(scope(request, project_id))

    @router.get("/template-packs/{template_id:path}/{version}")
    def template_pack(project_id: UUID, template_id: str, version: str, request: Request):
        return execution.template_pack(
            scope(request, project_id), template_id, version,
        )

    @router.get("/verification-profiles")
    def verification_profiles(project_id: UUID, request: Request):
        return execution.verification_profiles(scope(request, project_id))

    @router.post("/execution-bindings")
    def bind(project_id: UUID, body: BindRequest, request: Request):
        return execution.bind(scope(request, project_id), str(body.plan_revision_id), body.executor,
                              request.state.request_id, mode=body.mode,
                              check=body.check.model_dump() if body.check else None,
                              allow_delegation=body.allow_delegation, workflow=body.workflow,
                              token_budget_mode=body.token_budget_mode,
                              git_source=body.git_base, expected_package_hash=body.expected_package_hash,
                              verification_profile=body.verification_profile,
                              canonical_vectors=body.canonical_vectors,
                              browser_profiles=body.browser_profiles,
                              delivery_profile=body.delivery_profile,
                              template_packs=(
                                  [row.model_dump(mode="json") for row in body.template_packs]
                                  if body.template_packs is not None else None
                              ))

    @router.post("/execution-runs", status_code=202)
    def start(project_id: UUID, body: StartRequest, request: Request,
              key: UUID | None = Header(default=None, alias="Idempotency-Key")):
        return execution.enqueue(scope(request, project_id), str(body.binding_id), require_key(key),
                                 request.state.request_id)

    @router.get("/execution-runs")
    def runs(project_id: UUID, request: Request, limit: int = Query(default=20, ge=1, le=50)):
        return execution.list(scope(request, project_id), limit)

    @router.get("/execution-quality")
    def quality(project_id: UUID, request: Request):
        return execution.quality(scope(request, project_id))

    @router.post("/execution-cache/gc")
    def collect_cache(
        project_id: UUID, request: Request,
        max_bytes: int | None = Query(default=None, ge=0, le=2**40),
    ):
        return execution.collect_cache(scope(request, project_id), max_bytes)

    @router.get("/execution-runs/{run_id}")
    def run(project_id: UUID, run_id: UUID, request: Request):
        return execution.get(scope(request, project_id), str(run_id))

    @router.post("/execution-runs/{run_id}/cancel")
    def cancel(project_id: UUID, run_id: UUID, request: Request):
        return execution.cancel(scope(request, project_id), str(run_id))

    @router.post("/execution-runs/{run_id}/commands")
    def command(project_id: UUID, run_id: UUID, body: CommandRequest, request: Request):
        return execution.command(scope(request, project_id), str(run_id), body.model_dump(mode="json"))

    @router.post("/execution-runs/{run_id}/instructions", status_code=202)
    def instruction(project_id: UUID, run_id: UUID, body: InstructionRequest, request: Request):
        return execution.instruction(scope(request, project_id), str(run_id), body.model_dump(mode="json"))

    @router.post("/execution-runs/{run_id}/approvals/{approval_id}")
    def approval(project_id: UUID, run_id: UUID, approval_id: UUID, body: ApprovalRequest, request: Request):
        return execution.resolve_approval(scope(request, project_id), str(run_id), str(approval_id), body.model_dump())

    @router.get("/execution-runs/{run_id}/delivery")
    def delivery(project_id: UUID, run_id: UUID, request: Request):
        return execution.delivery(scope(request, project_id), str(run_id))

    @router.get("/execution-runs/{run_id}/preview")
    def preview(project_id: UUID, run_id: UUID, request: Request):
        return execution.preview_status(
            scope(request, project_id), str(run_id),
        )

    @router.post("/execution-runs/{run_id}/preview")
    def start_preview(project_id: UUID, run_id: UUID, request: Request):
        return execution.start_preview(
            scope(request, project_id), str(run_id),
        )

    @router.delete("/execution-runs/{run_id}/preview")
    def stop_preview(project_id: UUID, run_id: UUID, request: Request):
        return execution.stop_preview(
            scope(request, project_id), str(run_id),
        )

    @router.get("/execution-runs/{run_id}/delivery/archive")
    def delivery_archive(project_id: UUID, run_id: UUID, request: Request):
        data, digest = execution.assembly_archive(scope(request, project_id), str(run_id))
        return Response(content=data, media_type="application/zip", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="assembly-{digest[:12]}.zip"',
        })

    @router.post("/execution-runs/{run_id}/delivery/accept")
    def accept(project_id: UUID, run_id: UUID, request: Request, body: DeliveryAcceptance):
        return execution.accept_delivery(scope(request, project_id), str(run_id), body.manifest_hash)

    @router.post("/execution-releases", status_code=201)
    def create_release(project_id: UUID, body: ReleaseRequest, request: Request,
                       key: UUID | None = Header(default=None, alias="Idempotency-Key")):
        pid = scope(request, project_id)
        if body.source_run_ids:
            sources = [{"run_id": str(run_id)} for run_id in body.source_run_ids]
        else:
            sources = [
                {
                    "run_id": str(source.run_id),
                    "node_ids": source.node_ids,
                    "artifact_ids": [str(item) for item in source.artifact_ids],
                }
                for source in body.sources
            ]
        return execution.create_release(
            pid, sources, body.name, require_key(key), request.state.request_id,
        )

    @router.get("/execution-releases")
    def releases(project_id: UUID, request: Request, limit: int = Query(default=20, ge=1, le=50)):
        return execution.releases(scope(request, project_id), limit)

    @router.get("/execution-releases/{release_id}")
    def release(project_id: UUID, release_id: UUID, request: Request):
        return execution.release(scope(request, project_id), str(release_id))

    @router.get("/execution-releases/{release_id}/archive")
    def release_archive(project_id: UUID, release_id: UUID, request: Request):
        data, digest = execution.release_archive(scope(request, project_id), str(release_id))
        return Response(content=data, media_type="application/zip", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="release-{digest[:12]}.zip"',
        })

    @router.get("/execution-runs/{run_id}/agents/{agent_id}")
    def agent(project_id: UUID, run_id: UUID, agent_id: UUID, request: Request):
        return execution.agent(scope(request, project_id), str(run_id), str(agent_id))

    @router.get("/execution-runs/{run_id}/artifacts/{artifact_id}")
    def artifact(project_id: UUID, run_id: UUID, artifact_id: UUID, request: Request, download: bool = False,
                 at_seq: int | None = Query(default=None, ge=1, le=2**63 - 1)):
        record, data = execution.artifact(scope(request, project_id), str(run_id), str(artifact_id),
                                          at_seq=at_seq, download=download)
        if not download:
            return record
        suffix = record["path"].rsplit(".", 1)[-1]
        extension = suffix if suffix in {"py", "pyz", "json", "zip", "md", "txt"} else "bin"
        return Response(content=data, media_type="application/octet-stream", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{artifact_id}.{extension}"',
        })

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
