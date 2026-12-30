"""Project-scoped manual review of the same PM proposal shape used by the planner."""
import json
from uuid import NAMESPACE_URL, uuid5

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.services import append_event
from .contracts import change_classification, compile_task_contract
from .incremental import read_impact, version_diff
from .repository import plan_content_hash
from .se_contracts import PlanningConfig, TaskProposal
from .validation import derive, layered_report
from .workflow_compiler import compile_frozen_plan


class PlanningReview:
    def __init__(self, planning):
        self.planning = planning
        self.repo = planning.repo

    def _derive(self, run, proposal):
        return derive(proposal, self.planning._spec(run), PlanningConfig.model_validate(run["config"]).policy)

    @staticmethod
    def _draft_row(conn, pid, draft_id):
        row = conn.execute("""SELECT d.*, j.spec_revision_id, j.spec_hash, j.mode, f.id AS frozen_plan_id,
            json_extract(j.result_json,'$.staged_plan') AS staged_plan_json, j.incremental_json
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
        assignments = json.loads(result.pop("package_assignments_json"))
        staged = json.loads(result.pop("staged_plan_json") or "null")
        incremental = json.loads(result.pop("incremental_json") or "null")
        if incremental and result["origin"].startswith("run:"):
            result["incremental"] = incremental
        result["work_packages"] = []
        if staged:
            owners = {**staged["task_packages"], **assignments}
            result["work_packages"] = [
                {**package, "task_ids": [task["task_id"] for task in result["proposal"]["tasks"]
                                        if owners.get(task["task_id"]) == package["id"]]}
                for package in staged["blueprint"]["packages"]
            ]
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
        incremental = run.get("incremental")
        if incremental and not parent:
            parent = self.repo.get_plan(pid, incremental["parent_plan_id"])
        raw = parent["proposal"] if parent_plan_id else (run["result"] or {}).get("proposal")
        if raw is None:
            raise ApiError("RESULT_NOT_READY", "规划运行尚无可编辑候选", status=409)
        proposal = TaskProposal.model_validate(raw)
        result = self._derive(run, proposal)
        origin = f"plan:{parent_plan_id}" if parent_plan_id else f"run:{rid}"
        with self.repo.store._write() as conn:
            row = conn.execute("SELECT id FROM planning_drafts WHERE project_id=? AND origin=?", (pid, origin)).fetchone()
            if row:
                return self._view(self._draft_row(conn, pid, row["id"]))
            draft_id = new_id()
            conn.execute("""INSERT INTO planning_drafts
                            (id,project_id,run_id,parent_plan_id,origin,revision,proposal_json,derivation_json,updated_at)
                            VALUES (?,?,?,?,?,1,?,?,?)""",
                         (draft_id, pid, rid, parent["id"] if parent else None, origin, proposal.to_json(), json.dumps(result), timestamp()))
            if parent:
                layout = conn.execute("SELECT layout_json FROM planning_layouts WHERE project_id=? AND subject_id=?",
                                      (pid, parent["id"])).fetchone()
                if layout:
                    content = json.loads(layout["layout_json"])
                    active_ids = {task.task_id for task in proposal.tasks}
                    content["positions"] = {key: value for key, value in content["positions"].items() if key in active_ids}
                    conn.execute("INSERT INTO planning_layouts VALUES (?,?,1,?)", (pid, draft_id, json.dumps(content)))
            append_event(conn, pid, "planning", "planning.candidate_opened",
                         {"draft_id": draft_id, "run_id": rid, "spec_revision_id": run["spec_revision_id"],
                          "parent_plan_id": parent["id"] if parent else None}, request_id)
            return self._view(self._draft_row(conn, pid, draft_id))

    def save(self, pid, draft_id, expected, proposal, request_id, *, change_id=None, package_id=None):
        draft = self.get(pid, draft_id)
        run = self.planning.get(pid, draft["run_id"])
        derivation = self._derive(run, proposal)
        content = proposal.model_dump(mode="json", by_alias=True)
        with self.repo.store._write() as conn:
            row = self._draft_row(conn, pid, draft_id)
            current = self._view(row)
            if current["frozen_plan_id"]:
                raise ApiError("REVISION_CONFLICT", "冻结草稿只能从历史计划派生新草稿")
            change = self._check_change_in(conn, pid, current, change_id, expected, content) if change_id else None
            if change and change["applied_revision"] is not None:
                return current
            if not change and current["proposal"] == content and current["revision"] in (expected, expected + 1):
                return current
            if current["revision"] != expected:
                raise ApiError("REVISION_CONFLICT", "草稿已更新，请重新读取", detail={"current_revision": current["revision"]})
            assignments = json.loads(row["package_assignments_json"])
            if package_id:
                if not any(item["id"] == package_id for item in current["work_packages"]):
                    raise ApiError("VALIDATION_FAILED", "所选工作包不属于此草稿")
                previous = {item["task_id"] for item in current["proposal"]["tasks"]}
                assignments.update({task.task_id: package_id for task in proposal.tasks if task.task_id not in previous})
            if change:
                preview = json.loads(change["preview_json"])
                if package_id := preview["package_id"]:
                    assignments.update({item["task_id"]: package_id for item in preview["changes"] if item["kind"] == "added"})
                conn.execute("UPDATE planning_change_previews SET applied_revision=? WHERE id=?",
                             (expected + 1, change_id))
                append_event(conn, pid, "planning", "planning.change_applied",
                             {"draft_id": draft_id, "change_id": change_id, "draft_revision": expected + 1}, request_id)
            ids = {task.task_id for task in proposal.tasks}
            assignments = {task_id: value for task_id, value in assignments.items() if task_id in ids}
            conn.execute("""UPDATE planning_drafts SET revision=revision+1, proposal_json=?, derivation_json=?,
                         package_assignments_json=?, updated_at=? WHERE id=?""",
                         (proposal.to_json(), json.dumps(derivation), json.dumps(assignments), timestamp(), draft_id))
            payload = {"draft_id": draft_id, "draft_revision": expected + 1, "spec_revision_id": run["spec_revision_id"]}
            append_event(conn, pid, "planning", "planning.tasks_changed", payload, request_id)
            append_event(conn, pid, "planning", "planning.validated",
                         {**payload, "valid": derivation["validation_report"]["valid"],
                          "input_hash": derivation["input_hash"]}, request_id)
            return self._view(self._draft_row(conn, pid, draft_id))

    def _check_change_in(self, conn, pid, draft, change_id, expected, content):
        change = conn.execute("SELECT * FROM planning_change_previews WHERE draft_id=? AND id=?",
                              (draft["id"], change_id)).fetchone()
        if change is None:
            raise ApiError("NOT_FOUND", "找不到该草稿的修改提案")
        if not change["can_apply"] or change["base_revision"] != expected or json.loads(change["proposal_json"]) != content:
            raise ApiError("REVISION_CONFLICT", "提案与待确认版本不一致")
        self.require_current_source(conn, pid, draft)
        if change["applied_revision"] is not None and (
                change["applied_revision"] != draft["revision"] or draft["proposal"] != content):
            raise ApiError("REVISION_CONFLICT", "此提案已应用到历史草稿版本")
        return change

    def require_current_source(self, conn, pid, draft):
        project = self.repo.projects.require_in(conn, pid)
        head = conn.execute("SELECT id,content_hash FROM project_spec_revisions WHERE project_id=? ORDER BY revision DESC LIMIT 1",
                            (pid,)).fetchone()
        if project["archived_at"] or not head or (head["id"], head["content_hash"]) != (
                draft["spec_revision_id"], draft["spec_hash"]):
            raise ApiError("REVISION_CONFLICT", "请使用当前项目最新签收规格的可编辑草稿")

    def workflow_preview(self, pid, draft_id):
        draft = self.get(pid, draft_id)
        if not draft["derivation"]["validation_report"]["valid"]:
            raise ApiError("RESULT_NOT_READY", "请在任务画布或任务表处理校验问题，再打开节点图", status=409)
        run = self.planning.get(pid, draft["run_id"])
        spec = self.planning._spec(run)
        base = self._workflow_subject(draft, run)
        wid = uuid5(NAMESPACE_URL, f"flowstudio:planning-preview:{draft_id}")
        def compile_preview():
            definition = compile_frozen_plan(base, spec.content.model_dump(mode="json"),
                                             workflow_id=wid, revision=draft["revision"])
            return definition.model_copy(update={"plan_revision_id": None}).model_dump(mode="json", by_alias=True)
        try:
            return compile_preview()
        except ValueError:
            base["staged_plan"] = None
            try:
                return compile_preview()
            except ValueError:
                raise ApiError("RESULT_NOT_READY", "任务图超出节点视图可展示规模，请使用任务画布", status=409) from None

    def task_contracts(self, pid, draft_id):
        draft = self.get(pid, draft_id)
        run = self.planning.get(pid, draft["run_id"])
        spec = self.planning._spec(run)
        contracts = [
            compile_task_contract(
                task, spec.content, verification_profile="static-source/v1",
            )
            for task in draft["proposal"]["tasks"]
        ]
        classification = None
        if incremental := draft.get("incremental"):
            parent = self.repo.get_plan(pid, incremental["parent_plan_id"])
            parent_spec = self.planning._spec(self.planning.get(pid, parent["run_id"]))
            classification = change_classification(
                parent["proposal"], draft["proposal"], parent_spec.content, spec.content,
            )
        return {
            "draft_id": draft_id,
            "revision": draft["revision"],
            "spec_revision_id": draft["spec_revision_id"],
            "contracts": contracts,
            "change_classification": classification,
        }

    @staticmethod
    def _workflow_subject(draft, run):
        staged = (run["result"] or {}).get("staged_plan")
        packages = [item for item in draft["work_packages"] if item["task_ids"]]
        owners = {task: item["id"] for item in packages for task in item["task_ids"]}
        if not staged or set(owners) != {task["task_id"] for task in draft["proposal"]["tasks"]}:
            return draft
        return {**draft, "staged_plan": {**staged, "task_packages": owners,
                                         "blueprint": {**staged["blueprint"], "packages": packages}}}

    def freeze(self, pid, draft_id, expected_draft, expected, assumptions, request_id, *, expected_diff_hash=None):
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
        acknowledgement = None
        if incremental := draft.get("incremental"):
            diff = self._version_diff(pid, draft, incremental)
            if expected_diff_hash != diff["diff_hash"]:
                raise ApiError("REVISION_CONFLICT", "请审核当前草稿的最新增量差异后再冻结")
            acknowledgement = {key: diff[key] for key in ("parent_plan_id", "parent_plan_hash", "diff_hash")}
        if not draft["frozen_plan_id"]:
            validation = self.validation(pid, draft_id)
            if not validation["can_freeze"]:
                issues = [item for layer in validation["layers"] for item in layer["issues"] if item["severity"] == "error"]
                code = "REVISION_CONFLICT" if any(item["code"] == "SOURCE_VERSION" for item in issues) else "RESULT_NOT_READY"
                raise ApiError(code, "草稿未通过交付校验", status=409, issues=issues)
        return self.repo.freeze(pid, draft["run_id"], expected, sorted(assumptions), result, request_id,
                                draft=draft, expected_draft=expected_draft, incremental_review=acknowledgement)

    def _version_diff(self, pid, draft, incremental):
        parent = self.repo.get_plan(pid, incremental["parent_plan_id"])
        if parent["plan_hash"] != incremental["parent_plan_hash"] or plan_content_hash(parent) != parent["plan_hash"]:
            raise ApiError("REVISION_CONFLICT", "冻结基准计划摘要不一致")
        return version_diff(parent, draft["proposal"], incremental["impact"])

    def diff(self, pid, subject_id, *, frozen=False):
        if frozen:
            plan = self.repo.get_plan(pid, subject_id)
            run = self.planning.get(pid, plan["run_id"])
            subject = plan
            incremental = run.get("incremental") if plan.get("incremental_review") else None
        else:
            subject = self.get(pid, subject_id)
            incremental = subject.get("incremental")
        if not incremental:
            raise ApiError("NOT_FOUND", "此版本没有增量差异")
        return self._version_diff(pid, subject, incremental)

    def frozen_approval_matches(self, plan, run):
        approval = plan.get("incremental_review")
        if not approval:
            return True
        if not (incremental := run.get("incremental")):
            return False
        diff = self._version_diff(plan["project_id"], plan, incremental)
        return all(approval.get(key) == diff[key] for key in ("parent_plan_id", "parent_plan_hash", "diff_hash"))

    def validation(self, pid, subject_id, *, frozen=False):
        subject = self.repo.get_plan(pid, subject_id) if frozen else self.get(pid, subject_id)
        run = self.planning.get(pid, subject["run_id"])
        source = self.planning._source(subject if frozen else run)
        config = PlanningConfig.model_validate(run["config"])
        proposal = TaskProposal.model_validate(subject["proposal"])
        derivation = derive(proposal, self.planning._revision_model(source.revision), config.policy)
        matches = not frozen or plan_content_hash(subject) == subject["plan_hash"]
        incremental = (run.get("incremental") if subject.get("incremental_review") else None) if frozen else subject.get("incremental")
        reviewed = bool(frozen and self.frozen_approval_matches(subject, run))
        with self.repo.store.connect() as conn:
            project = self.repo.projects.require_in(conn, pid)
            if frozen:
                registered = conn.execute("SELECT spec_revision_id,plan_hash FROM plan_revision_refs WHERE project_id=? AND id=?",
                                          (pid, subject_id)).fetchone()
                matches = matches and bool(registered and tuple(registered) == (subject["spec_revision_id"], subject["plan_hash"]))
            head = conn.execute("""SELECT id,content_hash FROM project_spec_revisions
                                   WHERE project_id=? ORDER BY revision DESC LIMIT 1""", (pid,)).fetchone()
            current = bool(head and (head["id"], head["content_hash"]) == (subject["spec_revision_id"], subject["spec_hash"]))
            superseded = frozen and self.repo.version_state(conn, subject)["superseded"]
            if incremental and not frozen:
                plan_head = conn.execute("""SELECT id FROM planning_frozen_revisions WHERE project_id=? AND mode=?
                                            ORDER BY revision DESC LIMIT 1""", (pid, subject["mode"])).fetchone()
                superseded = bool(not plan_head or plan_head["id"] != incremental["parent_plan_id"])
        review_subject = subject if frozen else self._workflow_subject(subject, run)
        return layered_report(review_subject, proposal, derivation, source, config, frozen=frozen or bool(subject.get("frozen_plan_id")),
                              current=current, reviewed=reviewed, source_matches=matches,
                              superseded=superseded, archived=bool(project["archived_at"]))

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
        with self.repo.store.connect() as conn:
            plan, _ = self.repo.require_verified_plan(conn, pid, plan_id)
        if "planning_context" in plan:
            source = self.planning._source(plan).handoff
        else:
            source = self.planning.spec_handoff.read(pid, plan["spec_revision_id"])
        if plan["spec_hash"] != source["revision"]["content_hash"] or plan_content_hash(plan) != plan["plan_hash"]:
            raise ApiError("REVISION_CONFLICT", "规格或冻结计划摘要不一致")
        with self.repo.store._write() as conn:
            saved, scope = self.repo.require_verified_plan(conn, pid, plan_id)
            if saved["plan_hash"] != plan["plan_hash"]:
                raise ApiError("REVISION_CONFLICT", "冻结计划摘要已变化")
            current = {key: scope[key] for key in ("stale", "superseded")}
            archived = self.repo.projects.require_in(conn, pid)["archived_at"]
            ready = plan["mode"] == "REAL" and not (archived or current["stale"] or current["superseded"])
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
        impact, _ = read_impact(self.planning, pid, plan)
        with self.repo.store.connect() as conn:
            if self.repo.version_state(conn, plan)["superseded"]:
                impact.update(replan_available=False, replan_unavailable_reason="SUPERSEDED_BASE")
        return impact
