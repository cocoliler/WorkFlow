"""执行绑定、顺序调度和可信本地工作区的应用服务。"""
import asyncio
from hashlib import sha256
import json
import logging
import os
import re
import shutil
from threading import Event, Lock
from zipfile import ZIP_DEFLATED, ZipFile

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.storage import StorageBusy
from spec_handoff import content_hash
from . import (acceptance, artifact_cache, assembly, assembly_verify, browser_verify, contract_verify, controls, delivery_build,
               delivery_manifest, delivery_profile, frontend_e2e, frontend_project, git_base, interface_check, journal,
               model_nodes, repair, rework, security_check, service_probe, test_consistency, verification_agent)
from .frontend_design import FRONTEND_ARTIFACT_BYTES, frontend_design_guidance
from .migrations import initialize
from .compiler import (DEEPSEEK_PROFILE, DELEGATION_PROFILE, PROFILE, RESOURCE, capability_issues, compile_package, deepseek_resource,
                       digest, dump, run_budget_limits, validate_executor)
from .evidence import (load_checkpoint, matches_outputs, read_evidence, restore_stashed,
                       retract_outputs, stage_inputs)
from .graph_runner import execute_graph, parallel_limit
from .real_runtime import MAX_DIFF_BYTES, _clip, _private, execute_real_node
from .runtime import ExecutionFailure, _Workspace, execute_node, prepare_workspace
from .workflow import workflow_resources
from .workflow_operations import execute_builtin


logger = logging.getLogger("flowstudio.execution")
MAX_PENDING = 25
MAX_DEEPSEEK_NODES = 20
CANCELED = "EXECUTION_CANCELED"
WORKFLOW_RETRYABLE_CODES = frozenset({
    "CONTRACT_TESTS_FAILED", "FRONTEND_BROWSER_VERIFICATION_FAILED", "PYTHON_FUNCTIONAL_TEST_FAILED",
    "PYTHON_HTTP_TEST_FAILED", "PYTHON_ACCEPTANCE_FAILED", "PYTHON_SECURITY_FAILED",
})
_WORKFLOW_FAILURE_LAYERS = {
    "CONTRACT_TESTS_FAILED": "L2", "PYTHON_SECURITY_FAILED": "L2",
    "PYTHON_FUNCTIONAL_TEST_FAILED": "L3", "PYTHON_HTTP_TEST_FAILED": "L4",
    "PYTHON_ACCEPTANCE_FAILED": "L4", "FRONTEND_BROWSER_VERIFICATION_FAILED": "L5",
}


def _checklist(results):
    """把一轮检查压成进度事件载荷：界面只需要用例名与通过与否。"""
    return {"status": "PASSED" if all(item["status"] == "PASS" for item in results) else "FAILED",
            "checks": [{"case_id": item["case_id"], "status": item["status"]} for item in results]}


def _current_cycle(conn, run_id):
    """当前重试周期：首次执行为 1，每次人工/程序显式重试开启新的返工预算周期。"""
    row = conn.execute("SELECT MAX(cycle) AS cycle FROM execution_retry_cycles WHERE run_id=?",
                       (run_id,)).fetchone()
    return int(row["cycle"]) if row is not None and row["cycle"] is not None else 1


class ExecutionService:
    def __init__(self, store, services, packages, *, enabled, model=None, model_secret='',
                 delivery_enabled=False, git_repositories=None):
        self.store = store
        self.services = services
        self.packages = packages
        self.enabled = enabled
        self.model = model
        self.model_secret = model_secret
        self.delivery_enabled = delivery_enabled
        self.git_repositories = git_repositories or {}
        self._active = {}
        self._active_lock = Lock()
        self._dispatch_lock = Lock()
        db = store.db_path.resolve()
        self.root = db.with_name(db.name + ".execution")
        self.configuration = {"profile_revision": PROFILE, "workspace_root": self.root.name,
                              "base_snapshot": {"kind": "empty_directory", "sha256": digest([])}}
        self.worker = None
        self.owner_id = new_id()
        self.stopping = False

    def start_worker(self):
        initialize(self.store)
        with self.store._write() as conn:
            self._recover(conn, startup=True)
        self.stopping = False
        if self.enabled or self.model is not None:
            self.worker = asyncio.create_task(self._work())

    async def stop_worker(self):
        with self._active_lock:
            self.stopping = True
            for token in self._active.values():
                token.set()
        if self.worker is not None:
            await self.worker
            self.worker = None

    def _profile(self, mode, check=None, allow_delegation=False):
        if mode == "FIXTURE":
            if not self.enabled:
                raise ApiError("EXECUTION_FIXTURE_DISABLED", "本机验证运行尚未启用", status=409)
            return self.configuration, RESOURCE
        if not self.model:
            raise ApiError("EXECUTION_DEEPSEEK_DISABLED", "请先启用真实执行并配置 DeepSeek 密钥", status=409)
        resource = deepseek_resource(self.model.model, allow_delegation)
        configuration = {**self.configuration, "profile_revision": resource["profile_revision"], "check": check}
        return configuration, resource

    @staticmethod
    def _require_not_canceled(conn, run_id):
        if journal.cancel_requested(conn, run_id):
            raise ExecutionFailure(CANCELED)

    def _require_current(self, conn, source):
        """绑定、启动与调度在写事务内核对源头，避免冻结版本切换竞争。"""
        pid = source["project_id"]
        if self.services.projects.require_in(conn, pid)["archived_at"]:
            raise ApiError("EXECUTION_PROJECT_ARCHIVED", "归档项目不能启动工程执行", status=409)
        if "package_hash" in source:
            plan, state = self.packages.repo.require_verified_plan(conn, pid, source["plan_revision_id"])
            if (plan["mode"] != "REAL" or state["stale"] or state["superseded"] or not state["plan_valid"]
                    or plan["spec_revision_id"] != source["spec_revision_id"]
                    or plan["spec_hash"] != source["spec_hash"] or plan["plan_hash"] != source["plan_hash"]):
                raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "工程规划交付包的冻结来源已失效", status=409)
            return
        spec = conn.execute("""SELECT id,content_hash FROM project_spec_revisions WHERE project_id=?
                               ORDER BY revision DESC LIMIT 1""", (pid,)).fetchone()
        plan = conn.execute("""SELECT id,plan_json FROM planning_frozen_revisions
                               WHERE project_id=? AND mode='REAL' ORDER BY revision DESC LIMIT 1""", (pid,)).fetchone()
        if (source["origin_mode"] != "REAL" or spec is None or plan is None
                or spec["id"] != source["spec_revision_id"] or spec["content_hash"] != source["spec_hash"]
                or plan["id"] != source["plan_revision_id"] or json.loads(plan["plan_json"])["plan_hash"] != source["plan_hash"]):
            raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "仅可执行当前已签收规格的最新 REAL 冻结计划", status=409)

    @staticmethod
    def _binding(conn, pid, binding_id):
        row = conn.execute("SELECT binding_json FROM execution_bindings WHERE project_id=? AND id=?",
                           (pid, binding_id)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到当前项目的执行绑定")
        return json.loads(row["binding_json"])

    def package_status(self, pid, plan_id, request_id):
        package = self.packages.get(pid, plan_id, request_id)
        content = package.content
        if package.handoff.status == "AWAITING_EXECUTION_BINDING":
            compile_package(package, RESOURCE)
        issues = capability_issues(content)
        if len(content.tasks) > MAX_DEEPSEEK_NODES:
            issues.append({"message": f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个模型节点"})
        with self.store.connect() as conn:
            bound = conn.execute("""SELECT 1 FROM execution_bindings WHERE project_id=? AND plan_revision_id=?
                AND json_extract(binding_json,'$.ir.source.package_hash')=? LIMIT 1""",
                                 (pid, plan_id, package.package_hash)).fetchone()
        return {"plan_revision_id": plan_id, "package_hash": package.package_hash,
                "status": package.handoff.status, "reasons": package.handoff.reasons,
                "registered": package.handoff.registered, "bound": bound is not None,
                "task_count": len(content.tasks),
                "work_package_count": sum(row.kind == "WORK_PACKAGE" for row in content.modules),
                "real_issues": issues}

    def bind(self, pid, plan_id, executor, request_id, *, mode="FIXTURE", check=None, allow_delegation=False,
             workflow=None, git_source=None, expected_package_hash=None):
        validate_executor(executor)
        if git_source is not None:
            if workflow is None or mode != "DEEPSEEK" or check is None:
                raise ApiError("GIT_BASE_MODE_UNSUPPORTED", "Git 源码修改需要显式工作流和 DeepSeek 静态验收", status=422)
            if workflow.delivery is not None:
                raise ApiError("GIT_BASE_BUILD_UNSUPPORTED", "Git 源码修改支持静态验收，当前构建配置无法执行该源码", status=422)
        configuration, resource = self._profile(mode, check, allow_delegation)
        package = self.packages.get(pid, plan_id, request_id)
        if expected_package_hash is not None and package.package_hash != expected_package_hash:
            raise ApiError("REVISION_CONFLICT", "工程规划交付包摘要已变化，请重新读取", status=409)
        if "ARCHIVED_PROJECT" in package.handoff.reasons:
            raise ApiError("EXECUTION_PROJECT_ARCHIVED", "归档项目不能启动工程执行", status=409)
        if mode == "DEEPSEEK" and len(package.content.tasks) > MAX_DEEPSEEK_NODES:
            raise ApiError("EXECUTION_PLAN_LIMIT", f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个节点", status=422)
        ir = compile_package(package, resource, workflow=workflow)
        model_count = sum(node["kind"] in {"llm", "agent"} or node.get("review_mode") == "semantic" for node in ir["nodes"])
        if any(node["kind"] == "llm" or node.get("review_mode") == "semantic" for node in ir["nodes"]) and mode != "DEEPSEEK":
            raise ApiError("EXECUTION_MODEL_REQUIRED", "直接模型与语义评审节点需要启用真实模型模式", status=422)
        if mode == "DEEPSEEK" and model_count > MAX_DEEPSEEK_NODES:
            raise ApiError("EXECUTION_PLAN_LIMIT", f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个模型节点", status=422)
        if workflow is not None and workflow.delivery is not None:
            spec = package.content.source_spec.content.model_dump(mode="json")
            ir["delivery"] = delivery_profile.configure(ir, workflow.delivery, spec, enabled=self.delivery_enabled,
                                                        mode=mode, check=check)
            if _private(dump(ir["delivery"]), self.model_secret):
                raise ApiError("VALIDATION_FAILED", "构建验收数据不能包含密钥", status=422)
            configuration = {**configuration, "delivery_environment": delivery_build.profile_fingerprint(self.delivery_enabled)}
        if git_source is not None:
            snapshot = git_base.bind(self.git_repositories, git_source, ir, check, self.model_secret)
            configuration = {**configuration, "base_snapshot": snapshot}
        ir_hash, configuration_hash = digest(ir), digest(configuration)
        lookup = (pid, plan_id, ir_hash, configuration_hash)
        with self.store._write() as conn:
            self._require_current(conn, ir["source"])
            prior = conn.execute("""SELECT binding_json FROM execution_bindings WHERE project_id=? AND plan_revision_id=?
                                   AND ir_hash=? AND configuration_hash=?""", lookup).fetchone()
            if prior:
                return json.loads(prior["binding_json"])
            result = {"id": new_id(), "ir_hash": ir_hash, "ir": ir, "configuration": configuration,
                      "configuration_hash": configuration_hash, "created_at": timestamp(),
                      "signoff": {key: package.content.source_spec.signoff[key]
                                  for key in ("draft_id", "review_id", "content_hash", "confirmed_at")}}
            conn.execute("""INSERT INTO execution_bindings
                            (id,project_id,plan_revision_id,ir_hash,configuration_hash,binding_json) VALUES (?,?,?,?,?,?)""",
                         (result["id"], *lookup, dump(result)))
            return result

    def _require_binding_config(self, binding):
        stored = binding["configuration"]
        profile = stored["profile_revision"]
        if profile not in {PROFILE, DEEPSEEK_PROFILE, DELEGATION_PROFILE}:
            raise ApiError("EXECUTION_BINDING_CHANGED", "执行配置版本已停用，请重新绑定", status=409)
        mode = "FIXTURE" if profile == PROFILE else "DEEPSEEK"
        configuration, resource = self._profile(mode, stored.get("check"), profile == DELEGATION_PROFILE)
        ir = binding["ir"]
        if "delivery" in ir:
            configuration = {**configuration, "delivery_environment": delivery_build.profile_fingerprint(self.delivery_enabled)}
        if stored["base_snapshot"]["kind"] == "git":
            configuration = {**configuration, "base_snapshot": stored["base_snapshot"]}
        if ir["source"]["workflow_revision_id"]:
            kinds = {node["kind"] for node in ir["nodes"]}
            valid_resources = ir["resource_bindings"] == workflow_resources(kinds, resource)
        else:
            valid_resources = ir["resource_bindings"] == [resource]
        if (configuration != stored or digest(stored) != binding["configuration_hash"]
                or not valid_resources or digest(ir) != binding["ir_hash"]):
            raise ApiError("EXECUTION_BINDING_CHANGED", "执行绑定完整性或本机配置发生变化，请重新绑定", status=409)

    def _git_baseline(self, configuration):
        snapshot = configuration["base_snapshot"]
        if snapshot["kind"] == "git":
            return git_base.verify(self.git_repositories, snapshot, self.model_secret)

    @staticmethod
    def _enqueued(conn, pid, binding_id, key):
        prior = conn.execute("SELECT * FROM execution_runs WHERE project_id=? AND idempotency_key=?",
                             (pid, key)).fetchone()
        if prior:
            if prior["binding_id"] != binding_id:
                raise ApiError("IDEMPOTENCY_CONFLICT", "此请求已绑定其他执行配置")
            return journal.snapshot(conn, prior)

    def enqueue(self, pid, binding_id, key, request_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            if prior := self._enqueued(conn, pid, binding_id, key):
                return prior
            binding = self._binding(conn, pid, binding_id)
        source = binding["ir"]["source"]
        if "package_hash" not in source:
            raise ApiError("EXECUTION_BINDING_CHANGED", "历史绑定只支持已有运行，请从交付包重新绑定", status=409)
        self._require_binding_config(binding)
        package = self.packages.get(pid, source["plan_revision_id"], request_id)
        if package.handoff.status != "AWAITING_EXECUTION_BINDING":
            raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "工程规划交付包的冻结来源已失效", status=409)
        if package.package_hash != source["package_hash"]:
            raise ApiError("EXECUTION_BINDING_CHANGED", "工程规划交付包摘要变化，请重新绑定", status=409)
        # Git 寄存库读取在 SQLite 写事务外完成，调度前还会重新核对。
        self._git_baseline(binding["configuration"])
        with self.store._write() as conn:
            if prior := self._enqueued(conn, pid, binding_id, key):
                return prior
            ir = binding["ir"]
            self._require_current(conn, ir["source"])
            pending = conn.execute("""SELECT COUNT(*) FROM execution_runs WHERE
                                    status IN ('QUEUED','RUNNING','PAUSING','PAUSED','WAITING_USER')""").fetchone()[0]
            if pending >= MAX_PENDING:
                raise ApiError("QUEUE_FULL", "当前执行队列已满")
            plan_id, run_id, now = ir["source"]["plan_revision_id"], new_id(), timestamp()
            self.services.execution.register_in(conn, {"id": run_id, "project_id": pid, "plan_revision_id": plan_id},
                                                request_id)
            conn.execute("""INSERT INTO execution_runs
                            (id,project_id,binding_id,plan_revision_id,idempotency_key,correlation_id,status,created_at,updated_at)
                            VALUES (?,?,?,?,?,?,'QUEUED',?,?)""", (run_id, pid, binding_id, plan_id, key, request_id, now, now))
            stages = {node_id: stage["stage_id"] for stage in ir["stages"] for node_id in stage["node_ids"]}
            conn.executemany("""INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status)
                                VALUES (?,?,?,?,?,'PENDING')""",
                             [(run_id, node["node_id"], stages[node["node_id"]], node["title"], node["kind"])
                              for node in ir["nodes"]])
            run = journal.require_run(conn, pid, run_id)
            journal.append(conn, run, "run.created",
                           {"status": "QUEUED", "binding_id": binding_id,
                            "profile": binding["configuration"]["profile_revision"]})
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def list(self, pid, limit):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
            rows = conn.execute(f"""SELECT {journal.RUN_SUMMARY} FROM execution_runs WHERE project_id=?
                                   ORDER BY created_at DESC,id DESC LIMIT ?""", (pid, limit))
            return {"enabled": self.enabled, "real_enabled": self.model is not None,
                    "delivery_enabled": self.delivery_enabled, "git_repositories": sorted(self.git_repositories),
                    "items": [dict(row) for row in rows]}

    def get(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def _cancel(self, conn, run):
        """先提交停止意图，空闲运行可直接结束，活动工具由执行线程负责停下。"""
        if run["status"] not in journal.ACTIVE or journal.cancel_requested(conn, run["id"]):
            return
        conn.execute("INSERT INTO execution_cancel_requests VALUES (?,?)", (run["id"], timestamp()))
        conn.execute("UPDATE execution_runs SET control_revision=control_revision+1 WHERE id=?", (run["id"],))
        journal.append(conn, run, "run.cancel_requested", {"status": run["status"]})
        if run["status"] in {"QUEUED", "PAUSED", "WAITING_USER"}:
            journal.mark_unfinished(conn, run, "INTERRUPTED", CANCELED)

    def _notify_cancel(self, run_id, snapshot):
        token = self._active.get(run_id)
        if token is not None and snapshot["cancel_requested"]:
            token.set()
        return snapshot

    def cancel(self, pid, run_id):
        with self._active_lock:
            with self.store._write() as conn:
                self._cancel(conn, journal.require_run(conn, pid, run_id))
                result = journal.snapshot(conn, journal.require_run(conn, pid, run_id))
            return self._notify_cancel(run_id, result)

    def command(self, pid, run_id, body):
        request_hash = digest(body)
        with self._active_lock:
            with self.store._write() as conn:
                run = journal.require_run(conn, pid, run_id)
                prior = conn.execute("""SELECT request_hash FROM execution_commands
                                      WHERE run_id=? AND command_id=?""", (run_id, body["command_id"])).fetchone()
                if prior:
                    if prior["request_hash"] != request_hash:
                        raise ApiError("IDEMPOTENCY_CONFLICT", "此命令编号已用于其他操作")
                else:
                    if body["expected_revision"] != run["control_revision"]:
                        raise ApiError("REVISION_CONFLICT", "运行控制状态已变化，请同步后再试")
                    self._apply_command(conn, run, body)
                    conn.execute("INSERT INTO execution_commands VALUES (?,?,?,?)",
                                 (run_id, body["command_id"], body["action"], request_hash))
                result = journal.snapshot(conn, journal.require_run(conn, pid, run_id))
            return self._notify_cancel(run_id, result)

    def _apply_command(self, conn, run, body):
        action, status = body["action"], run["status"]
        if action == "cancel" and status in journal.ACTIVE:
            self._cancel(conn, run)
            return
        if journal.cancel_requested(conn, run["id"]):
            raise ApiError("REVISION_CONFLICT", "运行已请求取消")
        if action == "pause" and status in {"QUEUED", "RUNNING", "WAITING_USER"}:
            journal.update_run(conn, run, "PAUSING" if status == "RUNNING" else "PAUSED")
        elif action == "resume" and status == "PAUSED":
            self._verify_binding(conn, run)
            journal.update_run(conn, run, "QUEUED", event_type="run.resumed")
        elif action == "retry" and status in {"FAILED", "INTERRUPTED"}:
            self._retry(conn, run, body["reconciled"])
        else:
            raise ApiError("REVISION_CONFLICT", "当前状态不能执行该操作")

    def _retry(self, conn, run, reconciled):
        binding = self._verify_binding(conn, run)
        if (not binding["ir"]["source"]["workflow_revision_id"]
                or run["error_code"] in journal.REBIND_REQUIRED_ERRORS):
            raise ApiError("EXECUTION_REBIND_REQUIRED", "请核对工作区并重新绑定工作流", status=409)
        run_id = run["id"]
        count = conn.execute("SELECT COUNT(*) FROM execution_commands WHERE run_id=? AND action='retry'",
                             (run_id,)).fetchone()[0]
        if count >= journal.MAX_RETRIES:
            raise ApiError("RETRY_LIMIT_REACHED", "本次运行的重试次数已用完", status=409)
        unknown = journal.unknown_intents(conn, run_id)
        if unknown and not reconciled:
            raise ApiError("EXECUTION_RECONCILIATION_REQUIRED", "需要核对未确认的工具副作用", status=409)
        if unknown:
            conn.execute("""UPDATE execution_tool_intents SET completion_status='RECONCILED'
                            WHERE run_id=? AND completion_status IS NULL""", (run_id,))
            journal.append(conn, run, "run.reconciled", {"activity_ids": [item["activity_id"] for item in unknown]})
        pending = conn.execute("""UPDATE execution_nodes SET status='PENDING',error_code=NULL
                                WHERE run_id=? AND status IN ('FAILED','BLOCKED') AND outcome IS NULL
                                RETURNING *""", (run_id,)).fetchall()
        for node in pending:
            journal.append(conn, run, "node.retrying", {"status": "PENDING"}, node=node)
        cycle = _current_cycle(conn, run_id)
        conn.execute("""INSERT INTO execution_retry_cycles (run_id,cycle,created_at) VALUES (?,?,?)
                        ON CONFLICT(run_id,cycle) DO UPDATE SET created_at=excluded.created_at""",
                     (run_id, cycle + 1, timestamp()))
        journal.update_run(conn, run, "QUEUED", event_type="run.retry_requested")

    def _verify_binding(self, conn, run):
        binding = self._binding(conn, run["project_id"], run["binding_id"])
        self._require_binding_config(binding)
        self._require_current(conn, binding["ir"]["source"])
        return binding

    def resolve_approval(self, pid, run_id, approval_id, body):
        with self.store._write() as conn:
            run = journal.require_run(conn, pid, run_id)
            self._verify_binding(conn, run)
            controls.resolve(conn, run, approval_id, body["subject_hash"], body["decision"])
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def instruction(self, pid, run_id, body):
        if self.model_secret and self.model_secret in body["text"]:
            raise ApiError("VALIDATION_FAILED", "指令不能包含模型凭据")
        with self.store._write() as conn:
            run = journal.require_run(conn, pid, run_id)
            binding = self._verify_binding(conn, run)
            if binding["configuration"]["profile_revision"] == PROFILE and body["kind"] == "guidance":
                raise ApiError("EXECUTION_GUIDANCE_UNAVAILABLE", "当前验证模式没有可接受指导的模型", status=409)
            controls.instruction(conn, run, body)
        if body["kind"] == "change_request":
            raise ApiError("EXECUTION_REBIND_REQUIRED", "请在上游确认规格并冻结新计划", status=409)
        return {"id": body["instruction_id"], "status": "RECEIVED"}

    def artifact(self, pid, run_id, artifact_id, *, at_seq=None, download=False):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            if at_seq is not None and not 1 <= at_seq <= run["seq"]:
                raise ApiError("VALIDATION_FAILED", "回放序号超出当前运行范围", status=422)
            row = conn.execute("SELECT * FROM execution_evidence WHERE run_id=? AND id=?", (run_id, artifact_id)).fetchone()
            registration = conn.execute("""SELECT json_extract(body_json,'$.payload.git_change') FROM run_events
                WHERE run_id=? AND seq<=? AND json_extract(body_json,'$.type')='artifact.registered'
                AND json_extract(body_json,'$.payload.artifact_id')=?""",
                                        (run_id, at_seq or run["seq"], artifact_id)).fetchone()
            if row is None or at_seq is not None and registration is None:
                raise ApiError("NOT_FOUND", "当前运行或回放位置没有此产物", status=404)
            artifact = dict(row)
            isolated = parallel_limit(self._binding(conn, pid, run["binding_id"])["ir"]) > 1
            if registration and registration[0]:
                artifact["git_change"] = json.loads(registration[0])
        if not download:
            return artifact, None
        try:
            return artifact, read_evidence(self.root / run_id, artifact, isolated=isolated)
        except ExecutionFailure:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "产物无法读取或文件摘要已经变化", status=409) from None

    def delivery(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            record = delivery_manifest.status(conn, run)
            isolated = parallel_limit(self._binding(conn, pid, run["binding_id"])["ir"]) > 1
            if record["status"] == "AWAITING_ACCEPTANCE":
                try:
                    self._require_delivery_source(conn, pid, run)
                except ApiError as error:
                    record["acceptance_block"] = {"code": error.code, "message": error.message}
            record["acceptance"] = journal.acceptance_record(conn, run_id)
            record["repair_tasks"] = journal.repair_task_records(conn, run_id)
            if record["manifest"] is None:
                # 计划派生运行不产出 python.web.build 交付清单，但每个节点的产物都已登记；
                # 交付页需要同一份证据才能展示和下载它们。
                record["artifacts"] = journal.artifacts(conn, run_id)
                record["assembly"] = self._assembly(conn, run_id)
                record["verification"] = self._verification(conn, run_id)
                record["verification_agent"] = self._agent(conn, run_id)
                record["rework"] = self._rework(conn, run_id)
        if record["manifest"] is not None:
            try:
                for item in record["manifest"]["artifacts"]:
                    read_evidence(self.root / run_id, item, isolated=isolated)
            except ExecutionFailure:
                return {"status": "NOT_DELIVERED", "manifest": None, "manifest_hash": None,
                        "accepted_at": None, "reason": "ARTIFACT_INTEGRITY_FAILED"}
        return record

    def _require_delivery_source(self, conn, pid, run):
        binding = self._binding(conn, pid, run["binding_id"])
        self._require_current(conn, binding["ir"]["source"])
        if run["status"] != "SUCCEEDED":
            raise ApiError("REVISION_CONFLICT", "当前运行暂无可验收的对应版本产物", status=409)

    @staticmethod
    def _assembly(conn, run_id):
        row = conn.execute("SELECT * FROM execution_assemblies WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        files = json.loads(row["entries_json"])
        roles = {}
        for item in files:
            # 旧记录没有 role：按文件名补算，交付页对新旧运行保持一致。
            item.setdefault("role", assembly.classify(item["target_path"]))
            roles.setdefault(item["node_id"], set()).add(item["role"])
        for item in files:
            item.setdefault("self_authored", item["role"] == "TEST" and bool(roles[item["node_id"]] - {"TEST"}))
        return {"status": row["status"], "files": files,
                "issues": json.loads(row["issues_json"]),
                "archive": row["archive_path"], "archive_sha256": row["archive_sha256"]}

    @staticmethod
    def _verification(conn, run_id):
        return [{"case_id": row["case_id"], "status": row["status"], "exit_code": row["exit_code"],
                 "duration_ms": row["duration_ms"], "stdout_tail": row["stdout_tail"],
                 "stderr_tail": row["stderr_tail"], "origin": row["origin"]}
                for row in conn.execute(
                    """SELECT * FROM execution_verifications WHERE run_id=?
                       ORDER BY CASE case_id WHEN 'compile' THEN 0 WHEN 'unittest' THEN 1 WHEN 'entry' THEN 2
                                             WHEN 'agent:compile' THEN 3 WHEN 'agent:unittest' THEN 4
                                             WHEN 'cold:compile' THEN 5 WHEN 'cold:unittest' THEN 6
                                             WHEN 'cold:entry' THEN 7 WHEN 'cold:agent' THEN 8 ELSE 9 END""",
                    (run_id,))]

    @staticmethod
    def _agent(conn, run_id):
        row = conn.execute("SELECT * FROM execution_verification_agent WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        return {"status": row["status"], "route": row["route"], "attempts": row["attempts"],
                "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"],
                "files": json.loads(row["files_json"]), "message": row["message"]}

    @staticmethod
    def _rework(conn, run_id):
        """返工台账：每次尝试的状态、失败签名与影响节点，供交付页核对上限与熔断。"""
        return [{"attempt": row["attempt"], "status": row["status"], "signature": row["signature"],
                 "failures": json.loads(row["failures_json"]), "nodes": json.loads(row["nodes_json"]),
                 "created_at": row["created_at"]}
                for row in conn.execute("SELECT * FROM execution_rework WHERE run_id=? ORDER BY attempt", (run_id,))]

    def assembly_archive(self, pid, run_id):
        """下载组装包；摘要不符时拒绝返回内容。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            journal.require_run(conn, pid, run_id)
            row = conn.execute("SELECT archive_path,archive_sha256 FROM execution_assemblies WHERE run_id=?",
                               (run_id,)).fetchone()
        if row is None or not row["archive_path"]:
            raise ApiError("NOT_FOUND", "当前运行没有可下载的组装包", status=404)
        try:
            data = (self.root / run_id / row["archive_path"]).read_bytes()
        except OSError:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "组装包缺失", status=409) from None
        if sha256(data).hexdigest() != row["archive_sha256"]:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "组装包摘要已变化", status=409)
        return data, row["archive_sha256"]

    def accept_delivery(self, pid, run_id, manifest_hash):
        with self.store._write() as conn:
            run = journal.require_run(conn, pid, run_id)
            self._require_delivery_source(conn, pid, run)
            isolated = parallel_limit(self._binding(conn, pid, run["binding_id"])["ir"]) > 1
            return delivery_manifest.accept(conn, run, manifest_hash,
                                            lambda item: read_evidence(self.root / run_id, item,
                                                                       isolated=isolated))

    def agent(self, pid, run_id, agent_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            session = next((row for row in journal.snapshot(conn, run)["agents"] if row["id"] == agent_id), None)
            if session is None:
                raise ApiError("NOT_FOUND", "找不到当前运行的 Agent 会话", status=404)
            rows = conn.execute("""SELECT body_json FROM run_events WHERE run_id=?
                AND json_extract(body_json,'$.agent_id')=? ORDER BY seq""", (run_id, agent_id)).fetchall()
            return {"session": session, "events": [json.loads(row[0]) for row in rows]}

    def event_page(self, pid, run_id, after):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            if after > run["seq"]:
                raise ApiError("INVALID_EVENT_CURSOR", "事件游标超出该运行的范围", status=422)
            return journal.events(conn, run_id, after), run["seq"], run["status"] not in journal.ACTIVE

    async def _work(self):
        """单实例仅有一个执行 worker，一次认领一个 Run。"""
        while not self.stopping:
            try:
                task = asyncio.create_task(asyncio.to_thread(self._process_next))
                while not task.done():
                    await asyncio.wait((task,), timeout=2)
                    if not task.done():
                        await asyncio.to_thread(self._heartbeat)
                if task.result():
                    continue
            except StorageBusy:
                logger.warning("Execution storage busy; will recover unfinished runs")
            except Exception:
                logger.exception("Execution worker failed")
            await asyncio.sleep(0.2)

    def _heartbeat(self):
        """活动时续写租约。应用实例锁确保恢复前旧 owner 已经退出。"""
        try:
            with self.store._write() as conn:
                conn.execute("UPDATE execution_leases SET heartbeat_at=? WHERE owner_id=?",
                             (timestamp(), self.owner_id))
        except StorageBusy:
            logger.warning("Could not renew execution heartbeat")

    def _recover(self, conn, *, startup=False):
        rows = conn.execute("""SELECT * FROM execution_runs WHERE status IN ('RUNNING','PAUSING')
                               OR (? AND status='QUEUED' AND control_revision=0)""", (startup,)).fetchall()
        for run in rows:
            run_id = run["id"]
            conn.execute("DELETE FROM execution_leases WHERE run_id=?", (run_id,))
            active = conn.execute("SELECT 1 FROM execution_attempts WHERE run_id=? AND status='RUNNING'",
                                  (run_id,)).fetchone()
            if journal.cancel_requested(conn, run_id):
                journal.mark_unfinished(conn, run, "INTERRUPTED", CANCELED if not active else "CANCEL_UNCONFIRMED")
            elif run["status"] == "QUEUED":
                binding = self._binding(conn, run["project_id"], run["binding_id"])
                # 显式工作流的队列是持久的，调度前仍会再次校验冻结来源和配置。
                if not binding["ir"]["source"]["workflow_revision_id"]:
                    journal.mark_unfinished(conn, run, "INTERRUPTED", "PROCESS_RESTARTED")
            elif active or journal.unknown_intents(conn, run_id):
                journal.mark_unfinished(conn, run, "INTERRUPTED",
                                        "PROCESS_RESTARTED" if startup else "UNCONFIRMED_EXECUTION")
            else:
                journal.update_run(conn, run, "PAUSED" if run["status"] == "PAUSING" else "QUEUED",
                                   event_type="run.checkpoint_restored")

    def _claim_next(self):
        with self.store.connect() as conn:
            work = conn.execute("""SELECT 1 FROM execution_runs r
                WHERE status IN ('QUEUED','RUNNING','PAUSING') OR (status='WAITING_USER' AND EXISTS (
                    SELECT 1 FROM execution_approvals a WHERE a.run_id=r.id AND a.status='PENDING' AND a.expires_at<=?
                )) LIMIT 1""", (timestamp(),)).fetchone()
        if work is None:
            return None, None
        with self.store._write() as conn:
            self._recover(conn)
            expired = conn.execute("""SELECT * FROM execution_runs r WHERE status='WAITING_USER' AND EXISTS (
                SELECT 1 FROM execution_approvals a WHERE a.run_id=r.id AND a.status='PENDING' AND a.expires_at<=?
            )""", (timestamp(),)).fetchall()
            for waiting in expired:
                journal.expire_approvals(conn, waiting)
                journal.update_run(conn, waiting, "QUEUED")
            run = conn.execute("SELECT * FROM execution_runs WHERE status='QUEUED' ORDER BY created_at,id LIMIT 1").fetchone()
            if run is None:
                return None, None
            try:
                binding = self._verify_binding(conn, run)
            except ApiError as error:
                journal.mark_unfinished(conn, run, "FAILED", error.code)
                return run, None
            conn.execute("INSERT INTO execution_leases VALUES (?,?,?)", (run["id"], self.owner_id, timestamp()))
            journal.update_run(conn, run, "RUNNING")
            return journal.require_run(conn, run["project_id"], run["id"]), binding

    def _process_next(self):
        if not self._dispatch_lock.acquire(blocking=False):
            return False
        try:
            return self._dispatch_next()
        finally:
            self._dispatch_lock.release()

    def _dispatch_next(self):
        token = Event()
        with self._active_lock:
            if self.stopping:
                return False
            run, binding = self._claim_next()
            if binding is None:
                return run is not None
            self._active[run["id"]] = token
        try:
            self._execute(run, binding, token)
        except (ApiError, ExecutionFailure) as error:
            self._fail(run, error.code)
        except Exception as error:
            logger.error("Native execution failed run_id=%s error_type=%s", run["id"], type(error).__name__)
            self._fail(run, "EXECUTION_INTERNAL_ERROR")
        finally:
            with self._active_lock:
                self._active.pop(run["id"], None)
            with self.store._write() as conn:
                conn.execute("DELETE FROM execution_leases WHERE run_id=? AND owner_id=?", (run["id"], self.owner_id))
        return True

    def _fail(self, run, code):
        with self.store._write() as conn:
            run = journal.require_run(conn, run["project_id"], run["id"])
            if run["status"] not in journal.EXECUTING:
                return
            if journal.unknown_intents(conn, run["id"]):
                code = "UNCONFIRMED_EXECUTION"
            elif journal.cancel_requested(conn, run["id"]):
                code = CANCELED
            elif self.stopping and code == CANCELED:
                code = "PROCESS_RESTARTED"
            status = "INTERRUPTED" if code in {CANCELED, "UNCONFIRMED_EXECUTION", "PROCESS_RESTARTED"} else "FAILED"
            journal.mark_unfinished(conn, run, status, code)

    @staticmethod
    def _hard_failure_outcome(code, failures, running_ids):
        """把节点硬失败（预算耗尽、工具错误等）也记成可返工证据，避免下一轮范围为空。"""
        items = [item for item in failures if isinstance(item, dict) and item.get("node_id")]
        if not items:
            items = [{"node_id": node_id, "code": code, "detail": None} for node_id in running_ids]
        checks = []
        for item in items:
            detail = item.get("detail")
            failure_code = item.get("code") or code
            message = failure_code
            if isinstance(detail, dict):
                lines = []
                for issue in detail.get("issues") or ():
                    if isinstance(issue, dict):
                        lines.append(f"{issue.get('code') or failure_code}: {issue.get('message') or ''}")
                for row in detail.get("checks") or ():
                    if isinstance(row, dict):
                        lines.append(f"{row.get('case_id')}: 第 {row.get('step')} 步失败（{row.get('code')}）")
                message = "\n".join(lines) or json.dumps(detail, ensure_ascii=False)[:1200]
            checks.append({
                "case_id": f"node:{item['node_id']}", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                "stdout_tail": json.dumps(detail, ensure_ascii=False)[:2000] if isinstance(detail, dict) else "",
                "stderr_tail": str(message)[:2000], "code": failure_code,
                "node_ids": [item["node_id"]],
            })
        node_ids = sorted({item["node_id"] for item in items})
        return {
            "status": "FAILED", "checks": checks, "issues": [], "node_ids": node_ids,
            "agent": None, "acceptance": None, "entries": [],
            "signature": rework.failure_signature(checks, [], None),
        }, node_ids

    def _record_hard_failure(self, run, attempt, code, failures):
        """在抛出硬失败前落库失败节点与证据，供重试/返工准确恢复。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            running_ids = [row["node_id"] for row in conn.execute(
                "SELECT node_id FROM execution_nodes WHERE run_id=? AND status='RUNNING'", (run["id"],))]
        outcome, node_ids = self._hard_failure_outcome(code, failures, running_ids)
        with self.store._write() as conn:
            self._settle_rework(conn, run, attempt, "FAILED", outcome)
        return node_ids

    def _start_node(self, run, source, node_id, profile, budget, approved_subject):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            current = journal.require_run(conn, run["project_id"], run["id"])
            if current["status"] == "PAUSING":
                return controls.Deferred("PAUSED")
            node = conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?",
                                (run["id"], node_id)).fetchone()
            if current["status"] != "RUNNING" or node["status"] != "PENDING":
                raise ExecutionFailure("NODE_NOT_READY")
            if approved_subject is not None:
                retry_generation = conn.execute("SELECT COUNT(*) FROM execution_commands WHERE run_id=? AND action='retry'",
                                                (run["id"],)).fetchone()[0]
                approved_subject = {**approved_subject, "retry_generation": retry_generation}
                if approved_subject["action"] == "python.web.build":
                    count = conn.execute("SELECT COUNT(*) FROM execution_attempts WHERE run_id=? AND node_id=?",
                                         (run["id"], node_id)).fetchone()[0]
                    approved_subject = {**approved_subject, "attempt_no": count + 1}
                waiting = controls.gate(conn, run, node, approved_subject)
                if waiting:
                    return waiting
            internal_agent = new_id()
            attempt = {"id": new_id(), "agent_id": internal_agent if node["kind"] == "agent" else None}
            journal.append(conn, run, "node.ready", {}, node=node)
            conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id=? AND node_id=?", (run["id"], node_id))
            conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) VALUES (?,?,?,?,'RUNNING')",
                         (attempt["id"], run["id"], node_id, internal_agent))
            journal.append(conn, run, "node.started", {"status": "RUNNING"}, node=node, attempt=attempt)
            journal.append(conn, run, "attempt.started", {}, node=node, attempt=attempt)
            if node["kind"] == "agent" and profile == PROFILE:
                journal.append(conn, run, "agent.started", {"profile": profile}, node=node, attempt=attempt)
            elif node["kind"] == "agent":
                journal.agent_event(conn, run, node, attempt, agent_id=attempt["agent_id"], parent_agent_id=None,
                                    event_type="agent.started", payload={"profile": profile, "budget": budget})
            return node, attempt

    def _finish_node(self, run, node, attempt, evidence, source, profile, outcome):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            journal.require_active_attempt(conn, run, node, attempt)
            # 新证据提交即完成对返工前旧证据的取代，归档快照不再可用于回滚。
            conn.execute("DELETE FROM execution_rework_archive WHERE run_id=? AND node_id=?",
                         (run["id"], node["node_id"]))
            for artifact in evidence:
                conn.execute("""INSERT INTO execution_evidence (id,run_id,node_id,deliverable_id,path,sha256,size_bytes)
                                VALUES (?,?,?,?,?,?,?)""", (artifact["id"], run["id"], node["node_id"],
                                                            artifact["deliverable_id"], artifact["path"],
                                                            artifact["sha256"], artifact["size_bytes"]))
                payload = {"artifact_id": artifact["id"], "deliverable_id": artifact["deliverable_id"]}
                if change := artifact.get("git_change"):
                    payload["git_change"] = change
                    preview = _clip(change["diff"], MAX_DIFF_BYTES)
                    journal.append(conn, run, "artifact.diff", {**payload, "git_change": {
                        key: value for key, value in change.items() if key != "diff"
                    }, "diff": preview, "sha256": artifact["sha256"], "truncated": preview != change["diff"]},
                                   node=node, attempt=attempt)
                journal.append(conn, run, "artifact.registered", payload, node=node, attempt=attempt)
            status = {"status": "SUCCEEDED"}
            artifact_ids = [item["id"] for item in evidence]
            if node["kind"] == "agent" or artifact_ids:
                journal.append(conn, run, "verification.completed", {**status, "evidence_refs": artifact_ids},
                               node=node, attempt=attempt)
            conn.execute("UPDATE execution_attempts SET status='SUCCEEDED' WHERE id=?", (attempt["id"],))
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED',outcome=? WHERE run_id=? AND node_id=?",
                         (outcome, run["id"], node["node_id"]))
            if node["kind"] == "agent" and profile == PROFILE:
                journal.append(conn, run, "agent.completed", status, node=node, attempt=attempt)
            elif node["kind"] == "agent":
                journal.agent_event(conn, run, node, attempt, agent_id=attempt["agent_id"], parent_agent_id=None,
                                    event_type="agent.completed", payload=status)
            journal.append(conn, run, "attempt.completed", status, node=node, attempt=attempt)
            journal.append(conn, run, "node.succeeded", {**status, "artifact_ids": artifact_ids, "outcome": outcome},
                           node=node, attempt=attempt)

    def _skip_node(self, run, source, node_id):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            current = journal.require_run(conn, run["project_id"], run["id"])
            if current["status"] not in journal.EXECUTING:
                raise ExecutionFailure("NODE_NOT_READY")
            node = conn.execute("""UPDATE execution_nodes SET status='BLOCKED',outcome='skipped'
                                   WHERE run_id=? AND node_id=? AND status='PENDING' RETURNING *""",
                                (run["id"], node_id)).fetchone()
            if node is None:
                raise ExecutionFailure("NODE_NOT_READY")
            journal.append(conn, run, "node.skipped", {"status": "SKIPPED", "code": "CONTROL_NOT_ACTIVATED"}, node=node)

    def _execute(self, run, binding, token):
        ir, configuration = binding["ir"], binding["configuration"]
        source = ir["source"]
        spec = self.services.specs.get(run["project_id"], source["spec_revision_id"])
        if content_hash(spec["content"]) != source["spec_hash"]:
            raise ApiError("EXECUTION_BINDING_CHANGED", "签收规格内容与绑定摘要不符")
        requirements = {item["id"]: item for item in spec["content"]["requirements"]}
        baseline = self._git_baseline(configuration)
        run_workspace, checkpoint = load_checkpoint(self.store, self.root, run, ir)
        nodes = {node["node_id"]: node for node in ir["nodes"]}
        resources = {item["binding_id"]: item for item in ir["resource_bindings"]}
        isolated = parallel_limit(ir) > 1
        abort = Event()
        # 返工是宿主的有界修复步骤：上限、失败证据与熔断都在 rework 模块里定义。
        attempts = rework.attempt_limit()
        failures = {}

        def cancelled():
            return token.is_set() or abort.is_set()

        def run_node(node_id, inputs):
            return self._execute_node(run, nodes[node_id], ir, resources, configuration, requirements,
                                      run_workspace, inputs, isolated=isolated, cancelled=cancelled,
                                      baseline=baseline, previous_failures=failures.get(node_id),
                                      rework_attempts=attempts)

        def pausing():
            with self.store.connect() as conn:
                return journal.require_run(conn, run["project_id"], run["id"])["status"] == "PAUSING"

        attempt = self._next_attempt(run["id"])
        last_outcome = None
        completed = False
        terminal_code = None
        fixture_profile = configuration.get("profile_revision") == PROFILE
        if attempt is None:
            terminal_code = "REWORK_EXHAUSTED"
        while attempt is not None:
            round_no = self._attempt_round(run["id"], attempt)
            if round_no > attempts:
                # 同一重试周期内的返工预算已经用尽：明确落一条耗尽记录并失败，绝不空转跳过循环。
                with self.store._write() as conn:
                    self._record_rework(conn, run, attempt, "EXHAUSTED", None, [], [])
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                terminal_code = "REWORK_EXHAUSTED"
                break
            failures, checkpoint = self._prepare_attempt(run, ir, attempt, checkpoint, baseline)
            if attempt > 1:
                self._progress(run, "regression.started", {"attempt": attempt, "scope": "full",
                                                            "layers": list(acceptance.LAYER_IDS)})
            node_failures = []

            def attempt_node(node_id, inputs, _failures=node_failures):
                try:
                    return run_node(node_id, inputs)
                except ExecutionFailure as error:
                    _failures.append({"node_id": node_id, "code": error.code,
                                      "detail": getattr(error, "detail", None)})
                    raise

            try:
                deferred = execute_graph(ir, attempt_node, lambda node_id: self._skip_node(run, source, node_id),
                                         cancelled=cancelled, abort=abort, checkpoint=checkpoint, pausing=pausing)
            except ExecutionFailure as error:
                recoverable = [item for item in node_failures if item["code"] in WORKFLOW_RETRYABLE_CODES]
                already_recorded = False
                if error.code in WORKFLOW_RETRYABLE_CODES and recoverable:
                    decision = self._recover_workflow_failure(
                        run, binding, ir, attempt, round_no, attempts, recoverable, error)
                    already_recorded = True
                    if decision == "rework":
                        abort.clear()
                        attempt += 1
                        continue
                # 返工轮硬失败/取消：恢复尚未被新证据取代的上一轮有效证据，成功产物不因返工启动而消失。
                self._rollback_retracted(run, run_workspace)
                # 节点硬失败时这一轮没有验证结论；先记录失败节点与证据，再把台账停在 FAILED。
                if not already_recorded:
                    self._record_hard_failure(run, attempt, error.code, node_failures)
                with self.store._write() as conn:
                    conn.execute("""UPDATE execution_rework SET status='FAILED',updated_at=?
                                    WHERE run_id=? AND attempt=? AND status='RUNNING'""",
                                 (timestamp(), run["id"], attempt))
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                raise
            except BaseException as error:
                # 未捕获异常/取消同样恢复上一轮有效证据，避免返工把一个已成功项目清空。
                self._rollback_retracted(run, run_workspace)
                # 节点硬失败时这一轮没有验证结论；先记录失败节点与证据，再把台账停在 FAILED。
                self._record_hard_failure(run, attempt, getattr(error, "code", type(error).__name__), node_failures)
                with self.store._write() as conn:
                    conn.execute("""UPDATE execution_rework SET status='FAILED',updated_at=?
                                    WHERE run_id=? AND attempt=? AND status='RUNNING'""",
                                 (timestamp(), run["id"], attempt))
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                raise
            with self.store._write() as conn:
                self._require_not_canceled(conn, run["id"])
                self._require_current(conn, source)
                current = journal.require_run(conn, run["project_id"], run["id"])
                if current["status"] == "PAUSING":
                    journal.update_run(conn, current, "PAUSED")
                    return
                if deferred:
                    ids = {item.approval_id for item in deferred}
                    resolved = any(row["id"] in ids and row["status"] != "PENDING"
                                   for row in journal.approvals(conn, run["id"]))
                    journal.update_run(conn, current, "QUEUED" if resolved else "WAITING_USER")
                    return
                journal.close_instructions(conn, run)
            # 收尾要跑真实子进程，可能持续数分钟。先把节点事实提交，再按阶段写进度事件，
            # 界面才能在 Run 仍为 RUNNING 时看到组装与验证的推进，而不是只等最终结果。
            if "delivery" in ir:
                try:
                    with self.store._write() as conn:
                        manifest = delivery_manifest.create(conn, run, binding, spec["content"],
                                                            lambda item: read_evidence(run_workspace, item,
                                                                                       isolated=isolated))
                        report = manifest.get("acceptance") if isinstance(manifest, dict) else None
                        valid_report = (isinstance(report, dict)
                                        and report.get("schema_version") == acceptance.SCHEMA
                                        and isinstance(report.get("status"), str))
                        if not valid_report:
                            # 交付清单缺少验收报告时不能臆造 PASS；没有真实验收结论就不得成功。
                            report = acceptance.failure_report(
                                "ACCEPTANCE_REPORT_MISSING", "交付清单缺少有效的五层验收报告")
                        passed_report = valid_report and acceptance.passed(report)
                        targets = [] if passed_report else self._repair_targets_from_report(report, binding)
                        self._record_acceptance(conn, run, attempt, report)
                        journal.append(conn, run, "acceptance.completed",
                                       {**acceptance.progress_payload(report), "attempt": attempt})
                        outcome = {"status": "PASSED" if passed_report else "FAILED", "checks": [],
                                   "issues": [], "node_ids": targets, "agent": None, "acceptance": report,
                                   "entries": [],
                                   "signature": f"delivery-acceptance:{report.get('failed_layer')}"}
                        self._settle_rework(conn, run, attempt,
                                            "PASSED" if passed_report else "FAILED", outcome)
                        if attempt > 1:
                            journal.append(conn, run, "regression.completed", {
                                "attempt": attempt, "status": "PASSED" if passed_report else "FAILED",
                                "full": True, "layers": acceptance.layer_statuses(report),
                                "failed_layer": report.get("failed_layer")})
                        if passed_report:
                            self._update_repair_tasks(conn, run["id"], attempt, "RESOLVED")
                        else:
                            # P1-11：交付验收失败同样要留下失败的修复任务与定向返工节点，
                            # 返工结束后不能存在"没有修复任务/没有返工目标"的悬空验收失败。
                            self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                            self._record_unresolved_tasks(conn, run, attempt, report, binding, targets, outcome)
                except ExecutionFailure as error:
                    # 清单/验收未通过时同样要留下与运行失败一致的验收结论和台账，
                    # 否则历史 PASSED/FAILED 记录会与本次失败互相矛盾，且再次重试无法正确编号。
                    report = acceptance.failure_report(error.code, str(error))
                    targets = self._repair_targets_from_report(report, binding)
                    outcome = {"status": "FAILED", "checks": [{
                        "case_id": "delivery:manifest", "status": "FAIL", "code": error.code,
                        "stderr_tail": error.code}], "issues": [], "node_ids": targets, "agent": None,
                        "acceptance": report, "entries": []}
                    outcome["signature"] = rework.failure_signature(outcome["checks"], [], None)
                    with self.store._write() as conn:
                        self._record_acceptance(conn, run, attempt, report)
                        journal.append(conn, run, "acceptance.completed",
                                       {**acceptance.progress_payload(report), "attempt": attempt})
                        self._settle_rework(conn, run, attempt, "FAILED", outcome)
                        self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                        self._record_unresolved_tasks(conn, run, attempt, report, binding, targets, outcome)
                    raise
                last_outcome = {"status": "PASSED" if passed_report else "FAILED", "acceptance": report}
                completed = passed_report
                if not passed_report:
                    terminal_code = "ACCEPTANCE_FAILED"
                break
            outcome = self._assemble_and_verify(run, binding, run_workspace, isolated, attempt=attempt)
            last_outcome = outcome
            report = outcome.get("acceptance")
            decision = rework.decide(passed=outcome["status"] == "PASSED", attempt=round_no,
                                     attempts=attempts, current=outcome["signature"],
                                     previous=self._previous_signature(run["id"], attempt))
            if decision == "rework" and not (outcome["node_ids"]
                                            and (any(item.get("status") == "FAIL" for item in outcome["checks"])
                                                 or bool((report or {}).get("failed_layers")))):
                # 只有没有任何可行动失败项时重写节点才不会改变结论。
                decision = "exhausted"
            with self.store._write() as conn:
                self._settle_rework(conn, run, attempt, rework.DECISION_STATUS[decision], outcome)
                journal.append(conn, run, "rework.completed",
                               {"attempt": attempt, "status": rework.DECISION_STATUS[decision],
                                "signature": outcome["signature"], "nodes": len(outcome["node_ids"])})
                if decision in {"stalled", "exhausted"}:
                    journal.append(conn, run, f"rework.{decision}", {"attempt": attempt})
                if report is not None:
                    self._record_acceptance(conn, run, attempt, report)
                    journal.append(conn, run, "acceptance.completed",
                                   {**acceptance.progress_payload(report), "attempt": attempt})
                if attempt > 1:
                    journal.append(conn, run, "regression.completed", {
                        "attempt": attempt, "status": outcome["status"], "full": True,
                        "layers": acceptance.layer_statuses(report) if report is not None else {},
                        "failed_layer": (report or {}).get("failed_layer")})
                fallback_nodes = list(outcome.get("node_ids") or ()) or sorted(
                    {entry["node_id"] for entry in outcome.get("entries", ())})
                contract = self._contract(binding)
                if decision == "passed":
                    self._update_repair_tasks(conn, run["id"], attempt, "RESOLVED")
                elif decision == "rework":
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                    tasks = repair.build_tasks(
                        attempt + 1, outcome.get("checks", ()), outcome.get("entries", ()),
                        binding=binding, contract=contract, fallback_nodes=fallback_nodes,
                        acceptance_report=report)
                    self._record_repair_tasks(conn, run, tasks)
                    journal.append(conn, run, "repair.diagnosed", {
                        "attempt": attempt, "target_attempt": attempt + 1, "task_count": len(tasks),
                        "failed_layers": (report or {}).get("failed_layers", []),
                        "failed_modules": (report or {}).get("failed_modules", [])})
                    for task in tasks:
                        journal.append(conn, run, "repair.task.created", repair.task_summary(task))
                else:
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                    existing = self._repair_tasks(conn, run["id"])
                    if not any(row["attempt"] == attempt for row in existing) and (outcome.get("checks") or report):
                        tasks = repair.build_tasks(
                            attempt, outcome.get("checks", ()), outcome.get("entries", ()),
                            binding=binding, contract=contract, fallback_nodes=fallback_nodes,
                            acceptance_report=report)
                        self._record_repair_tasks(conn, run, tasks, status="FAILED")
                        for task in tasks:
                            journal.append(conn, run, "repair.task.created", repair.task_summary(task))
            if decision != "rework":
                completed = decision == "passed"
                if not completed:
                    terminal_code = "ACCEPTANCE_FAILED"
                break
            attempt += 1
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            current = journal.require_run(conn, run["project_id"], run["id"])
            if completed or (fixture_profile and (last_outcome or {}).get("status") == "PASSED"):
                issues = self._completion_issues(conn, run, binding, fixture_profile=fixture_profile,
                                                 include_tasks=False)
                if issues:
                    code = ("ACCEPTANCE_FAILED"
                            if any(str(item.get("code", "")).startswith("ACCEPTANCE") for item in issues)
                            else "EXECUTION_INCOMPLETE")
                    journal.append(conn, run, "run.completeness_failed",
                                   {"code": code, "attempt": attempt or 1, "issues": issues[:20]})
                    journal.update_run(conn, current, "FAILED", code)
                else:
                    self._resolve_repair_tasks(conn, run, attempt or 1)
                    residual = self._completion_issues(conn, run, binding, fixture_profile=fixture_profile)
                    if residual:
                        code = ("ACCEPTANCE_FAILED"
                                if any(str(item.get("code", "")).startswith("ACCEPTANCE") for item in residual)
                                else "EXECUTION_INCOMPLETE")
                        journal.append(conn, run, "run.completeness_failed",
                                       {"code": code, "attempt": attempt or 1, "issues": residual[:20]})
                        journal.update_run(conn, current, "FAILED", code)
                    else:
                        journal.update_run(conn, current, "SUCCEEDED")
            elif last_outcome is not None and last_outcome.get("status") != "PASSED":
                self._close_unresolved_repairs(conn, run, binding, attempt, last_outcome.get("acceptance"))
                journal.update_run(conn, current, "FAILED", "ACCEPTANCE_FAILED")
            else:
                self._close_unresolved_repairs(conn, run, binding, attempt, None)
                journal.update_run(conn, current, "FAILED", terminal_code or "REWORK_EXHAUSTED")

    @staticmethod
    def _completion_issues(conn, run, binding, *, fixture_profile=False, include_tasks=True):
        """项目成功前的完整性校验：节点、DAG 结束、交付物、验收结论与修复任务必须全部自洽。"""
        ir = binding.get("ir") or {}
        nodes = {node["node_id"]: node for node in ir.get("nodes") or ()
                 if isinstance(node, dict) and node.get("node_id")}
        rows = {row["node_id"]: row for row in conn.execute(
            "SELECT node_id,status,outcome,error_code FROM execution_nodes WHERE run_id=?", (run["id"],))}
        issues = []
        for node_id, node in nodes.items():
            row = rows.get(node_id)
            status = row["status"] if row is not None else "MISSING"
            if node.get("kind") == "end":
                if status != "SUCCEEDED":
                    issues.append({"code": "END_NODE_INCOMPLETE", "node_id": node_id, "status": status,
                                   "message": f"DAG 结束节点 {node_id} 未完成（{status}）"})
                continue
            if status == "SUCCEEDED":
                continue
            if status == "BLOCKED" and str(row["outcome"] or "") == "skipped":
                # 控制边未激活而合法跳过的分支不属于必须执行节点。
                continue
            issues.append({"code": "NODE_NOT_COMPLETED", "node_id": node_id, "status": status,
                           "message": f"必须执行的节点 {node_id} 未完成（{status}）"})
        stray = sorted(node_id for node_id in rows if node_id not in nodes)
        if stray:
            issues.append({"code": "NODE_UNKNOWN", "node_ids": stray,
                           "message": f"运行记录包含当前工作流不存在的节点：{', '.join(stray[:8])}"})
        running = sorted({row["node_id"] for row in conn.execute(
            "SELECT node_id FROM execution_attempts WHERE run_id=? AND status='RUNNING'", (run["id"],))})
        if running:
            issues.append({"code": "ATTEMPT_STILL_RUNNING", "node_ids": running,
                           "message": f"仍有节点尝试处于 RUNNING：{', '.join(running[:8])}"})
        evidence = [dict(row) for row in conn.execute(
            "SELECT node_id,deliverable_id FROM execution_evidence WHERE run_id=?", (run["id"],))]
        delivered = {(item["node_id"], item["deliverable_id"]) for item in evidence}
        ports = {node_id: [port for port in (node.get("output_ports") or ()) if isinstance(port, dict)]
                 for node_id, node in nodes.items()}
        for item in evidence:
            node_id, deliverable_id = item["node_id"], item["deliverable_id"]
            if node_id not in nodes:
                issues.append({"code": "EVIDENCE_UNKNOWN_NODE", "node_id": node_id,
                               "deliverable_id": deliverable_id,
                               "message": f"交付物 {deliverable_id} 属于不存在或已失效的节点 {node_id}"})
                continue
            row = rows.get(node_id)
            if row is None or row["status"] != "SUCCEEDED":
                issues.append({"code": "EVIDENCE_INACTIVE_NODE", "node_id": node_id,
                               "deliverable_id": deliverable_id,
                               "message": f"交付物 {deliverable_id} 的产出节点 {node_id} 不是成功状态"})
            known = {str(port.get("id")) for port in ports.get(node_id, ()) if port.get("id")}
            if known and deliverable_id not in known:
                issues.append({"code": "EVIDENCE_UNKNOWN_DELIVERABLE", "node_id": node_id,
                               "deliverable_id": deliverable_id,
                               "message": f"节点 {node_id} 登记的交付物 {deliverable_id} 不在当前输出端口定义中"})
        for node_id, node in nodes.items():
            row = rows.get(node_id)
            if row is None or row["status"] != "SUCCEEDED":
                continue
            for port in ports.get(node_id, ()):
                if port.get("required", True) is False:
                    continue
                port_id = port.get("id")
                if port_id and (node_id, str(port_id)) not in delivered:
                    issues.append({"code": "DELIVERABLE_MISSING", "node_id": node_id,
                                   "deliverable_id": str(port_id),
                                   "message": f"节点 {node_id} 缺少必需交付物 {port_id}"})
        if fixture_profile:
            return issues
        assembly = conn.execute("SELECT status FROM execution_assemblies WHERE run_id=?",
                                (run["id"],)).fetchone()
        if assembly is not None and assembly["status"] != "PASSED":
            issues.append({"code": "ASSEMBLY_FAILED", "status": assembly["status"],
                           "message": f"组装与校验状态为 {assembly['status']}，不是 PASSED"})
        acceptance_row = conn.execute(
            "SELECT attempt,status,report_json FROM execution_acceptance WHERE run_id=?", (run["id"],)).fetchone()
        requires_acceptance = (any(node.get("kind") in {"agent", "llm", "tool", "build", "review"}
                                   for node in nodes.values())
                               or "delivery" in ir
                               or any(ports.values()))
        if requires_acceptance:
            if acceptance_row is None:
                issues.append({"code": "ACCEPTANCE_MISSING", "message": "缺少最终五层验收结论"})
            else:
                try:
                    report = json.loads(acceptance_row["report_json"])
                except (TypeError, ValueError):
                    report = None
                if (acceptance_row["status"] != "PASSED" or not isinstance(report, dict)
                        or report.get("status") != "PASSED" or report.get("failed_layers")
                        or report.get("failed_layer")):
                    issues.append({"code": "ACCEPTANCE_FAILED", "status": acceptance_row["status"],
                                   "message": "最终验收结论不是 PASSED，存在未消除的失败层"})
        latest_row = conn.execute("SELECT MAX(attempt) AS attempt FROM execution_rework WHERE run_id=?",
                                  (run["id"],)).fetchone()
        latest = latest_row["attempt"] if latest_row is not None else None
        if (acceptance_row is not None and isinstance(latest, int)
                and acceptance_row["attempt"] != latest):
            issues.append({"code": "ACCEPTANCE_STALE", "acceptance_attempt": acceptance_row["attempt"],
                           "attempt": latest,
                           "message": f"验收结论来自第 {acceptance_row['attempt']} 轮，落后于当前第 {latest} 轮"})
        if include_tasks:
            unresolved = [dict(row) for row in conn.execute(
                """SELECT task_id,attempt,layer,node_id,module,status,code FROM execution_repair_tasks
                   WHERE run_id=? AND status IN ('OPEN','RUNNING','FAILED') ORDER BY task_id""", (run["id"],))]
            if unresolved:
                issues.append({"code": "REPAIR_TASKS_UNRESOLVED", "tasks": unresolved[:20],
                               "message": "仍有未解决的自动修复任务：" + ", ".join(
                                   f"{item['task_id']}({item['status']})" for item in unresolved[:6])})
        return issues

    @staticmethod
    def _repair_targets_from_report(report, binding):
        """从验收报告失败模块/节点推导定向返工节点；无归属时回退到实现类 Agent 节点。"""
        ir = (binding or {}).get("ir") or {}
        nodes = {node.get("node_id"): node for node in ir.get("nodes") or ()
                 if isinstance(node, dict) and node.get("node_id")}
        targets = {node for node in (report or {}).get("failed_nodes") or ()
                   if isinstance(node, str) and node in nodes}
        _, package_nodes = repair.node_context(binding)
        for module in (report or {}).get("failed_modules") or ():
            targets |= set(package_nodes.get(module, ()))
        if not targets:
            targets = {node_id for node_id, node in nodes.items() if node.get("kind") in {"agent", "llm"}}
        return sorted(targets)

    def _record_unresolved_tasks(self, conn, run, attempt, report, binding, fallback_nodes, outcome):
        """P1-11：为仍未消除的验收失败落库 FAILED 修复任务与诊断事件（同轮已有任务不重复创建）。"""
        existing = {row["task_id"] for row in self._repair_tasks(conn, run["id"])}
        tasks = repair.build_tasks(attempt, list(outcome.get("checks") or ()), list(outcome.get("entries") or ()),
                                   binding=binding, contract=self._contract(binding),
                                   fallback_nodes=fallback_nodes, acceptance_report=report)
        if not tasks:
            layers = (report or {}).get("failed_layers") or [(report or {}).get("failed_layer") or "L1"]
            tasks = [{"task_id": f"repair-{attempt}-{index}", "attempt": attempt, "layer": layer,
                      "node_id": fallback_nodes[0] if len(fallback_nodes) == 1 else None,
                      "module": None, "code": f"{str(layer).replace(':', '_')}_UNRESOLVED",
                      "codes": [f"{str(layer).replace(':', '_')}_UNRESOLVED"],
                      "reason": "验收未通过且无法定位到具体失败检查项", "failures": []}
                     for index, layer in enumerate(layers, 1)]
        fresh = [task for task in tasks if task["task_id"] not in existing]
        if not fresh:
            return []
        self._record_repair_tasks(conn, run, fresh, status="FAILED")
        journal.append(conn, run, "repair.diagnosed", {
            "attempt": attempt, "target_attempt": attempt, "task_count": len(fresh),
            "failed_layers": (report or {}).get("failed_layers", []),
            "failed_modules": (report or {}).get("failed_modules", [])})
        for task in fresh:
            journal.append(conn, run, "repair.task.created", repair.task_summary(task))
        return fresh

    def _close_unresolved_repairs(self, conn, run, binding, attempt, report):
        """失败终态收口：未决修复任务统一落 FAILED，并保证最后失败轮有可追溯的失败修复任务。"""
        conn.execute("""UPDATE execution_repair_tasks SET status='FAILED',updated_at=?
                        WHERE run_id=? AND status IN ('OPEN','RUNNING')""", (timestamp(), run["id"]))
        if not isinstance(report, dict) or acceptance.passed(report) or attempt is None:
            return
        targets = self._repair_targets_from_report(report, binding)
        self._record_unresolved_tasks(conn, run, attempt, report, binding, targets, {"checks": [], "entries": []})

    @staticmethod
    def _resolve_repair_tasks(conn, run, attempt):
        """最终完整性校验通过后，把历史轮次遗留的修复任务统一标记为已解决。"""
        rows = conn.execute(
            """UPDATE execution_repair_tasks SET status='RESOLVED',updated_at=?
               WHERE run_id=? AND status IN ('OPEN','RUNNING','FAILED')
               RETURNING task_id,attempt""", (timestamp(), run["id"])).fetchall()
        if rows:
            journal.append(conn, run, "repair.resolved", {
                "attempt": attempt, "task_ids": [row["task_id"] for row in rows]})

    @staticmethod
    def _failure_summary(code, detail):
        if not isinstance(detail, dict):
            return code
        lines = []
        for item in detail.get("issues") or ():
            if isinstance(item, dict):
                lines.append(f"{item.get('code') or code}: {str(item.get('message') or '').strip()}")
        for item in detail.get("checks") or ():
            if isinstance(item, dict):
                text = f"{item.get('case_id')}: 第 {item.get('step')} 步失败（{item.get('code')}）"
                if "expected" in item:
                    text += f"；期望 {json.dumps(item.get('expected'), ensure_ascii=False)[:180]}"
                if "actual" in item:
                    text += f"；实际 {json.dumps(item.get('actual'), ensure_ascii=False)[:180]}"
                lines.append(text)
        if not lines and detail:
            lines.append(json.dumps(detail, ensure_ascii=False)[:600])
        return ("\n".join(lines) or code)[:2000]

    @staticmethod
    def _workflow_repair_targets(binding, failed_ids, detail):
        """把显式工作流检查失败定位到产出源码的 Agent 节点与所属工作包。"""
        ir = binding.get("ir") or {}
        nodes = {node.get("node_id"): node for node in ir.get("nodes") or () if isinstance(node, dict)}
        delivery = ir.get("delivery") if isinstance(ir.get("delivery"), dict) else {}
        check_node = delivery.get("check_node_id")
        source_map = {}
        for ref in ir.get("data_bindings") or ():
            if not isinstance(ref, dict) or ref.get("type") != "artifact_ref":
                continue
            if check_node and ref.get("to_node") != check_node:
                continue
            producer = ref.get("from_node")
            if not producer or nodes.get(producer, {}).get("kind") != "agent":
                continue
            port = ref.get("to_port")
            aliases = source_map.setdefault(producer, set())
            if isinstance(port, str):
                aliases.add(port)
                filename = (delivery.get("sources") or {}).get(port)
                if isinstance(filename, str):
                    aliases.add(filename)
                    aliases.add(filename.rsplit("/", 1)[-1])
        if not source_map:
            # 通用显式工作流：回溯失败节点的上游 Agent 节点。
            parents = {}
            for edge in ir.get("control_edges") or ():
                if isinstance(edge, dict):
                    parents.setdefault(edge.get("to"), set()).add(edge.get("from"))
            for ref in ir.get("data_bindings") or ():
                if isinstance(ref, dict) and ref.get("type") == "artifact_ref":
                    parents.setdefault(ref.get("to_node"), set()).add(ref.get("from_node"))
            seen, stack = set(), list(failed_ids)
            while stack:
                current = stack.pop()
                for parent in parents.get(current, ()):
                    if parent in seen:
                        continue
                    seen.add(parent)
                    stack.append(parent)
                    if nodes.get(parent, {}).get("kind") == "agent":
                        source_map.setdefault(parent, set())
        all_sources = sorted(source_map)
        text = json.dumps(detail, ensure_ascii=False) if detail else ""
        joined = "\n".join(str(item.get("message") or "") for item in (detail or {}).get("issues") or ()
                            if isinstance(item, dict)) or text
        matched = set()
        for node_id, aliases in source_map.items():
            for alias in aliases:
                if not alias:
                    continue
                if re.search(r"(?<![A-Za-z0-9_./-])" + re.escape(alias) + r"(?![A-Za-z0-9_./-])", joined):
                    matched.add(node_id)
                    break
            context = nodes.get(node_id, {}).get("task_context") if isinstance(nodes.get(node_id), dict) else None
            package = context.get("package_id") if isinstance(context, dict) else None
            if isinstance(package, str) and package and re.search(
                    r"(?:模块|工作包)\s+" + re.escape(package) + r"\b", joined):
                matched.add(node_id)
        sources = sorted(matched) or all_sources or sorted(failed_ids)
        modules = set()
        for node_id in sources:
            context = nodes.get(node_id, {}).get("task_context") if isinstance(nodes.get(node_id), dict) else None
            if isinstance(context, dict) and isinstance(context.get("package_id"), str):
                modules.add(context["package_id"])
        for issue in (detail or {}).get("issues") or ():
            if isinstance(issue, dict) and isinstance(issue.get("module"), str) and issue["module"]:
                modules.add(issue["module"])
        return sources, sorted(modules)

    def _recover_workflow_failure(self, run, binding, ir, attempt, round_no, attempts, failures, error):
        """显式工作流检查节点失败后的自动修复：定位源码节点、生成任务并返回是否继续返工。"""
        primary = failures[0]
        failed_ids = sorted({item["node_id"] for item in failures if item.get("node_id")})
        detail = primary.get("detail") if isinstance(primary.get("detail"), dict) else {}
        sources, modules = self._workflow_repair_targets(binding, failed_ids, detail)
        layer = _WORKFLOW_FAILURE_LAYERS.get(error.code, "L4")
        message = self._failure_summary(primary["code"], detail)
        module = None
        for item in detail.get("issues") or ():
            if isinstance(item, dict) and isinstance(item.get("module"), str) and item["module"]:
                module = item["module"]
                break
        nodes = {node.get("node_id"): node for node in ir.get("nodes") or () if isinstance(node, dict)}
        if module is None:
            for node_id in sources:
                context = nodes.get(node_id, {}).get("task_context") if isinstance(nodes.get(node_id), dict) else None
                if isinstance(context, dict) and isinstance(context.get("package_id"), str):
                    module = context["package_id"]
                    break
        check = {
            "case_id": f"workflow:{error.code.casefold()}", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
            "stdout_tail": json.dumps(detail, ensure_ascii=False)[:2000] if detail else "",
            "stderr_tail": message, "code": error.code, "layer": layer,
            "node_ids": sources or failed_ids, **({"module": module} if module else {}),
        }
        return self._workflow_retry_response(
            run, binding, check, layer, message, sources, failed_ids, modules, attempt, round_no, attempts)

    def _workflow_retry_response(self, run, binding, check, layer, message, sources, failed_ids, modules,
                                 attempt, round_no, attempts):
        report = acceptance.failure_report(check["code"], message, layer=layer)
        report["failed_nodes"] = sorted(sources)
        report["failed_modules"] = sorted(modules)
        signature = rework.failure_signature([check], [], None)
        decision = rework.decide(passed=False, attempt=round_no, attempts=attempts, current=signature,
                                 previous=self._previous_signature(run["id"], attempt))
        nodes_to_reset = sorted(set(sources) | set(failed_ids))
        outcome = {
            "status": "FAILED", "checks": [check], "issues": [], "node_ids": nodes_to_reset,
            "agent": None, "acceptance": report, "entries": [], "signature": signature,
        }
        with self.store._write() as conn:
            self._settle_rework(conn, run, attempt, rework.DECISION_STATUS[decision], outcome)
            # 节点失败时不会走到 _finish_node，先把仍处于 RUNNING 的节点/尝试收尾为可重新调度。
            running_attempts = conn.execute(
                """SELECT id,node_id FROM execution_attempts WHERE run_id=? AND status='RUNNING'""",
                (run["id"],)).fetchall()
            for row in running_attempts:
                conn.execute("UPDATE execution_attempts SET status='FAILED' WHERE id=?", (row["id"],))
            conn.execute("""UPDATE execution_nodes SET status='PENDING',outcome=NULL,error_code=NULL
                            WHERE run_id=? AND status='RUNNING'""", (run["id"],))
            journal.append(conn, run, "rework.completed",
                           {"attempt": attempt, "status": rework.DECISION_STATUS[decision],
                            "signature": signature, "nodes": len(nodes_to_reset)})
            if decision in {"stalled", "exhausted"}:
                journal.append(conn, run, f"rework.{decision}", {"attempt": attempt})
            self._record_acceptance(conn, run, attempt, report)
            journal.append(conn, run, "acceptance.completed",
                           {**acceptance.progress_payload(report), "attempt": attempt})
            fallback = sorted(set(sources) | set(failed_ids)) or failed_ids
            contract = self._contract(binding)
            if decision == "rework":
                self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                tasks = repair.build_tasks(
                    attempt + 1, [check], [], binding=binding, contract=contract,
                    fallback_nodes=fallback)
                self._record_repair_tasks(conn, run, tasks)
                journal.append(conn, run, "repair.diagnosed", {
                    "attempt": attempt, "target_attempt": attempt + 1, "task_count": len(tasks),
                    "failed_layers": [layer], "failed_modules": modules})
                for task in tasks:
                    journal.append(conn, run, "repair.task.created", repair.task_summary(task))
            else:
                self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                tasks = repair.build_tasks(
                    attempt, [check], [], binding=binding, contract=contract,
                    fallback_nodes=fallback)
                self._record_repair_tasks(conn, run, tasks, status="FAILED")
                for task in tasks:
                    journal.append(conn, run, "repair.task.created", repair.task_summary(task))
        return decision

    def _settle_rework(self, conn, run, attempt, status, outcome=None):
        """记录一次尝试的结论；签名与失败证据是下一轮熔断和提示的唯一依据。"""
        self._record_rework(conn, run, attempt, status,
                            None if outcome is None else outcome.get("signature"),
                            [] if outcome is None else rework.evidence(outcome.get("checks", ()),
                                                                      outcome.get("issues", ()), attempt),
                            [] if outcome is None else outcome.get("node_ids", ()))

    @staticmethod
    def _record_rework(conn, run, attempt, status, signature, failures, nodes):
        now = timestamp()
        cycle = _current_cycle(conn, run["id"])
        conn.execute("""INSERT INTO execution_rework
                        (run_id,attempt,status,signature,failures_json,nodes_json,cycle,created_at,updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,attempt) DO UPDATE SET status=excluded.status,
                        signature=excluded.signature, failures_json=excluded.failures_json,
                        nodes_json=excluded.nodes_json, cycle=excluded.cycle, updated_at=excluded.updated_at""",
                     (run["id"], attempt, status, signature, dump(failures), dump(nodes), cycle, now, now))

    def _next_attempt(self, run_id):
        """下一轮编号：每个重试周期独立计算。

        首轮从 1 开始；本轮周期内的自动返工终态后不再自动递增；但用户/程序
        显式发起 retry 会在 `execution_retry_cycles` 写入新周期，从而重新获得
        完整的返工预算并继续全局递增的 attempt 编号（历史记录不丢失）。
        """
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            cycle = _current_cycle(conn, run_id)
            rows = conn.execute("SELECT attempt,status,cycle FROM execution_rework WHERE run_id=? ORDER BY attempt",
                                (run_id,)).fetchall()
        if not rows:
            return 1
        current = [row for row in rows if row["cycle"] == cycle]
        if not current:
            return rows[-1]["attempt"] + 1
        last = current[-1]
        if last["status"] in rework.TERMINAL:
            return None
        return last["attempt"] if last["status"] == "RUNNING" else last["attempt"] + 1

    def _attempt_round(self, run_id, attempt):
        """attempt 在所属重试周期内的轮次（1 起），用于判断返工预算与熔断。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            cycle = _current_cycle(conn, run_id)
            row = conn.execute("SELECT MIN(attempt) AS first FROM execution_rework WHERE run_id=? AND cycle=?",
                               (run_id, cycle)).fetchone()
        first = row["first"] if row is not None else None
        return 1 if first is None else max(1, attempt - first + 1)

    def _previous_signature(self, run_id, attempt):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            cycle = _current_cycle(conn, run_id)
            row = conn.execute("SELECT signature,cycle FROM execution_rework WHERE run_id=? AND attempt=?",
                               (run_id, attempt - 1)).fetchone()
        if row is None or row["cycle"] != cycle:
            return None
        return row["signature"]

    @staticmethod
    def _rework_scope(ir, node_ids, completed=None):
        """返工范围：失败节点 + 真正消费其产物的下游 + 尚未完成的下游。

        - ``artifact_ref`` 下游：会消费上游产物，上游改写后必须重新生成（或由
          artifact_cache 在输入未变时命中复用）。
        - ``control_edges`` 下游：只表达执行顺序；若该节点上一轮已 SUCCEEDED
          （``completed`` 包含它）则没有理由重写——测试断言/解析模块失败不应
          牵连同一条顺序链上的无关前端或其他后端任务。未完成的下游（被阻塞、
          未执行）仍需进入本轮范围恢复执行。
        ``completed=None`` 时保持旧语义（所有控制下游都纳入），供兼容调用。
        """
        data_children, control_children = {}, {}
        for ref in ir.get("data_bindings", ()):
            if ref.get("type") == "artifact_ref" and ref.get("from_node") and ref.get("to_node"):
                data_children.setdefault(ref["from_node"], set()).add(ref["to_node"])
        for edge in ir.get("control_edges", ()) or ():
            if edge.get("from") and edge.get("to"):
                control_children.setdefault(edge["from"], set()).add(edge["to"])
        scope, stack = set(node_ids), list(node_ids)
        finished = set(completed or ())
        while stack:
            current = stack.pop()
            for child in data_children.get(current, ()):
                if child not in scope:
                    scope.add(child)
                    stack.append(child)
            if completed is None:
                for child in control_children.get(current, ()):
                    if child not in scope:
                        scope.add(child)
                        stack.append(child)
            else:
                for child in control_children.get(current, ()):
                    if child not in scope and child not in finished:
                        scope.add(child)
                        stack.append(child)
        kinds = {node["node_id"]: node.get("kind") for node in ir["nodes"]}
        return sorted(node_id for node_id in scope if kinds.get(node_id) not in {"human", "build"})

    def _prepare_attempt(self, run, ir, attempt, checkpoint, baseline=None):
        """开始一轮尝试：首轮沿用检查点；返工轮先撤回目标节点的证据，再把失败证据交给它们。"""
        if attempt == 1:
            with self.store._write() as conn:
                self._settle_rework(conn, run, 1, "RUNNING")
            return {}, checkpoint
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT failures_json,nodes_json FROM execution_rework WHERE run_id=? AND attempt=?",
                               (run["id"], attempt - 1)).fetchone()
            current_row = conn.execute("SELECT status FROM execution_rework WHERE run_id=? AND attempt=?",
                                       (run["id"], attempt)).fetchone()
            completed = {item["node_id"] for item in conn.execute(
                "SELECT node_id FROM execution_nodes WHERE run_id=? AND status='SUCCEEDED'", (run["id"],))}
        previous = json.loads(row["nodes_json"]) if row is not None else []
        evidence = json.loads(row["failures_json"]) if row is not None else {}
        if not isinstance(previous, list):
            previous = []
        if not isinstance(evidence, dict):
            evidence = {}
        scope = self._rework_scope(ir, previous, completed)
        if current_row is not None and current_row["status"] == "RUNNING":
            # 同一轮尝试因等待审批/暂停后恢复执行：不得再次撤回已在本轮成功替换的节点，
            # 直接沿用已有检查点（包含本轮已成功节点）与失败证据继续未完成部分。
            if not scope:
                scope = self._rework_scope(ir, previous, None)
            previous_set = {item for item in previous if isinstance(item, str)}
            return ({node_id: {**evidence, "rework_target": node_id in previous_set}
                     for node_id in scope}, checkpoint)
        if not scope:
            # 兼容历史遗留在返工行里空节点列表的情况：从当前未完成节点推导可重跑范围；
            # 仍为空则明确失败，绝不发出 nodes=0 的空返工。
            with self.store.connect() as conn:
                conn.execute("BEGIN")
                rows = conn.execute("""SELECT node_id FROM execution_nodes
                                       WHERE run_id=? AND kind IN ('agent','llm','tool')
                                         AND status IN ('PENDING','FAILED','BLOCKED')""",
                                    (run["id"],)).fetchall()
            seeds = sorted({row["node_id"] for row in rows if row["node_id"] in {node["node_id"] for node in ir["nodes"]}})
            scope = self._rework_scope(ir, seeds)
            if scope:
                previous = sorted(set(previous) | set(seeds))
            else:
                seeds = [node["node_id"] for node in ir["nodes"] if node.get("kind") in {"agent", "llm", "tool"}]
                scope = self._rework_scope(ir, seeds)
            if not scope:
                raise ExecutionFailure("REWORK_SCOPE_EMPTY")
        now = timestamp()
        preserved = []
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._settle_rework(conn, run, attempt, "RUNNING")
            for node_id in scope:
                node_row = conn.execute(
                    "SELECT status,outcome,error_code FROM execution_nodes WHERE run_id=? AND node_id=?",
                    (run["id"], node_id)).fetchone()
                evidence_rows = [dict(row) for row in conn.execute(
                    """SELECT id,deliverable_id,path,sha256,size_bytes FROM execution_evidence
                       WHERE run_id=? AND node_id=? ORDER BY deliverable_id""", (run["id"], node_id))]
                if node_row is not None and node_row["status"] == "SUCCEEDED":
                    # 先归档旧证据与节点状态，而不是直接销毁：仅当新证据提交成功才真正取代；
                    # 本轮失败/取消/验证不通过时由 _rollback_retracted 原样恢复。
                    conn.execute("""INSERT INTO execution_rework_archive
                        (run_id,node_id,attempt,node_status,node_outcome,node_error_code,evidence_json,
                         stashed_files_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,node_id) DO UPDATE SET attempt=excluded.attempt,
                        node_status=excluded.node_status,node_outcome=excluded.node_outcome,
                        node_error_code=excluded.node_error_code,evidence_json=excluded.evidence_json,
                        stashed_files_json='[]',created_at=excluded.created_at""",
                                 (run["id"], node_id, attempt, node_row["status"], node_row["outcome"],
                                  node_row["error_code"], dump(evidence_rows), "[]", now))
                    preserved.append(node_id)
                conn.execute("DELETE FROM execution_evidence WHERE run_id=? AND node_id=?", (run["id"], node_id))
                conn.execute("""UPDATE execution_nodes SET status='PENDING',outcome=NULL,error_code=NULL
                                WHERE run_id=? AND node_id=? AND status='SUCCEEDED'""", (run["id"], node_id))
            running = conn.execute("""UPDATE execution_repair_tasks SET status='RUNNING',updated_at=?
                                      WHERE run_id=? AND attempt=? AND status='OPEN'""",
                                   (now, run["id"], attempt)).rowcount
            if running:
                tasks = [dict(row) for row in conn.execute(
                    """SELECT task_id,layer,node_id,module,code FROM execution_repair_tasks
                       WHERE run_id=? AND attempt=? ORDER BY task_id""", (run["id"], attempt))]
                journal.append(conn, run, "repair.started", {"attempt": attempt, "tasks": tasks})
            journal.append(conn, run, "rework.started", {
                "attempt": attempt, "nodes": len(scope), "scope": list(scope),
                "preserved_evidence": len(preserved)})
        workspace, checkpoint = load_checkpoint(self.store, self.root, run, ir)
        stashed = retract_outputs(workspace, {node["node_id"]: node for node in ir["nodes"]}, scope, baseline,
                                  stash_dir=workspace / ".rework-stash" / str(attempt))
        if stashed:
            with self.store._write() as conn:
                for node_id, names in stashed.items():
                    conn.execute("""UPDATE execution_rework_archive SET stashed_files_json=?
                                    WHERE run_id=? AND node_id=?""", (dump(names), run["id"], node_id))
        previous_set = {item for item in previous if isinstance(item, str)}
        # 标记真正被返工的失败节点：它们必须重跑模型（不能命中旧缓存），下游节点若输入未变可复用缓存。
        return {node_id: {**evidence, "rework_target": node_id in previous_set} for node_id in scope}, checkpoint

    def _rollback_retracted(self, run, workspace=None):
        """把本轮尚未被新证据取代的返工前证据与工作区文件恢复原状（失败/取消兜底）。"""
        restored, stash_items = [], []
        with self.store._write() as conn:
            rows = conn.execute("SELECT * FROM execution_rework_archive WHERE run_id=? ORDER BY node_id",
                                (run["id"],)).fetchall()
            for row in rows:
                current = conn.execute("SELECT status FROM execution_nodes WHERE run_id=? AND node_id=?",
                                       (run["id"], row["node_id"])).fetchone()
                if current is not None and current["status"] == "SUCCEEDED":
                    conn.execute("DELETE FROM execution_rework_archive WHERE run_id=? AND node_id=?",
                                 (run["id"], row["node_id"]))
                    continue
                for item in json.loads(row["evidence_json"] or "[]"):
                    conn.execute("""INSERT INTO execution_evidence
                        (id,run_id,node_id,deliverable_id,path,sha256,size_bytes) VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,node_id,deliverable_id) DO UPDATE SET id=excluded.id,
                        path=excluded.path,sha256=excluded.sha256,size_bytes=excluded.size_bytes""",
                                 (item["id"], run["id"], row["node_id"], item["deliverable_id"], item["path"],
                                  item["sha256"], item["size_bytes"]))
                conn.execute("""UPDATE execution_nodes SET status=?,outcome=?,error_code=?
                                WHERE run_id=? AND node_id=?""",
                             (row["node_status"], row["node_outcome"], row["node_error_code"],
                              run["id"], row["node_id"]))
                names = json.loads(row["stashed_files_json"] or "[]")
                if names:
                    stash_items.append((int(row["attempt"]), names))
                conn.execute("DELETE FROM execution_rework_archive WHERE run_id=? AND node_id=?",
                             (run["id"], row["node_id"]))
                restored.append(row["node_id"])
            if restored:
                journal.append(conn, run, "rework.rolled_back", {
                    "nodes": sorted(restored), "restored_evidence": len(restored)})
        if restored:
            root = workspace or (self.root / run["id"])
            for attempt, names in stash_items:
                restore_stashed(root, root / ".rework-stash" / str(attempt), names)
        return restored

    def _progress(self, run, event_type, payload):
        with self.store._write() as conn:
            journal.append(conn, run, event_type, payload)

    def _assemble_and_verify(self, run, binding, run_workspace, isolated, attempt=1):
        """计划派生的收尾：按 target_path 组装，再在组装目录内独立执行五层验收。

        验证结论只影响交付资格与是否返工，不改变节点执行事实；但执行是否最终
        成功由五层验收决定：验收失败且返工无法消除时，Run 以 ACCEPTANCE_FAILED
        结束，不再把仅通过静态检查的执行标成成功。
        """
        try:
            outcome = self._assemble_and_verify_strict(run, binding, run_workspace, isolated, attempt=attempt)
        except (ExecutionFailure, OSError) as error:
            # 宿主自身的组装或校验失败同样只影响交付资格，不回滚已完成的执行事实。
            code = getattr(error, "code", "ASSEMBLY_FAILED")
            report = acceptance.failure_report(code, str(error))
            with self.store._write() as conn:
                self._record_assembly(conn, run, "FAILED", [], [{"code": code}], None, None)
                journal.append(conn, run, "assembly.failed", {"code": code, "status": "FAILED"})
            outcome = {"status": "FAILED", "checks": [], "issues": [{"code": code}],
                       "node_ids": [], "agent": None, "acceptance": report, "entries": []}
        outcome["signature"] = rework.failure_signature(outcome.get("checks", ()), outcome.get("issues", ()),
                                                        outcome.get("agent"))
        return outcome

    @staticmethod
    def _contract(binding):
        for node in (binding.get("ir") or {}).get("nodes") or ():
            context = node.get("task_context") if isinstance(node, dict) else None
            if isinstance(context, dict) and isinstance(context.get("engineering_contract"), dict):
                return context["engineering_contract"]
        return None

    def _artifact_cache(self):
        return artifact_cache.ArtifactCache(self.root)

    @staticmethod
    def _cache_eligible(base_files, profile):
        if base_files or profile not in {DEEPSEEK_PROFILE, DELEGATION_PROFILE}:
            return False
        return os.getenv("FLOWSTUDIO_DISABLE_ARTIFACT_CACHE", "").strip().casefold() not in {"1", "true", "yes"}

    @staticmethod
    def _cache_rework_target(previous_failures):
        return bool(isinstance(previous_failures, dict) and previous_failures.get("rework_target"))

    def _materialize_cached_artifacts(self, workspace, node, check, cached):
        """把校验通过的缓存产物写入当前节点工作区（沿用候选命名规则），失败返回 None。"""
        from pathlib import Path

        from .real_runtime import CHECK_EXTENSIONS, _candidate_stem

        by_id = {item["deliverable_id"]: item for item in cached or ()}
        ports = node.get("output_ports") or []
        if not ports or any(port.get("id") not in by_id for port in ports):
            return None
        extension = CHECK_EXTENSIONS.get(check.get("kind"), "json")
        files = _Workspace(workspace)
        planned = [(f"{_candidate_stem(node['node_id'], port['id'])}.v1.{extension}", by_id[port["id"]], port["id"])
                   for port in ports]
        if any((Path(workspace) / filename).exists() for filename, _, _ in planned):
            return None
        written, evidence = [], []
        try:
            for filename, entry, deliverable in planned:
                data = Path(entry["path"]).read_bytes()
                if len(data) != entry["size_bytes"] or sha256(data).hexdigest() != entry["sha256"]:
                    raise ExecutionFailure("CACHE_ENTRY_INVALID")
                files.write(filename, data)
                written.append(filename)
                evidence.append({"id": new_id(), "deliverable_id": deliverable, "path": filename,
                                 "sha256": entry["sha256"], "size_bytes": entry["size_bytes"]})
        except (ExecutionFailure, OSError, ValueError, KeyError):
            for name in written:
                try:
                    files.discard(name)
                except Exception:
                    pass
            return None
        return evidence

    def _store_cached_artifacts(self, cache_key, workspace, evidence, node, emit):
        """节点成功后把已验证产物写入跨 Run 内容寻址缓存；缓存写入失败不影响本次执行。"""
        try:
            files = _Workspace(workspace)
            entries = []
            for item in evidence:
                data = files.read(item["path"])
                entries.append({"deliverable_id": item["deliverable_id"], "sha256": item["sha256"],
                                "size_bytes": item["size_bytes"], "content": data})
            if not entries or len(entries) != len(node.get("output_ports") or []):
                return
            self._artifact_cache().store(cache_key, entries)
            emit("artifact.cache.stored", {"fingerprint": cache_key[:16], "artifacts": len(entries)})
        except Exception:
            return

    @staticmethod
    def _record_acceptance(conn, run, attempt, report):
        conn.execute("""INSERT INTO execution_acceptance (run_id,attempt,status,report_json,updated_at)
                        VALUES (?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET attempt=excluded.attempt,
                        status=excluded.status, report_json=excluded.report_json, updated_at=excluded.updated_at""",
                     (run["id"], attempt, report.get("status", "FAILED"), dump(report), timestamp()))

    @staticmethod
    def _record_repair_tasks(conn, run, tasks, status="OPEN"):
        now = timestamp()
        for task in tasks:
            conn.execute("""INSERT INTO execution_repair_tasks
                (run_id,task_id,attempt,layer,node_id,module,status,code,reason,failures_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(run_id,task_id) DO UPDATE SET layer=excluded.layer, node_id=excluded.node_id,
                module=excluded.module, status=excluded.status, code=excluded.code, reason=excluded.reason,
                failures_json=excluded.failures_json, updated_at=excluded.updated_at""",
                     (run["id"], task["task_id"], task.get("attempt", 1), task.get("layer", "L1"),
                      task.get("node_id"), task.get("module"), status, task.get("code"), task.get("reason", ""),
                      dump(task.get("failures", [])), now, now))

    @staticmethod
    def _update_repair_tasks(conn, run_id, attempt, status):
        return conn.execute("UPDATE execution_repair_tasks SET status=?,updated_at=? WHERE run_id=? AND attempt=?",
                            (status, timestamp(), run_id, attempt)).rowcount

    @staticmethod
    def _repair_tasks(conn, run_id):
        return journal.repair_task_records(conn, run_id)

    def _run_unittest(self, root, checks, python):
        """L3：发现并执行全部已交付单元测试（不依赖测试是否位于根目录）。"""
        directories = sorted({
            path.parent.relative_to(root) for path in root.rglob("*test*.py")
            if path.is_file() and "verification" not in path.relative_to(root).parts
        }, key=lambda value: (len(value.parts), str(value)))
        # 若父目录本身可独立发现测试，则不再重复执行子目录。
        chosen = []
        for directory in directories:
            relative = str(directory).replace(".", "") if str(directory) == "." else str(directory).replace("\\", "/")
            if any(parent == relative or relative.startswith(parent.rstrip("/") + "/") for parent in chosen):
                continue
            chosen.append(relative)
        if not chosen:
            checks.append({"case_id": "unittest", "status": "NOT_RUN", "exit_code": None, "duration_ms": 0,
                           "stdout_tail": "", "stderr_tail": "NO_TEST_FILES"})
            return
        passed_all, failures, tails, duration = True, 0, [], 0
        for directory in chosen:
            target = "." if directory == "." else directory
            outcome = assembly_verify._execute(
                root, [python, "-m", "unittest", "discover", "-s", target, "-p", "*test*.py"], 120)
            duration += outcome.get("duration_ms") or 0
            if outcome.get("status") != "PASS":
                passed_all = False
                failures += 1
                tail = ((outcome.get("stderr_tail") or "") + "\n" + (outcome.get("stdout_tail") or "")).strip()
                tails.append(f"[{target}] {tail[-1200:]}")
        checks.append({"case_id": "unittest", "status": "PASS" if passed_all else "FAIL",
                       "exit_code": 0 if passed_all else 1, "duration_ms": duration,
                       "stdout_tail": "\n".join(tails)[-assembly_verify.MAX_TAIL:] if not passed_all else "",
                       "stderr_tail": ("\n".join(tails)[-assembly_verify.MAX_TAIL:] if not passed_all
                                       else f"{len(chosen)} 组单元测试通过")})

    def _assemble_and_verify_strict(self, run, binding, run_workspace, isolated, attempt=1):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            items = journal.artifacts(conn, run["id"])
        if not items:
            return {"status": "PASSED", "checks": [], "issues": [], "node_ids": [], "agent": None,
                    "acceptance": None, "entries": []}
        entries, issues = assembly.plan(items, assembly.port_paths(binding))
        root = run_workspace / assembly.ASSEMBLY_DIR
        if issues:
            with self.store._write() as conn:
                self._record_assembly(conn, run, "FAILED", [], issues, None, None)
                journal.append(conn, run, "assembly.failed", {"issues": issues[:10], "status": "FAILED"})
            report = acceptance.failure_report(issues[0].get("code", "ASSEMBLY_FAILED"),
                                               str(issues[0].get("message", "")))
            return {"status": "FAILED", "checks": [], "issues": issues, "node_ids": [], "agent": None,
                    "acceptance": report, "entries": entries}
        self._progress(run, "assembly.started", {"files": len(entries)})
        # 组装目录必须是本次产物的完整快照，避免恢复运行时残留旧文件进入交付包。
        if root.exists():
            shutil.rmtree(root)
        assembly.materialize(root, entries, lambda item: read_evidence(run_workspace, item, isolated=isolated))
        contract = self._contract(binding)
        fixture = (binding.get("configuration") or {}).get("profile_revision") == PROFILE
        entries_for_acceptance = (
            [{**entry, "target_path": "artifact.json"} for entry in entries] if fixture else entries)
        service_entries = [] if fixture else service_probe.detect_service_entries(root, entries)
        service_paths = [item["path"] for item in service_entries]
        python = str(assembly_verify.registered_interpreter())

        # L1：语法检查；L3：单元测试；entry 作为脚本入口由 L4 归类。
        checks = [{"case_id": "compile", **assembly_verify._execute(
            root, [python, "-m", "compileall", "-q", "."], 30)}]
        self._run_unittest(root, checks, python)
        entry_name = assembly_verify.entry_file(root)
        if entry_name and entry_name in service_paths:
            entry_name = None
        if entry_name is None:
            checks.append({"case_id": "entry", "status": "NOT_RUN", "exit_code": None, "duration_ms": 0,
                           "stdout_tail": "", "stderr_tail": "SERVICE_ENTRY_DEFERRED" if service_entries
                           else "NO_ENTRY_FILE"})
        else:
            checks.append({"case_id": "entry", **assembly_verify._execute(root, [python, entry_name], 60)})
        host_checks = list(checks)
        self._progress(run, "assembly.host.completed", _checklist(host_checks))
        if verification_agent.enabled(os.getenv("FLOWSTUDIO_ENABLE_VERIFICATION_AGENT", ""), self.model, binding):
            self._progress(run, "assembly.agent.started", {})
        agent = self._agent_verification(binding, root, entries, run_workspace, isolated)

        # L2：真实导入模块 + 运行期接口匹配，以及冻结契约的静态接口测试。
        package_files = None
        try:
            _, package_files = contract_verify._split_inputs(root, binding)
        except Exception:
            package_files = None
        security_checks = []
        if not fixture and any(str(entry.get("target_path", "")).casefold().endswith(".py") for entry in entries):
            security_checks = security_check.check_root(root, entries, package_files=package_files, contract=contract)
            if security_checks:
                checks.extend(security_checks)
                self._progress(run, "assembly.security.completed", _checklist(security_checks))
        imports_checks = [] if fixture else interface_check.check_imports(
            root, entries, binding=binding, contract=contract, package_files=package_files,
            skip_paths=service_paths)
        if not fixture and not imports_checks and any(
                str(entry.get("target_path", "")).casefold().endswith(".py") for entry in entries):
            imports_checks = [{"case_id": "imports", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                               "stdout_tail": "", "stderr_tail": "SERVICE_ENTRY_ONLY"}]
        if imports_checks:
            checks.extend(imports_checks)
            self._progress(run, "assembly.imports.completed", _checklist(imports_checks))
        # 契约测试在独立验证代理写入测试之后生成，避免其清理 verification 目录时被删除。
        contract_checks, contract_file = ([], None) if fixture else contract_verify.verify(root, binding)
        if not fixture and contract and package_files:
            contract_checks = interface_check.check_contract_rules(
                root, contract=contract, package_files=package_files) + contract_checks
        if contract_checks:
            checks.extend(contract_checks)
            self._progress(run, "assembly.contract.completed", _checklist(contract_checks))
        consistency_checks = [] if fixture else test_consistency.check_root(
            root, entries, package_files=package_files)
        if consistency_checks:
            checks.extend(consistency_checks)
            self._progress(run, "assembly.tests.completed", _checklist(consistency_checks))

        # L4：真实启动本机服务并通过 HTTP 探测首页、健康检查与契约 API。
        service_checks = service_probe.probe_service(root, entries, contract=contract) if service_entries else []
        if service_checks:
            checks.extend(service_checks)
            self._progress(run, "assembly.service.completed", _checklist(service_checks))

        # L5：真实无头浏览器与 E2E 场景。
        browser_checks, _browser_outcome = self._browser_verification(binding, root, entries)
        if browser_checks:
            checks.extend(browser_checks)
            self._progress(run, "assembly.browser.completed", _checklist(browser_checks))
        if agent is not None:
            if agent["status"] == "FAILED" or (agent["status"] != "PASSED"
                                               and not any(item.get("status") == "FAIL" for item in agent["checks"])):
                checks.append({"case_id": "agent:verification", "status": "FAIL", "exit_code": 1,
                               "duration_ms": 0, "stdout_tail": "",
                               "stderr_tail": str(agent.get("message") or f"VERIFICATION_AGENT_{agent['status']}")})
            elif agent["status"] == "PASSED":
                checks.append({"case_id": "agent:verification", "status": "PASS", "exit_code": 0,
                               "duration_ms": 0, "stdout_tail": "", "stderr_tail": ""})
        host_passed = all(item.get("status") == "PASS" for item in checks if item.get("status") != "NOT_RUN")
        if agent is not None:
            self._progress(run, "assembly.agent.completed", {
                "status": agent["status"], "attempts": agent["attempts"], "files": len(agent["files"]),
                "route": None if agent["status"] == "ERROR" else verification_agent.route(host_passed, agent),
                "code": agent["message"] if agent["status"] == "ERROR" else None})
        assembly_verify.cleanup(root)
        paths = [entry["target_path"] for entry in entries]
        if agent is not None and agent["status"] != "ERROR":
            paths.extend(item["path"] for item in agent["files"])
        if contract_file is not None:
            paths.append(contract_file)
        archive, archive_sha = self._archive(root, paths)
        cold = self._cold_verify(run, archive, run_workspace) if archive else []

        has_frontend = any(
            str(entry.get("target_path", "")).replace("\\", "/").casefold() in {"frontend.html"}
            or str(entry.get("target_path", "")).replace("\\", "/").casefold().startswith("frontend/")
            for entry in entries)
        browser_state, browser_reason = None, None
        if has_frontend and not browser_checks:
            browser_state = "skipped"
            browser_reason = browser_verify.unavailable_reason() or "browser_verification_skipped"
        all_checks = list(checks)
        if agent is not None and agent["status"] != "ERROR":
            all_checks.extend(agent["checks"])
        all_checks.extend(cold)
        report = acceptance.assess(all_checks, entries_for_acceptance, delivery=False, contract=contract,
                                   service_entry=bool(service_entries), browser_state=browser_state,
                                   browser_reason=browser_reason)
        # 缺失层（例如没有单元测试）在验收报告里是失败项，也必须进入返工证据与修复任务。
        reported = {(item.get("case_id"), str(item.get("code") or ""))
                    for item in all_checks if item.get("status") == "FAIL"}
        synthetic = []
        for failure in acceptance.failure_checks(report):
            key = (failure.get("case_id"), str(failure.get("code") or ""))
            if key in reported:
                continue
            reported.add(key)
            synthetic.append({**failure, "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                              "stderr_tail": failure.get("message") or failure.get("code") or "",
                              "stdout_tail": ""})
        outcome_checks = all_checks + synthetic
        agent_passed = agent is None or agent["status"] in {"PASSED", "ERROR"}
        passed = acceptance.passed(report) and agent_passed
        with self.store._write() as conn:
            self._record_assembly(conn, run, "PASSED" if passed else "FAILED", entries, [], archive, archive_sha)
            for item in host_checks:
                self._record_check(conn, run["id"], item, "HOST")
            for item in security_checks + imports_checks + contract_checks + consistency_checks + service_checks + browser_checks:
                origin = "CONTRACT" if item.get("case_id", "").startswith("contract:") else (
                    "BROWSER" if item.get("case_id", "").startswith("browser") else "HOST")
                self._record_check(conn, run["id"], item, origin)
            if agent is not None:
                if agent["status"] != "ERROR":
                    self._record_agent(conn, run, agent, host_passed)
                for item in agent["checks"]:
                    self._record_check(conn, run["id"], item, "AGENT")
            for item in cold:
                self._record_check(conn, run["id"], item, "COLD")
            journal.append(conn, run, "assembly.created", {
                "status": "PASSED" if passed else "FAILED", "files": len(entries),
                "checks": [{"case_id": item["case_id"], "status": item["status"]} for item in host_checks],
                "independent": None if agent is None else {
                    "status": agent["status"], "route": verification_agent.route(host_passed, agent),
                    "files": len(agent["files"])},
                "contract": [{"case_id": item["case_id"], "status": item["status"]} for item in contract_checks],
                "browser": [{"case_id": item["case_id"], "status": item["status"]} for item in browser_checks],
                "cold": [{"case_id": item["case_id"], "status": item["status"]} for item in cold],
                "acceptance": acceptance.progress_payload(report),
                "archive_sha256": archive_sha})
        node_package, package_nodes = repair.node_context(binding)
        mapped = {node for node in report.get("failed_nodes") or () if isinstance(node, str)}
        for module in report.get("failed_modules") or ():
            mapped |= set(package_nodes.get(module, ()))
        failing = [item for item in outcome_checks if item.get("status") == "FAIL"]
        if failing:
            mapped |= set(rework.failure_nodes(failing, entries))
            # 只命中测试文件时，用静态 import 找出被测实现节点，避免把无关任务全部返工。
            mapped |= set(rework.imported_nodes(root, entries, failing))
            if not mapped:
                mapped = set(rework.fallback_nodes(entries, failing))
        node_ids = sorted(mapped) if mapped else rework.fallback_nodes(entries, [])
        return {"status": "PASSED" if passed else "FAILED", "checks": outcome_checks, "issues": [],
                "node_ids": node_ids, "agent": None if agent is None else agent["status"],
                "acceptance": report, "entries": entries}

    @staticmethod
    def _browser_verification(binding, root, entries):
        """对组装后的前端页面执行真实无头浏览器验收；不可用时返回空列表（静态门禁仍生效）。"""
        frontend_files, e2e_documents = {}, {}
        frontend_nodes, e2e_nodes = set(), set()
        for entry in entries:
            path = str(entry.get("target_path") or "").replace("\\", "/")
            source = root / path
            if not source.is_file():
                continue
            node_id = entry.get("node_id")
            if path == frontend_project.FRONTEND_ENTRY or frontend_project.is_companion_path(path):
                try:
                    frontend_files[path] = source.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                             "stdout_tail": "", "stderr_tail": "FRONTEND_SOURCE_UNREADABLE",
                             "node_ids": [node_id] if node_id else []}], None
                if node_id:
                    frontend_nodes.add(node_id)
            elif frontend_e2e.is_spec_path(path):
                try:
                    e2e_documents[path] = source.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                             "stdout_tail": "", "stderr_tail": "FRONTEND_E2E_UNREADABLE",
                             "node_ids": [node_id] if node_id else []}], None
                if node_id:
                    e2e_nodes.add(node_id)
        if frontend_project.FRONTEND_ENTRY not in frontend_files:
            return [], None
        projection, capabilities = None, set()
        for node in (binding.get("ir") or {}).get("nodes") or ():
            context = node.get("task_context") if isinstance(node, dict) else None
            if not isinstance(context, dict):
                continue
            if projection is None and isinstance(context.get("engineering_contract"), dict):
                projection = context["engineering_contract"]
            ui_design = context.get("ui_design") if isinstance(context.get("ui_design"), dict) else {}
            capabilities.update(item.get("id") for item in ui_design.get("capabilities") or ()
                                if isinstance(item, dict) and isinstance(item.get("id"), str))
        try:
            outcome = browser_verify.verify_project(
                frontend_files, contract=projection, capabilities=sorted(capabilities),
                e2e_documents=e2e_documents)
        except Exception as error:  # 浏览器探针属于附加宿主验收，环境异常不能伪装成通过
            return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                     "stdout_tail": "", "stderr_tail": f"BROWSER_VERIFY_ERROR: {type(error).__name__}",
                     "node_ids": sorted(frontend_nodes)}], None
        status = outcome.get("status")
        if status == "skipped":
            return [], None
        if status == "passed":
            return [{"case_id": "browser:frontend", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                     "stdout_tail": "", "stderr_tail": "", "node_ids": []}], outcome
        failures = outcome.get("failures") or []
        categories = {item.get("category") for item in failures}
        nodes = set(frontend_nodes)
        if "e2e" in categories:
            nodes |= e2e_nodes
        message = "；".join(f"{item.get('code')}: {item.get('message')}" for item in failures[:6])[:2000]
        return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                 "stdout_tail": "", "stderr_tail": message or "BROWSER_VERIFY_FAILED",
                 "node_ids": sorted(node for node in nodes if node)}], outcome

    def _cold_verify(self, run, archive, run_workspace):
        """把刚封好的 ZIP 解到干净目录重跑，证明交付包本身可复现。"""
        directory = run_workspace / "cold-verify"
        self._progress(run, "assembly.cold.started", {})
        try:
            results = assembly_verify.cold_run(run_workspace / archive, directory)
        except (ExecutionFailure, OSError) as error:
            results = [{"case_id": "cold:archive", "status": "FAIL", "exit_code": None, "duration_ms": 0,
                        "stdout_tail": "", "stderr_tail": getattr(error, "code", "COLD_VERIFY_FAILED")}]
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        self._progress(run, "assembly.cold.completed", _checklist(results))
        return results

    def _agent_verification(self, binding, root, entries, run_workspace, isolated):
        if not verification_agent.enabled(os.getenv("FLOWSTUDIO_ENABLE_VERIFICATION_AGENT", ""), self.model, binding):
            return None
        try:
            return verification_agent.execute(
                self.model, self.model_secret, root, entries, binding,
                lambda item: read_evidence(run_workspace, item, isolated=isolated))
        except Exception as error:  # 独立验证是附加证据，自身故障不能兜底成产物缺陷。
            logger.warning("verification_agent_failed error_type=%s", type(error).__name__)
            return {"status": "ERROR", "checks": [], "files": [],
                    "usage": {"input_tokens": 0, "output_tokens": 0}, "attempts": 0,
                    "message": "AGENT_INTERNAL_ERROR"}

    @staticmethod
    def _record_check(conn, run_id, item, origin):
        conn.execute("""INSERT INTO execution_verifications
            (run_id,case_id,status,exit_code,duration_ms,stdout_tail,stderr_tail,origin) VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id,case_id) DO UPDATE SET status=excluded.status, exit_code=excluded.exit_code,
            duration_ms=excluded.duration_ms, stdout_tail=excluded.stdout_tail, stderr_tail=excluded.stderr_tail,
            origin=excluded.origin""",
                     (run_id, item["case_id"], item["status"], item.get("exit_code"),
                      item.get("duration_ms"), item.get("stdout_tail", ""), item.get("stderr_tail", ""), origin))

    @staticmethod
    def _record_agent(conn, run, agent, host_passed):
        conn.execute("""INSERT INTO execution_verification_agent
            (run_id,status,route,attempts,input_tokens,output_tokens,files_json,checks_json,message,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id) DO UPDATE SET status=excluded.status, route=excluded.route,
            attempts=excluded.attempts, input_tokens=excluded.input_tokens,
            output_tokens=excluded.output_tokens, files_json=excluded.files_json,
            checks_json=excluded.checks_json, message=excluded.message, created_at=excluded.created_at""",
                     (run["id"], agent["status"], verification_agent.route(host_passed, agent),
                      agent["attempts"], agent["usage"]["input_tokens"], agent["usage"]["output_tokens"],
                      dump(agent["files"]), dump(agent["checks"]), agent["message"], timestamp()))

    @staticmethod
    def _record_assembly(conn, run, status, entries, issues, archive, archive_sha):
        files = [{"node_id": row["node_id"], "deliverable_id": row["deliverable_id"],
                  "target_path": row["target_path"], "sha256": row["sha256"], "size_bytes": row["size_bytes"],
                  "inferred": row.get("target_path_inferred", False),
                  "role": row.get("role", "CODE"), "self_authored": bool(row.get("self_authored"))}
                 for row in entries]
        conn.execute("""INSERT INTO execution_assemblies
            (run_id,status,entries_json,issues_json,archive_path,archive_sha256,created_at) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(run_id) DO UPDATE SET status=excluded.status, entries_json=excluded.entries_json,
            issues_json=excluded.issues_json, archive_path=excluded.archive_path,
            archive_sha256=excluded.archive_sha256, created_at=excluded.created_at""",
                     (run["id"], status, dump(files), dump(issues), archive, archive_sha, timestamp()))

    @staticmethod
    def _archive(root, paths):
        """只打包计划内条目与独立测试：验证过程产生的临时文件不得进入交付包。"""
        path = root.parent / "assembly.zip"
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            for item in sorted(set(paths)):
                archive.write(root / item, item)
        return path.name, sha256(path.read_bytes()).hexdigest()

    def _execute_node(self, run, ir_node, ir, resources, configuration, requirements, run_workspace, inputs, *,
                      isolated, cancelled, baseline=None, previous_failures=None, rework_attempts=1):
        source = ir["source"]
        node_id = ir_node["node_id"]
        is_agent = ir_node["kind"] == "agent"
        # 整轮上限由 IR 的节点预算派生，避免固定额度先于节点预算耗尽；返工时按尝试次数放大。
        run_limits = run_budget_limits(ir, rework_attempts)
        if cancelled():
            raise ExecutionFailure(CANCELED)
        resource = resources[ir_node["resource_binding_id"]]
        profile, budget = resource["profile_revision"], ir_node.get("model_budget", resource["budget"])
        subject = None
        delivery = ir.get("delivery")
        is_build = delivery is not None and node_id == delivery["build_node_id"]
        if ir_node["kind"] == "human" or is_build:
            subject = {"action": "python.web.build" if is_build else "human_gate",
                       "title": ir_node["title"], "node_id": node_id,
                       "binding_id": run["binding_id"], "run_id": run["id"],
                       "inputs": [{"id": item["id"], "sha256": item["sha256"], "port": item["input_port"]}
                                  for item in inputs]}
            if is_build:
                subject["profile"] = delivery["profile"]
        claim = self._start_node(run, source, node_id, profile, budget, subject)
        if isinstance(claim, controls.Deferred):
            raise claim
        node, attempt = claim
        workspace = prepare_workspace(run_workspace / "nodes", attempt["id"]) if isolated else run_workspace
        if isolated:
            inputs = stage_inputs(run_workspace, workspace, inputs)
        base_files = baseline.files_for(node_id) if baseline else {}
        if base_files:
            inputs = [*inputs, *baseline.stage(workspace, base_files)]
        cache_key, cache_hit = None, False

        def emit(event_type, payload, activity_id=None, *, child=None):
            with self.store._write() as conn:
                journal.require_active_attempt(conn, run, node, attempt)
                if event_type in {"tool.started", "model.started", "agent.spawned"}:
                    if cancelled():
                        raise ExecutionFailure(CANCELED)
                    self._require_not_canceled(conn, run["id"])
                    self._require_current(conn, source)
                if journal.repeated_completion(conn, run, attempt, event_type, activity_id, payload,
                                               child.id if child else attempt["agent_id"]):
                    return
                journal.track_intent(conn, run, attempt, event_type, payload, activity_id)
                journal.track_model_reservation(conn, run, event_type, payload, activity_id, run_limits)
                if not is_agent or profile == PROFILE:
                    journal.append(conn, run, event_type, payload, node=node, attempt=attempt,
                                   activity_id=activity_id)
                else:
                    parent_id = attempt["agent_id"]
                    journal.agent_event(conn, run, node, attempt, agent_id=child.id if child else parent_id,
                                        parent_agent_id=parent_id if child else None, event_type=event_type,
                                        payload=payload, activity_id=activity_id)

        def record_child(child, event_type, payload, activity_id=None):
            emit(event_type, payload, activity_id, child=child)

        def user_messages(child=None):
            with self.store._write() as conn:
                self._require_not_canceled(conn, run["id"])
                journal.require_active_attempt(conn, run, node, attempt)
                parent_id = attempt["agent_id"]
                return controls.take_instructions(conn, run, node, attempt, child.id if child else parent_id,
                                                   parent_id if child else None)

        if is_agent:
            requirement_ids = set(ir_node["requirement_refs"])
            requirement_ids.update(ref["requirement_id"] for ref in ir["data_bindings"]
                                   if ref["to_node"] == node_id and ref["type"] == "spec_ref")
            source_tasks = {row["node_id"]: row["source_task_id"] for row in ir["nodes"]}
            inputs = [{**entry, "source_task_id": source_tasks.get(entry.get("node_id"))} for entry in inputs]
            arguments = {"node": ir_node, "source": source,
                         "requirements": {key: requirements[key] for key in sorted(requirement_ids)},
                         "input_artifacts": inputs, "emit": emit, "staged_inputs": isolated}
            if profile == PROFILE:
                evidence = execute_node(workspace, **arguments)
            else:
                guidance, checker, port_checks = None, None, None
                node_check = configuration["check"]
                node_context = ir_node.get("task_context") if isinstance(ir_node.get("task_context"), dict) else {}
                ui_design = node_context.get("ui_design") if isinstance(node_context.get("ui_design"), dict) else {}
                ui_capabilities = [item.get("id") for item in ui_design.get("capabilities", [])
                                   if isinstance(item, dict) and item.get("id")]
                html_guidance = frontend_design_guidance(ui_design)

                def html_check():
                    return {"kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES,
                            "capabilities": ui_capabilities,
                            "host_integration": bool((ui_design.get("host_integration") or {}).get("required"))}

                e2e_output = any(
                    frontend_e2e.is_spec_path(str(port.get("target_path") or "").replace("\\", "/"))
                    for port in ir_node["output_ports"])
                frontend_output = any(
                    str(port.get("target_path") or "").replace("\\", "/").casefold() == "frontend.html"
                    for port in ir_node["output_ports"])
                if e2e_output:
                    node_check = {"kind": "json", "required_names": [], "max_bytes": frontend_e2e.MAX_SPEC_BYTES}
                    guidance = frontend_e2e.GUIDANCE
                elif frontend_output:
                    node_check = html_check()
                    guidance = html_guidance
                if base_files:
                    arguments["node"] = {**ir_node, "output_ports": [
                        {**port, "description": f"{port.get('description', '')} Git path: {base_files[port['id']]['path']}."}
                        if port["id"] in base_files else port for port in ir_node["output_ports"]
                    ]}
                    guidance = ((html_guidance + " ") if frontend_output else "") + (
                        "In workspace inputs, git-base identifies the original committed file for "
                        "the output with the same deliverable ID. Read it using read_content. "
                        "Write its full changed text to that output. The host verifies the original "
                        "digest and publishes the diff. Use null as expected_sha256 for your first candidate.")

                    def checker(artifacts):
                        return [{"deliverable_id": item["deliverable_id"], "code": "GIT_BASE_NO_CHANGE"}
                                for item in artifacts if item["deliverable_id"] in base_files
                                and item["sha256"] == base_files[item["deliverable_id"]]["sha256"]]
                host_context = baseline.context() if baseline else []
                if host_context:
                    # 宿主项目上下文：把既有角色/权限/模型/约定片段交给节点，避免另起一套与宿主冲突的权限体系。
                    node_context_now = (arguments["node"].get("task_context")
                                        if isinstance(arguments["node"].get("task_context"), dict) else {})
                    arguments["node"] = {**arguments["node"], "task_context": {
                        **node_context_now,
                        "host_project": {"repository_id": baseline.snapshot.get("repository_id"),
                                         "context": host_context},
                    }}
                if delivery is not None:
                    mapped_ports = {row["from_port"]: row["to_port"] for row in ir["data_bindings"]
                                    if row["to_node"] == delivery["check_node_id"] and row.get("from_node") == node_id}
                    if e2e_output:
                        pass
                    elif "frontend.html" in (delivery["sources"][name] for name in mapped_ports.values()):
                        node_check = html_check()
                        guidance = html_guidance
                    elif mapped_ports:
                        entry_ports = sorted(port for port, name in mapped_ports.items()
                                             if delivery["sources"][name] == "logic.py")
                        helper_ports = sorted(set(mapped_ports) - set(entry_ports))
                        guidance = delivery_build.GUIDANCE
                        if entry_ports:
                            guidance += (" Entrypoint deliverables " + ", ".join(entry_ports) + ": "
                                         + delivery_build.HANDLER_CONTRACT)
                        if helper_ports:
                            guidance += (" Helper deliverables " + ", ".join(helper_ports)
                                         + " must supply reusable helpers and omit handle.")
                        port_checks = {port: ["handle", *configuration["check"]["required_names"]]
                                       if port in entry_ports else [] for port in mapped_ports}
                        checker = delivery_build.candidate_checker(workspace, delivery, mapped_ports, emit, cancelled,
                                                                   self.model_secret)
                    source_baselines = delivery.get("source_baselines") or {}
                    for name in mapped_ports.values():
                        output_file = delivery["sources"][name]
                        if output_file not in source_baselines:
                            continue
                        source_bytes = source_baselines[output_file].encode("utf-8")
                        filename = f"prior-{output_file}"
                        _Workspace(workspace).write(filename, source_bytes)
                        arguments["input_artifacts"].append({
                            "id": new_id(), "node_id": "source-baseline", "source_task_id": None,
                            "input_port": filename, "deliverable_id": filename,
                            "path": filename, "size_bytes": len(source_bytes), "sha256": sha256(source_bytes).hexdigest(),
                        })
                        guidance += " Read the frozen " + filename + " input and preserve its established behavior."
                cached_evidence = None
                if self._cache_eligible(base_files, profile):
                    cache_key = artifact_cache.fingerprint(
                        project_id=run["project_id"], node=arguments["node"], source=source,
                        requirements=arguments["requirements"], input_artifacts=arguments["input_artifacts"],
                        check=node_check, model_ref=resource.get("model_ref"), profile=profile)
                    # 返工目标节点必须重新生成，避免命中旧失败产物；下游节点输入未变时允许复用。
                    if not self._cache_rework_target(previous_failures):
                        cached_evidence = self._materialize_cached_artifacts(
                            workspace, ir_node, node_check, self._artifact_cache().lookup(cache_key))
                if cached_evidence is not None:
                    evidence, outcome, cache_hit = cached_evidence, "success", True
                    emit("artifact.cache.hit", {"fingerprint": cache_key[:16],
                                                "deliverables": sorted(item["deliverable_id"] for item in evidence)})
                else:
                    evidence = execute_real_node(workspace, **arguments, provider=self.model, budget=budget,
                                                 profile_guidance=guidance, post_verify=checker, port_checks=port_checks,
                                                 check=node_check, cancelled=cancelled,
                                                 secret=self.model_secret, user_messages=user_messages,
                                                 previous_failures=previous_failures,
                                                 record_child=record_child if profile == DELEGATION_PROFILE else None)
            outcome = "success"
        elif ir_node["kind"] == "llm" or ir_node.get("review_mode") == "semantic":
            evidence, outcome = model_nodes.execute(workspace, ir_node, inputs, self.model, budget, emit, cancelled,
                                                    self.model_secret)
        elif is_build:
            evidence, outcome = delivery_build.execute_build(workspace, ir_node, inputs, delivery, emit, cancelled,
                                                             self.model_secret)
        elif delivery is not None and node_id == delivery["check_node_id"]:
            evidence, outcome = delivery_build.execute_check(workspace, ir_node, inputs, delivery, emit, cancelled,
                                                             self.model_secret)
        else:
            evidence, outcome = execute_builtin(workspace, node=ir_node, inputs=inputs, emit=emit,
                                                cancelled=cancelled, secret=self.model_secret)
        if not matches_outputs(ir_node, evidence):
            raise ExecutionFailure("VERIFICATION_MISSING_EVIDENCE")
        if cancelled():
            raise ExecutionFailure(CANCELED)
        if base_files:
            self._git_baseline(configuration)
            evidence = baseline.changes(workspace, base_files, evidence)
        if cache_key is not None and not cache_hit:
            self._store_cached_artifacts(cache_key, workspace, evidence, ir_node, emit)
        if isolated:
            evidence = [{**item, "path": f"nodes/{attempt['id']}/{item['path']}"} for item in evidence]
        self._finish_node(run, node, attempt, evidence, source, profile, outcome)
        return evidence, outcome
