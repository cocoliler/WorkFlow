"""工作流草稿、冻结版本与画布布局的持久化（schema v3）。

草稿是唯一可编辑的头，`revision` 是保存与冻结共用的 CAS 版本号；布局独立 CAS，
拖动节点不会让业务版本递增。冻结版本只读，定义与结构报告一起固化。

内容哈希用契约层唯一的 `workflow_hash`：身份与版本字段不参与，所以"内容没变"
和"存过一次"是两件事，重复保存不会制造版本噪音。
"""

import json

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.services import append_event
from .se_contracts.generated import workflow_hash

DEFAULT_VIEWPORT = {"x": 0.0, "y": 0.0, "zoom": 1.0}


class WorkflowRepository:
    def __init__(self, store, projects):
        self.store, self.projects = store, projects

    @staticmethod
    def _view(row):
        result = dict(row)
        result["definition"] = json.loads(result.pop("definition_json"))
        result["validation"] = json.loads(result.pop("validation_json"))
        return result

    @staticmethod
    def _summary(row):
        return {name: row[name] for name in ("id", "workflow_id", "revision", "name", "content_hash", "created_at")}

    @staticmethod
    def _layout_view(row):
        return {"workflow_id": row["workflow_id"], "revision": row["revision"],
                "positions": json.loads(row["positions_json"]),
                "viewport": json.loads(row["viewport_json"])}

    def current(self, pid, wid):
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM workflow_drafts WHERE project_id=? AND id=?", (pid, wid)).fetchone()
            return self._view(row) if row else None

    def get(self, pid, wid):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            row = conn.execute("SELECT * FROM workflow_drafts WHERE project_id=? AND id=?", (pid, wid)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到项目工作流草稿")
            return self._view(row)

    def list(self, pid, workflow_type=None, limit=30):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            if workflow_type:
                rows = conn.execute("""SELECT * FROM workflow_drafts WHERE project_id=? AND workflow_type=?
                                       ORDER BY updated_at DESC,id DESC LIMIT ?""", (pid, workflow_type, limit))
            else:
                rows = conn.execute("""SELECT * FROM workflow_drafts WHERE project_id=?
                                       ORDER BY updated_at DESC,id DESC LIMIT ?""", (pid, limit))
            return [self._view(row) for row in rows]

    def require_refs(self, pid, plan_revision_id=None, spec_revision_id=None):
        """外键错误只会抛 IntegrityError；先显式检查，返回可定位的 400。"""

        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            for column, table, value, label in (
                ("plan_revision_id", "plan_revision_refs", plan_revision_id, "计划版本"),
                ("spec_revision_id", "project_spec_revisions", spec_revision_id, "规格版本"),
            ):
                if not value:
                    continue
                found = conn.execute(f"SELECT 1 FROM {table} WHERE project_id=? AND id=?", (pid, value)).fetchone()
                if found is None:
                    raise ApiError("VALIDATION_FAILED", f"{label}不存在",
                                   issues=[{"path": f"/{column}", "message": f"项目内找不到该{label}"}])

    def plan_tasks(self, pid, plan_revision_id):
        """冻结计划里的任务与规格版本；生成工作流时只信任已冻结的版本。"""

        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            row = conn.execute("SELECT plan_json FROM planning_frozen_revisions WHERE project_id=? AND id=?",
                               (pid, plan_revision_id)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到项目冻结计划")
            plan = json.loads(row["plan_json"])
        return list((plan.get("proposal") or {}).get("tasks") or []), plan.get("spec_revision_id")

    def put(self, pid, *, workflow_id, definition, report, expected_revision, name=None, request_id=None):
        """按 CAS 写入草稿；`expected_revision=0` 表示新建。内容未变则不升版本。"""

        digest = workflow_hash(definition)
        stored = json.dumps(definition.model_dump(mode="json", by_alias=True), ensure_ascii=False)
        validation = json.dumps(report, ensure_ascii=False)
        now = timestamp()
        with self.store._write() as conn:
            self.projects.require_in(conn, pid)
            row = conn.execute("SELECT * FROM workflow_drafts WHERE project_id=? AND id=?", (pid, workflow_id)).fetchone()
            current = row["revision"] if row else 0
            if current != expected_revision:
                raise ApiError("REVISION_CONFLICT", "工作流草稿已变化，请刷新后重试",
                               detail={"current_revision": current})
            if row is not None and row["content_hash"] == digest and (name is None or name == row["name"]):
                return self._view(row)
            revision = current + 1
            if row is None:
                conn.execute("""INSERT INTO workflow_drafts
                    (id,project_id,spec_revision_id,plan_revision_id,workflow_type,name,definition_json,
                     validation_json,content_hash,revision,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (workflow_id, pid, definition.spec_revision_id and str(definition.spec_revision_id),
                              definition.plan_revision_id and str(definition.plan_revision_id),
                              str(definition.workflow_type), name, stored, validation, digest, revision, now, now))
            else:
                conn.execute("""UPDATE workflow_drafts SET definition_json=?,validation_json=?,content_hash=?,
                                revision=?,updated_at=?,name=COALESCE(?,name) WHERE project_id=? AND id=?""",
                             (stored, validation, digest, revision, now, name, pid, workflow_id))
            append_event(conn, pid, "planning", "workflow.saved",
                         {"workflow_id": workflow_id, "revision": revision, "workflow_type": str(definition.workflow_type),
                          "valid": report["valid"], "content_hash": digest}, request_id)
            return self._view(conn.execute("SELECT * FROM workflow_drafts WHERE project_id=? AND id=?",
                                           (pid, workflow_id)).fetchone())

    def freeze(self, pid, wid, expected_revision, *, name=None, request_id=None):
        """把当前草稿固化成只读版本；结构无效时拒绝，内容相同则不重复冻结。"""

        with self.store._write() as conn:
            self.projects.require_in(conn, pid)
            row = conn.execute("SELECT * FROM workflow_drafts WHERE project_id=? AND id=?", (pid, wid)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到项目工作流草稿")
            if row["revision"] != expected_revision:
                raise ApiError("REVISION_CONFLICT", "工作流草稿已变化，请刷新后重试",
                               detail={"current_revision": row["revision"]})
            report = json.loads(row["validation_json"])
            if not report["valid"]:
                raise ApiError("RESULT_NOT_READY", "工作流存在结构错误，修复后才能冻结版本", status=409,
                               issues=[{"path": item["path"], "message": item["message"]} for item in report["errors"]])
            latest = conn.execute("SELECT * FROM workflow_versions WHERE workflow_id=? ORDER BY revision DESC LIMIT 1",
                                  (wid,)).fetchone()
            if latest is not None and latest["content_hash"] == row["content_hash"]:
                return self._view(latest)
            version = latest["revision"] + 1 if latest else 1
            version_id, now = new_id(), timestamp()
            conn.execute("""INSERT INTO workflow_versions
                (id,workflow_id,revision,name,definition_json,validation_json,content_hash,created_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                         (version_id, wid, version, name or row["name"], row["definition_json"],
                          row["validation_json"], row["content_hash"], now))
            append_event(conn, pid, "planning", "workflow.frozen",
                         {"workflow_id": wid, "version_id": version_id, "revision": version,
                          "content_hash": row["content_hash"]}, request_id)
            return self._view(conn.execute("SELECT * FROM workflow_versions WHERE id=?", (version_id,)).fetchone())

    def versions(self, pid, wid, limit=50):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            rows = conn.execute("""SELECT * FROM workflow_versions WHERE workflow_id=?
                                   ORDER BY revision DESC LIMIT ?""", (wid, limit))
            return [self._summary(row) for row in rows]

    def version(self, pid, wid, version_id):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            row = conn.execute("""SELECT * FROM workflow_versions WHERE workflow_id=? AND id=?""",
                               (wid, version_id)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到工作流冻结版本")
            return self._view(row)

    def layout(self, pid, wid):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            if conn.execute("SELECT 1 FROM workflow_drafts WHERE project_id=? AND id=?", (pid, wid)).fetchone() is None:
                raise ApiError("NOT_FOUND", "找不到项目工作流草稿")
            row = conn.execute("SELECT * FROM workflow_layouts WHERE workflow_id=?", (wid,)).fetchone()
            if row is None:
                return {"workflow_id": wid, "revision": 0, "positions": {}, "viewport": dict(DEFAULT_VIEWPORT)}
            return self._layout_view(row)

    def put_layout(self, pid, wid, *, positions, viewport, expected_revision, request_id=None):
        now = timestamp()
        with self.store._write() as conn:
            self.projects.require_in(conn, pid)
            if conn.execute("SELECT 1 FROM workflow_drafts WHERE project_id=? AND id=?", (pid, wid)).fetchone() is None:
                raise ApiError("NOT_FOUND", "找不到项目工作流草稿")
            row = conn.execute("SELECT * FROM workflow_layouts WHERE workflow_id=?", (wid,)).fetchone()
            current = row["revision"] if row else 0
            if current != expected_revision:
                raise ApiError("REVISION_CONFLICT", "画布布局已变化，请刷新后重试",
                               detail={"current_revision": current})
            revision = current + 1
            values = (json.dumps(positions, ensure_ascii=False), json.dumps(viewport or DEFAULT_VIEWPORT, ensure_ascii=False))
            if row is None:
                conn.execute("""INSERT INTO workflow_layouts(workflow_id,revision,positions_json,viewport_json,updated_at)
                                VALUES (?,?,?,?,?)""", (wid, revision, *values, now))
            else:
                conn.execute("""UPDATE workflow_layouts SET revision=?,positions_json=?,viewport_json=?,updated_at=?
                                WHERE workflow_id=?""", (revision, *values, now, wid))
            append_event(conn, pid, "planning", "workflow.layout_saved",
                         {"workflow_id": wid, "revision": revision, "nodes": len(positions)}, request_id)
            return self._layout_view(conn.execute("SELECT * FROM workflow_layouts WHERE workflow_id=?", (wid,)).fetchone())
