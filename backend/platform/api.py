from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from backend.discussions.errors import ApiError
from backend.discussions.project_design import design_view

from .contracts import EventEnvelope, EventPage, Project, ProjectCreate, ProjectUpdate, SignedSpecRevision


def create_router(services, spec_handoff, discussion):
    router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

    @router.post("", response_model=Project, status_code=201)
    def create_project(body: ProjectCreate, request: Request, key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        if key is None:
            raise ApiError("VALIDATION_FAILED", "创建项目必须携带 UUID 幂等键")
        discussion._reject_model_credential(body.model_dump_json())
        project = services.projects.create(body.name, str(key), request.state.request_id, body.description)
        request.state.project_id = project["id"]
        return project

    @router.get("", response_model=list[Project])
    def list_projects(limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0),
                      search: str = Query(default="", max_length=120), archived: bool = False):
        return services.projects.list(limit, search=search.strip(), archived=archived, offset=offset)

    @router.patch("/{project_id}", response_model=Project)
    def update_project(project_id: UUID, body: ProjectUpdate, request: Request):
        request.state.project_id = str(project_id)
        discussion._reject_model_credential(body.model_dump_json())
        return services.projects.update(str(project_id), body, request.state.request_id)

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

    planning_path = "/{project_id}/spec-revisions/{revision_id}/planning-input"

    def planning_source(project_id, revision_id, request):
        request.state.project_id = str(project_id)
        return spec_handoff.planning_source(str(project_id), str(revision_id))

    @router.get(planning_path)
    def get_planning_input(project_id: UUID, revision_id: UUID, request: Request, summary: bool = False):
        source = planning_source(project_id, revision_id, request)
        prepared, package = source.handoff, source.package
        revision = prepared["revision"]
        content = revision["content"]
        design = design_view(package) if package else None
        if summary:
            content = {key: value for key, value in content.items() if key != "requirements"}
            if design:
                design["traceability"] = {key: value for key, value in design["traceability"].items()
                                          if key != "requirements"}
            return {"revision": {**revision, "content": content}, "spec_content": content, "design": design,
                    "planning_context": source.provenance}
        if package is None:
            return prepared
        return {**prepared, "spec_content": content, "design": design}

    @router.get(planning_path + "/modules/{module_id}")
    def get_planning_module(project_id: UUID, revision_id: UUID, module_id: str, request: Request):
        return planning_source(project_id, revision_id, request).module_context(module_id, include_review=True)

    @router.get("/{project_id}/events", response_model=EventPage)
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
