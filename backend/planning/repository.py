import json
from datetime import datetime
from pathlib import Path

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.services import append_event
from .se_contracts import sha256_hex

ACTIVE = ("QUEUED", "RUNNING")
QUEUE_CAPACITY = 10


def _elapsed_ms(started_at, finished_at):
    if started_at is None:
        return 0
    return max(0, int((datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds() * 1000))


class PlanningRepository:
    def __init__(self, store, projects, plan_refs):
        self.store, self.projects, self.plan_refs = store, projects, plan_refs

    def migrate(self):
        sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        with self.store._write() as conn:
            for stmt in sql.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute("INSERT OR IGNORE INTO planning_schema_versions VALUES (1, ?)", (timestamp(),))

    @staticmethod
    def _row(conn, pid, rid):
        row = conn.execute("SELECT * FROM planning_jobs WHERE project_id=? AND id=?", (pid, rid)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到项目规划运行")
        return row

    @staticmethod
    def _view(row):
        result = dict(row)
        for name in ("command_key", "request_hash", "request_id"):
            result.pop(name)
        result["config"] = json.loads(result.pop("config_json"))
        result["result"] = json.loads(result.pop("result_json") or "null")
        return result

    def get(self, pid, rid):
        with self.store.connect() as conn:
            return self._view(self._row(conn, pid, rid))

    def list(self, pid, limit):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            return [self._view(row) for row in conn.execute(
                "SELECT * FROM planning_jobs WHERE project_id=? ORDER BY created_at DESC,id DESC LIMIT ?", (pid, limit))]

    def enqueue(self, project_id, spec, mode, fixture_id, config, key, request_id, retry_of=None):
        payload = {"project_id": project_id, "spec_revision_id": spec["id"], "spec_hash": spec["content_hash"],
                   "mode": mode, "fixture_id": fixture_id, "config_json": config.to_json(), "retry_of": retry_of}
        digest = sha256_hex({**{name: value for name, value in payload.items() if name != "config_json"},
                             "granularity": config.granularity.value})
        with self.store._write() as conn:
            previous = conn.execute(
                "SELECT * FROM planning_jobs WHERE project_id=? AND command_key=?", (project_id, key)).fetchone()
            if previous:
                if previous["request_hash"] != digest:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "幂等键已用于其他规划请求")
                return self._view(previous)
            if retry_of and self._row(conn, project_id, retry_of)["status"] not in ("FAILED", "CANCELED"):
                raise ApiError("REVISION_CONFLICT", "仅失败或已取消运行可重试")
            if conn.execute("SELECT count(*) FROM planning_jobs WHERE status IN ('QUEUED','RUNNING')").fetchone()[0] >= QUEUE_CAPACITY:
                raise ApiError("QUEUE_FULL", "规划队列已满")
            job = {**payload, "id": new_id(), "status": "QUEUED", "command_key": key, "request_hash": digest,
                   "request_id": request_id, "created_at": timestamp()}
            conn.execute("""INSERT INTO planning_jobs(id,project_id,spec_revision_id,spec_hash,mode,fixture_id,
                            config_json,status,command_key,request_hash,request_id,retry_of,created_at)
                            VALUES (:id,:project_id,:spec_revision_id,:spec_hash,:mode,:fixture_id,
                            :config_json,:status,:command_key,:request_hash,:request_id,:retry_of,:created_at)""", job)
            append_event(conn, project_id, "planning", "planning.queued",
                         {"run_id": job["id"], "spec_revision_id": spec["id"], "mode": mode, "retry_of": retry_of}, request_id)
            return self._view(self._row(conn, project_id, job["id"]))

    def ready(self):
        with self.store.connect() as conn:
            return [(row["project_id"], row["id"]) for row in conn.execute(
                "SELECT project_id,id FROM planning_jobs WHERE status='QUEUED' ORDER BY created_at,id LIMIT ?",
                (QUEUE_CAPACITY,))]

    def claim(self, pid, rid):
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            if row["status"] != "QUEUED":
                return None
            conn.execute("UPDATE planning_jobs SET status='RUNNING',started_at=? WHERE id=?", (timestamp(), rid))
            append_event(conn, pid, "planning", "planning.started", {"run_id": rid}, row["request_id"])
            return self._view(self._row(conn, pid, rid))

    @staticmethod
    def _finish(conn, row, status, result, request_id):
        now = timestamp()
        elapsed = _elapsed_ms(row["started_at"], now)
        conn.execute("UPDATE planning_jobs SET status=?,finished_at=?,result_json=? WHERE id=?",
                     (status, now, json.dumps({**result, "elapsed_ms": elapsed}, ensure_ascii=False), row["id"]))
        summary = {"run_id": row["id"], "status": status, "elapsed_ms": elapsed,
                   "attempt_count": len(result.get("attempts", [])), "error_code": (result.get("error") or {}).get("code"),
                   "attempts": [{name: item[name] for name in ("index", "elapsed_ms", "finish_reason", "error_code")}
                                for item in result.get("attempts", [])]}
        append_event(conn, row["project_id"], "planning", "planning.finished", summary, request_id)

    def finish(self, pid, rid, status, result):
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            if row["status"] == "RUNNING":
                self._finish(conn, row, status, result, row["request_id"])

    def cancel(self, pid, rid, request_id):
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            if row["status"] in ACTIVE:
                self._finish(conn, row, "CANCELED", {"error": {"code": "USER_CANCELED", "message": "规划已取消"}}, request_id)
            elif row["status"] != "CANCELED":
                raise ApiError("REVISION_CONFLICT", "此规划已结束")
            return self._view(self._row(conn, pid, rid))

    def recover(self):
        with self.store._write() as conn:
            for row in conn.execute("SELECT * FROM planning_jobs WHERE status='RUNNING'").fetchall():
                self._finish(conn, row, "FAILED", {"error": {"code": "PROCESS_INTERRUPTED", "message": "上次进程中断，可显式重试"}},
                             row["request_id"])

    def plans(self, pid, mode, limit):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            return [json.loads(row["plan_json"]) for row in conn.execute(
                "SELECT plan_json FROM planning_frozen_revisions WHERE project_id=? AND mode=? ORDER BY revision DESC LIMIT ?",
                (pid, mode, limit))]

    def freeze(self, pid, rid, expected, assumptions, derivation, request_id):
        command_hash = sha256_hex({"expected_revision": expected, "confirmed_assumption_ids": assumptions})
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            existing = conn.execute("SELECT * FROM planning_frozen_revisions WHERE run_id=?", (rid,)).fetchone()
            if existing:
                if existing["apply_hash"] != command_hash:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "此候选已使用不同的审核参数应用")
                return json.loads(existing["plan_json"])
            if row["status"] != "SUCCEEDED":
                raise ApiError("RESULT_NOT_READY", "仅已通过校验的候选可应用", status=409)
            head = conn.execute("SELECT COALESCE(MAX(revision),0) FROM planning_frozen_revisions WHERE project_id=? AND mode=?",
                                (pid, row["mode"])).fetchone()[0]
            if head != expected:
                raise ApiError("REVISION_CONFLICT", "已冻结计划发生变化，请先重新审核当前版本",
                               detail={"current_revision": head})
            plan = {"id": new_id(), "project_id": pid, "run_id": rid, "mode": row["mode"], "revision": head + 1,
                    "spec_revision_id": row["spec_revision_id"], "spec_hash": row["spec_hash"],
                    "proposal": json.loads(row["result_json"])["proposal"], "derivation": derivation,
                    "confirmed_assumption_ids": assumptions, "created_at": timestamp()}
            plan["plan_hash"] = sha256_hex({name: plan[name] for name in (
                "spec_revision_id", "spec_hash", "proposal", "derivation", "confirmed_assumption_ids", "mode")})
            self.plan_refs.register_in(conn, {name: plan[name] for name in (
                "id", "project_id", "spec_revision_id", "plan_hash")}, request_id)
            conn.execute("INSERT INTO planning_frozen_revisions VALUES (?,?,?,?,?,?,?)",
                         (plan["id"], pid, rid, row["mode"], head + 1, command_hash, json.dumps(plan, ensure_ascii=False)))
            append_event(conn, pid, "planning", "planning.applied",
                         {"run_id": rid, "plan_revision_id": plan["id"], "revision": head + 1, "mode": row["mode"]}, request_id)
            return plan
