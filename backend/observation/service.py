"""Run 归属校验与观测读模型的组装。"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import quote

from backend.discussions.errors import ApiError
from backend.platform.contracts import RunRegistration, timestamp

from .client import ObservatoryClient
from . import native
from backend.execution import journal

RUN_PAGE = "observation.run-list/v1"
EVENT_PAGE = "observation.run-events/v1"

_SUMMARY_FIELDS = ("status", "profile_id", "created_at", "started_at", "ended_at",
                   "correlation_id", "snapshot_seq", "progress", "counters")


def binding_state(link: dict, run: dict | None) -> str:
    if not run:
        return "pending"
    plan_id, plan_hash = run.get("plan_revision_id"), run.get("plan_hash")
    if ((plan_id and plan_id != link["plan_revision_id"])
            or (isinstance(plan_hash, str) and plan_hash
                and plan_hash.removeprefix("sha256:") != link["plan_hash"])):
        return "mismatch"
    if not plan_id or not isinstance(plan_hash, str) or not plan_hash:
        return "pending"
    return "verified"


class ObservationService:
    def __init__(self, store, projects, execution, client: ObservatoryClient | None = None) -> None:
        self.store = store
        self.projects = projects
        self.execution = execution
        self.client = client or ObservatoryClient()

    # 归属 ---------------------------------------------------------------

    def _link(self, conn, project_id: str, run_id: str) -> dict:
        row = conn.execute(
            """SELECT r.id AS run_id, r.plan_revision_id, p.spec_revision_id, p.plan_hash,
                      s.revision AS spec_revision
                 FROM run_refs AS r
                 JOIN plan_revision_refs AS p ON p.project_id = r.project_id AND p.id = r.plan_revision_id
                 LEFT JOIN project_spec_revisions AS s
                        ON s.project_id = p.project_id AND s.id = p.spec_revision_id
                WHERE r.project_id = ? AND r.id = ?""",
            (project_id, run_id),
        ).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "这个项目没有登记此运行", status=404)
        return {"project_id": project_id, "run_id": row["run_id"],
                "plan_revision_id": row["plan_revision_id"], "plan_hash": row["plan_hash"],
                "spec_revision_id": row["spec_revision_id"], "spec_revision": row["spec_revision"]}

    def _item(self, link: dict, summary: dict | None, *, is_native: bool = False) -> dict:
        binding = binding_state(link, summary)
        item = {**link, "observed": binding == "verified", "binding_status": binding,
                "source": summary.get("source") if summary else None,
                "mode": summary.get("mode") if summary else None}
        for field in _SUMMARY_FIELDS:
            item[field] = summary.get(field) if binding == "verified" else None
        if binding == "verified" and is_native:
            item["native"] = True
        return item

    def _projection(self, project_id, run_id, at_seq=None, *, compare_snapshot=False):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.projects.require_in(conn, project_id)
            link = self._link(conn, project_id, run_id)
            run = conn.execute("SELECT * FROM execution_runs WHERE id=? AND project_id=?", (run_id, project_id)).fetchone()
            return link, native.read_projection(conn, run, at_seq, compare_snapshot=compare_snapshot) if run else None

    # 读操作 -------------------------------------------------------------

    def list_runs(self, project_id: str, limit: int = 50, after: int = 0) -> dict:
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.projects.require_in(conn, project_id)
            rows = conn.execute(
                """SELECT r.rowid AS cursor_id, r.id AS run_id, r.plan_revision_id, p.spec_revision_id, p.plan_hash,
                          s.revision AS spec_revision
                     FROM run_refs AS r
                     JOIN plan_revision_refs AS p ON p.project_id = r.project_id AND p.id = r.plan_revision_id
                     LEFT JOIN project_spec_revisions AS s
                            ON s.project_id = p.project_id AND s.id = p.spec_revision_id
                    WHERE r.project_id = ? AND r.rowid < CASE WHEN ? = 0 THEN 9223372036854775807 ELSE ? END
                    ORDER BY r.rowid DESC LIMIT ?""",
                (project_id, after, after, limit + 1),
            ).fetchall()
            native_summaries = {}
            for row in rows[:limit]:
                run = conn.execute("SELECT * FROM execution_runs WHERE id=? AND project_id=?",
                                   (row["run_id"], project_id)).fetchone()
                if run:
                    projected = native.read_projection(conn, run)
                    snapshot = projected.snapshot()
                    native_summaries[run["id"]] = {**snapshot["run"], "counters": snapshot["counters"]}
        has_more = len(rows) > limit
        rows = rows[:limit]
        links = [{"project_id": project_id, "run_id": row["run_id"], "plan_revision_id": row["plan_revision_id"],
                  "plan_hash": row["plan_hash"], "spec_revision_id": row["spec_revision_id"],
                  "spec_revision": row["spec_revision"], "cursor_id": row["cursor_id"]} for row in rows]
        if not links:
            return {"schema_version": RUN_PAGE, "project_id": project_id, "observatory": "unchecked", "items": [],
                    "next_cursor": after, "has_more": False}
        status, summaries = "ok", dict(native_summaries)
        if any(link["run_id"] not in native_summaries for link in links):
            try:
                for item in self.client.list_runs():
                    if isinstance(item.get("id"), str):
                        summaries.setdefault(item["id"], item)
            except ApiError as error:
                if error.code != "OBSERVATORY_UNAVAILABLE":
                    raise
                status = "unavailable"
        items = [self._item({key: value for key, value in link.items() if key != "cursor_id"},
                            summaries.get(link["run_id"]), is_native=link["run_id"] in native_summaries)
                 for link in links]
        cursor = int(rows[-1]["cursor_id"]) if rows else after
        return {"schema_version": RUN_PAGE, "project_id": project_id, "observatory": status, "items": items,
                "next_cursor": cursor, "has_more": has_more}

    def snapshot(self, project_id: str, run_id: str, at_seq: int | None = None) -> dict:
        link, projected = self._projection(project_id, run_id, at_seq)
        if projected is not None:
            return {**projected.snapshot(), "link": link}
        return self._external_snapshot(link, at_seq)

    def _external_snapshot(self, link: dict, at_seq: int | None = None) -> dict:
        run_id = link["run_id"]
        snapshot = self.client.snapshot(quote(run_id, safe=""), at_seq)
        run = snapshot.get("run") if isinstance(snapshot, dict) else None
        if not isinstance(run, dict) or run.get("id") != run_id or type(run.get("snapshot_seq")) is not int:
            raise ApiError("INTERNAL_ERROR", "观测服务返回的快照不符合契约", status=502)
        if binding_state(link, run) != "verified":
            raise ApiError("REVISION_CONFLICT", "运行的计划版本或摘要与项目冻结计划不一致，或尚未提供可校验的绑定。")
        if at_seq is not None and run["snapshot_seq"] > at_seq:
            raise ApiError("INTERNAL_ERROR", "观测服务返回了超出回放位置的快照", status=502)
        if at_seq is not None and at_seq > run["snapshot_seq"]:
            raise ApiError("VALIDATION_FAILED", "回放序号超出当前运行范围", status=422)
        snapshot["link"] = link
        snapshot["at_seq"] = run["snapshot_seq"] if at_seq is not None else None
        return snapshot

    def events(self, project_id: str, run_id: str, after_seq: int = 0, limit: int = 200) -> dict:
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.projects.require_in(conn, project_id)
            link = self._link(conn, project_id, run_id)
            run = conn.execute("SELECT seq FROM execution_runs WHERE id=? AND project_id=?", (run_id, project_id)).fetchone()
            if run and after_seq > run["seq"]:
                raise ApiError("INVALID_EVENT_CURSOR", "事件游标超出该运行的范围", status=422)
            events = journal.events(conn, run_id, after_seq, limit + 1) if run else None
        if events is None:
            self._external_snapshot(link)
            raw = self.client.events(quote(run_id, safe=""), after_seq, limit + 1)
        else:
            raw = [native.format_event(event) for event in events]
        previous_seq = after_seq
        seen_ids: set[str] = set()
        for event in raw:
            seq = event.get("seq")
            event_id = event.get("event_id")
            if (event.get("run_id") != run_id or type(seq) is not int or seq != previous_seq + 1
                    or not isinstance(event_id, str) or event_id in seen_ids):
                raise ApiError("INTERNAL_ERROR", "观测服务返回的事件序列不符合契约", status=502)
            previous_seq = seq
            seen_ids.add(event_id)
        items = raw[:limit]
        cursor = items[-1].get("seq") if items else after_seq
        return {"schema_version": EVENT_PAGE, "project_id": project_id, "run_id": run_id,
                "after_seq": after_seq, "items": items,
                "next_cursor": int(cursor) if isinstance(cursor, int) else after_seq,
                "has_more": len(raw) > limit}

    def report(self, project_id: str, run_id: str) -> dict:
        link, projected = self._projection(project_id, run_id)
        if projected is not None:
            return {**projected.report(), "link": link}
        self._external_snapshot(link)
        report = self.client.report(quote(run_id, safe=""))
        if not isinstance(report, dict) or report.get("run_id") != run_id:
            raise ApiError("INTERNAL_ERROR", "观测服务返回的复盘不符合契约", status=502)
        return {**report, "link": link}

    def evidence(self, project_id: str, run_id: str, at_seq: int | None = None) -> dict:
        link, projected = self._projection(project_id, run_id, at_seq, compare_snapshot=True)
        if projected is not None:
            return {**projected.evidence(), "link": link}
        snapshot = self._external_snapshot(link, at_seq)
        bundle = self.client.evidence(quote(run_id, safe=""), at_seq)
        evidence = bundle.get("evidence") if isinstance(bundle, dict) else None
        if (not isinstance(bundle, dict) or bundle.get("run_id") != run_id
                or not isinstance(evidence, dict) or (at_seq is not None and bundle.get("at_seq") != snapshot["at_seq"])):
            raise ApiError("INTERNAL_ERROR", "观测服务返回的证据不符合契约", status=502)
        return {"schema_version": "observation.run-evidence/v1", "run_id": run_id,
                "at_seq": bundle.get("at_seq"), "generated_at": bundle.get("generated_at"),
                "evidence": evidence, "link": link}

    # 写操作 -------------------------------------------------------------

    def register(self, project_id: str, run_id, plan_revision_id, idempotency_key: str,
                 request_id: str | None = None) -> dict:
        """登记冻结计划与真实 Run 的引用；观测侧是否有数据不影响登记结果。"""
        registration = RunRegistration(id=run_id, project_id=project_id, plan_revision_id=plan_revision_id)
        normalized = registration.model_dump(mode="json")
        request_hash = hashlib.sha256(json.dumps(
            normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        scope = f"POST /api/v1/projects/{project_id}/runs"
        with self.store.connect() as conn:
            self.projects.require_in(conn, project_id)
            existing = conn.execute(
                "SELECT request_hash, response_body FROM idempotency_keys WHERE scope=? AND key=?",
                (scope, idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "同一 Idempotency-Key 携带了不同请求体", status=409)
                self._link(conn, project_id, str(run_id))
                return json.loads(existing["response_body"])
            plan = conn.execute(
                "SELECT id AS plan_revision_id, plan_hash FROM plan_revision_refs WHERE project_id=? AND id=?",
                (project_id, str(plan_revision_id)),
            ).fetchone()
            if plan is None:
                raise ApiError("NOT_FOUND", "找不到同一项目内的冻结计划", status=404)

        summary = None
        try:
            summary = next((item for item in self.client.list_runs() if item.get("id") == str(run_id)), None)
        except ApiError as error:
            if error.code != "OBSERVATORY_UNAVAILABLE":
                raise
        if binding_state(dict(plan), summary) == "mismatch":
            raise ApiError("REVISION_CONFLICT", "运行的计划版本或摘要与项目冻结计划不一致。")

        with self.store._write() as conn:
            self.projects.require_in(conn, project_id)
            existing = conn.execute(
                "SELECT request_hash, response_body FROM idempotency_keys WHERE scope=? AND key=?",
                (scope, idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "同一 Idempotency-Key 携带了不同请求体", status=409)
                self._link(conn, project_id, str(run_id))
                return json.loads(existing["response_body"])
            else:
                saved = self.execution.register_in(conn, registration, request_id)
                link = self._link(conn, project_id, str(run_id))
                body = {**self._item(link, summary), "registered": True,
                        "plan_revision_id": saved["plan_revision_id"]}
                response = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                conn.execute(
                    "INSERT INTO idempotency_keys(scope,key,request_hash,status_code,response_body,created_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (scope, idempotency_key, request_hash, 201, response, timestamp()),
                )
        return body
