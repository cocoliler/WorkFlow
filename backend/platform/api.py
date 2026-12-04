from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from backend.discussions.errors import ApiError

from .contracts import EventEnvelope, EventPage, Project, ProjectCreate, ProjectUpdate, SignedSpecRevision


def create_router(services, spec_handoff):
    router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

    @router.post("", response_model=Project, status_code=201)
    def create_project(body: ProjectCreate, request: Request, key: UUID | None = Header(alias="Idempotency-Key", default=None)):
        if key is None:
            raise ApiError("VALIDATION_FAILED", "创建项目必须携带 UUID 幂等键")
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

    @router.get("/{project_id}/spec-revisions/{revision_id}/planning-input")
    def get_planning_input(project_id: UUID, revision_id: UUID, request: Request):
        request.state.project_id = str(project_id)
        return spec_handoff.read(str(project_id), str(revision_id))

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
