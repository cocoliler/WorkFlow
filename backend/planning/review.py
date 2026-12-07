"""Project-scoped manual review of the same PM proposal shape used by the planner."""
import json

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.services import append_event
from .orchestration import OrchestrationLimitError, build_plan
from .repository import plan_content_hash
from .se_contracts import PlanningConfig, TaskProposal


def derive(proposal, spec, policy):
    try:
        result = build_plan(proposal.tasks, spec.content, policy).model_dump(mode="json", by_alias=True)
    except OrchestrationLimitError as error:
        raise ApiError("VALIDATION_FAILED", "依赖图超出编排上限", issues=[
            {"path": "/tasks", "message": f"上限 {error.limit}，实际 {error.actual}"},
        ]) from None
    report = result["validation_report"]
    if report["coverage"]["uncovered_ids"]:
        report["valid"] = False
        report["errors"].append({
            "code": "REQUIREMENT_COVERAGE", "path": "/tasks", "severity": "error",
            "message": "未覆盖需求：" + "、".join(report["coverage"]["uncovered_ids"]),
        })
    return result


class PlanningReview:
    def __init__(self, planning):
        self.planning = planning
        self.repo = planning.repo

    def _derive(self, run, proposal):
        return derive(proposal, self.planning._spec(run), PlanningConfig.model_validate(run["config"]).policy)

    @staticmethod
    def _draft_row(conn, pid, draft_id):
        row = conn.execute("""SELECT d.*, j.spec_revision_id, j.spec_hash, j.mode, f.id AS frozen_plan_id
            FROM planning_drafts d JOIN planning_jobs j ON j.id=d.run_id
            LEFT JOIN planning_frozen_revisions f ON f.draft_id=d.id WHERE d.project_id=? AND d.id=?""",
                           (pid, draft_id)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到项目规划草稿")
        return row

    @staticmethod
    def _view(row):
        result = dict(row)
        result["proposal"] = json.loads(result.pop("proposal_json"))
        result["derivation"] = json.loads(result.pop("derivation_json"))
        return result

    def get(self, pid, draft_id):
        with self.repo.store.connect() as conn:
            return self._view(self._draft_row(conn, pid, draft_id))

    def list(self, pid):
        with self.repo.store.connect() as conn:
            self.repo.projects.require_in(conn, pid)
            ids = conn.execute("SELECT id FROM planning_drafts WHERE project_id=? ORDER BY updated_at DESC LIMIT 30", (pid,))
            return [self._view(self._draft_row(conn, pid, row["id"])) for row in ids]

    def create(self, pid, rid, parent_plan_id, request_id):
        parent = self.repo.get_plan(pid, parent_plan_id) if parent_plan_id else None
        if parent:
            rid = parent["run_id"]
        run = self.planning.get(pid, rid)
        raw = parent["proposal"] if parent else (run["result"] or {}).get("proposal")
        if raw is None:
            raise ApiError("RESULT_NOT_READY", "规划运行尚无可编辑候选", status=409)
        proposal = TaskProposal.model_validate(raw)
        result = self._derive(run, proposal)
        origin = f"plan:{parent_plan_id}" if parent else f"run:{rid}"
        with self.repo.store._write() as conn:
            row = conn.execute("SELECT id FROM planning_drafts WHERE project_id=? AND origin=?", (pid, origin)).fetchone()
            if row:
                return self._view(self._draft_row(conn, pid, row["id"]))
            draft_id = new_id()
            conn.execute("""INSERT INTO planning_drafts
                            (id,project_id,run_id,parent_plan_id,origin,revision,proposal_json,derivation_json,updated_at)
                            VALUES (?,?,?,?,?,1,?,?,?)""",
                         (draft_id, pid, rid, parent_plan_id, origin, proposal.to_json(), json.dumps(result), timestamp()))
            if parent:
                layout = conn.execute("SELECT layout_json FROM planning_layouts WHERE project_id=? AND subject_id=?",
                                      (pid, parent_plan_id)).fetchone()
                if layout:
                    conn.execute("INSERT INTO planning_layouts VALUES (?,?,1,?)", (pid, draft_id, layout["layout_json"]))
            append_event(conn, pid, "planning", "planning.candidate_opened",
                         {"draft_id": draft_id, "run_id": rid, "spec_revision_id": run["spec_revision_id"],
                          "parent_plan_id": parent_plan_id}, request_id)
            return self._view(self._draft_row(conn, pid, draft_id))

    def save(self, pid, draft_id, expected, proposal, request_id):
        draft = self.get(pid, draft_id)
        run = self.planning.get(pid, draft["run_id"])
        derivation = self._derive(run, proposal)
        content = proposal.model_dump(mode="json", by_alias=True)
        with self.repo.store._write() as conn:
            current = self._view(self._draft_row(conn, pid, draft_id))
            if current["frozen_plan_id"]:
                raise ApiError("REVISION_CONFLICT", "冻结草稿只能从历史计划派生新草稿")
            if current["proposal"] == content and current["revision"] in (expected, expected + 1):
                return current
            if current["revision"] != expected:
                raise ApiError("REVISION_CONFLICT", "草稿已更新，请重新读取", detail={"current_revision": current["revision"]})
            conn.execute("""UPDATE planning_drafts SET revision=revision+1, proposal_json=?, derivation_json=?,
                         updated_at=? WHERE id=?""", (proposal.to_json(), json.dumps(derivation), timestamp(), draft_id))
            payload = {"draft_id": draft_id, "draft_revision": expected + 1, "spec_revision_id": run["spec_revision_id"]}
            append_event(conn, pid, "planning", "planning.tasks_changed", payload, request_id)
            append_event(conn, pid, "planning", "planning.validated",
                         {**payload, "valid": derivation["validation_report"]["valid"],
                          "input_hash": derivation["input_hash"]}, request_id)
            return self._view(self._draft_row(conn, pid, draft_id))

    def freeze(self, pid, draft_id, expected_draft, expected, assumptions, request_id):
        draft = self.get(pid, draft_id)
        run = self.planning.get(pid, draft["run_id"])
        proposal = TaskProposal.model_validate(draft["proposal"])
        roles = {item.id: (item.text, item.impact) for task in proposal.tasks for item in task.assumptions}
        if any(roles[item.id] != (item.text, item.impact) for task in proposal.tasks for item in task.assumptions):
            raise ApiError("VALIDATION_FAILED", "相同假设 ID 不能表达不同内容")
        if len(assumptions) != len(set(assumptions)) or set(assumptions) != set(proposal.low_assumption_ids):
            raise ApiError("VALIDATION_FAILED", "请确认全部低影响假设")
        result = self._derive(run, proposal)
        if not result["validation_report"]["valid"] or proposal.is_blocked or proposal.critical_assumption_ids:
            raise ApiError("RESULT_NOT_READY", "存在阻断诊断或待补充问题", status=409)
        return self.repo.freeze(pid, draft["run_id"], expected, sorted(assumptions), result, request_id,
                                draft=draft, expected_draft=expected_draft)

    def _subject(self, conn, pid, subject_id):
        plan = conn.execute("SELECT plan_json FROM planning_frozen_revisions WHERE project_id=? AND id=?",
                            (pid, subject_id)).fetchone()
        return json.loads(plan["plan_json"]) if plan else self._view(self._draft_row(conn, pid, subject_id))

    @staticmethod
    def _layout(conn, pid, subject_id):
        row = conn.execute("SELECT revision,layout_json FROM planning_layouts WHERE project_id=? AND subject_id=?",
                           (pid, subject_id)).fetchone()
        return {"revision": row["revision"], **json.loads(row["layout_json"])} if row else {
            "revision": 0, "positions": {}, "notes": [], "viewport": None,
        }

    def layout(self, pid, subject_id):
        with self.repo.store.connect() as conn:
            self._subject(conn, pid, subject_id)
            return self._layout(conn, pid, subject_id)

    def save_layout(self, pid, subject_id, expected, content):
        with self.repo.store._write() as conn:
            subject = self._subject(conn, pid, subject_id)
            task_ids = {task["task_id"] for task in subject["proposal"]["tasks"]}
            note_ids = [note["id"] for note in content["notes"]]
            if len(note_ids) != len(set(note_ids)) or set(note_ids) & task_ids or set(content["positions"]) - task_ids:
                raise ApiError("VALIDATION_FAILED", "布局包含重复或不属于该计划的节点")
            current = self._layout(conn, pid, subject_id)
            revision = current.pop("revision")
            if content == current and revision in (expected, expected + 1):
                return {"revision": revision, **current}
            if revision != expected:
                raise ApiError("REVISION_CONFLICT", "布局已更新，请重新读取", detail={"current_revision": revision})
            conn.execute("""INSERT INTO planning_layouts VALUES (?,?,?,?)
                         ON CONFLICT(project_id,subject_id) DO UPDATE SET revision=excluded.revision,
                         layout_json=excluded.layout_json""", (pid, subject_id, revision + 1, json.dumps(content)))
            return {"revision": revision + 1, **content}

    def preparation(self, pid, plan_id, request_id, *, record=False):
        plan = self.repo.get_plan(pid, plan_id)
        if "planning_context" in plan:
            source = self.planning._source(plan).handoff
        else:
            source = self.planning.spec_handoff.read(pid, plan["spec_revision_id"])
        if plan["spec_hash"] != source["revision"]["content_hash"] or plan_content_hash(plan) != plan["plan_hash"]:
            raise ApiError("REVISION_CONFLICT", "规格或冻结计划摘要不一致")
        with self.repo.store._write() as conn:
            current = self.repo.version_state(conn, plan)
            ready = plan["mode"] == "REAL" and not current["stale"] and not current["superseded"]
            package = {"schema_version": "1.0", "project_id": pid, "spec_revision_id": plan["spec_revision_id"],
                       "spec_revision": source["revision"]["revision"], "spec_hash": plan["spec_hash"],
                       "plan_revision_id": plan_id, "plan_revision": plan["revision"], "plan_hash": plan["plan_hash"],
                       "signoff": source["signoff"], "requirement_sources": source["requirement_sources"],
                       "tasks": plan["proposal"]["tasks"], "derivation": plan["derivation"],
                       "origin_mode": plan["mode"], "execution_binding": None,
                       "status": "AWAITING_EXECUTION_MODULE" if ready else "PREVIEW_ONLY", **current}
            if record:
                already = conn.execute("""SELECT 1 FROM platform_events WHERE project_id=?
                    AND json_extract(envelope_json,'$.event_type')='planning.execution_prepared'
                    AND json_extract(envelope_json,'$.payload.plan_revision_id')=? AND
                    json_extract(envelope_json,'$.payload.status')=?""", (pid, plan_id, package["status"])).fetchone()
                if not already:
                    append_event(conn, pid, "planning", "planning.execution_prepared",
                                 {"plan_revision_id": plan_id, "spec_revision_id": plan["spec_revision_id"],
                                  "status": package["status"]}, request_id)
            return package

    def impact(self, pid, plan_id):
        plan = self.repo.get_plan(pid, plan_id)
        previous = self.planning.spec_handoff.specs.get(pid, plan["spec_revision_id"])
        latest = self.planning.spec_handoff.specs.latest(pid)
        old = {item["id"]: item for item in previous["content"]["requirements"]}
        new = {item["id"]: item for item in latest["content"]["requirements"]}
        changed = sorted(rid for rid in old.keys() | new.keys() if old.get(rid) != new.get(rid))
        global_change = any(previous["content"].get(key) != value for key, value in latest["content"].items() if key != "requirements")
        tasks = plan["proposal"]["tasks"]
        affected = {task["task_id"] for task in tasks
                    if global_change or set(task["source_requirement_ids"]).intersection(changed)}
        for task_id in plan["derivation"]["ordered_task_ids"]:
            task = next(task for task in tasks if task["task_id"] == task_id)
            if affected.intersection(task["dependencies"]):
                affected.add(task_id)
        return {"current_spec_revision_id": latest["id"], "current_spec_revision": latest["revision"],
                "stale": latest["id"] != previous["id"], "changed_requirement_ids": changed,
                "affected_task_ids": sorted(affected), "global_change": global_change}
