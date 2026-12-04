"""执行绑定、顺序调度和可信本地工作区的应用服务。"""
import asyncio
from hashlib import sha256
import json
import logging
from pathlib import Path, PurePosixPath
from threading import Event, Lock
from uuid import UUID

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.storage import StorageBusy
from spec_handoff import content_hash
from . import journal
from .compiler import (DEEPSEEK_PROFILE, DELEGATION_PROFILE, PROFILE, RESOURCE, compile_ir, deepseek_resource,
                       digest, dump, validate_executor)
from .graph_runner import execute_graph
from .real_runtime import execute_real_node
from .runtime import ExecutionFailure, _Workspace, execute_node, prepare_workspace
from .workflow import compile_workflow, workflow_resources
from .workflow_operations import execute_builtin


logger = logging.getLogger("flowstudio.execution")
MAX_PENDING = 25
MAX_DEEPSEEK_NODES = 4
CANCELED = "EXECUTION_CANCELED"


class ExecutionService:
    def __init__(self, store, services, review, *, enabled, model=None, model_secret=''):
        self.store = store
        self.services = services
        self.review = review
        self.enabled = enabled
        self.model = model
        self.model_secret = model_secret
        self._active = {}
        self._active_lock = Lock()
        db = store.db_path.resolve()
        self.root = db.with_name(db.name + ".execution")
        self.configuration = {"profile_revision": PROFILE, "workspace_root": self.root.name,
                              "base_snapshot": {"kind": "empty_directory", "sha256": digest([])}}
        self.worker = None
        self.stopping = False

    def start_worker(self):
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        with self.store._write() as conn:
            for statement in schema.split(";"):
                if statement.strip():
                    conn.execute(statement)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(execution_nodes)")}
            if "kind" not in columns:
                conn.execute("ALTER TABLE execution_nodes ADD COLUMN kind TEXT NOT NULL DEFAULT 'agent'")
            if "outcome" not in columns:
                conn.execute("ALTER TABLE execution_nodes ADD COLUMN outcome TEXT")
            interrupted = conn.execute("SELECT * FROM execution_runs WHERE status IN ('RUNNING','QUEUED')").fetchall()
            for run in interrupted:
                journal.mark_unfinished(conn, run, "INTERRUPTED", "PROCESS_RESTARTED")
        self.stopping = False
        if self.enabled or self.model is not None:
            self.worker = asyncio.create_task(self._work())

    async def stop_worker(self):
        self.stopping = True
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

    def bind(self, pid, plan_id, executor, request_id, *, mode="FIXTURE", check=None, allow_delegation=False,
             workflow=None):
        validate_executor(executor)
        configuration, resource = self._profile(mode, check, allow_delegation)
        package = self.review.preparation(pid, plan_id, request_id)
        if mode == "DEEPSEEK" and len(package["tasks"]) > MAX_DEEPSEEK_NODES:
            raise ApiError("EXECUTION_PLAN_LIMIT", f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个节点", status=422)
        ir = compile_workflow(package, workflow, resource) if workflow is not None else compile_ir(package, resource)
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
                      "signoff": {key: package["signoff"][key]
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
        if ir["source"]["workflow_revision_id"]:
            kinds = {node["kind"] for node in ir["nodes"]}
            valid_resources = ir["resource_bindings"] == workflow_resources(kinds, resource)
        else:
            valid_resources = ir["resource_bindings"] == [resource]
        if (configuration != stored or digest(stored) != binding["configuration_hash"]
                or not valid_resources or digest(ir) != binding["ir_hash"]):
            raise ApiError("EXECUTION_BINDING_CHANGED", "执行绑定完整性或本机配置发生变化，请重新绑定", status=409)

    def enqueue(self, pid, binding_id, key, request_id):
        with self.store._write() as conn:
            prior = conn.execute("SELECT * FROM execution_runs WHERE project_id=? AND idempotency_key=?",
                                 (pid, key)).fetchone()
            if prior:
                if prior["binding_id"] != binding_id:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "此请求已绑定其他执行配置")
                return journal.snapshot(conn, prior)
            binding = self._binding(conn, pid, binding_id)
            self._require_binding_config(binding)
            ir = binding["ir"]
            self._require_current(conn, ir["source"])
            pending = conn.execute("SELECT COUNT(*) FROM execution_runs WHERE status IN ('QUEUED','RUNNING')").fetchone()[0]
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
            return {"enabled": self.enabled, "real_enabled": self.model is not None, "items": [dict(row) for row in rows]}

    def get(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def cancel(self, pid, run_id):
        """先持久化停止请求。执行器确认停下后才记录终态。"""
        with self._active_lock:
            with self.store._write() as conn:
                run = journal.require_run(conn, pid, run_id)
                if run["status"] in journal.ACTIVE and not journal.cancel_requested(conn, run_id):
                    conn.execute("INSERT INTO execution_cancel_requests VALUES (?,?)", (run_id, timestamp()))
                    journal.append(conn, run, "run.cancel_requested", {"status": run["status"]})
                    if run["status"] == "QUEUED":
                        journal.mark_unfinished(conn, run, "INTERRUPTED", CANCELED)
                result = journal.snapshot(conn, journal.require_run(conn, pid, run_id))
            token = self._active.get(run_id)
            if token is not None and result["cancel_requested"]:
                token.set()
            return result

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
                processed = await asyncio.to_thread(self._process_next)
                if processed:
                    continue
            except StorageBusy:
                logger.warning("Execution storage busy; will recover unfinished runs")
            except Exception:
                logger.exception("Execution worker failed")
            await asyncio.sleep(0.2)

    def _process_next(self):
        with self.store.connect() as conn:
            work = conn.execute("SELECT 1 FROM execution_runs WHERE status IN ('QUEUED','RUNNING') LIMIT 1").fetchone()
        if work is None:
            return False
        with self.store._write() as conn:
            # 此 worker 串行运行。遗留 RUNNING 表示上一次处理未能提交终态。
            abandoned = conn.execute("SELECT * FROM execution_runs WHERE status='RUNNING'").fetchall()
            for row in abandoned:
                journal.mark_unfinished(conn, row, "INTERRUPTED", "UNCONFIRMED_EXECUTION")
            run = conn.execute("SELECT * FROM execution_runs WHERE status='QUEUED' ORDER BY created_at,id LIMIT 1").fetchone()
            if run is None:
                return False
            try:
                binding = self._binding(conn, run["project_id"], run["binding_id"])
                self._require_binding_config(binding)
                self._require_current(conn, binding["ir"]["source"])
            except ApiError as error:
                journal.mark_unfinished(conn, run, "FAILED", error.code)
                return True
            journal.update_run(conn, run, "RUNNING")
        token = Event()
        with self._active_lock:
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
        return True

    def _fail(self, run, code):
        with self.store._write() as conn:
            if journal.cancel_requested(conn, run["id"]):
                code = CANCELED
            journal.mark_unfinished(conn, run, "INTERRUPTED" if code == CANCELED else "FAILED", code)

    def _start_node(self, run, source, node_id, profile, budget):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            node = conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?",
                                (run["id"], node_id)).fetchone()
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
            for artifact in evidence:
                conn.execute("""INSERT INTO execution_evidence (id,run_id,node_id,deliverable_id,path,sha256,size_bytes)
                                VALUES (?,?,?,?,?,?,?)""", (artifact["id"], run["id"], node["node_id"],
                                                            artifact["deliverable_id"], artifact["path"],
                                                            artifact["sha256"], artifact["size_bytes"]))
                journal.append(conn, run, "artifact.registered", {"artifact_id": artifact["id"],
                               "deliverable_id": artifact["deliverable_id"]}, node=node, attempt=attempt)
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

    @staticmethod
    def _stage_inputs(run_workspace, node_workspace, artifacts):
        """每个节点只拿到显式绑定且重新核验过的产物副本。"""
        destination = _Workspace(node_workspace)
        copied, staged = set(), []
        for artifact in artifacts:
            path = PurePosixPath(artifact["path"])
            if len(path.parts) != 3 or path.parts[0] != "nodes":
                raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
            _, directory, filename = path.parts
            try:
                if str(UUID(directory)) != directory:
                    raise ValueError
            except ValueError:
                raise ExecutionFailure("INPUT_ARTIFACT_INVALID") from None
            if artifact["id"] not in copied:
                data = _Workspace(run_workspace / "nodes" / directory).read(filename)
                if sha256(data).hexdigest() != artifact["sha256"] or len(data) != artifact["size_bytes"]:
                    raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
                destination.write(filename, data)
                copied.add(artifact["id"])
            staged.append({**artifact, "path": filename})
        return staged

    def _skip_node(self, run, source, node_id):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            node = conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?",
                                (run["id"], node_id)).fetchone()
            conn.execute("""UPDATE execution_nodes SET status='BLOCKED',outcome='skipped'
                            WHERE run_id=? AND node_id=?""", (run["id"], node_id))
            journal.append(conn, run, "node.skipped", {"status": "SKIPPED", "code": "CONTROL_NOT_ACTIVATED"}, node=node)

    def _execute(self, run, binding, token):
        ir, configuration = binding["ir"], binding["configuration"]
        source = ir["source"]
        spec = self.services.specs.get(run["project_id"], source["spec_revision_id"])
        if content_hash(spec["content"]) != source["spec_hash"]:
            raise ApiError("EXECUTION_BINDING_CHANGED", "签收规格内容与绑定摘要不符")
        requirements = {item["id"]: item for item in spec["content"]["requirements"]}
        run_workspace = prepare_workspace(self.root, run["id"])
        nodes = {node["node_id"]: node for node in ir["nodes"]}
        resources = {item["binding_id"]: item for item in ir["resource_bindings"]}
        isolated = bool(source["workflow_revision_id"])
        abort = Event()

        def cancelled():
            return token.is_set() or abort.is_set()

        def run_node(node_id, inputs):
            return self._execute_node(run, nodes[node_id], ir, resources, configuration, requirements,
                                      run_workspace, inputs, isolated=isolated, cancelled=cancelled)

        execute_graph(ir, run_node, lambda node_id: self._skip_node(run, source, node_id),
                      cancelled=cancelled, abort=abort)
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            journal.update_run(conn, run, "SUCCEEDED")

    def _execute_node(self, run, ir_node, ir, resources, configuration, requirements, run_workspace, inputs, *,
                      isolated, cancelled):
        source = ir["source"]
        node_id = ir_node["node_id"]
        is_agent = ir_node["kind"] == "agent"
        if cancelled():
            raise ExecutionFailure(CANCELED)
        resource = resources[ir_node["resource_binding_id"]]
        profile, budget = resource["profile_revision"], resource["budget"]
        node, attempt = self._start_node(run, source, node_id, profile, budget)
        workspace = prepare_workspace(run_workspace / "nodes", attempt["id"]) if isolated else run_workspace
        if isolated:
            inputs = self._stage_inputs(run_workspace, workspace, inputs)

        def emit(event_type, payload, activity_id=None, *, child=None):
            with self.store._write() as conn:
                if event_type in {"tool.started", "model.started", "agent.spawned"}:
                    if cancelled():
                        raise ExecutionFailure(CANCELED)
                    self._require_not_canceled(conn, run["id"])
                    self._require_current(conn, source)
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

        if is_agent:
            requirement_ids = set(ir_node["requirement_refs"])
            requirement_ids.update(ref["requirement_id"] for ref in ir["data_bindings"]
                                   if ref["to_node"] == node_id and ref["type"] == "spec_ref")
            arguments = {"node": ir_node, "source": source,
                         "requirements": {key: requirements[key] for key in sorted(requirement_ids)},
                         "input_artifacts": inputs, "emit": emit, "staged_inputs": isolated}
            if profile == PROFILE:
                evidence = execute_node(workspace, **arguments)
            else:
                evidence = execute_real_node(workspace, **arguments, provider=self.model, budget=budget,
                                             check=configuration["check"], cancelled=cancelled,
                                             secret=self.model_secret,
                                             record_child=record_child if profile == DELEGATION_PROFILE else None)
            outcome = "success"
        else:
            evidence, outcome = execute_builtin(workspace, node=ir_node, inputs=inputs, emit=emit,
                                                cancelled=cancelled, secret=self.model_secret)
        expected = {port["id"] for port in ir_node["output_ports"] if port["required"]}
        if {item["deliverable_id"] for item in evidence} != expected or len(evidence) != len(expected):
            raise ExecutionFailure("VERIFICATION_MISSING_EVIDENCE")
        if cancelled():
            raise ExecutionFailure(CANCELED)
        if isolated:
            evidence = [{**item, "path": f"nodes/{attempt['id']}/{item['path']}"} for item in evidence]
        self._finish_node(run, node, attempt, evidence, source, profile, outcome)
        return evidence, outcome
