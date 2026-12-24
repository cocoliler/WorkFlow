"""REST 接口层：``/api/v1/discussions``（实施方案 §7）。

接线方式（不改动既有 demo 路由）::

    from backend.discussions.routes import install
    install(app)          # 追加路由与异常处理器，仅此一行

接口字段定稿时，本文件与 ``schemas.py``/``errors.py`` 是唯一需要改动的三处。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import hashlib
import json
import os
import uuid
from pathlib import Path
from uuid import UUID
from typing import Any, Callable
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from backend.platform.config import ModelSettings
from spec_handoff import check_export, content_hash, dump_text

from .application import DiscussionService
from .agent_execution import AgentExecution
from .changes import ChangeCommand, ChangeProposal, ChangeRequest
from .change_execution import ExecutionCommand
from .execution_service import control as control_execution, execution_view
from .engineering_handoff import EngineeringAction, act_on_engineering_handoff, engineering_view, read_bundle
from .engineering_port import EngineeringModule
from .execution_feedback import FeedbackDecision, decide as decide_feedback, read_feedback
from .errors import ApiError, error_body
from .impact import ImpactCommand, ImpactReport, ImpactRequest
from .gap_service import analysis_lock, coordinated, drain_analyses, GapAction, GapAnalysisRequest, analyze_gaps, handle_gap_action, read_gap_reports
from .spec_gaps import GapReport, Kind
from .impact_service import command_report, read_reports, run_analysis
from .observability import RunLinkAction, artifacts, event_page, link_run, metrics, run_links, snapshot
from .patch_generation import generate_patch
from .patch_service import patch_command, preview_patch, read_patches
from .project_design import DecisionApproval, approve_decision, archive, design_view, module_view, read as read_design
from .spec_patch import PatchCommand, PatchGeneration, PatchProposal, SpecPatch
from .repository import DiscussionRepository, StorageBusy, VersionConflict
from .schemas import (
    ActionRequest,
    ActivityPage,
    ChangeDecisionEnvelope,
    ConfirmEnvelope,
    ConfirmRequest,
    CreateDiscussionRequest,
    DiscussionList,
    DraftDetail,
    DraftMetricsView,
    InitialDraftView,
    DecisionEnvelope,
    IssueDetail,
    WorkingDraftHistory,
    MessagePage,
    PostMessageRequest,
    SessionView,
    UserInteraction,
)

#: 约束：单个请求最大 1 MiB
MAX_PAYLOAD_BYTES = 1 << 20

DEFAULT_DB = Path(os.getenv("DISCUSSION_DB", str(Path(__file__).resolve().parent.parent / ".data" / "discussions.sqlite3")))

_service: DiscussionService | None = None


def build_service(db_path: str | Path | None = None, *, engineering: EngineeringModule | None = None) -> DiscussionService:
    repository = DiscussionRepository(db_path or DEFAULT_DB)
    repository.init_schema()
    repository.mark_interrupted_attempts()
    return DiscussionService(repository, engineering=engineering)


def get_service() -> DiscussionService:
    global _service
    if _service is None:
        _service = build_service()
    return _service


def _canonical_hash(payload: BaseModel, **legacy_fields: Any) -> str:
    fields = {**payload.model_dump(mode="json"), **legacy_fields}
    if isinstance(payload, GapAnalysisRequest) and not payload.automatic:
        fields.pop("automatic")
    raw = json.dumps(fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _uuid(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiError(
            "VALIDATION_FAILED",
            f"{field} 不是合法 UUID",
            status=422,
            issues=[{"path": f"/{field}", "message": "需要 UUID 字符串"}],
        ) from exc


def _request_id(request: Request) -> str:
    """接口约定要求信封里的 request_id 非空；缺省时生成一个，便于日志串联。"""
    if hasattr(request.state, "request_id"):
        return request.state.request_id
    supplied = (request.headers.get("X-Request-Id") or "").strip()
    if supplied:
        return supplied[:200]
    return f"req-{uuid.uuid4()}"


def _require_key(key: str | None) -> str:
    if not key:
        raise ApiError(
            "VALIDATION_FAILED",
            "写命令必须携带 Idempotency-Key",
            status=422,
            issues=[{"path": "/Idempotency-Key", "message": "缺少幂等键"}],
        )
    try:
        uuid.UUID(key)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiError(
            "VALIDATION_FAILED",
            "Idempotency-Key 必须是 UUID 字符串",
            status=422,
            issues=[{"path": "/Idempotency-Key", "message": "格式非法"}],
        ) from exc
    return key


def spec_download(content: Any, *, filename: str = "design-spec.json") -> Response:
    """把签收正文写成 FlowStudio「导入规格 JSON」可直接读取的文件。

    导出统一走 `spec_handoff.export`：契约字段顺序、2 空格缩进、UTF-8 无 BOM、LF 行尾，
    并在写出前重跑一次结构 + 1 MiB 校验，避免导出 FlowStudio 会拒绝的正文。
    响应头 `X-Content-Hash` 与 FlowStudio `content_hash()` 同一算法，可直接比对。
    """

    findings = check_export(content)
    if findings:
        raise ApiError(
            "VALIDATION_FAILED",
            "签收正文未通过交付校验，无法导出",
            status=409,
            issues=[item.as_dict() for item in findings],
        )
    body = dump_text(content)
    return Response(
        content=body.encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Hash": content_hash(content),
        },
    )


def create_router(
    provider: Callable[[], DiscussionService] = get_service,
    *,
    with_export: bool = False,
    with_agents: bool = False,
    model_settings: ModelSettings | None = None,
) -> APIRouter:
    agents = AgentExecution(model_settings) if with_agents else None

    def configured_service() -> DiscussionService:
        service = provider()
        if agents is not None:
            service.agent_mode = agents.mode
        return service

    @asynccontextmanager
    async def lifespan(_app):
        if agents is None or agents.mode == "off":
            yield
            return
        recovery = asyncio.create_task(agents.recover(configured_service()))
        try:
            yield
        finally:
            recovery.cancel()
            await asyncio.gather(recovery, return_exceptions=True)

    router = APIRouter(prefix="/api/v1", tags=["discussions"], lifespan=lifespan)
    service_dep = Depends(configured_service)

    def export_url(sid: str, draft_id: str | None = None) -> str | None:
        if not with_export:
            return None
        path = f"/api/v1/discussions/{sid}/export"
        return f"{path}?{urlencode({'draft_id': draft_id})}" if draft_id else path

    @router.post(
        "/projects/{project_id}/discussions",
        response_model=SessionView,
        status_code=201,
        operation_id="createDiscussion",
    )
    def create_discussion(
        project_id: str,
        body: CreateDiscussionRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        pid = _uuid(project_id, "project_id")
        request.state.project_id = pid
        key = _require_key(idempotency_key)
        status, payload = service.create(
            pid,
            body.idea,
            idempotency_key=key,
            # Preserve idempotency keys recorded by the previous create schema.
            request_hash=_canonical_hash(body, limits=None),
            scope=f"POST /api/v1/projects/{pid}/discussions",
            request_id=_request_id(request),
        )
        if agents is not None:
            background_tasks.add_task(agents.run, service, payload["id"])
        return JSONResponse(payload, status_code=status)

    @router.get("/discussions", response_model=DiscussionList, operation_id="listLocalDiscussions")
    def list_discussions(
        limit: int = Query(default=25, ge=1, le=100),
        cursor: str | None = Query(default=None, max_length=100),
        project_id: str | None = Query(default=None),
        service: DiscussionService = service_dep,
    ) -> Any:
        before = None
        if cursor is not None:
            updated_at, separator, session_id = cursor.rpartition("|")
            try:
                if not separator or not updated_at.endswith("Z"):
                    raise ValueError
                datetime.fromisoformat(updated_at)
            except ValueError as exc:
                raise ApiError("VALIDATION_FAILED", "无效的聊天历史游标", status=422) from exc
            before = (updated_at, _uuid(session_id, "cursor"))
        return service.discussions(limit, before, _uuid(project_id, "project_id") if project_id else None)

    @router.get("/discussions/{session_id}/drafts/{draft_id}", response_model=DraftDetail,
                operation_id="getDiscussionDraft")
    def get_draft(session_id: str, draft_id: str, service: DiscussionService = service_dep) -> Any:
        return service.draft(_uuid(session_id, "session_id"), draft_id)

    design_path = "/discussions/{session_id}/drafts/{draft_id}/design-package"

    @router.post(design_path + "/decisions/{decision_id}")
    def decide_architecture(session_id: str, draft_id: str, decision_id: str, body: DecisionApproval,
                            request: Request, background_tasks: BackgroundTasks,
                            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                            service: DiscussionService = service_dep):
        sid = _uuid(session_id, "session_id")
        replay = (f"POST /api/v1/discussions/{sid}/drafts/{draft_id}/design-package/decisions/{decision_id}",
                  _require_key(idempotency_key), _canonical_hash(body))
        status, payload = approve_decision(service, sid, draft_id, decision_id, body, replay, _request_id(request))
        if agents is not None and payload["decision"]["ok"]:
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.get(design_path)
    def get_design_package(session_id: str, draft_id: str, service: DiscussionService = service_dep):
        package, status = read_design(service, _uuid(session_id, "session_id"), draft_id)
        return {"status": status, **(design_view(package) if package else {})}

    @router.get(design_path + "/modules/{module_id}")
    def get_design_module(session_id: str, draft_id: str, module_id: str, service: DiscussionService = service_dep):
        package, status = read_design(service, _uuid(session_id, "session_id"), draft_id)
        if package is None:
            raise ApiError("NOT_FOUND", "此历史签收版本没有结构化模块视图", status=404)
        return {"status": status, **module_view(package, module_id)}

    @router.get(design_path + "/archive")
    def export_design_package(session_id: str, draft_id: str, service: DiscussionService = service_dep):
        package, status = read_design(service, _uuid(session_id, "session_id"), draft_id)
        if status != "signed":
            raise ApiError("NOT_FOUND", "此版本没有已签收的项目设计包", status=404)
        return Response(archive(package), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="design-package.zip"'})

    @router.get("/discussions/{session_id}/working-drafts", response_model=WorkingDraftHistory)
    def get_working_draft_history(session_id: str, service: DiscussionService = service_dep) -> Any:
        return service.working_draft_history(_uuid(session_id, "session_id"))

    @router.get("/discussions/{session_id}/working-drafts/{draft_id}", response_model=InitialDraftView)
    def get_working_draft(session_id: str, draft_id: str, service: DiscussionService = service_dep) -> Any:
        return service.working_draft(_uuid(session_id, "session_id"), draft_id)

    @router.get("/discussions/{session_id}/draft-metrics", response_model=DraftMetricsView)
    def get_draft_metrics(session_id: str, service: DiscussionService = service_dep) -> Any:
        return service.draft_metrics(_uuid(session_id, "session_id"))

    @router.post("/discussions/{session_id}/working-drafts/{draft_id}/visible")
    def mark_working_draft_visible(session_id: str, draft_id: str, service: DiscussionService = service_dep) -> Any:
        service.record_outline_visible(_uuid(session_id, "session_id"), draft_id)
        return {"recorded": True}

    @router.delete("/discussions/{session_id}", operation_id="deleteLocalDiscussion")
    def delete_discussion(session_id: str, service: DiscussionService = service_dep) -> dict[str, bool]:
        service.delete(_uuid(session_id, "session_id"))
        return {"deleted": True}

    @router.get("/discussions/{session_id}", response_model=SessionView, operation_id="getDiscussion")
    def get_discussion(session_id: str, service: DiscussionService = service_dep) -> Any:
        sid = _uuid(session_id, "session_id")
        state = service.view(sid)
        if state["status"] == "completed" or any(draft.get("signed") for draft in state.get("drafts", ())):
            state["export_url"] = export_url(sid)
        return state

    @router.get(
        "/discussions/{session_id}/messages",
        response_model=MessagePage,
        operation_id="listDiscussionMessages",
    )
    def list_messages(
        session_id: str,
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=20, ge=1, le=100),
        service: DiscussionService = service_dep,
    ) -> Any:
        return service.messages(_uuid(session_id, "session_id"), after_seq, limit)

    @router.get("/discussions/{session_id}/activity", response_model=ActivityPage)
    def list_activity(
        session_id: str,
        before: int | None = Query(default=None, gt=0),
        limit: int = Query(default=30, ge=1, le=100),
        service: DiscussionService = service_dep,
    ) -> Any:
        return service.activity(_uuid(session_id, "session_id"), before, limit)

    @router.get("/discussions/{session_id}/issues/{issue_id}", response_model=IssueDetail, response_model_exclude_unset=True)
    def get_issue(session_id: str, issue_id: str, service: DiscussionService = service_dep) -> Any:
        return service.issue(_uuid(session_id, "session_id"), issue_id)

    @router.get("/discussions/{session_id}/events", response_class=StreamingResponse)
    async def discussion_events(session_id: str, request: Request, service: DiscussionService = service_dep) -> Any:
        sid = _uuid(session_id, "session_id")
        initial_marker = await run_in_threadpool(service.activity_marker, sid)

        async def events():
            marker = initial_marker
            yield "event: change\ndata: {}\n\n"
            for tick in range(1, 34):
                # A newly opened workbench can receive a persisted outline before its message history.
                # Use a brief faster window and keep the steady-state polling rate unchanged.
                await asyncio.sleep(0.25 if tick <= 4 else 1)
                if await request.is_disconnected():
                    return
                try:
                    next_marker = await run_in_threadpool(service.activity_marker, sid)
                except ApiError:
                    yield "event: change\ndata: {}\n\n"
                    return
                if next_marker != marker:
                    marker = next_marker
                    yield "event: change\ndata: {}\n\n"
                elif tick % 10 == 0:
                    yield ": heartbeat\n\n"

        return StreamingResponse(events(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
        })

    @router.post(
        "/discussions/{session_id}/messages",
        response_model=DecisionEnvelope,
        operation_id="postDiscussionMessage",
    )
    def post_message(
        session_id: str,
        body: PostMessageRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        key = _require_key(idempotency_key)
        status, payload = service.post_message(
            sid,
            text=body.text,
            reply_to_seq=body.reply_to_seq,
            **({"clarification_answers": tuple(answer.model_dump() for answer in body.clarification_answers)}
               if body.clarification_answers else {}),
            **({"replaces_answer_seq": body.replaces_answer_seq} if body.replaces_answer_seq is not None else {}),
            substantive=body.substantive,
            expected_state_version=body.expected_state_version,
            input_version=body.input_version,
            idempotency_key=key,
            request_hash=_canonical_hash(body),
            scope=f"POST /api/v1/discussions/{sid}/messages",
            request_id=_request_id(request),
        )
        if agents is not None and payload["decision"]["ok"] and any(
            message["kind"] == "user_input" and message["substantive"] for message in payload["new_messages"]
        ):
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.get("/discussions/{session_id}/changes")
    def list_changes(session_id: str, service: DiscussionService = service_dep) -> dict[str, list[ChangeRequest]]:
        return service.changes(_uuid(session_id, "session_id"))

    @router.get("/discussions/{session_id}/impact-reports")
    def list_impacts(session_id: str, service: DiscussionService = service_dep) -> dict[str, list[ImpactReport]]:
        return read_reports(service, _uuid(session_id, "session_id"))

    def analysis_result(service, sid, scope, key):
        row = service.repo.get_idempotent(scope, _require_key(key))
        if row:
            if ref := json.loads(row["response_body"]).get("gap_report_ref"):
                return JSONResponse(service.repo.get_gap_report(sid, ref)["report"])
            return Response(row["response_body"], status_code=row["status_code"], media_type="application/json")
        return JSONResponse({"pending": True}, status_code=202)

    @router.get("/discussions/{session_id}/changes/{change_id}/impact")
    def read_impact(session_id: str, change_id: str, x_analysis_key: str | None = Header(default=None),
                    service: DiscussionService = service_dep) -> dict[str, list[ImpactReport]]:
        sid, cid = _uuid(session_id, "session_id"), _uuid(change_id, "change_id")
        if x_analysis_key:
            return analysis_result(service, sid, f"POST /api/v1/discussions/{sid}/changes/{cid}/impact", x_analysis_key)
        return read_reports(service, sid, cid)

    @router.get("/discussions/{session_id}/changes/{change_id}/patches")
    def list_patches(session_id: str, change_id: str,
                     service: DiscussionService = service_dep) -> dict[str, list[SpecPatch]]:
        return read_patches(service, _uuid(session_id, "session_id"), _uuid(change_id, "change_id"))

    @router.get("/discussions/{session_id}/changes/{change_id}/execution")
    def get_execution(session_id: str, change_id: str, service: DiscussionService = service_dep) -> Any:
        return execution_view(service, _uuid(session_id, "session_id"), _uuid(change_id, "change_id"))

    @router.post("/discussions/{session_id}/changes/{change_id}/execution/actions")
    async def post_execution(
        session_id: str, change_id: str, body: ExecutionCommand, request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, cid = _uuid(session_id, "session_id"), _uuid(change_id, "change_id")
        scope = f"POST /api/v1/discussions/{sid}/changes/{cid}/execution/actions"
        replay = (scope, _require_key(idempotency_key), _canonical_hash(body))
        status, payload = await control_execution(service, sid, cid, body, _request_id(request), replay)
        if agents is not None and body.action == "start_full_discussion" and payload["decision"]["ok"]:
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/changes/{change_id}/patches", response_model=SpecPatch, status_code=201)
    def create_patch(
        session_id: str, change_id: str, body: PatchProposal,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, cid = _uuid(session_id, "session_id"), _uuid(change_id, "change_id")
        replay = (f"POST /api/v1/discussions/{sid}/changes/{cid}/patches", _require_key(idempotency_key), _canonical_hash(body))
        status, payload = preview_patch(service, sid, cid, body.expected_state_version, body.operations, replay)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/changes/{change_id}/patches/generate", response_model=SpecPatch, status_code=201)
    async def propose_patch(
        session_id: str, change_id: str, body: PatchGeneration,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, cid = _uuid(session_id, "session_id"), _uuid(change_id, "change_id")
        replay = (f"POST /api/v1/discussions/{sid}/changes/{cid}/patches/generate",
                  _require_key(idempotency_key), _canonical_hash(body))
        status, payload = await generate_patch(service, sid, cid, body.expected_state_version, replay)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/changes/{change_id}/patches/{patch_id}/actions")
    def control_patch(
        session_id: str, change_id: str, patch_id: str, body: PatchCommand, request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, cid, pid = (_uuid(session_id, "session_id"), _uuid(change_id, "change_id"), _uuid(patch_id, "patch_id"))
        replay = (f"POST /api/v1/discussions/{sid}/changes/{cid}/patches/{pid}/actions",
                  _require_key(idempotency_key), _canonical_hash(body))
        status, payload = patch_command(service, sid, cid, pid, body, replay, _request_id(request))
        if agents is not None and body.action == "apply" and payload["decision"]["ok"]:
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.get("/discussions/{session_id}/spec-gaps")
    def get_gap_reports(session_id: str, kind: Kind, latest_only: bool = False,
                        x_analysis_key: str | None = Header(default=None),
                        service: DiscussionService = service_dep) -> Any:
        sid = _uuid(session_id, "session_id")
        if x_analysis_key:
            return analysis_result(service, sid, f"POST /api/v1/discussions/{sid}/spec-gaps", x_analysis_key)
        return read_gap_reports(service, sid, kind, latest_only=latest_only)

    @router.get("/discussions/{session_id}/observability")
    def observation_snapshot(session_id: str, service: DiscussionService = service_dep):
        return snapshot(service, _uuid(session_id, "session_id"))

    @router.get("/discussions/{session_id}/observability/events")
    def observation_events(session_id: str, cursor: str | None = Query(default=None, max_length=116),
                           limit: int = Query(100, ge=1, le=200), workflow_run_id: UUID | None = None,
                           service: DiscussionService = service_dep):
        return event_page(service, _uuid(session_id, "session_id"), cursor, limit, workflow_run_id=workflow_run_id)

    @router.get("/discussions/{session_id}/observability/trace")
    def observation_trace(session_id: str, cursor: str | None = Query(default=None, max_length=116),
                          limit: int = Query(100, ge=1, le=200), workflow_run_id: UUID | None = None,
                          service: DiscussionService = service_dep):
        return event_page(service, _uuid(session_id, "session_id"), cursor, limit, trace=True, workflow_run_id=workflow_run_id)

    @router.get("/discussions/{session_id}/observability/metrics")
    def observation_metrics(session_id: str, service: DiscussionService = service_dep):
        return metrics(service, _uuid(session_id, "session_id"))

    @router.get("/discussions/{session_id}/observability/artifacts")
    def observation_artifacts(session_id: str, draft_id: str | None = Query(default=None, max_length=160),
                              service: DiscussionService = service_dep):
        return artifacts(service, _uuid(session_id, "session_id"), draft_id)

    @router.get("/discussions/{session_id}/observability/links")
    def observation_links(session_id: str, service: DiscussionService = service_dep):
        return {"items": run_links(service, _uuid(session_id, "session_id"))}

    @router.post("/discussions/{session_id}/observability/links")
    def bind_observation_run(session_id: str, body: RunLinkAction, service: DiscussionService = service_dep):
        return link_run(service, _uuid(session_id, "session_id"), body)

    @router.get("/discussions/{session_id}/execution-feedback")
    def list_execution_feedback(session_id: str, before: int | None = Query(None, ge=1),
                                limit: int = Query(30, ge=1, le=100), service: DiscussionService = service_dep):
        return read_feedback(service, _uuid(session_id, "session_id"), before=before, limit=limit)

    @router.get("/discussions/{session_id}/execution-feedback/{feedback_id}")
    def get_execution_feedback(session_id: str, feedback_id: UUID, service: DiscussionService = service_dep):
        return read_feedback(service, _uuid(session_id, "session_id"), str(feedback_id))

    @router.post("/discussions/{session_id}/execution-feedback/{feedback_id}/decision")
    def post_feedback_decision(session_id: str, feedback_id: UUID, body: FeedbackDecision,
                               service: DiscussionService = service_dep):
        return decide_feedback(service, _uuid(session_id, "session_id"), str(feedback_id), body)

    @router.get("/discussions/{session_id}/drafts/{draft_id}/engineering-handoff")
    def engineering_handoff_status(session_id: str, draft_id: str, service: DiscussionService = service_dep):
        return engineering_view(service, _uuid(session_id, "session_id"), draft_id)

    @router.post("/discussions/{session_id}/drafts/{draft_id}/engineering-handoff")
    def engineering_handoff_action(session_id: str, draft_id: str, body: EngineeringAction, request: Request,
                                   service: DiscussionService = service_dep):
        return act_on_engineering_handoff(service, _uuid(session_id, "session_id"), draft_id, body, _request_id(request))

    @router.get("/discussions/{session_id}/drafts/{draft_id}/engineering-handoff/bundle")
    def download_engineering_bundle(session_id: str, draft_id: str, service: DiscussionService = service_dep):
        bundle = read_bundle(service, _uuid(session_id, "session_id"), draft_id)
        return Response(bundle, media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="engineering-handoff.json"'})

    @router.post("/discussions/{session_id}/spec-gaps", response_model=GapReport)
    async def post_gap_report(
        session_id: str, body: GapAnalysisRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        replay = (f"POST /api/v1/discussions/{sid}/spec-gaps", _require_key(idempotency_key), _canonical_hash(body))
        status, payload = await analyze_gaps(service, sid, body, replay)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/spec-gaps/{report_id}/actions", response_model=GapReport | ChangeRequest)
    def act_on_gap_report(
        session_id: str, report_id: str, body: GapAction,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, rid = _uuid(session_id, "session_id"), _uuid(report_id, "report_id")
        replay = (f"POST /api/v1/discussions/{sid}/spec-gaps/{rid}/actions",
                  _require_key(idempotency_key), _canonical_hash(body))
        status, payload = handle_gap_action(service, sid, rid, body, replay)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/changes/{change_id}/impact", response_model=ImpactReport)
    async def analyze_impact(
        session_id: str, change_id: str, body: ImpactRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, cid = _uuid(session_id, "session_id"), _uuid(change_id, "change_id")
        replay = (f"POST /api/v1/discussions/{sid}/changes/{cid}/impact", _require_key(idempotency_key), _canonical_hash(body))
        async def analyze():
            async with analysis_lock(service, sid, ("impact", cid, replay[1])):
                return await run_analysis(service, sid, cid, body, replay, service.agent_mode)

        status, payload = await coordinated(service, sid, replay, analyze)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/changes/{change_id}/impact/{report_id}/actions", response_model=ImpactReport)
    def impact_command(
        session_id: str, change_id: str, report_id: str, body: ImpactCommand,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid, cid, rid = (_uuid(session_id, "session_id"), _uuid(change_id, "change_id"), _uuid(report_id, "report_id"))
        scope = f"POST /api/v1/discussions/{sid}/changes/{cid}/impact/{rid}/actions"
        status, payload = command_report(service, sid, cid, rid, body,
                                         (scope, _require_key(idempotency_key), _canonical_hash(body)))
        return JSONResponse(payload, status_code=status)

    @router.get("/discussions/{session_id}/changes/{change_id}")
    def get_change(session_id: str, change_id: str, service: DiscussionService = service_dep) -> ChangeRequest:
        return service.changes(_uuid(session_id, "session_id"), _uuid(change_id, "change_id"))

    @router.post("/discussions/{session_id}/changes", response_model=ChangeRequest, status_code=201)
    def prepare_change(
        session_id: str,
        body: ChangeProposal,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        replay = (f"POST /api/v1/discussions/{sid}/changes", _require_key(idempotency_key), _canonical_hash(body))
        status, payload = service.prepare_change(sid, body, replay=replay)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/changes/{change_id}/actions",
                 response_model=ChangeRequest | ChangeDecisionEnvelope)
    def change_command(
        session_id: str,
        change_id: str,
        body: ChangeCommand,
        request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        cid = _uuid(change_id, "change_id")
        replay = (f"POST /api/v1/discussions/{sid}/changes/{cid}/actions", _require_key(idempotency_key), _canonical_hash(body))
        status, payload = service.change_command(sid, cid, body, replay=replay, request_id=_request_id(request))
        if agents is not None and body.action == "submit" and payload["decision"]["ok"]:
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.post("/discussions/{session_id}/interactions", response_model=DecisionEnvelope,
                 operation_id="postDiscussionInteraction")
    def post_interaction(
        session_id: str,
        body: UserInteraction,
        request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        status, payload = service.interact(
            sid, body, key=_require_key(idempotency_key), request_hash=_canonical_hash(body),
            scope=f"POST /api/v1/discussions/{sid}/interactions", request_id=_request_id(request),
        )
        if agents is not None and payload["decision"]["ok"]:
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.post(
        "/discussions/{session_id}/actions",
        response_model=DecisionEnvelope,
        operation_id="postDiscussionAction",
    )
    def post_action(
        session_id: str,
        body: ActionRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        key = _require_key(idempotency_key)
        status, payload = service.act(
            sid,
            action=body.type,
            payload=body.payload,
            expected_state_version=body.expected_state_version,
            idempotency_key=key,
            request_hash=_canonical_hash(body),
            scope=f"POST /api/v1/discussions/{sid}/actions",
            request_id=_request_id(request),
        )
        if agents is not None and payload["decision"]["ok"] and body.type in {"run_agents", "submit_agenda", "submit_output", "submit_review", "propose",
                                                      "consolidate_requirements", "require_changes", "resume", "request_analysis", "abandon_task", "retry_directed"}:
            background_tasks.add_task(agents.run, service, sid)
        return JSONResponse(payload, status_code=status)

    @router.post(
        "/discussions/{session_id}/confirm",
        response_model=ConfirmEnvelope,
        operation_id="confirmDiscussion",
    )
    def confirm_discussion(
        session_id: str,
        body: ConfirmRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        service: DiscussionService = service_dep,
    ) -> Any:
        sid = _uuid(session_id, "session_id")
        key = _require_key(idempotency_key)
        status, payload = service.confirm(
            sid,
            draft_id=body.draft_id,
            input_version=body.input_version,
            expected_state_version=body.expected_state_version,
            spec_expected_revision=body.spec_expected_revision,
            idempotency_key=key,
            request_hash=_canonical_hash(body),
            scope=f"POST /api/v1/discussions/{sid}/confirm",
            request_id=_request_id(request),
        )
        # 下载地址取决于当前应用挂载的路由，旧签收回执也可在升级后重放。
        if payload.get("handoff"):
            payload["handoff"]["export_url"] = export_url(sid, payload["handoff"]["draft_id"])
        return JSONResponse(payload, status_code=status)

    if with_export:
        # 导出不在 §6 的 6 个讨论操作内，默认不注册。
        @router.get("/discussions/{session_id}/export", response_model=None)
        def export_discussion(
            session_id: str,
            draft_id: str | None = Query(default=None, max_length=200),
            service: DiscussionService = service_dep,
        ) -> Any:
            sid = _uuid(session_id, "session_id")
            payload = (
                service.export_content(sid)
                if draft_id is None
                else service.export_content(sid, draft_id=draft_id)
            )
            return spec_download(payload["content"])

    return router


async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    body = error_body(exc.code, exc.message, issues=exc.issues, request_id=_request_id(request))
    if exc.detail:
        body["error"]["detail"] = exc.detail
    return JSONResponse(body, status_code=exc.status)


async def _version_conflict_handler(request: Request, exc: VersionConflict) -> JSONResponse:
    body = error_body(
        "REVISION_CONFLICT",
        "会话已被其他写入更新，请刷新后重试",
        request_id=_request_id(request),
    )
    body["error"]["detail"] = {"state_version": exc.current, "expected_state_version": exc.expected}
    return JSONResponse(body, status_code=409)


async def _storage_busy_handler(request: Request, exc: StorageBusy) -> JSONResponse:
    body = error_body("STORAGE_BUSY", "存储繁忙，请稍后重试", request_id=_request_id(request))
    return JSONResponse(body, status_code=503)


class PayloadLimitMiddleware:
    """ASGI 层请求体上限：接口约束为单请求最大 1 MiB，超出返回 413。

    必须放在 ASGI 层而不是 FastAPI 依赖里：依赖执行时请求体已被读完，
    无法阻止大包进入内存，也拿不到稳定的 413 语义。
    """

    def __init__(self, app: Any, max_bytes: int = MAX_PAYLOAD_BYTES, prefix: str = "/api/v1/") -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.prefix = prefix

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not str(scope.get("path", "")).startswith(self.prefix):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        declared = headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self.max_bytes:
            await self._too_large(scope, receive, send, headers)
            return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > self.max_bytes:
                await self._too_large(scope, receive, send, headers)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break

        buffered = b"".join(chunks)
        replayed = False

        async def replay() -> Any:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def _too_large(self, scope: Any, receive: Any, send: Any, headers: dict[str, str]) -> None:
        body = error_body(
            "PAYLOAD_TOO_LARGE",
            f"请求体超过 {self.max_bytes} 字节上限",
            request_id=scope.get("state", {}).get("request_id") or headers.get("x-request-id") or f"req-{uuid.uuid4()}",
        )
        await JSONResponse(body, status_code=413)(scope, receive, send)


def install(
    app: Any,
    service: DiscussionService | None = None,
    *,
    with_export: bool = False,
    with_agents: bool = False,
    model_settings: ModelSettings | None = None,
) -> None:
    """把讨论接口挂到既有 FastAPI 应用上（不改动 demo 路由）。

    ``with_export`` 默认关闭；需要 JSON 导出时显式置 True。
    """
    provider: Callable[[], DiscussionService] = (lambda: service) if service is not None else get_service
    if service is not None:
        service.export_enabled = with_export
    app.include_router(create_router(provider, with_export=with_export, with_agents=with_agents,
                                     model_settings=model_settings))
    app.add_middleware(PayloadLimitMiddleware)
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(VersionConflict, _version_conflict_handler)
    app.add_exception_handler(StorageBusy, _storage_busy_handler)


def create_app(service: DiscussionService | None = None, *, with_agents: bool = False) -> Any:
    """独立启动用（本地调试）：``uvicorn backend.discussions.routes:create_app --factory``。"""
    from fastapi import FastAPI

    from backend.planning.lock import InstanceLock

    managed = service is None
    if managed:
        service = DiscussionService(DiscussionRepository(DEFAULT_DB))
    database = getattr(getattr(service, "repo", None), "db_path", None)
    owner = InstanceLock.for_database(database) if database is not None else None

    @asynccontextmanager
    async def lifespan(_app):
        if owner is None:  # injected in-memory service
            yield
            return
        owner.acquire()
        try:
            if managed:
                service.repo.init_schema()
                service.repo.mark_interrupted_attempts()
            yield
        finally:
            try:
                await drain_analyses(service)
            finally:
                owner.release()

    app = FastAPI(title="多 Agent 需求讨论工作台", version="0.1.0", lifespan=lifespan)
    if managed:
        @app.middleware("http")
        async def require_startup(request, call_next):
            if not owner.held:
                return JSONResponse({"detail": "数据库实例锁尚未获取"}, status_code=503)
            return await call_next(request)

    install(app, service, with_agents=with_agents)
    return app
