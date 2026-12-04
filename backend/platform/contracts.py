from datetime import datetime, timezone
import re
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue
from typing import Literal


def new_id() -> str:
    return str(uuid4())


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def correlation_id(value: str | None = None) -> str:
    if value and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value):
        return value
    return f"req-{new_id()}"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(Contract):
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")


    description: str = Field(default="", max_length=4000)


class ProjectUpdate(Contract):
    name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"\S")
    archived: bool | None = None


class Project(Contract):
    id: UUID
    name: str
    description: str = ""
    created_at: datetime
    updated_at: datetime | None = None
    archived_at: datetime | None = None
    stage: Literal["discussion", "planning", "execution", "delivery"] = "discussion"


class SignedSpecRevision(Contract):
    id: UUID
    project_id: UUID
    session_id: UUID
    draft_id: str
    review_id: str
    revision: int = Field(ge=1)
    confirmed_at: datetime
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: dict[str, JsonValue]


class EventEnvelope(Contract):
    event_id: UUID
    project_id: UUID
    source: Literal["projects", "discussion", "specs", "planning", "execution", "delivery"]
    event_type: str = Field(pattern=r"^[a-z]+\.[a-z_]+$")
    timestamp: AwareDatetime
    correlation_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    payload: dict[str, JsonValue]
    schema_version: Literal["1.0"]


class EventPage(Contract):
    items: list[EventEnvelope]
    next_cursor: int = Field(ge=0)
    has_more: bool


class PlanRegistration(Contract):
    id: UUID
    project_id: UUID
    spec_revision_id: UUID
    plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class RunRegistration(Contract):
    id: UUID
    project_id: UUID
    plan_revision_id: UUID


class ArtifactRegistration(Contract):
    id: UUID
    project_id: UUID
    run_id: UUID
    kind: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=0)
