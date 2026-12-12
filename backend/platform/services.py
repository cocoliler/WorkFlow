"""Project-scoped write ports. Each port owns its tables and shares the application database."""
from dataclasses import dataclass
import json
from pathlib import Path
from uuid import UUID

from backend.discussions.errors import ApiError
from spec_handoff import check_export, content_hash
from spec_handoff.handoff import Attempt, SubmissionStatus

from .contracts import (ArtifactRegistration, EventEnvelope, PlanRegistration, RunRegistration, SignedSpecRevision,
                        correlation_id, new_id, timestamp)


def append_event(conn, project_id, source, event_type, payload, request_id=None):
    event = EventEnvelope(event_id=new_id(), project_id=project_id, source=source,
                          event_type=event_type, timestamp=timestamp(),
                          correlation_id=correlation_id(request_id), payload=payload, schema_version="1.0")
    conn.execute("INSERT INTO platform_events(event_id, project_id, envelope_json) VALUES (?, ?, ?)",
                 (str(event.event_id), project_id, event.model_dump_json()))


class ProjectService:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def require_in(conn, project_id):
        row = conn.execute("SELECT id, name, created_at, archived_at FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到项目")
        return dict(row)

    _summary = """SELECT p.id, p.name, p.description, p.created_at, p.archived_at,
        MAX(p.updated_at, COALESCE((SELECT json_extract(e.envelope_json, '$.timestamp')
            FROM platform_events e WHERE e.project_id=p.id ORDER BY e.seq DESC LIMIT 1), p.created_at),
            COALESCE((SELECT MAX(s.updated_at) FROM discussion_sessions s WHERE s.project_id=p.id
                AND s.deleted_at IS NULL), p.created_at)) AS updated_at,
        CASE WHEN EXISTS (SELECT 1 FROM artifact_refs a WHERE a.project_id=p.id) THEN 'delivery'
             WHEN EXISTS (SELECT 1 FROM run_refs r WHERE r.project_id=p.id) THEN 'execution'
             WHEN EXISTS (SELECT 1 FROM project_spec_revisions s WHERE s.project_id=p.id) THEN 'planning'
             ELSE 'discussion' END AS stage FROM projects p"""

    def get(self, project_id):
        with self.store.connect() as conn:
            self.require_in(conn, project_id)
            return dict(conn.execute(self._summary + " WHERE p.id=?", (project_id,)).fetchone())

    def list(self, limit, *, search="", archived=False, offset=0):
        with self.store.connect() as conn:
            rows = conn.execute(self._summary + """ WHERE (p.archived_at IS NOT NULL)=?
                AND (instr(lower(p.name),lower(?))>0 OR instr(lower(p.description),lower(?))>0)
                ORDER BY updated_at DESC, p.id DESC LIMIT ? OFFSET ?""",
                (archived, search, search, limit, offset))
            return [dict(row) for row in rows]

    def update(self, project_id, body, request_id):
        with self.store._write() as conn:
            row = conn.execute("SELECT name, archived_at FROM projects WHERE id=?", (project_id,)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到项目")
            name = body.name.strip() if body.name is not None else row["name"]
            now = timestamp()
            archived = row["archived_at"]
            if body.archived is not None:
                archived = (archived or now) if body.archived else None
            if name != row["name"] or archived != row["archived_at"]:
                conn.execute("UPDATE projects SET name=?, archived_at=?, updated_at=? WHERE id=?",
                             (name, archived, now, project_id))
                if name != row["name"]:
                    append_event(conn, project_id, "projects", "projects.renamed", {}, request_id)
                if archived != row["archived_at"]:
                    append_event(conn, project_id, "projects", "projects.archived" if archived else "projects.restored", {}, request_id)
            return dict(conn.execute(self._summary + " WHERE p.id=?", (project_id,)).fetchone())

    def create(self, name, key, request_id, description=""):
        name = name.strip()
        description = description.strip()
        with self.store._write() as conn:
            previous = conn.execute(self._summary + " WHERE p.create_key=?", (key,)).fetchone()
            if previous:
                if previous["name"] != name or previous["description"] != description:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "同一个幂等键已用于不同的项目名称")
                return dict(previous)
            pid, now = new_id(), timestamp()
            conn.execute("INSERT INTO projects(id,name,created_at,create_key,description,updated_at) VALUES (?,?,?,?,?,?)",
                         (pid, name, now, key, description, now))
            append_event(conn, pid, "projects", "project.created", {}, request_id)
            return dict(conn.execute(self._summary + " WHERE p.id=?", (pid,)).fetchone())

    def register_discussion(self, conn, project_id, session_id, request_id):
        if self.require_in(conn, project_id)["archived_at"]:
            raise ApiError("REVISION_CONFLICT", "请先恢复归档项目")
        append_event(conn, project_id, "discussion", "discussion.created", {"session_id": session_id}, request_id)

    def events(self, project_id, after, limit):
        with self.store.connect() as conn:
            self.require_in(conn, project_id)
            rows = conn.execute(
                "SELECT seq, envelope_json FROM platform_events WHERE project_id=? AND seq>? ORDER BY seq LIMIT ?",
                (project_id, after, limit + 1),
            ).fetchall()
        page = rows[:limit]
        return {"items": [json.loads(row["envelope_json"]) for row in page],
                "next_cursor": page[-1]["seq"] if page else after, "has_more": len(rows) > limit}


class SpecService:
    def __init__(self, store, projects):
        self.store = store
        self.projects = projects

    @staticmethod
    def _record(row):
        data = dict(row)
        data["content"] = json.loads(data.pop("content_json"))
        return data

    def register_signed(self, conn, project_id, session_id, handoff, request_id=None):
        self.projects.require_in(conn, project_id)
        try:
            content = json.loads(handoff["content_json"])
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_FAILED", "签收规格缺少有效正文") from None
        if check_export(content):
            raise ApiError("VALIDATION_FAILED", "签收规格正文不符合导出契约")
        digest = content_hash(content)
        if digest != handoff["content_hash"]:
            raise ApiError("REVISION_CONFLICT", "签收规格正文与摘要不一致")
        existing = conn.execute("SELECT * FROM project_spec_revisions WHERE session_id=? AND draft_id=?",
                                (session_id, handoff["draft_id"])).fetchone()
        if existing:
            if (existing["project_id"], existing["content_hash"], existing["review_id"]) != (
                project_id, digest, handoff["review_id"],
            ):
                raise ApiError("REVISION_CONFLICT", "既有签收来源与本次规格不一致")
            return self._record(existing)
        head = conn.execute("SELECT COALESCE(MAX(revision), 0) FROM project_spec_revisions WHERE project_id=?",
                            (project_id,)).fetchone()[0]
        data = {
            "id": new_id(), "project_id": project_id, "session_id": session_id, "draft_id": handoff["draft_id"],
            "review_id": handoff["review_id"], "revision": head + 1, "confirmed_at": handoff["confirmed_at"],
            "content_hash": digest, "content_json": handoff["content_json"],
        }
        SignedSpecRevision.model_validate(self._record(data))
        conn.execute("""INSERT INTO project_spec_revisions
                        (id, project_id, session_id, draft_id, review_id, revision, confirmed_at, content_hash, content_json)
                        VALUES (:id, :project_id, :session_id, :draft_id, :review_id, :revision, :confirmed_at,
                                :content_hash, :content_json)""", data)
        append_event(conn, project_id, "specs", "spec.signed",
                     {"spec_revision_id": data["id"], "session_id": session_id, "revision": head + 1}, request_id)
        return self._record(data)

    def list(self, project_id, after, limit):
        with self.store.connect() as conn:
            self.projects.require_in(conn, project_id)
            rows = conn.execute(
                """SELECT * FROM project_spec_revisions WHERE project_id=? AND revision>? ORDER BY revision LIMIT ?""",
                (project_id, after, limit),
            ).fetchall()
        return [self._record(row) for row in rows]

    def latest(self, project_id):
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM project_spec_revisions WHERE project_id=? ORDER BY revision DESC LIMIT 1",
                               (project_id,)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到项目规格版本")
            return self._record(row)

    def get(self, project_id, revision_id):
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM project_spec_revisions WHERE project_id=? AND id=?",
                               (project_id, revision_id)).fetchone()
        if not row:
            raise ApiError("NOT_FOUND", "找不到项目规格版本")
        return self._record(row)

    def for_source(self, project_id, session_id, draft_id, *, conn=None):
        if conn is None:
            with self.store.connect() as db:
                return self.for_source(project_id, session_id, draft_id, conn=db)
        else:
            row = conn.execute(
                "SELECT * FROM project_spec_revisions WHERE project_id=? AND session_id=? AND draft_id=?",
                (project_id, session_id, draft_id),
            ).fetchone()
        return self._record(row) if row else None


class ResourceRegistry:
    """Immutable reference registration; future modules own plan bodies, state and files."""
    def __init__(self, store, projects, contract, table, parent, parent_id, source, event_type):
        self.store = store
        self.projects = projects
        self.contract = contract
        self.table = table
        self.parent = parent
        self.parent_id = parent_id
        self.source = source
        self.event_type = event_type

    def get(self, project_id, resource_id):
        with self.store.connect() as conn:
            row = conn.execute(f"SELECT * FROM {self.table} WHERE project_id=? AND id=?",
                               (str(project_id), str(resource_id))).fetchone()
        return dict(row) if row else None

    def register(self, registration, request_id=None):
        with self.store._write() as conn:
            return self.register_in(conn, registration, request_id)

    def register_in(self, conn, registration, request_id=None):
        registration = self.contract.model_validate(registration)
        data = registration.model_dump(mode="json")
        pid = data["project_id"]
        self.projects.require_in(conn, pid)
        existing = conn.execute(f"SELECT * FROM {self.table} WHERE id=?", (data["id"],)).fetchone()
        if existing:
            if dict(existing) != data:
                raise ApiError("IDEMPOTENCY_CONFLICT", "资源 ID 已绑定到不同内容")
            return data
        parent = conn.execute(f"SELECT id FROM {self.parent} WHERE project_id=? AND id=?",
                              (pid, data[self.parent_id])).fetchone()
        if not parent:
            raise ApiError("NOT_FOUND", "找不到同一项目内的上游版本")
        columns = ', '.join(data)
        values = ', '.join(f":{field}" for field in data)
        conn.execute(f"INSERT INTO {self.table} ({columns}) VALUES ({values})", data)
        append_event(conn, pid, self.source, self.event_type, {"resource_id": data["id"]}, request_id)
        return data


@dataclass
class ApplicationServices:
    projects: ProjectService
    specs: SpecService
    planning: ResourceRegistry
    execution: ResourceRegistry
    delivery: ResourceRegistry

    @classmethod
    def bind(cls, store):
        projects = ProjectService(store)
        return cls(
            projects, SpecService(store, projects),
            ResourceRegistry(store, projects, PlanRegistration, "plan_revision_refs", "project_spec_revisions",
                             "spec_revision_id", "planning", "plan.registered"),
            ResourceRegistry(store, projects, RunRegistration, "run_refs", "plan_revision_refs",
                             "plan_revision_id", "execution", "run.registered"),
            ResourceRegistry(store, projects, ArtifactRegistration, "artifact_refs", "run_refs",
                             "run_id", "delivery", "artifact.registered"),
        )

    def migrate(self, store, discussion):
        """Apply the additive migration plus its provenance record in one transaction."""
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        with store._write() as conn:
            for statement in schema.split(";"):
                if statement.strip():
                    conn.execute(statement)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(projects)")}
            if "description" not in columns:
                conn.execute("ALTER TABLE projects ADD COLUMN description TEXT NOT NULL DEFAULT ''")
                conn.execute("ALTER TABLE projects ADD COLUMN archived_at TEXT")
                conn.execute("ALTER TABLE projects ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
                conn.execute("UPDATE projects SET updated_at=created_at")
            previous = conn.execute("SELECT * FROM platform_migrations WHERE version=1").fetchone()
            if previous:
                return dict(previous)
            projects = specs = skipped = 0
            for pid, created_at in discussion.iter_legacy_projects(conn):
                try:
                    if str(UUID(pid)) != pid:
                        raise ValueError("Legacy project ID is not canonical")
                except (ValueError, TypeError):
                    conn.execute("INSERT INTO project_migration_issues VALUES (?, ?, ?)", ("project", pid, "NON_CANONICAL_ID"))
                    skipped += 1
                    continue
                conn.execute("INSERT INTO projects(id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                             (pid, f"旧项目 {pid[:8]}", created_at, created_at))
                projects += 1
            for signed in discussion.iter_legacy_signoffs(conn):
                try:
                    UUID(signed["session_id"])
                    self.specs.register_signed(conn, signed["project_id"], signed["session_id"], signed, "migration-1")
                except (ApiError, ValueError) as exc:
                    code = exc.code if isinstance(exc, ApiError) else "INVALID_SOURCE"
                    conn.execute("INSERT INTO project_migration_issues VALUES (?, ?, ?)",
                                 ("signoff", json.dumps([signed["session_id"], signed["draft_id"]]), code))
                    skipped += 1
                else:
                    specs += 1
            conn.execute("INSERT INTO platform_migrations VALUES (1, ?, ?, ?, ?)", (timestamp(), projects, specs, skipped))
            return dict(conn.execute("SELECT * FROM platform_migrations WHERE version=1").fetchone())


class LocalEngineering:
    """Adapt the existing engineering handoff port to the signed revision registry."""
    destination_id = "flowstudio"

    def __init__(self, services, spec_handoff):
        self.services = services
        self.spec_handoff = spec_handoff

    def signed_revision(self, project_id, session_id, draft_id):
        return self.services.specs.for_source(project_id, session_id, draft_id)

    def submit_spec(self, submission):
        signed = submission.handoff
        saved = self.signed_revision(signed.project_id, signed.session_id, signed.draft_id)
        if (not saved or saved["content_hash"] != signed.content_hash
                or saved["review_id"] != signed.review_id or content_hash(signed.content) != signed.content_hash):
            submission.status = SubmissionStatus.FAILED
            submission.attempts.append(Attempt(1, 422, "VALIDATION_FAILED"))
        elif saved["revision"] != submission.expected_revision + 1:
            submission.status = SubmissionStatus.CONFLICT
            submission.attempts.append(Attempt(1, 409, "REVISION_CONFLICT"))
        else:
            self.spec_handoff.prepare(signed.project_id, saved["id"])
            submission.status = SubmissionStatus.SUCCEEDED
            submission.spec_revision_id = saved["id"]
            submission.spec_revision = saved["revision"]
            submission.spec_hash = saved["content_hash"]
            submission.attempts.append(Attempt(1, 200, None))
        return submission

    def read_plan(self, revision_id):
        return None

    def read_planning_run(self, run_id):
        return None

    def read_attempt(self, run_id, task_id, attempt_id):
        return None
