import json
from datetime import datetime
from pathlib import Path

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.services import append_event
from spec_handoff import content_hash
from .se_contracts import sha256_hex

ACTIVE = ("QUEUED", "RUNNING")
QUEUE_CAPACITY = 10
# 版本号必须递增且只追加：已发布的迁移文件不得修改
MIGRATIONS = ((2, "schema_v2.sql"), (3, "schema_v3.sql"), (4, "schema_v4.sql"),
              (5, "schema_v5.sql"), (6, "schema_v6.sql"), (7, "schema_v7.sql"))
PLAN_CONTENT_FIELDS = ("spec_revision_id", "spec_hash", "proposal", "derivation",
                       "confirmed_assumption_ids", "mode")


def plan_content_hash(plan):
    content = {key: plan[key] for key in PLAN_CONTENT_FIELDS}
    if "planning_context" in plan:
        content["planning_context"] = plan["planning_context"]
    if "staged_plan" in plan:
        content["staged_plan"] = plan["staged_plan"]
    if "incremental_review" in plan:
        content["incremental_review"] = plan["incremental_review"]
    return sha256_hex(content)


def _staged_tasks_match(draft_proposal, outcome_proposal):
    """确认假设或清空阻塞问题不改变任务结构与工作包归属，其余修改仍需与运行结果完全一致。"""
    def normalize(proposal):
        return {**proposal, "blocking_questions": [],
                "tasks": [{**task, "assumptions": []} for task in proposal["tasks"]]}
    return outcome_proposal is not None and normalize(draft_proposal) == normalize(outcome_proposal)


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
            for version, name in MIGRATIONS:
                self._migrate_to(conn, version, name)

    @staticmethod
    def _migrate_to(conn, version, name):
        if conn.execute("SELECT 1 FROM planning_schema_versions WHERE version=?", (version,)).fetchone():
            return
        migration = Path(__file__).with_name(name).read_text(encoding="utf-8")
        for stmt in migration.split(";"):
            if stmt.strip():
                conn.execute(stmt)
        conn.execute("INSERT INTO planning_schema_versions VALUES (?, ?)", (version, timestamp()))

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
        result["planning_context"] = json.loads(result.pop("context_json") or "null")
        result["result"] = json.loads(result.pop("result_json") or "null")
        if incremental := json.loads(result.pop("incremental_json") or "null"):
            result["incremental"] = incremental
        if state := json.loads(result.pop("stage_state_json") or "null"):
            result["stage_progress"] = {
                "revision": state["revision"], "phase": state["phase"],
                "blueprint": state["blueprint"], "completed_packages": list(state["modules"]),
                "active_units": state["running"] if result["status"] == "RUNNING" else [],
                "attempts": len(state["attempts"]),
                "accounted_tokens": sum(item["accounted_tokens"] for item in state["attempts"]),
                "failure": state.get("failure"),
            }
        return result

    def get(self, pid, rid):
        with self.store.connect() as conn:
            return self._view(self._row(conn, pid, rid))

    def list(self, pid, limit):
        with self.store.connect() as conn:
            self.projects.require_in(conn, pid)
            return [self._view(row) for row in conn.execute(
                "SELECT * FROM planning_jobs WHERE project_id=? ORDER BY created_at DESC,id DESC LIMIT ?", (pid, limit))]

    def activity(self, pid, rid, after, limit):
        with self.store.connect() as conn:
            self._row(conn, pid, rid)
            rows = conn.execute("""SELECT seq,envelope_json FROM platform_events
                WHERE project_id=? AND seq>? AND json_extract(envelope_json,'$.source')='planning'
                    AND json_extract(envelope_json,'$.payload.run_id')=?
                    AND json_extract(envelope_json,'$.event_type') IN
                        ('planning.queued','planning.started','planning.stage','planning.finished')
                ORDER BY seq LIMIT ?""", (pid, after, rid, limit + 1)).fetchall()
        page = rows[:limit]
        return {"items": [json.loads(row["envelope_json"]) for row in page],
                "next_cursor": page[-1]["seq"] if page else after, "has_more": len(rows) > limit}

    def enqueue(self, project_id, spec, mode, fixture_id, config, key, request_id, *, context=None,
                retry_of=None, strategy="DIRECT", requested_strategy="auto", incremental=None):

        payload = {"project_id": project_id, "spec_revision_id": spec["id"], "spec_hash": spec["content_hash"],
                   "mode": mode, "fixture_id": fixture_id, "config_json": config.to_json(), "retry_of": retry_of}
        intent = {**{name: value for name, value in payload.items() if name != "config_json"},
                  "granularity": config.granularity.value}
        if config.planning_constraints:
            intent["constraints"] = config.planning_constraints
        if requested_strategy != "auto":
            intent["strategy"] = requested_strategy
        if incremental:
            intent["incremental"] = incremental
        digest = sha256_hex(intent)
        with self.store._write() as conn:
            previous = conn.execute(
                "SELECT * FROM planning_jobs WHERE project_id=? AND command_key=?", (project_id, key)).fetchone()
            if previous:
                if previous["request_hash"] != digest:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "幂等键已用于其他规划请求")
                return self._view(previous)
            if self.projects.require_in(conn, project_id)["archived_at"]:
                raise ApiError("REVISION_CONFLICT", "请先恢复归档项目")
            if incremental:
                self._guard_increment_in(conn, project_id, mode, spec["id"], spec["content_hash"], incremental)
            prior = self._row(conn, project_id, retry_of) if retry_of else None
            if prior and prior["status"] not in ("FAILED", "CANCELED"):
                raise ApiError("REVISION_CONFLICT", "仅失败或已取消运行可重试")
            if prior and prior["strategy"] == "STAGED" and conn.execute(
                "SELECT 1 FROM planning_jobs WHERE project_id=? AND retry_of=?", (project_id, retry_of)
            ).fetchone():
                raise ApiError("REVISION_CONFLICT", "此分阶段运行已有后续重试，请从最新运行恢复")
            if conn.execute("SELECT count(*) FROM planning_jobs WHERE status IN ('QUEUED','RUNNING')").fetchone()[0] >= QUEUE_CAPACITY:
                raise ApiError("QUEUE_FULL", "规划队列已满")
            job = {**payload, "id": new_id(), "status": "QUEUED", "command_key": key, "request_hash": digest,
                   "request_id": request_id, "created_at": timestamp(),
                   "context_json": json.dumps(context, ensure_ascii=False) if context else None,
                   "incremental_json": json.dumps(incremental, ensure_ascii=False) if incremental else None,
                   "strategy": prior["strategy"] if prior else strategy,
                   "stage_state_json": prior["stage_state_json"] if prior else None}
            conn.execute("""INSERT INTO planning_jobs(id,project_id,spec_revision_id,spec_hash,mode,fixture_id,
                            config_json,status,command_key,request_hash,request_id,retry_of,created_at,context_json,
                            strategy,stage_state_json,incremental_json)
                            VALUES (:id,:project_id,:spec_revision_id,:spec_hash,:mode,:fixture_id,
                            :config_json,:status,:command_key,:request_hash,:request_id,:retry_of,:created_at,:context_json,
                            :strategy,:stage_state_json,:incremental_json)""", job)
            append_event(conn, project_id, "planning", "planning.queued",
                         {"run_id": job["id"], "spec_revision_id": spec["id"], "mode": mode, "retry_of": retry_of}, request_id)
            return self._view(self._row(conn, project_id, job["id"]))

    def _guard_increment_in(self, conn, pid, mode, spec_id, spec_hash, incremental):
        latest = conn.execute("""SELECT id,content_hash FROM project_spec_revisions
                                 WHERE project_id=? ORDER BY revision DESC LIMIT 1""", (pid,)).fetchone()
        parent = conn.execute("""SELECT f.id,f.plan_json,r.plan_hash,r.spec_revision_id FROM planning_frozen_revisions f
                                 JOIN plan_revision_refs r ON r.project_id=f.project_id AND r.id=f.id
                                 WHERE f.project_id=? AND f.mode=? ORDER BY f.revision DESC LIMIT 1""", (pid, mode)).fetchone()
        if (not latest or (latest["id"], latest["content_hash"]) != (spec_id, spec_hash)
                or not parent or parent["id"] != incremental["parent_plan_id"]
                or self.projects.require_in(conn, pid)["archived_at"]):
            raise ApiError("REVISION_CONFLICT", "签收规格或基准计划已更新，请重新分析影响")
        plan = json.loads(parent["plan_json"])
        if (plan["id"] != parent["id"] or plan["project_id"] != pid or plan["mode"] != mode
                or plan["spec_revision_id"] != parent["spec_revision_id"] or plan["plan_hash"] != parent["plan_hash"]
                or plan["plan_hash"] != incremental["parent_plan_hash"] or plan_content_hash(plan) != plan["plan_hash"]):
            raise ApiError("REVISION_CONFLICT", "冻结基准计划摘要不一致")
        return plan

    def incremental_parent(self, run):
        with self.store.connect() as conn:
            return self._guard_increment_in(conn, run["project_id"], run["mode"], run["spec_revision_id"],
                                            run["spec_hash"], run["incremental"])

    def stages(self, pid, rid):
        with self.store.connect() as conn:
            return json.loads(self._row(conn, pid, rid)["stage_state_json"] or "null")

    def checkpoint(self, pid, rid, expected, state, unit, event):
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            if row["status"] != "RUNNING":
                return False
            previous = json.loads(row["stage_state_json"] or "null")
            if (previous or {}).get("revision", 0) != expected:
                raise ApiError("REVISION_CONFLICT", "阶段检查点版本已变化", status=409)
            conn.execute("UPDATE planning_jobs SET stage_state_json=? WHERE project_id=? AND id=?",
                         (json.dumps(state, ensure_ascii=False), pid, rid))
            if event:
                append_event(conn, pid, "planning", "planning.stage", {
                    "run_id": rid, "phase": state["phase"], "unit": unit, "state": event,
                    "revision": state["revision"], "completed_package_count": len(state["modules"]),
                }, row["request_id"])
            return True

    @staticmethod
    def flag_stale(conn, signed, request_id):
        previous = conn.execute("SELECT id FROM project_spec_revisions WHERE project_id=? AND revision=?",
                                (signed["project_id"], signed["revision"] - 1)).fetchone()
        if not previous:
            return
        rows = conn.execute("""SELECT f.id FROM planning_frozen_revisions f JOIN plan_revision_refs p ON p.id=f.id
                              WHERE f.project_id=? AND p.spec_revision_id=?""",
                            (signed["project_id"], previous["id"]))
        for row in rows:
            append_event(conn, signed["project_id"], "planning", "planning.stale",
                         {"plan_revision_id": row["id"], "previous_spec_revision_id": previous["id"],
                          "spec_revision_id": signed["id"]}, request_id)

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
            append_event(conn, pid, "planning", "planning.started", {"run_id": rid, "spec_revision_id": row["spec_revision_id"]}, row["request_id"])
            return self._view(self._row(conn, pid, rid))

    @staticmethod
    def _finish(conn, row, status, result, request_id):
        now = timestamp()
        elapsed = _elapsed_ms(row["started_at"], now)
        conn.execute("UPDATE planning_jobs SET status=?,finished_at=?,result_json=? WHERE id=?",
                     (status, now, json.dumps({**result, "elapsed_ms": elapsed}, ensure_ascii=False), row["id"]))
        summary = {"run_id": row["id"], "spec_revision_id": row["spec_revision_id"], "status": status, "elapsed_ms": elapsed,
                   "attempt_count": len(result.get("attempts", [])), "error_code": (result.get("error") or {}).get("code"),
                   "attempts": [{name: item[name] for name in ("index", "elapsed_ms", "finish_reason", "error_code")}
                                for item in result.get("attempts", [])]}
        append_event(conn, row["project_id"], "planning", "planning.finished", summary, request_id)

    def finish(self, pid, rid, status, result):
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            if row["status"] == "RUNNING":
                if status in ("SUCCEEDED", "NEEDS_INPUT") and row["incremental_json"]:
                    try:
                        self._guard_increment_in(conn, pid, row["mode"], row["spec_revision_id"], row["spec_hash"],
                                                 json.loads(row["incremental_json"]))
                    except ApiError as error:
                        status, result = "FAILED", {"error": {"code": error.code, "message": error.message},
                                                    "usage": result.get("usage")}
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

    def get_plan(self, pid, plan_id):
        with self.store.connect() as conn:
            row = conn.execute("SELECT plan_json FROM planning_frozen_revisions WHERE project_id=? AND id=?",
                               (pid, plan_id)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "找不到项目冻结计划")
            return json.loads(row["plan_json"])

    @staticmethod
    def plan_source_in(conn, pid, plan_id, spec_id=None):
        row = conn.execute("""SELECT p.plan_json, p.revision, p.mode, r.plan_hash, r.spec_revision_id AS registered_spec_id,
                                     s.content_hash, s.content_json
                              FROM planning_frozen_revisions p
                              JOIN plan_revision_refs r ON r.project_id=p.project_id AND r.id=p.id
                              JOIN project_spec_revisions s ON s.project_id=r.project_id AND s.id=r.spec_revision_id
                              WHERE p.project_id=? AND p.id=?""", (pid, plan_id)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到项目冻结计划")
        plan = json.loads(row["plan_json"])
        content = json.loads(row["content_json"])
        state = PlanningRepository.version_state(conn, {
            "project_id": pid, "revision": row["revision"], "mode": row["mode"],
            "spec_revision_id": row["registered_spec_id"],
        })
        state["source_matches"] = (
            plan.get("project_id") == pid and plan.get("id") == plan_id
            and plan.get("revision") == row["revision"] and plan.get("mode") == row["mode"]
            and plan.get("spec_revision_id") == row["registered_spec_id"]
            and (spec_id is None or spec_id == row["registered_spec_id"])
            and plan.get("spec_hash") == row["content_hash"] == content_hash(content)
            and all(field in plan for field in PLAN_CONTENT_FIELDS)
            and plan.get("plan_hash") == row["plan_hash"] == plan_content_hash(plan)
        )
        state["mode"] = row["mode"]
        state["plan_valid"] = (plan.get("derivation") or {}).get("validation_report", {}).get("valid") is True
        return plan, content, state

    def require_verified_plan(self, conn, pid, plan_id):
        self.projects.require_in(conn, pid)
        plan, _, state = self.plan_source_in(conn, pid, plan_id)
        if not state["source_matches"]:
            raise ApiError("REVISION_CONFLICT", "冻结计划与签收规格的来源或摘要不一致")
        return plan, state

    @staticmethod
    def version_state(conn, plan):
        pid = plan["project_id"]
        latest = conn.execute("SELECT id FROM project_spec_revisions WHERE project_id=? ORDER BY revision DESC LIMIT 1",
                              (pid,)).fetchone()
        head = conn.execute("SELECT MAX(revision) FROM planning_frozen_revisions WHERE project_id=? AND mode=?",
                            (pid, plan["mode"])).fetchone()[0]
        return {"stale": latest is None or latest["id"] != plan["spec_revision_id"],
                "superseded": head != plan["revision"]}

    def freeze(self, pid, rid, expected, assumptions, derivation, request_id, *, draft=None, expected_draft=None,
               incremental_review=None):
        payload = {"expected_revision": expected, "confirmed_assumption_ids": assumptions}
        if draft:
            payload["expected_draft_revision"] = expected_draft
        if incremental_review:
            payload["diff_hash"] = incremental_review["diff_hash"]
        command_hash = sha256_hex(payload)
        with self.store._write() as conn:
            row = self._row(conn, pid, rid)
            if draft:
                existing = conn.execute("SELECT * FROM planning_frozen_revisions WHERE project_id=? AND draft_id=?",
                                        (pid, draft["id"])).fetchone()
            else:
                existing = conn.execute("SELECT * FROM planning_frozen_revisions WHERE run_id=? AND draft_id IS NULL",
                                        (rid,)).fetchone()
            if existing:
                if existing["apply_hash"] != command_hash:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "此候选已使用不同的审核参数应用")
                return json.loads(existing["plan_json"])
            latest = conn.execute("SELECT id,content_hash FROM project_spec_revisions WHERE project_id=? ORDER BY revision DESC LIMIT 1",
                                  (pid,)).fetchone()
            if (latest is None or tuple(latest) != (row["spec_revision_id"], row["spec_hash"])
                    or self.projects.require_in(conn, pid)["archived_at"]):
                raise ApiError("REVISION_CONFLICT", "输入规格已过期，请使用最新签收版本重新规划")
            if row["incremental_json"] and (not draft or draft["origin"].startswith("run:")):
                incremental = json.loads(row["incremental_json"])
                if not draft or not incremental_review or draft["parent_plan_id"] != incremental["parent_plan_id"]:
                    raise ApiError("RESULT_NOT_READY", "增量候选必须在审核草稿中确认版本差异", status=409)
                self._guard_increment_in(conn, pid, row["mode"], row["spec_revision_id"], row["spec_hash"], incremental)
            if draft:
                saved = conn.execute("SELECT revision FROM planning_drafts WHERE project_id=? AND id=?",
                                     (pid, draft["id"])).fetchone()
                if not saved or saved["revision"] != expected_draft or draft["revision"] != expected_draft:
                    raise ApiError("REVISION_CONFLICT", "草稿版本已改变，请重新审核")
            elif row["status"] != "SUCCEEDED":
                raise ApiError("RESULT_NOT_READY", "仅已通过校验的候选可应用", status=409)
            head = conn.execute("SELECT COALESCE(MAX(revision),0) FROM planning_frozen_revisions WHERE project_id=? AND mode=?",
                                (pid, row["mode"])).fetchone()[0]
            if head != expected:
                raise ApiError("REVISION_CONFLICT", "已冻结计划发生变化，请先重新审核当前版本",
                               detail={"current_revision": head})
            outcome = json.loads(row["result_json"])
            plan = {"id": new_id(), "project_id": pid, "run_id": rid, "mode": row["mode"], "revision": head + 1,
                    "spec_revision_id": row["spec_revision_id"], "spec_hash": row["spec_hash"],
                    "proposal": draft["proposal"] if draft else outcome["proposal"], "derivation": derivation,
                    "confirmed_assumption_ids": assumptions, "created_at": timestamp()}
            if row["context_json"]:
                plan["planning_context"] = json.loads(row["context_json"])
            if outcome.get("staged_plan") and _staged_tasks_match(plan["proposal"], outcome.get("proposal")):
                plan["staged_plan"] = outcome["staged_plan"]
            if incremental_review:
                plan["incremental_review"] = incremental_review
            plan["plan_hash"] = plan_content_hash(plan)
            self.plan_refs.register_in(conn, {name: plan[name] for name in (
                "id", "project_id", "spec_revision_id", "plan_hash")}, request_id)
            if draft:
                plan.update(draft_id=draft["id"], draft_revision=expected_draft, parent_plan_id=draft["parent_plan_id"])
            conn.execute("INSERT INTO planning_frozen_revisions VALUES (?,?,?,?,?,?,?,?)",
                         (plan["id"], pid, rid, row["mode"], head + 1, command_hash,
                          json.dumps(plan, ensure_ascii=False), draft["id"] if draft else None))
            if draft:
                conn.execute("""INSERT INTO planning_layouts(project_id,subject_id,revision,layout_json)
                    SELECT project_id,?,1,layout_json FROM planning_layouts WHERE project_id=? AND subject_id=?""",
                             (plan["id"], pid, draft["id"]))
            append_event(conn, pid, "planning", "planning.frozen",
                         {"run_id": rid, "plan_revision_id": plan["id"], "spec_revision_id": plan["spec_revision_id"],
                          "draft_id": plan.get("draft_id"), "input_hash": derivation["input_hash"]}, request_id)
            append_event(conn, pid, "planning", "planning.applied",
                         {"run_id": rid, "plan_revision_id": plan["id"], "revision": head + 1, "mode": row["mode"]}, request_id)
            return plan
