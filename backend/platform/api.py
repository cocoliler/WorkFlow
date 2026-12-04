from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from backend.discussions.errors import ApiError
from backend.discussions.project_design import design_view, frozen, module_view
from spec_handoff import content_hash

from .contracts import EventEnvelope, Project, ProjectCreate, SignedSpecRevision


def create_router(services, discussion=None):
    router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

    @router.post("", response_model=Project, status_code=201)
    def create_project(body: ProjectCreate, request: Request, key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        if key is None:
            raise ApiError("VALIDATION_FAILED", "创建项目必须携带 UUID 幂等键")
        if discussion is not None:
            discussion._reject_model_credential(body.name)
        if discussion is not None:
            discussion._reject_model_credential(body.name)
        project = services.projects.create(body.name, str(key), request.state.request_id)
        request.state.project_id = project["id"]
        return project

    @router.get("", response_model=list[Project])
    def list_projects(limit: int = Query(default=50, ge=1, le=100)):
        return services.projects.list(limit)

    @router.get("/{project_id}", response_model=Project)
    def get_project(project_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return services.projects.get(str(project_id))

    @router.get("/{project_id}/spec-revisions", response_model=list[SignedSpecRevision])
    def list_spec_revisions(project_id: UUID, request: Request, after: int = Query(default=0, ge=0),
                            limit: int = Query(default=25, ge=1, le=100)):
        request.state.project_id = str(project_id)
        return services.specs.list(str(project_id), after, limit)

    @router.get("/{project_id}/spec-revisions/{revision_id}", response_model=SignedSpecRevision)
    def get_spec_revision(project_id: UUID, revision_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return services.specs.get(str(project_id), str(revision_id))

    if discussion is not None:
        def planning_source(project_id, revision_id, request):
            request.state.project_id = str(project_id)
            revision = services.specs.get(str(project_id), str(revision_id))
            if content_hash(revision["content"]) != revision["content_hash"]:
                raise ApiError("REVISION_CONFLICT", "规划规格版本的完整性校验失败", status=409)
            package = frozen(discussion, revision["session_id"], revision["draft_id"])
            if package and (package["source"]["project_id"] != str(project_id) or
                            content_hash(package["spec"]) != revision["content_hash"]):
                raise ApiError("REVISION_CONFLICT", "设计包与规划规格版本不一致", status=409)
            return revision, package

        planning_path = "/{project_id}/spec-revisions/{revision_id}/planning-input"

        @router.get(planning_path)
        def get_planning_input(project_id: UUID, revision_id: UUID, request: Request, summary: bool = False):
            revision, package = planning_source(project_id, revision_id, request)
            design = design_view(package) if package else None
            spec = revision["content"]
            if summary:
                spec = {key: value for key, value in spec.items() if key != "requirements"}
                if design:
                    design["traceability"] = {key: value for key, value in design["traceability"].items()
                                              if key != "requirements"}
            return {"spec_revision_id": revision["id"], "revision": revision["revision"],
                    "content_hash": revision["content_hash"], "spec_content": spec, "design": design}

        @router.get(planning_path + "/modules/{module_id}")
        def get_planning_module(project_id: UUID, revision_id: UUID, module_id: str, request: Request):
            _, package = planning_source(project_id, revision_id, request)
            if package is None:
                raise ApiError("NOT_FOUND", "此历史规格没有结构化模块视图", status=404)
            return module_view(package, module_id)

    @router.get("/{project_id}/events")
    def project_events(project_id: UUID, request: Request, after: int = Query(default=0, ge=0),
                       limit: int = Query(default=50, ge=1, le=500)):
        request.state.project_id = str(project_id)
        return services.projects.events(str(project_id), after, limit)

    @router.get("/{project_id}/event-schema")
    def event_schema(project_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        services.projects.get(str(project_id))
        return EventEnvelope.model_json_schema()

    return router
