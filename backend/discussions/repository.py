"""仓储层：SQLite 事务、seq 镜像、CAS 与幂等（实施方案 §6）。

设计要点：

* ``save_after_decision`` 是**唯一**改写会话与投影表的事务入口，对应设计文档
  "协调服务在单次事务中校验尝试身份和输入版本、追加发言、更新状态"。
* ``seq`` 由引擎生成，本层只做镜像：任何 SQL 都不出现 ``seq + 1``。
* 模型调用发生在事务之外，因此本层不感知模型，只落结果。
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from time import time
from typing import Any, Mapping, Sequence

from backend.platform.storage import SQLiteStore, StorageBusy
from backend.roles.telemetry import USAGE_FIELDS, summarize_usage

from .changes import ChangeRequest
from .change_execution import ChangeExecutionPlan
from .codec import dump_message_row, dump_session, encode, load_session
from .errors import ApiError
from .impact import ImpactReport
from .observation_store import install_observation
from .spec_patch import SpecPatch

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

MSG_COLUMNS = (
    "session_id, seq, role, kind, text, topic_id, task_id, reply_to_seq, "
    "source_seqs, item_refs, issue_ids, input_version, round_no, created_at, analysis"
)


def _utc_timestamp(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utcnow() -> str:
    return _utc_timestamp(datetime.now(timezone.utc))


class PendingHandoff(RuntimeError):
    pass


class NotFound(LookupError):
    """会话不存在。"""


class ReviewIdentityConflict(RuntimeError):
    """A review ID is already bound to another session or candidate."""


class VersionConflict(RuntimeError):
    """乐观并发令牌过期。"""

    def __init__(self, session_id: str, expected: int, current: int) -> None:
        super().__init__(f"会话 {session_id} 的 state_version 期望 {expected}，当前 {current}")
        self.session_id = session_id
        self.expected = expected
        self.current = current


class DuplicateProjection(RuntimeError):
    """投影表与引擎序号不一致。"""


class IdempotencyRecorded(RuntimeError):
    """已有相同作用域和幂等键的结果。"""


class LeaseLost(RuntimeError):
    """另一个执行器已接管会话。"""


class DiscussionRepository(SQLiteStore):
    """Discussion snapshots, attempts and signed handoffs."""

    def __init__(
        self, db_path: str | Path, *, busy_timeout_ms: int = 5000,
        dumper: Any = None, loader: Any = None, register_discussion=None, register_signed=None, register_handoff=None, planning_ready=None,
    ) -> None:
        super().__init__(db_path, busy_timeout_ms=busy_timeout_ms)
        self._dump = dumper or dump_session
        self._load = loader or load_session
        self._register_discussion = register_discussion
        self._register_signed = register_signed
        self._planning_ready = planning_ready
        self._register_handoff = register_handoff

    def write_test_handoff(self, conn, project_id, session_id, draft_id, review_id, now, digest, record):
        """Create the minimal discussion shadow rows for a test-only signed handoff.

        Planning reads the discussion session only for foreign-key integrity and
        source alignment; it never reads discussion messages or reviews.
        """
        from discussion_orchestration import DiscussionSession

        session = DiscussionSession(
            session_id=session_id, project_id=project_id, input_version=1,
        )
        conn.execute(
            """INSERT INTO discussion_sessions
               (id,project_id,status,input_version,round_no,last_seq,active_draft_id,config_snapshot,
                session_state,codec_version,state_version,created_at,updated_at,deleted_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (session_id, project_id, "completed", 1, 0, 0, draft_id, "{}",
             self._dump(session), 1, 1, now, now, None),
        )
        conn.execute(
            "INSERT INTO spec_handoff_versions VALUES (?,?,?,?,?,?,?)",
            (session_id, draft_id, review_id, 1, now, digest, record["content_json"]),
        )

    @staticmethod
    def iter_legacy_projects(conn):
        return conn.execute(
            "SELECT project_id, MIN(created_at) FROM discussion_sessions GROUP BY project_id ORDER BY project_id"
        )

    @staticmethod
    def iter_legacy_signoffs(conn):
        return conn.execute(
            """SELECT s.project_id, h.* FROM spec_handoff_versions h
               JOIN discussion_sessions s ON s.id=h.session_id
               ORDER BY h.confirmed_at, h.session_id, h.draft_id"""
        )

    # ------------------------------------------------------------------ 迁移

    #: 已发布表结构上新增的列（CREATE TABLE IF NOT EXISTS 不会补列）。
    COLUMN_ADDITIONS: dict[str, dict[str, str]] = {
        "discussion_sessions": {"deleted_at": "TEXT"},
        "role_attempts": {"elapsed_seconds": "REAL", "call_metrics": "TEXT"},
        "discussion_role_token_budget": {"charged_calls": "INTEGER CHECK (charged_calls >= 0)"},
        "discussion_messages": {"analysis": "TEXT NOT NULL DEFAULT '{}'"},
        "review_results": {
            "verified_findings": "TEXT NOT NULL DEFAULT '[]'",
            "source_seqs": "TEXT NOT NULL DEFAULT '[]'",
        },
        "spec_handoffs": {
            "spec_expected_revision": "INTEGER NOT NULL DEFAULT 0",
            "content_hash": "TEXT",
            "content_json": "TEXT",
        },
    }

    def init_schema(self) -> None:
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        with self.connect() as conn:
            conn.executescript(sql)
        with self._write() as conn:
            self._apply_column_additions(conn)
            conn.execute(
                "INSERT OR IGNORE INTO spec_handoff_versions"
                " SELECT session_id, draft_id, review_id, input_version, confirmed_at, content_hash, content_json"
                " FROM spec_handoffs"
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (1, utcnow()),
            )
            if os.getenv("DISCUSSION_OBSERVABILITY", "on") != "off":
                install_observation(conn)

    def _apply_column_additions(self, conn: sqlite3.Connection) -> None:
        for table, columns in self.COLUMN_ADDITIONS.items():
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    # ------------------------------------------------------------------ 会话

    def create_session(
        self,
        session: Any,
        *,
        config_snapshot: str | None = None,
        request_id: str = "",
        agent_mode: str = "off",
        idempotency: tuple[str, str, str, int, str] | None = None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self._write() as conn:
            self._assert_new_idempotency(conn, idempotency)
            if self._register_discussion is not None:
                self._register_discussion(conn, session.project_id, session.session_id, request_id)
            conn.execute(
                """
                INSERT INTO discussion_sessions
                  (id, project_id, status, input_version, round_no, last_seq, active_draft_id,
                   config_snapshot, session_state, codec_version, state_version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?)
                """,
                (
                    session.session_id,
                    session.project_id,
                    session.status.value,
                    session.input_version,
                    session.round_no,
                    session.last_seq,
                    getattr(getattr(session, "current_draft", None), "draft_id", None),
                    config_snapshot or "{}",
                    self._dump(session),
                    now,
                    now,
                ),
            )
            self._insert_messages(conn, session, after_seq=0, created_at=now)
            self._sync_derived(conn, session, now)
            self._record_milestone(conn, session.session_id, "input_received", str(session.input_version),
                                   session.input_version, session.round_no, now)
            self._queue_run(conn, session.session_id, agent_mode)
            if idempotency is not None:
                scope, key, request_hash, status_code, body = idempotency
                conn.execute(
                    "INSERT INTO idempotency_keys(scope, key, request_hash, status_code, response_body, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (scope, key, request_hash, status_code, body, now),
                )
        return self.load_meta(session.session_id)

    def list_discussions(self, limit: int, before: tuple[str, str] | None = None,
                         project_id: str | None = None) -> list[dict[str, Any]]:
        scope = "AND s.project_id=?" if project_id else ""
        boundary = "AND (s.updated_at, s.id) < (?, ?)" if before else ""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT s.id, s.project_id, s.status, s.round_no, s.updated_at,"
                " COALESCE(substr(m.text, 1, 120), '') AS title"
                " FROM discussion_sessions s"
                " LEFT JOIN discussion_messages m ON m.session_id = s.id AND m.seq = 1"
                " WHERE s.deleted_at IS NULL"
                f" {scope} {boundary} ORDER BY s.updated_at DESC, s.id DESC LIMIT ?",
                (*((project_id,) if project_id else ()), *(before or ()), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def pending_signoffs(self, conn, project_id, session_id):
        for draft_id in sorted(self.signed_draft_ids(session_id, conn=conn)):
            if not self._planning_ready or not self._planning_ready(conn, project_id, session_id, draft_id):
                yield draft_id

    def delete_discussion(self, session_id: str) -> None:
        """Hide the discussion and revoke its execution lease in the same transaction."""
        now = utcnow()
        with self._write() as conn:
            session = conn.execute("SELECT project_id, deleted_at FROM discussion_sessions WHERE id=?",
                                   (session_id,)).fetchone()
            if not session:
                raise NotFound(session_id)
            if session["deleted_at"] is not None:
                return
            if next(self.pending_signoffs(conn, session["project_id"], session_id), None) is not None:
                raise PendingHandoff(session_id)
            conn.execute(
                "UPDATE discussion_sessions SET deleted_at = ?, state_version = state_version + 1"
                " WHERE id = ? AND deleted_at IS NULL",
                (now, session_id),
            )
            conn.execute("DELETE FROM discussion_runs WHERE session_id = ?", (session_id,))
            conn.execute(
                "UPDATE role_attempts SET status = 'CANCELLED', finished_at = ?"
                " WHERE session_id = ? AND status IN ('QUEUED', 'RUNNING')",
                (now, session_id),
            )

    def load_state(self, session_id: str) -> tuple[Any, dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT session_state, state_version, status, input_version, round_no, last_seq,"
                " active_draft_id, codec_version FROM discussion_sessions WHERE id = ? AND deleted_at IS NULL",
                (session_id,),
            ).fetchone()
        if row is None:
            raise NotFound(session_id)
        session = self._load(row["session_state"])
        return session, self._meta_from_row(row)

    def load_meta(self, session_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state_version, status, input_version, round_no, last_seq,"
                " active_draft_id, codec_version FROM discussion_sessions WHERE id = ? AND deleted_at IS NULL",
                (session_id,),
            ).fetchone()
        if row is None:
            raise NotFound(session_id)
        return self._meta_from_row(row)

    def read_adaptive_draft(self, session_id, task_id, snapshot_key) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state FROM adaptive_drafts WHERE session_id=? AND task_id=? AND snapshot_key=?",
                (session_id, task_id, snapshot_key),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def completed_review(self, session_id, task_id):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state FROM adaptive_drafts WHERE session_id=? AND task_id=? ORDER BY changed_at DESC LIMIT 1",
                (session_id, task_id),
            ).fetchone()
        if row:
            state = json.loads(row[0])
            if state.get("status") == "complete" and state.get("design_stage") == "module_review":
                return state
        return None

    def adaptive_session_reservations(self, session_id) -> int:
        with self.connect() as conn:
            return self._session_token_charge(conn, session_id)

    @staticmethod
    def _session_token_charge(conn, session_id) -> int:
        return conn.execute(
            "SELECT COALESCE((SELECT SUM(json_extract(state, '$.charged_tokens'))"
            " FROM adaptive_drafts WHERE session_id=?),0) +"
            " COALESCE((SELECT charged_tokens FROM discussion_role_token_budget WHERE session_id=?),0)",
            (session_id, session_id),
        ).fetchone()[0]

    def reserve_role_tokens(self, session_id, owner, tokens, limit) -> bool:
        with self._write() as conn:
            self._check_lease(conn, session_id, owner)
            if limit is not None and self._session_token_charge(conn, session_id) + tokens > limit:
                return False
            conn.execute(
                "INSERT INTO discussion_role_token_budget(session_id, charged_tokens) VALUES (?,?) ON CONFLICT(session_id)"
                " DO UPDATE SET charged_tokens=charged_tokens+excluded.charged_tokens", (session_id, tokens),
            )
            return True

    @staticmethod
    def _charged_model_calls(conn, session_id):
        row = conn.execute("SELECT charged_calls FROM discussion_role_token_budget WHERE session_id=?",
                           (session_id,)).fetchone()
        if row and row[0] is not None:
            return row[0]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_events'").fetchone():
            return conn.execute(
                "SELECT COUNT(*) FROM observation_events WHERE discussion_id=? AND event_type='model.call_started'",
                (session_id,),
            ).fetchone()[0]
        return 0

    def charged_model_calls(self, session_id) -> int:
        with self.connect() as conn:
            return self._charged_model_calls(conn, session_id)

    def reserve_model_call(self, session_id, owner, limit) -> bool:
        """每次真实请求在发出前持久化占用一次额度。重启后沿用同一计数。"""
        with self._write() as conn:
            self._check_lease(conn, session_id, owner)
            used = self._charged_model_calls(conn, session_id)
            if limit is not None and used >= limit:
                return False
            conn.execute(
                "INSERT INTO discussion_role_token_budget(session_id, charged_tokens, charged_calls) VALUES (?,0,?)"
                " ON CONFLICT(session_id) DO UPDATE SET charged_calls=excluded.charged_calls",
                (session_id, used + 1),
            )
            return True

    def settle_role_tokens(self, session_id, owner, reserved, used) -> None:
        with self._write() as conn:
            self._check_lease(conn, session_id, owner)
            conn.execute("UPDATE discussion_role_token_budget SET charged_tokens=charged_tokens-?+? WHERE session_id=?",
                         (reserved, used, session_id))

    def write_adaptive_draft(self, session_id, task_id, input_version, snapshot_key, owner, state, *, status="clarifying") -> None:
        with self._write() as conn:
            self._check_lease(conn, session_id, owner)
            if not conn.execute(
                "SELECT 1 FROM discussion_sessions WHERE id=? AND input_version=? AND deleted_at IS NULL AND status=?",
                (session_id, input_version, status),
            ).fetchone():
                raise LeaseLost(session_id)
            conn.execute(
                "INSERT INTO adaptive_drafts VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(session_id,task_id,snapshot_key) DO UPDATE SET"
                " state=excluded.state, changed_at=excluded.changed_at",
                (session_id, task_id, input_version, snapshot_key, json.dumps(state, ensure_ascii=False), utcnow()),
            )

    def adaptive_draft_progress(self, session_id, input_version) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state FROM adaptive_drafts WHERE session_id=? AND input_version=?"
                " AND json_extract(state, '$.design_stage') IS NULL ORDER BY changed_at DESC LIMIT 1",
                (session_id, input_version),
            ).fetchone()
        if not row:
            return None
        state = json.loads(row[0])
        return {**{key: state[key] for key in ("status", "strategy", "calls", "recoveries", "usage", "active_unit", "error")},
                "completed": list(state["units"]), "total": len(state.get("plan", ())),
                "elapsed_ms": state.get("elapsed_ms", 0)}

    def design_stage_progress(self, session_id, input_version):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state FROM adaptive_drafts WHERE session_id=? AND input_version=?"
                " AND json_extract(state, '$.design_stage') IS NOT NULL ORDER BY changed_at DESC LIMIT 1",
                (session_id, input_version),
            ).fetchone()
        if row is None:
            return None
        state = json.loads(row[0])
        completed = set(state["units"]) - {"final"}
        return {"stage": state["design_stage"], "status": state["status"], "completed": len(completed),
                "unfinished": len(state["attempts"].keys() - completed)}

    def activity_marker(self, session_id: str) -> tuple[Any, ...]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state_version, last_seq,"
                " (SELECT MAX(id) FROM role_attempts WHERE session_id = s.id),"
                " (SELECT MAX(started_at) FROM role_attempts WHERE session_id = s.id),"
                " (SELECT MAX(finished_at) FROM role_attempts WHERE session_id = s.id),"
                " (SELECT COUNT(finished_at) FROM role_attempts WHERE session_id = s.id),"
                " (SELECT MAX(changed_at) FROM adaptive_drafts WHERE session_id = s.id)"
                " FROM discussion_sessions s WHERE id = ? AND deleted_at IS NULL",
                (session_id,),
            ).fetchone()
        if row is None:
            raise NotFound(session_id)
        return tuple(row)

    def list_public_attempts(self, session_id: str, before: int | None, limit: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            where_before = " AND id < ?" if before is not None else ""
            params = (session_id, before, limit) if before is not None else (session_id, limit)
            rows = conn.execute(
                "SELECT id, logical_task_id, attempt_no, role, task_kind, input_version, status,"
                " started_at, finished_at, elapsed_seconds, json_extract(error, '$.code') AS error_code"
                " FROM role_attempts WHERE session_id = ?" + where_before + " ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _meta_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "state_version": row["state_version"],
            "status": row["status"],
            "input_version": row["input_version"],
            "round_no": row["round_no"],
            "last_seq": row["last_seq"],
            "active_draft_id": row["active_draft_id"],
            "codec_version": row["codec_version"],
        }

    def save_after_decision(
        self,
        session: Any,
        expected_state_version: int,
        *,
        action: str | None = None,
        decision_code: str | None = None,
        request_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        idempotency: tuple[str, str, str, int, str] | None = None,
        handoff: Mapping[str, Any] | None = None,
        agent_mode: str = "off",
        lease_owner: str | None = None,
        changes: Sequence[ChangeRequest] = (),
        patch_write: tuple[SpecPatch, SpecPatch] | None = None,
    ) -> dict[str, Any]:
        """CAS 更新会话 + 追加投影 + 审计 + 幂等键，单事务完成。"""
        now = utcnow()
        with self._write() as conn:
            self._check_lease(conn, session.session_id, lease_owner)
            self._assert_new_idempotency(conn, idempotency)
            if patch_write is not None:
                self._write_patch(conn, patch_write[1], patch_write[0])
            change_id = (payload or {}).get("change_id")
            if change_id and conn.execute(
                "SELECT 1 FROM impact_reports WHERE session_id = ? AND change_id = ?",
                (session.session_id, change_id),
            ).fetchone():
                raise ApiError("REVISION_CONFLICT", "此变更已有影响报告，请在报告中确认计划", status=409)
            cursor = conn.execute(
                """
                UPDATE discussion_sessions
                   SET status = ?, input_version = ?, round_no = ?, last_seq = ?,
                       active_draft_id = ?, session_state = ?, codec_version = 1,
                       state_version = state_version + 1, updated_at = ?
                 WHERE id = ? AND state_version = ? AND deleted_at IS NULL
                """,
                (
                    session.status.value,
                    session.input_version,
                    session.round_no,
                    session.last_seq,
                    getattr(getattr(session, "current_draft", None), "draft_id", None),
                    self._dump(session),
                    now,
                    session.session_id,
                    expected_state_version,
                ),
            )
            if cursor.rowcount != 1:
                current = conn.execute(
                    "SELECT state_version FROM discussion_sessions WHERE id = ?",
                    (session.session_id,),
                ).fetchone()
                if current is None:
                    raise NotFound(session.session_id)
                raise VersionConflict(session.session_id, expected_state_version, current["state_version"])

            high_water = self._high_water(conn, session.session_id)
            self._insert_messages(conn, session, after_seq=high_water, created_at=now)
            self._sync_derived(conn, session, now)
            for change in changes:
                self._write_change(conn, change)
            new_kinds = {m.kind.value for m in session.messages[high_water:]
                         if m.input_version == session.input_version}
            if action == "post_message" and (payload or {}).get("substantive"):
                self._record_milestone(conn, session.session_id, "input_received", str(session.input_version),
                                       session.input_version, session.round_no, now)
            outline = getattr(session, "initial_draft", None)
            if action == "submit_agenda" and "agenda" in new_kinds and outline and outline.working_schema_version:
                self._record_milestone(conn, session.session_id, "outline_committed", outline.draft_id,
                                       outline.input_version, 0, now)
            if outline and outline.working_changes and outline.publication_seq and outline.publication_seq > high_water:
                self._record_milestone(conn, session.session_id, "outline_revised", outline.draft_id,
                                       outline.input_version, session.round_no, now)
            draft = getattr(session, "current_draft", None)
            if action == "submit_output" and "draft" in new_kinds and draft and session.status.value == "reviewing":
                self._record_milestone(conn, session.session_id, "candidate_frozen", draft.draft_id,
                                       draft.input_version, session.round_no, now)
            if action == "submit_review" and "review" in new_kinds and session.reviews:
                review = session.reviews[-1]
                self._record_milestone(conn, session.session_id, "review_delivered", review.review_id,
                                       review.input_version, session.round_no, now)

            self._queue_run(conn, session.session_id, agent_mode)

            if action is not None:
                conn.execute(
                    "INSERT INTO discussion_events(session_id, action, payload, decision_code, request_id, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        session.session_id,
                        action,
                        json.dumps(dict(payload or {}), ensure_ascii=False),
                        decision_code or "ok",
                        request_id,
                        now,
                    ),
                )
            self._write_idempotency(conn, idempotency, now)
            if handoff is not None:
                if self._register_signed is not None:
                    self._register_signed(conn, session.project_id, session.session_id, handoff, request_id)
                conn.execute(
                    "INSERT OR IGNORE INTO spec_handoff_versions VALUES (?,?,?,?,?,?,?)",
                    (session.session_id, handoff["draft_id"], handoff["review_id"], handoff["input_version"],
                     handoff["confirmed_at"], handoff.get("content_hash"), handoff.get("content_json")),
                )
                if package := handoff.get("design_package"):
                    conn.execute(
                        "INSERT INTO project_design_packages(session_id, draft_id, content, content_hash) VALUES (?,?,?,?)",
                        (session.session_id, handoff["draft_id"], package["content"], package["content_hash"]),
                    )
                # 签收与状态更新同事务，避免"已签收但会话未推进"的半提交
                conn.execute(
                    "INSERT INTO spec_handoffs(session_id, draft_id, review_id, input_version,"
                    " confirmed_at, handoff_status, spec_revision_id, spec_expected_revision,"
                    " content_hash, content_json, idempotency_key)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(session_id) DO UPDATE SET draft_id = excluded.draft_id,"
                    " review_id = excluded.review_id, input_version = excluded.input_version,"
                    " confirmed_at = excluded.confirmed_at, handoff_status = excluded.handoff_status,"
                    " spec_expected_revision = excluded.spec_expected_revision,"
                    " content_hash = excluded.content_hash,"
                    " content_json = excluded.content_json,"
                    " spec_revision_id = excluded.spec_revision_id",
                    (
                        session.session_id,
                        handoff["draft_id"],
                        handoff["review_id"],
                        handoff["input_version"],
                        handoff["confirmed_at"],
                        handoff.get("handoff_status", "confirmed"),
                        handoff.get("spec_revision_id"),
                        int(handoff.get("spec_expected_revision", 0) or 0),
                        handoff.get("content_hash"),
                        handoff.get("content_json"),
                        handoff.get("idempotency_key"),
                    ),
                )
            row = conn.execute(
                "SELECT state_version FROM discussion_sessions WHERE id = ?",
                (session.session_id,),
            ).fetchone()
        return {
            "state_version": row["state_version"],
            "status": session.status.value,
            "input_version": session.input_version,
            "round_no": session.round_no,
            "last_seq": session.last_seq,
            "active_draft_id": getattr(getattr(session, "current_draft", None), "draft_id", None),
            "codec_version": 1,
        }

    @staticmethod
    def _record_milestone(conn, session_id, stage, subject, input_version, round_no, now):
        conn.execute(
            "INSERT OR IGNORE INTO discussion_milestones VALUES (?,?,?,?,?,"
            " (SELECT COALESCE(MAX(id), 0) FROM role_attempts WHERE session_id = ?), ?)",
            (session_id, stage, subject, input_version, round_no, session_id, now),
        )

    def record_outline_visible(self, session_id: str, draft_id: str) -> None:
        with self._write() as conn:
            committed = conn.execute(
                "SELECT m.input_version, m.round_no FROM discussion_milestones m"
                " JOIN discussion_sessions s ON s.id = m.session_id"
                " WHERE m.session_id = ? AND m.stage IN ('outline_committed', 'outline_revised') AND m.subject = ?"
                " AND s.deleted_at IS NULL AND s.input_version = m.input_version",
                (session_id, draft_id),
            ).fetchone()
            if committed is None:
                raise NotFound(draft_id)
            self._record_milestone(conn, session_id, "outline_visible", draft_id,
                                   committed["input_version"], committed["round_no"], utcnow())

    def draft_metrics(self, session_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            conn.execute("BEGIN")
            if conn.execute("SELECT 1 FROM discussion_sessions WHERE id = ? AND deleted_at IS NULL",
                            (session_id,)).fetchone() is None:
                raise NotFound(session_id)
            milestones = conn.execute(
                "SELECT stage, subject, input_version, round_no, attempt_high_water, created_at"
                " FROM discussion_milestones WHERE session_id = ? ORDER BY created_at, stage, subject",
                (session_id,),
            ).fetchall()
            rows = conn.execute(
                "SELECT id, session_id, logical_task_id, role, task_kind, attempt_no, input_version, status,"
                " started_at, finished_at, elapsed_seconds, usage, error, call_metrics FROM role_attempts"
                " WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
            clarifications = conn.execute(
                "SELECT payload, created_at FROM discussion_events WHERE session_id = ? AND action = 'submit_agenda'"
                " AND json_type(payload, '$.initial_questions') = 'array' ORDER BY id",
                (session_id,),
            ).fetchall()
        attempts = []
        for row in rows:
            attempt = dict(row)
            raw_usage = attempt.pop("usage")
            usage = json.loads(raw_usage) if raw_usage else {}
            raw_error = attempt.pop("error")
            error = json.loads(raw_error) if raw_error else {}
            raw_metrics = attempt.pop("call_metrics")
            metrics = json.loads(raw_metrics) if raw_metrics else {}
            prompt = metrics.get("prompt")
            actual = usage.get("prompt_tokens")
            attempts.append({**attempt, **metrics, "error_code": error.get("code"), "diagnostic": error.get("diagnostic"),
                             "prompt_estimate_delta": actual - prompt["estimated_prompt_tokens"]
                             if metrics.get("mode") == "real" and prompt and actual is not None else None,
                             **{key: usage.get(key) for key in USAGE_FIELDS}})
        clarification_metrics = []
        for row in clarifications:
            payload = json.loads(row["payload"])
            clarification_metrics.append({
                "input_version": payload["initial_input_version"], "asked_count": len(payload["asked_initial_ids"]),
                "pause_reason": payload["initial_pause_reason"], "created_at": row["created_at"],
            })
        return {"milestones": [dict(row) for row in milestones], "attempts": attempts,
                "initial_clarifications": clarification_metrics, "cost_usage": summarize_usage(attempts)}

    @staticmethod
    def _high_water(conn: sqlite3.Connection, session_id: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS seq FROM discussion_messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return int(row["seq"])

    def _insert_messages(self, conn: sqlite3.Connection, session: Any, *, after_seq: int, created_at: str) -> int:
        pending = [m for m in session.messages if m.seq > after_seq]
        if not pending:
            return 0
        expected = list(range(after_seq + 1, after_seq + 1 + len(pending)))
        actual = [m.seq for m in pending]
        if actual != expected:
            raise DuplicateProjection(f"投影序号不连续：期望 {expected[:5]}…，实际 {actual[:5]}…")
        conn.executemany(
            f"INSERT INTO discussion_messages({MSG_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [dump_message_row(m, session.session_id, created_at) for m in pending],
        )
        return len(pending)

    def _sync_derived(self, conn: sqlite3.Connection, session: Any, now: str) -> None:
        """把引擎内存里的草稿与评审投影到表。

        设计文档 §5 要求持久化 "草稿与评审历史"；引擎把这些对象放在会话状态里，
        但历史查看、差异视图和签收导出都必须能按版本查询，因此每次事务内同步一次。
        行是不可变的按版本追加，``is_current`` 随引擎的当前草稿翻转。
        """
        current = getattr(session, "current_draft", None)
        current_id = getattr(current, "draft_id", None)
        for draft in getattr(session, "drafts", ()) or ():
            source_map = {
                "source_seqs": list(getattr(draft, "source_seqs", ()) or ()),
                "review_id": getattr(draft, "review_id", None),
            }
            conn.execute(
                "INSERT INTO draft_revisions(id, session_id, parent_id, version, input_version, content,"
                " source_map, open_issue_ids, is_current, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET content = excluded.content,"
                " source_map = excluded.source_map, open_issue_ids = excluded.open_issue_ids,"
                " is_current = excluded.is_current",
                (
                    draft.draft_id,
                    session.session_id,
                    getattr(draft, "parent_id", None),
                    draft.version,
                    draft.input_version,
                    json.dumps(dict(draft.content), ensure_ascii=False),
                    json.dumps(source_map, ensure_ascii=False),
                    json.dumps(list(getattr(draft, "open_issue_ids", ()) or ()), ensure_ascii=False),
                    1 if draft.draft_id == current_id else 0,
                    now,
                ),
            )
        for review in getattr(session, "reviews", ()) or ():
            self._write_review(
                conn, review.review_id, session.session_id, review.draft_id, review.input_version,
                getattr(review.verdict, "value", review.verdict), encode(getattr(review, "findings", ())),
                encode(getattr(review, "verified_findings", ())), encode(getattr(review, "source_seqs", ())), now,
            )

    @staticmethod
    def _write_review(conn, review_id, session_id, draft_id, input_version, verdict, findings, verified, sources, now):
        updated = conn.execute(
            "INSERT INTO review_results(id, session_id, draft_id, input_version, verdict, findings,"
            " verified_findings, source_seqs, created_at) VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET verdict = excluded.verdict, findings = excluded.findings,"
            " verified_findings = excluded.verified_findings, source_seqs = excluded.source_seqs"
            " WHERE review_results.session_id = excluded.session_id AND review_results.draft_id = excluded.draft_id"
            " AND review_results.input_version = excluded.input_version",
            (review_id, session_id, draft_id, input_version, verdict, json.dumps(findings, ensure_ascii=False),
             json.dumps(verified, ensure_ascii=False), json.dumps(sources), now),
        )
        if not updated.rowcount:
            raise ReviewIdentityConflict("review ID belongs to a different session or draft")

    # ------------------------------------------------------------------ 消息

    def message_high_water(self, session_id: str) -> int:
        with self.connect() as conn:
            return self._high_water(conn, session_id)

    def list_messages_after(self, session_id: str, after_seq: int, limit: int) -> tuple[list[dict[str, Any]], bool]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT seq, role, kind, text, topic_id, task_id, reply_to_seq, source_seqs,"
                " item_refs, issue_ids, input_version, round_no, created_at, analysis"
                " FROM discussion_messages WHERE session_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (session_id, after_seq, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        return [self._message_row(row) for row in rows[:limit]], has_more

    @staticmethod
    def _message_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "seq": row["seq"],
            "role": row["role"],
            "kind": row["kind"],
            "text": row["text"],
            "topic_id": row["topic_id"],
            "task_id": row["task_id"],
            "reply_to_seq": row["reply_to_seq"],
            "source_seqs": json.loads(row["source_seqs"]),
            "item_refs": json.loads(row["item_refs"]),
            "issue_ids": json.loads(row["issue_ids"]),
            "input_version": row["input_version"],
            "round_no": row["round_no"],
            "created_at": row["created_at"],
            **json.loads(row["analysis"]),
        }

    @staticmethod
    def _queue_run(conn: sqlite3.Connection, session_id: str, mode: str) -> None:
        if mode not in {"simulation", "real"}:
            return
        conn.execute(
            "INSERT INTO discussion_runs(session_id, mode) VALUES (?, ?)"
            " ON CONFLICT(session_id) DO UPDATE SET generation = generation + 1,"
            " owner = CASE WHEN mode = excluded.mode THEN owner END,"
            " mode = excluded.mode",
            (session_id, mode),
        )

    def pending_runs(self, mode: str, limit: int | None = None) -> list[str]:
        with self.connect() as conn:
            return [row[0] for row in conn.execute(
                "SELECT session_id FROM discussion_runs WHERE mode = ? AND expires_at <= ? ORDER BY expires_at, session_id LIMIT ?",
                (mode, time(), -1 if limit is None else limit),
            )]

    def claim_run(self, session_id: str, mode: str, owner: str, ttl: float) -> int | None:
        with self._write() as conn:
            now = time()
            row = conn.execute(
                "UPDATE discussion_runs SET owner = ?, expires_at = ?"
                " WHERE session_id = ? AND mode = ? AND expires_at <= ? RETURNING generation",
                (owner, now + ttl, session_id, mode, now),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE role_attempts SET status = 'FAILED', error = ?, finished_at = ?"
                " WHERE session_id = ? AND status IN ('QUEUED', 'RUNNING')",
                (json.dumps({"code": "PROCESS_INTERRUPTED"}), utcnow(), session_id),
            )
            return row["generation"]

    def renew_run(self, session_id: str, owner: str, ttl: float) -> None:
        with self._write() as conn:
            self._check_lease(conn, session_id, owner)
            conn.execute("UPDATE discussion_runs SET expires_at = ? WHERE session_id = ?", (time() + ttl, session_id))

    def release_run(self, session_id: str, owner: str, generation: int, *, finished: bool) -> None:
        with self._write() as conn:
            if finished:
                conn.execute(
                    "DELETE FROM discussion_runs WHERE session_id = ? AND owner = ? AND generation = ?",
                    (session_id, owner, generation),
                )
            conn.execute(
                "UPDATE discussion_runs SET owner = NULL, expires_at = 0 WHERE session_id = ? AND owner = ?",
                (session_id, owner),
            )

    @staticmethod
    def _check_lease(conn: sqlite3.Connection, session_id: str, owner: str | None) -> None:
        if owner is not None and not conn.execute(
            "SELECT 1 FROM discussion_runs WHERE session_id = ? AND owner = ? AND expires_at > ?",
            (session_id, owner, time()),
        ).fetchone():
            raise LeaseLost(session_id)

    # ------------------------------------------------------------------ 调用尝试

    def record_attempt(
        self,
        *,
        session_id: str,
        logical_task_id: str,
        attempt_no: int,
        role: str,
        task_kind: str,
        snapshot_ref: str,
        input_version: int,
        status: str = "QUEUED",
        lease_owner: str | None = None,
    ) -> None:
        with self._write() as conn:
            self._check_lease(conn, session_id, lease_owner)
            conn.execute(
                "INSERT INTO role_attempts(session_id, logical_task_id, attempt_no, role, task_kind,"
                " snapshot_ref, input_version, status, started_at) VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(session_id, logical_task_id, attempt_no) DO UPDATE SET"
                " status = excluded.status, started_at = excluded.started_at",
                (
                    session_id,
                    logical_task_id,
                    attempt_no,
                    role,
                    task_kind,
                    snapshot_ref,
                    input_version,
                    status,
                    utcnow(),
                ),
            )

    def finish_attempt(
        self,
        *,
        session_id: str,
        logical_task_id: str,
        attempt_no: int,
        status: str,
        usage: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
        output: str | None = None,
        elapsed_seconds: float | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        call_metrics: Mapping[str, Any] | None = None,
        lease_owner: str | None = None,
    ) -> None:
        with self._write() as conn:
            self._check_lease(conn, session_id, lease_owner)
            conn.execute(
                "UPDATE role_attempts SET status = ?, usage = ?, error = ?, output = ?,"
                " started_at = COALESCE(?, started_at), finished_at = COALESCE(?, finished_at, ?), elapsed_seconds = ?,"
                " call_metrics = COALESCE(?, call_metrics)"
                " WHERE session_id = ? AND logical_task_id = ? AND attempt_no = ?",
                (
                    status,
                    json.dumps(dict(usage), ensure_ascii=False) if usage else None,
                    json.dumps(dict(error), ensure_ascii=False) if error else None,
                    output,
                    _utc_timestamp(started_at) if started_at else None,
                    _utc_timestamp(finished_at) if finished_at else None,
                    utcnow(),
                    elapsed_seconds,
                    json.dumps(dict(call_metrics), ensure_ascii=False) if call_metrics else None,
                    session_id,
                    logical_task_id,
                    attempt_no,
                ),
            )

    def latest_attempt(self, session_id: str, logical_task_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT attempt_no, input_version, snapshot_ref, status, error FROM role_attempts"
                " WHERE session_id = ? AND logical_task_id = ? ORDER BY attempt_no DESC LIMIT 1",
                (session_id, logical_task_id),
            ).fetchone()
        return {**dict(row), "error": json.loads(row["error"]) if row["error"] else None} if row else None

    def list_attempts(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, logical_task_id, attempt_no, role, task_kind, snapshot_ref, input_version,"
                " status, usage, error, output, started_at, finished_at, elapsed_seconds FROM role_attempts"
                " WHERE session_id = ? ORDER BY logical_task_id, attempt_no",
                (session_id,),
            ).fetchall()
        return [
            {
                **{k: row[k] for k in row.keys()},
                "usage": json.loads(row["usage"]) if row["usage"] else None,
                "error": json.loads(row["error"]) if row["error"] else None,
            }
            for row in rows
        ]

    def mark_interrupted_attempts(self, reason: str = "PROCESS_INTERRUPTED") -> int:
        """进程启动时调用：未终结的调用置 FAILED，避免"已有结果"的假象。"""
        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE role_attempts SET status = 'FAILED', error = ?, finished_at = ?"
                " WHERE status IN ('QUEUED', 'RUNNING')"
                " AND NOT EXISTS (SELECT 1 FROM discussion_runs WHERE discussion_runs.session_id = role_attempts.session_id)",
                (json.dumps({"code": reason, "message": "进程重启，调用结果不明"}, ensure_ascii=False), utcnow()),
            )
            return cursor.rowcount

    # ------------------------------------------------------------------ 草稿 / 评审 / 交接

    def save_draft(
        self,
        *,
        draft_id: str,
        session_id: str,
        version: int,
        input_version: int,
        content: Mapping[str, Any],
        source_map: Mapping[str, Any] | None = None,
        open_issue_ids: Sequence[str] = (),
        parent_id: str | None = None,
        is_current: bool = True,
    ) -> None:
        with self._write() as conn:
            if is_current:
                conn.execute("UPDATE draft_revisions SET is_current = 0 WHERE session_id = ?", (session_id,))
            conn.execute(
                "INSERT OR REPLACE INTO draft_revisions(id, session_id, parent_id, version, input_version,"
                " content, source_map, open_issue_ids, is_current, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    draft_id,
                    session_id,
                    parent_id,
                    version,
                    input_version,
                    json.dumps(dict(content), ensure_ascii=False),
                    json.dumps(dict(source_map or {}), ensure_ascii=False),
                    json.dumps(list(open_issue_ids), ensure_ascii=False),
                    1 if is_current else 0,
                    utcnow(),
                ),
            )

    def save_review(
        self,
        *,
        review_id: str,
        session_id: str,
        draft_id: str,
        input_version: int,
        verdict: str,
        findings: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        with self._write() as conn:
            self._write_review(conn, review_id, session_id, draft_id, input_version, verdict,
                               [dict(finding) for finding in findings], [], [], utcnow())

    def record_handoff(
        self,
        *,
        session_id: str,
        draft_id: str,
        review_id: str,
        input_version: int,
        idempotency_key: str | None = None,
        spec_expected_revision: int = 0,
        content_hash: str | None = None,
        content_json: str | None = None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self._write() as conn:
            conn.execute(
                "INSERT INTO spec_handoffs(session_id, draft_id, review_id, input_version, confirmed_at,"
                " handoff_status, spec_expected_revision, content_hash, content_json, idempotency_key)"
                " VALUES (?,?,?,?,?, 'confirmed', ?, ?, ?, ?)"
                " ON CONFLICT(session_id) DO UPDATE SET draft_id = excluded.draft_id,"
                " review_id = excluded.review_id, input_version = excluded.input_version,"
                " confirmed_at = excluded.confirmed_at, handoff_status = 'confirmed',"
                " spec_expected_revision = excluded.spec_expected_revision,"
                " content_hash = excluded.content_hash,"
                " content_json = excluded.content_json,"
                " idempotency_key = COALESCE(excluded.idempotency_key, spec_handoffs.idempotency_key)",
                (
                    session_id,
                    draft_id,
                    review_id,
                    input_version,
                    now,
                    spec_expected_revision,
                    content_hash,
                    content_json,
                    idempotency_key,
                ),
            )
        return self.get_handoff(session_id) or {}

    def get_handoff(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM spec_handoffs WHERE session_id = ?", (session_id,)).fetchone()
        return dict(row) if row else None

    def get_signed_draft(self, session_id: str, draft_id: str, *, conn=None) -> dict[str, Any] | None:
        with (nullcontext(conn) if conn is not None else self.connect()) as conn:
            row = conn.execute(
                "SELECT * FROM spec_handoff_versions WHERE session_id = ? AND draft_id = ?",
                (session_id, draft_id),
            ).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM spec_handoffs WHERE session_id = ? AND draft_id = ?",
                                   (session_id, draft_id)).fetchone()
        return dict(row) if row else None

    def read_design_package(self, session_id: str, draft_id: str, *, conn=None) -> dict[str, Any] | None:
        with (nullcontext(conn) if conn is not None else self.connect()) as conn:
            row = conn.execute("SELECT content, content_hash FROM project_design_packages WHERE session_id=? AND draft_id=?",
                               (session_id, draft_id)).fetchone()
        return dict(row) if row else None

    def signed_draft_ids(self, session_id: str, *, conn=None) -> set[str]:
        with (nullcontext(conn) if conn is not None else self.connect()) as conn:
            return {row[0] for row in conn.execute(
                "SELECT draft_id FROM spec_handoff_versions WHERE session_id = ?"
                " UNION SELECT draft_id FROM spec_handoffs WHERE session_id = ?", (session_id, session_id),
            )}

    def mark_handoff_delivered(self, session_id: str, spec_revision_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE spec_handoffs SET handoff_status = 'delivered', spec_revision_id = ? WHERE session_id = ?",
                (spec_revision_id, session_id),
            )

    # ------------------------------------------------------------------ 历史

    def history(self, session_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            drafts = conn.execute(
                "SELECT id, parent_id, version, input_version, content, source_map, open_issue_ids,"
                " is_current, created_at FROM draft_revisions WHERE session_id = ? ORDER BY version",
                (session_id,),
            ).fetchall()
            reviews = conn.execute(
                "SELECT id, draft_id, input_version, verdict, findings, verified_findings, source_seqs, created_at FROM review_results"
                " WHERE session_id = ? ORDER BY created_at",
                (session_id,),
            ).fetchall()
        return {
            "drafts": [
                {
                    **{k: row[k] for k in ("id", "parent_id", "version", "input_version", "is_current", "created_at")},
                    "content": json.loads(row["content"]),
                    "source_map": json.loads(row["source_map"]),
                    "open_issue_ids": json.loads(row["open_issue_ids"]),
                }
                for row in drafts
            ],
            "reviews": [
                {
                    **{k: row[k] for k in ("id", "draft_id", "input_version", "verdict", "created_at")},
                    "findings": json.loads(row["findings"]),
                    "verified_findings": json.loads(row["verified_findings"]),
                    "source_seqs": json.loads(row["source_seqs"]),
                }
                for row in reviews
            ],
            "attempts": self.list_attempts(session_id),
            "handoff": self.get_handoff(session_id),
        }

    # ------------------------------------------------------------------ 幂等

    def read_gap_reports(self, session_id, kind, limit=25):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT record FROM spec_gap_reports WHERE session_id=? AND kind=? ORDER BY rowid DESC LIMIT ?",
                (session_id, kind, limit),
            ).fetchall()
        return [json.loads(row["record"]) for row in rows]

    def latest_gap_report(self, session_id, kind):
        return next(iter(self.read_gap_reports(session_id, kind, limit=1)), None)

    @staticmethod
    def _engineering_report(conn, session_id, draft_id):
        row = conn.execute(
            "SELECT record FROM spec_gap_reports WHERE session_id=? AND kind='candidate'"
            " AND json_extract(record, '$.report.draft_id')=?"
            " AND json_extract(record, '$.report.engineering_checked')=1 ORDER BY rowid DESC LIMIT 1",
            (session_id, draft_id),
        ).fetchone()
        return json.loads(row["record"]) if row else None

    def engineering_state(self, session_id, draft_id, *, conn=None):
        with (nullcontext(conn) if conn is not None else self.connect()) as conn:
            report = self._engineering_report(conn, session_id, draft_id)
            bundle = conn.execute("SELECT bundle FROM engineering_handoff_bundles WHERE session_id=? AND draft_id=?",
                                  (session_id, draft_id)).fetchone()
            rows = conn.execute(
                "SELECT record FROM engineering_handoff_submissions WHERE session_id=? AND draft_id=? ORDER BY rowid DESC",
                (session_id, draft_id),
            ).fetchall()
        return report, bundle["bundle"] if bundle else None, [json.loads(row["record"]) for row in rows]

    @staticmethod
    def _engineering_event(conn, session_id, action, payload, decision, request_id):
        conn.execute("INSERT INTO discussion_events(session_id,action,payload,decision_code,request_id,created_at)"
                     " VALUES (?,?,?,?,?,?)", (session_id, action, json.dumps(payload), decision, request_id, utcnow()))

    def freeze_engineering_bundle(self, session_id, draft_id, version, report_id, bundle, request_id):
        with self._write() as conn:
            self._check_change_version(conn, session_id, version)
            existing = conn.execute("SELECT bundle FROM engineering_handoff_bundles WHERE session_id=? AND draft_id=?",
                                    (session_id, draft_id)).fetchone()
            if existing:
                return existing["bundle"]
            report = self._engineering_report(conn, session_id, draft_id)
            if not report or report["report"]["report_id"] != report_id:
                raise ApiError("REVISION_CONFLICT", "工程检查已更新，请重新核对版本", status=409)
            conn.execute("INSERT INTO engineering_handoff_bundles VALUES (?,?,?)", (session_id, draft_id, bundle))
            manifest = json.loads(bundle)["manifest"]
            self._engineering_event(conn, session_id, "engineering_bundle_frozen",
                                    {"draft_id": draft_id, "report_id": report_id, "bundle_id": manifest["bundle_id"],
                                     "content_hash": manifest["content_hash"]}, "ok", request_id)
        return bundle

    def claim_engineering_submission(self, session_id, draft_id, version, destination, record, owner, request_id):
        with self._write() as conn:
            self._check_change_version(conn, session_id, version)
            rows = conn.execute(
                "SELECT * FROM engineering_handoff_submissions WHERE session_id=? AND draft_id=? AND destination=?"
                " AND project_id=? ORDER BY rowid DESC",
                (session_id, draft_id, destination, record["project_id"]),
            ).fetchall()
            for row in rows:
                saved = json.loads(row["record"])
                if saved["status"] == "SUCCEEDED":
                    return saved, False
            current = next((row for row in rows if row["submission_id"] == record["submission_id"]), None)
            if current:
                saved = json.loads(current["record"])
                if saved["status"] == "CONFLICT" or current["owner"] and current["expires_at"] > time():
                    return saved, False
                record = saved
            else:
                if any(json.loads(row["record"])["status"] in {"PENDING", "VERIFY_FAILED"} for row in rows):
                    raise ApiError("REVISION_CONFLICT", "先使用原项目和期望版本重试尚未确认的交接", status=409)
                conn.execute("INSERT INTO engineering_handoff_submissions"
                             "(submission_id,session_id,draft_id,destination,project_id,expected_revision,record)"
                             " VALUES (?,?,?,?,?,?,?)",
                             (record["submission_id"], session_id, draft_id, destination, record["project_id"],
                              record["expected_revision"], json.dumps(record)))
                self._engineering_event(conn, session_id, "engineering_submission_created", record, "pending", request_id)
            conn.execute("UPDATE engineering_handoff_submissions SET owner=?, expires_at=? WHERE submission_id=?",
                         (owner, time() + 120, record["submission_id"]))
        return record, True

    def finish_engineering_submission(self, session_id, submission_id, owner, record, request_id):
        with self._write() as conn:
            result = conn.execute("UPDATE engineering_handoff_submissions SET record=?, owner=NULL, expires_at=0"
                                  " WHERE session_id=? AND submission_id=? AND owner=?",
                                  (json.dumps(record), session_id, submission_id, owner))
            if not result.rowcount:
                row = conn.execute("SELECT record FROM engineering_handoff_submissions WHERE submission_id=?",
                                   (submission_id,)).fetchone()
                return json.loads(row["record"])
            if self._register_handoff and record["status"] == "SUCCEEDED":
                self._register_handoff(conn, record, request_id)
            self._engineering_event(conn, session_id, "engineering_submission_finished",
                                    {key: value for key, value in record.items() if key != "attempts"},
                                    record["status"].lower(), request_id)
        return record

    def get_gap_report(self, session_id, report_id):
        with self.connect() as conn:
            row = conn.execute("SELECT record FROM spec_gap_reports WHERE session_id=? AND report_id=?",
                               (session_id, report_id)).fetchone()
        return json.loads(row["record"]) if row else None

    @staticmethod
    def _assert_gap_head(conn, session_id, kind, expected):
        row = conn.execute(
            "SELECT report_id FROM spec_gap_reports WHERE session_id=? AND kind=? ORDER BY rowid DESC LIMIT 1",
            (session_id, kind),
        ).fetchone()
        if (row["report_id"] if row else None) != expected:
            raise ApiError("REVISION_CONFLICT", "缺口报告已有更新，请刷新后重试", status=409)

    @staticmethod
    def _active_gap_ids(conn, session_id, kind, draft_id):
        rows = conn.execute(
            "SELECT record FROM change_requests WHERE session_id=?"
            " AND json_extract(record, '$.status') != 'withdrawn'"
            " AND json_extract(record, '$.target.kind') = ?"
            " AND json_extract(record, '$.base_draft_id') = ?"
            " AND json_type(record, '$.enrichment') = 'object'",
            (session_id, kind, draft_id),
        )
        return {gap_id for row in rows for gap_id in json.loads(row["record"])["enrichment"]["gap_ids"]}

    def save_gap_report(self, session_id, expected, record, version, idempotency):
        report = record["report"]
        with self._write() as conn:
            self._assert_new_idempotency(conn, idempotency)
            self._check_change_version(conn, session_id, version)
            self._assert_gap_head(conn, session_id, report["kind"], expected)
            edits = {gap_id for gap_id, answer in record["answers"].items() if answer["report_id"] == report["report_id"]}
            if edits and edits & self._active_gap_ids(conn, session_id, report["kind"], report["draft_id"]):
                raise ApiError("REVISION_CONFLICT", "此回答已用于当前变更，请先撤回提案", status=409)
            conn.execute("INSERT INTO spec_gap_reports(session_id,kind,report_id,record) VALUES (?,?,?,?)",
                         (session_id, report["kind"], report["report_id"], json.dumps(record, ensure_ascii=False)))
            self._write_idempotency(conn, idempotency, utcnow())

    def gap_links(self, session_id, kind):
        return [{"change_id": change.change_id, "status": change.status, "base_draft_id": change.base_draft_id,
                 **change.enrichment.model_dump(
            mode="json", exclude={"clauses"})} for change in self.read_changes(session_id)
                if change.enrichment and change.target.kind == kind]


    def read_changes(self, session_id: str, change_id: str | None = None) -> list[ChangeRequest]:
        with self.connect() as conn:
            if change_id is None:
                rows = conn.execute(
                    "SELECT record FROM change_requests WHERE session_id = ? ORDER BY rowid DESC",
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT record FROM change_requests WHERE session_id = ? AND change_id = ?",
                    (session_id, change_id),
                ).fetchall()
        return [ChangeRequest.model_validate_json(row["record"]) for row in rows]

    def save_change(self, change: ChangeRequest, expected_version: int, idempotency: tuple) -> None:
        with self._write() as conn:
            self._assert_new_idempotency(conn, idempotency)
            self._check_change_version(conn, change.session_id, expected_version)
            if change.status == "withdrawn" and conn.execute(
                "SELECT 1 FROM (SELECT record FROM impact_reports"
                " WHERE session_id=? AND change_id=? ORDER BY rowid DESC LIMIT 1)"
                " WHERE json_extract(record, '$.analysis_status') = 'confirmed'",
                (change.session_id, change.change_id),
            ).fetchone():
                raise ApiError("REVISION_CONFLICT", "已确认计划不可取消", status=409)
            if change.enrichment and change.status == "proposed":
                self._assert_gap_head(conn, change.session_id, change.target.kind, change.enrichment.report_id)
                selected = set(change.enrichment.gap_ids)
                occupied = self._active_gap_ids(conn, change.session_id, change.target.kind, change.base_draft_id)
                if selected & occupied:
                    raise ApiError("REVISION_CONFLICT", "所选缺口已有变更提案", status=409)
            self._write_change(conn, change)
            self._write_idempotency(conn, idempotency, utcnow())

    @staticmethod
    def _check_change_version(conn, session_id, expected_version):
        row = conn.execute(
            "SELECT state_version FROM discussion_sessions WHERE id = ? AND deleted_at IS NULL", (session_id,),
        ).fetchone()
        if row is None or row["state_version"] != expected_version:
            raise VersionConflict(session_id, expected_version, row["state_version"] if row else 0)

    def has_impact(self, session_id, change_id):
        with self.connect() as conn:
            return conn.execute("SELECT 1 FROM impact_reports WHERE session_id=? AND change_id=? LIMIT 1",
                                (session_id, change_id)).fetchone() is not None

    def read_patches(self, session_id, change_id):
        with self.connect() as conn:
            rows = conn.execute("SELECT record FROM spec_patches WHERE session_id=? AND change_id=? ORDER BY rowid DESC",
                                (session_id, change_id)).fetchall()
        return [SpecPatch.model_validate_json(row["record"]) for row in rows]

    def save_patch_preview(self, patch, expected_version, idempotency, *, previous=None, execution_owner=None):
        with self._write() as conn:
            self._assert_new_idempotency(conn, idempotency)
            self._check_change_version(conn, patch.session_id, expected_version)
            if execution_owner is not None:
                self._check_execution_owner(conn, patch.session_id, patch.change_id, execution_owner)
            self._write_patch(conn, patch, previous)
            self._write_idempotency(conn, idempotency, utcnow())

    @staticmethod
    def _check_execution_owner(conn, session_id, change_id, owner):
        if not conn.execute(
            "SELECT 1 FROM change_executions WHERE session_id=? AND change_id=? AND owner=? AND expires_at>?",
            (session_id, change_id, owner, time()),
        ).fetchone():
            raise LeaseLost(change_id)

    def read_execution(self, session_id, change_id):
        with self.connect() as conn:
            row = conn.execute("SELECT record FROM change_executions WHERE session_id=? AND change_id=?",
                               (session_id, change_id)).fetchone()
        return ChangeExecutionPlan.model_validate_json(row["record"]) if row else None

    def insert_execution(self, plan, expected_version):
        with self._write() as conn:
            self._check_change_version(conn, plan.session_id, expected_version)
            conn.execute("INSERT OR IGNORE INTO change_executions(session_id,change_id,mode,status,record)"
                         " VALUES (?,?,?,?,?)", (plan.session_id, plan.change_id, plan.mode, plan.status, plan.model_dump_json()))

    def claim_execution(self, session_id, change_id, owner, mode, ttl):
        with self._write() as conn:
            row = conn.execute(
                "UPDATE change_executions SET owner=?, expires_at=? WHERE session_id=? AND change_id=?"
                " AND mode=? AND expires_at<=? AND status IN ('queued','running') RETURNING record",
                (owner, time() + ttl, session_id, change_id, mode, time()),
            ).fetchone()
        return ChangeExecutionPlan.model_validate_json(row["record"]) if row else None

    def pending_executions(self, mode, limit):
        with self.connect() as conn:
            return [(row["session_id"], row["change_id"]) for row in conn.execute(
                "SELECT c.session_id,c.change_id FROM change_executions c JOIN discussion_sessions s ON s.id=c.session_id"
                " WHERE c.mode=? AND c.expires_at<=? AND c.status IN ('queued','running') AND s.deleted_at IS NULL"
                " ORDER BY c.expires_at,c.rowid LIMIT ?", (mode, time(), limit))]

    def save_execution(self, plan, owner, ttl=0, *, expected_version=None):
        with self._write() as conn:
            self._check_execution_owner(conn, plan.session_id, plan.change_id, owner)
            if expected_version is not None:
                self._check_change_version(conn, plan.session_id, expected_version)
            conn.execute("UPDATE change_executions SET status=?, record=?, owner=?, expires_at=?"
                         " WHERE session_id=? AND change_id=?",
                         (plan.status, plan.model_dump_json(), owner if ttl else None, time() + ttl if ttl else 0,
                          plan.session_id, plan.change_id))

    def control_execution(self, previous, plan, *, interrupt=False, idempotency=None):
        with self._write() as conn:
            self._assert_new_idempotency(conn, idempotency)
            row = conn.execute("SELECT record,expires_at FROM change_executions WHERE session_id=? AND change_id=?",
                               (plan.session_id, plan.change_id)).fetchone()
            if not row or ChangeExecutionPlan.model_validate_json(row["record"]) != previous or (
                row["expires_at"] > time() and not interrupt
            ):
                raise ApiError("REVISION_CONFLICT", "执行计划已更新，请刷新", status=409)
            conn.execute("UPDATE change_executions SET status=?,record=?,owner=NULL,expires_at=0"
                         " WHERE session_id=? AND change_id=?",
                         (plan.status, plan.model_dump_json(), plan.session_id, plan.change_id))
            self._write_idempotency(conn, idempotency, utcnow())

    def reusable_change_tasks(self, session_id, change_id, role, fingerprint):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.value FROM change_executions c, json_each(c.record,'$.tasks') t"
                " WHERE c.session_id=? AND c.change_id<>? AND json_extract(t.value,'$.role')=?"
                " AND json_extract(t.value,'$.input_fingerprint')=?"
                " AND json_extract(t.value,'$.status') IN ('succeeded','reused')"
                " ORDER BY c.rowid DESC LIMIT 8", (session_id, change_id, role, fingerprint),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    @staticmethod
    def _write_patch(conn, patch, previous):
        key = (patch.session_id, patch.change_id)
        change = conn.execute("SELECT status FROM change_requests WHERE session_id=? AND change_id=?", key).fetchone()
        latest_report = conn.execute("SELECT report_id,record FROM impact_reports WHERE session_id=? AND change_id=?"
                                     " ORDER BY rowid DESC LIMIT 1", key).fetchone()
        if (not change or change["status"] != "proposed" or not latest_report or latest_report["report_id"] != patch.report_id
                or ImpactReport.model_validate_json(latest_report["record"]).analysis_status != "confirmed"):
            raise ApiError("REVISION_CONFLICT", "补丁授权已变更", status=409)
        latest = conn.execute("SELECT record FROM spec_patches WHERE session_id=? AND change_id=? ORDER BY rowid DESC LIMIT 1",
                              key).fetchone()
        if previous is not None:
            if not latest or SpecPatch.model_validate_json(latest["record"]) != previous:
                raise ApiError("REVISION_CONFLICT", "补丁预览已变更", status=409)
            if patch.status == "applied" and patch.generation_usage:
                execution = conn.execute("SELECT status, json_extract(record,'$.patch_id') AS patch_id"
                                         " FROM change_executions WHERE session_id=? AND change_id=?", key).fetchone()
                if execution and (execution["status"] != "ready" or execution["patch_id"] != patch.patch_id):
                    raise ApiError("REVISION_CONFLICT", "当前补丁仍有执行任务或未解决问题", status=409)
            conn.execute("UPDATE spec_patches SET record=? WHERE session_id=? AND change_id=? AND patch_id=?",
                         (patch.model_dump_json(), *key, patch.patch_id))
        else:
            conn.execute("INSERT INTO spec_patches(session_id,change_id,patch_id,record) VALUES (?,?,?,?)",
                         (*key, patch.patch_id, patch.model_dump_json()))

    def read_impacts(self, session_id, change_id=None):
        with self.connect() as conn:
            if change_id is None:
                rows = conn.execute(
                    "SELECT record FROM impact_reports WHERE session_id=? AND rowid IN"
                    " (SELECT MAX(rowid) FROM impact_reports WHERE session_id=? GROUP BY change_id) ORDER BY rowid",
                    (session_id, session_id),
                ).fetchall()
            else:
                rows = conn.execute("SELECT record FROM impact_reports WHERE session_id=? AND change_id=? ORDER BY rowid DESC",
                                    (session_id, change_id)).fetchall()
        return [ImpactReport.model_validate_json(row["record"]) for row in rows]

    def save_impact(self, report, previous, expected_version, idempotency, *, withdrawal=None):
        with self._write() as conn:
            self._assert_new_idempotency(conn, idempotency)
            self._check_change_version(conn, report.session_id, expected_version)
            key = (report.session_id, report.change_id)
            current = conn.execute(
                "SELECT record FROM impact_reports WHERE session_id=? AND change_id=? ORDER BY rowid DESC LIMIT 1", key,
            ).fetchone()
            if (current["record"] if current else None) != (previous.model_dump_json() if previous else None):
                raise ApiError("REVISION_CONFLICT", "影响报告已更新，请刷新后重试", status=409)
            change = conn.execute("SELECT status FROM change_requests WHERE session_id=? AND change_id=?", key).fetchone()
            if change is None or change["status"] != "proposed":
                raise ApiError("REVISION_CONFLICT", "当前变更不再接受分析操作", status=409)
            if withdrawal:
                self._write_change(conn, withdrawal)
            if previous and report.report_id == previous.report_id:
                conn.execute("UPDATE impact_reports SET record=? WHERE session_id=? AND change_id=? AND report_id=?",
                             (report.model_dump_json(), *key, report.report_id))
            else:
                conn.execute("INSERT INTO impact_reports(session_id,change_id,report_id,record) VALUES (?,?,?,?)",
                             (*key, report.report_id, report.model_dump_json()))
            self._write_idempotency(conn, idempotency, utcnow())

    @staticmethod
    def _write_change(conn, change):
        record = change.model_dump_json()
        if len(change.history) == 1:
            cursor = conn.execute(
                "INSERT INTO change_requests(session_id, change_id, status, record) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(session_id, change_id) DO NOTHING",
                (change.session_id, change.change_id, change.status, record),
            )
        else:
            cursor = conn.execute(
                "UPDATE change_requests SET status = ?, record = ?"
                " WHERE session_id = ? AND change_id = ? AND status = ?",
                (change.status, record, change.session_id, change.change_id, change.history[-2].status),
            )
        if cursor.rowcount != 1:
            raise ApiError("REVISION_CONFLICT", "变更记录已更新，请刷新后重试", status=409)

    @staticmethod
    def _write_idempotency(conn, record, now):
        if record is not None:
            conn.execute(
                "INSERT INTO idempotency_keys(scope, key, request_hash, status_code, response_body, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (*record, now),
            )

    @staticmethod
    def _assert_new_idempotency(conn: sqlite3.Connection, record: tuple | None) -> None:
        if record is not None and conn.execute(
            "SELECT 1 FROM idempotency_keys WHERE scope = ? AND key = ?", record[:2],
        ).fetchone():
            raise IdempotencyRecorded

    def get_idempotent(self, scope: str, key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT request_hash, status_code, response_body FROM idempotency_keys WHERE scope = ? AND key = ?",
                (scope, key),
            ).fetchone()
        return dict(row) if row else None

    def put_idempotent(self, scope: str, key: str, request_hash: str, status_code: int, body: str) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO idempotency_keys(scope, key, request_hash, status_code, response_body, created_at)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT(scope, key) DO NOTHING",
                (scope, key, request_hash, status_code, body, utcnow()),
            )

    def list_events(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT action, payload, decision_code, request_id, created_at FROM discussion_events"
                " WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [
            {
                "action": row["action"],
                "payload": json.loads(row["payload"]) if row["payload"] else None,
                "decision_code": row["decision_code"],
                "request_id": row["request_id"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
