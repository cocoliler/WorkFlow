"""FlowStudio composition root. Run with uvicorn backend.main:app."""
from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .demo import create_demo_router
from .execution.api import create_router as create_execution_router
from .execution.model import DeepSeekToolProvider
from .execution.git_base import REPOSITORIES_ENV, repositories_from_environment
from .execution.service import ExecutionService
from .discussions.application import DiscussionService
from .discussions.errors import error_body
from .discussions.gap_service import drain_analyses
from .discussions.project_design import read_frozen
from .discussions.repository import DiscussionRepository
from .discussions.routes import install as install_discussions
from .observation.api import create_router as create_observation_router
from .observation.service import ObservationService
from .planning.api import create_router as create_planning_router
from .planning.engineering_package import EngineeringPlanPackages
from .planning.lock import InstanceLock
from .planning.provider import open_provider
from .planning.repository import PlanningRepository
from .planning.sample_handoff import SampleHandoffService, create_router as create_sample_router
from .planning.review_api import create_router as create_review_router
from .planning.review import PlanningReview
from .planning.service import PlanningService
from .planning.spec_handoff import SpecHandoffService
from .planning.workflow_api import create_router as create_workflow_router, create_spec_router
from .planning.workflow_repository import WorkflowRepository
from .planning.workflow_service import WorkflowService
from .platform.api import create_router as create_project_router
from .platform.config import Settings
from .platform.contracts import correlation_id
from .platform.services import ApplicationServices, LocalEngineering, append_event
from .platform.storage import SQLiteStore
from .scenario import BACKEND

logger = logging.getLogger("flowstudio.api")


def create_app(db_path=None, *, planning_provider_factory=open_provider, execution_provider_factory=DeepSeekToolProvider):
    settings = Settings.from_environment(db_path)
    store = SQLiteStore(settings.db_path)
    services = ApplicationServices.bind(store)
    def register_signed(conn, project_id, session_id, handoff, request_id):
        saved = services.specs.register_signed(conn, project_id, session_id, handoff, request_id)
        PlanningRepository.flag_stale(conn, saved, request_id)
        return saved

    def register_handoff(conn, record, request_id):
        append_event(conn, record["project_id"], "specs", "spec.handed_off",
                     {"spec_revision_id": record["spec_revision_id"], "submission_id": record["submission_id"]}, request_id)

    def planning_ready(conn, project_id, session_id, draft_id):
        from functools import partial
        from backend.discussions.errors import ApiError

        try:
            revision = services.specs.for_source(project_id, session_id, draft_id, conn=conn)
            signed = repository.get_signed_draft(session_id, draft_id, conn=conn)
            if not revision or revision["content_hash"] != signed["content_hash"]:
                return False
            prepared = spec_handoff.prepare_revision(revision, partial(repository.engineering_state, conn=conn))
            handoff = spec_handoff.validate_receipts(*prepared)
            spec_handoff.validate_design(handoff, read_frozen(repository, session_id, draft_id, conn=conn))
            return True
        except (ApiError, ValueError, KeyError, TypeError, AttributeError):
            return False

    repository = DiscussionRepository(
        settings.db_path,
        register_discussion=services.projects.register_discussion,
        register_signed=register_signed,
        register_handoff=register_handoff,
        planning_ready=planning_ready,
    )
    spec_handoff = SpecHandoffService(
        services.specs, repository.engineering_state,
        lambda session_id, draft_id: read_frozen(repository, session_id, draft_id),
    )
    sample_handoff = SampleHandoffService(store, services, spec_handoff, repository)
    discussion = DiscussionService(
        repository, engineering=LocalEngineering(services, spec_handoff), model_settings=settings.models,
    )

    planning = PlanningService(
        PlanningRepository(store, services.projects, services.planning),
        spec_handoff, settings.models, planning_provider_factory,
    )
    review = PlanningReview(planning)
    engineering_packages = EngineeringPlanPackages(review)
    workflows = WorkflowService(WorkflowRepository(store, services.projects), spec_handoff)
    execution_online = os.getenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK") == "1"
    execution_key = settings.models.api_key if execution_online else ""
    model = execution_provider_factory(execution_key, "deepseek-flash") if execution_key else None
    execution = ExecutionService(store, services, engineering_packages,
                                 enabled=os.getenv("FLOWSTUDIO_ENABLE_EXECUTION_FIXTURE") == "1",
                                 model=model, model_secret=execution_key,
                                 delivery_enabled=os.getenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY") == "1",
                                 git_repositories=repositories_from_environment(os.getenv(REPOSITORIES_ENV)))
    observation = ObservationService(store, services.projects, services.execution)
    owner = InstanceLock.for_database(settings.db_path)

    @asynccontextmanager
    async def lifespan(app):
        owner.acquire()
        try:
            if execution_online and not execution_key:
                logger.warning("已请求启用 DeepSeek 工程执行，但未配置 DEEPSEEK_API_KEY。真实工程执行不可用。")
            repository.init_schema()
            migration = services.migrate(store, repository)
            repository.mark_interrupted_attempts()
            app.state.migration = migration
            logger.info("platform_schema version=%s skipped_sources=%s", migration["version"], migration["skipped_sources"])
            execution.start_worker()
            try:
                planning.start()
                try:
                    yield
                finally:
                    await planning.stop()
            finally:
                await execution.stop_worker()
        finally:
            try:
                await drain_analyses(discussion)
            finally:
                owner.release()


    app = FastAPI(title="FlowStudio", version="0.2.0", lifespan=lifespan)
    app.state.services = services
    app.state.spec_handoff = spec_handoff
    app.state.planning = planning
    app.state.engineering_plan_packages = engineering_packages
    app.state.workflows = workflows
    app.state.discussion = discussion
    app.state.observation = observation
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    async def correlate(request: Request, call_next):
        if not owner.held:
            return JSONResponse({"detail": "数据库实例锁尚未获取"}, status_code=503)
        supplied = request.headers.get("X-Request-Id")
        secret = settings.models.api_key
        request.state.request_id = correlation_id(None if secret and supplied and secret in supplied else supplied)
        try:
            response = await call_next(request)
        except Exception as error:
            logger.error("request_failed request_id=%s project_id=%s error_type=%s",
                         request.state.request_id, getattr(request.state, "project_id", "-"), type(error).__name__)
            response = JSONResponse(error_body("INTERNAL_ERROR", "请求处理失败", request_id=request.state.request_id),
                                    status_code=500)
        response.headers["X-Request-Id"] = request.state.request_id
        if request.url.path.startswith("/api/"):
            logger.info("request request_id=%s project_id=%s method=%s status=%s", request.state.request_id,
                        getattr(request.state, "project_id", "-"), request.method, response.status_code)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        def issue(item):
            path = "/" + "/".join(
                str(part) for part in item["loc"]
                if isinstance(part, int) or part in {"body", "path", "query", "header"}
            )
            detail = {
                "path": path,
                "message": "参数或请求结构无效",
                "code": item.get("type"),
                "reason": str(item.get("msg", ""))[:240],
                "received_type": type(item.get("input")).__name__,
                "repair": "按该字段 Schema 的约束修正后重试",
            }
            constraints = {
                key: value for key, value in (item.get("ctx") or {}).items()
                if isinstance(value, (str, int, float, bool))
            }
            if constraints:
                detail["constraint"] = constraints
            return detail

        issues = [issue(item) for item in error.errors()]
        return JSONResponse(error_body("VALIDATION_FAILED", "请求校验失败", issues=issues,
                                       request_id=request.state.request_id), status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        code, message = {404: ("NOT_FOUND", "找不到资源"),
                         405: ("METHOD_NOT_ALLOWED", "请求方法不可用"),
                         409: ("REVISION_CONFLICT", "当前状态不允许此操作")}.get(
            error.status_code, ("HTTP_ERROR", "请求处理失败"))
        return JSONResponse(error_body(code, message, request_id=request.state.request_id),
                            status_code=error.status_code, headers=error.headers)

    app.include_router(create_project_router(services, spec_handoff, discussion))
    app.include_router(create_planning_router(planning))
    app.include_router(create_sample_router(sample_handoff))
    app.include_router(create_review_router(review, engineering_packages))
    app.include_router(create_workflow_router(workflows))
    app.include_router(create_spec_router())
    app.include_router(create_execution_router(execution))
    app.include_router(create_observation_router(observation))
    install_discussions(app, discussion, with_agents=True, with_export=True, model_settings=settings.models)
    app.include_router(create_demo_router(store))
    app.middleware("http")(correlate)
    dist = BACKEND.parent / "frontend/dist"
    if (dist / "index.html").is_file():
        @app.get("/settings", include_in_schema=False)
        @app.get("/projects/new", include_in_schema=False)
        @app.get("/projects/{project_id}", include_in_schema=False)
        @app.get("/projects/{project_id}/{workspace}", include_in_schema=False)
        def project_workspace(project_id: str | None = None, workspace: str | None = None):
            return FileResponse(dist / "index.html")

        app.mount("/", StaticFiles(directory=dist, html=True), name="workspace")
    return app


app = create_app()
