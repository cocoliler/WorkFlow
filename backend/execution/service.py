"""执行绑定、顺序调度和可信本地工作区的应用服务。"""
import asyncio
import json
import logging
from pathlib import Path

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from backend.platform.storage import StorageBusy
from spec_handoff import content_hash
from . import journal
from .compiler import PROFILE, compile_ir, digest, dump, ordered_nodes, validate_executor
from .runtime import ExecutionFailure, execute_node, prepare_workspace


logger = logging.getLogger("flowstudio.execution")
MAX_PENDING = 25


class ExecutionService:
    def __init__(self, store, services, review, *, enabled):
        self.store = store
        self.services = services
        self.review = review
        self.enabled = enabled
        db = store.db_path.resolve()
        self.root = db.with_name(db.name + ".execution")
        self.configuration = {"profile_revision": PROFILE, "workspace_root": self.root.name,
                              "base_snapshot": {"kind": "empty_directory", "sha256": digest([])}}
        self.configuration_hash = digest(self.configuration)
        self.worker = None
        self.stopping = False

    def start_worker(self):
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        with self.store._write() as conn:
            for statement in schema.split(";"):
                if statement.strip():
                    conn.execute(statement)
            interrupted = conn.execute("SELECT * FROM execution_runs WHERE status IN ('RUNNING','QUEUED')").fetchall()
            for run in interrupted:
                journal.mark_unfinished(conn, run, "INTERRUPTED", "PROCESS_RESTARTED")
        self.stopping = False
        if self.enabled:
            self.worker = asyncio.create_task(self._work())

    async def stop_worker(self):
        self.stopping = True
        if self.worker is not None:
            await self.worker
            self.worker = None

    def _require_enabled(self):
        if not self.enabled:
            raise ApiError("EXECUTION_FIXTURE_DISABLED", "本机验证运行尚未启用", status=409)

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

    def bind(self, pid, plan_id, executor, request_id):
        validate_executor(executor)
        self._require_enabled()
        package = self.review.preparation(pid, plan_id, request_id)
        ir = compile_ir(package)
        ir_hash = digest(ir)
        lookup = (pid, plan_id, ir_hash, self.configuration_hash)
        with self.store._write() as conn:
            self._require_current(conn, ir["source"])
            prior = conn.execute("""SELECT binding_json FROM execution_bindings WHERE project_id=? AND plan_revision_id=?
                                   AND ir_hash=? AND configuration_hash=?""", lookup).fetchone()
            if prior:
                return json.loads(prior["binding_json"])
            result = {"id": new_id(), "ir_hash": ir_hash, "ir": ir, "configuration": self.configuration,
                      "configuration_hash": self.configuration_hash, "created_at": timestamp(),
                      "signoff": {key: package["signoff"][key]
                                  for key in ("draft_id", "review_id", "content_hash", "confirmed_at")}}
            conn.execute("""INSERT INTO execution_bindings
                            (id,project_id,plan_revision_id,ir_hash,configuration_hash,binding_json) VALUES (?,?,?,?,?,?)""",
                         (result["id"], *lookup, dump(result)))
            return result

    def _require_binding_config(self, binding):
        if (binding["configuration_hash"] != self.configuration_hash
                or digest(binding["configuration"]) != binding["configuration_hash"]
                or digest(binding["ir"]) != binding["ir_hash"]):
            raise ApiError("EXECUTION_BINDING_CHANGED", "执行绑定完整性或本机配置发生变化，请重新绑定", status=409)

    def enqueue(self, pid, binding_id, key, request_id):
        with self.store._write() as conn:
            prior = conn.execute("SELECT * FROM execution_runs WHERE project_id=? AND idempotency_key=?",
                                 (pid, key)).fetchone()
            if prior:
                if prior["binding_id"] != binding_id:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "此请求已绑定其他执行配置")
                return journal.snapshot(conn, prior)
            self._require_enabled()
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
            conn.executemany("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,status) VALUES (?,?,?,?,'PENDING')",
                             [(run_id, node["node_id"], stages[node["node_id"]], node["title"]) for node in ir["nodes"]])
            run = journal.require_run(conn, pid, run_id)
            journal.append(conn, run, "run.created", {"status": "QUEUED", "binding_id": binding_id, "profile": PROFILE})
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def list(self, pid, limit):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
            rows = conn.execute(f"""SELECT {journal.RUN_SUMMARY} FROM execution_runs WHERE project_id=?
                                   ORDER BY created_at DESC,id DESC LIMIT ?""", (pid, limit))
            return {"enabled": self.enabled, "items": [dict(row) for row in rows]}

    def get(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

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
        try:
            self._execute(run, binding["ir"])
        except (ApiError, ExecutionFailure) as error:
            self._fail(run, error.code)
        except Exception:
            logger.exception("Native fixture execution failed run_id=%s", run["id"])
            self._fail(run, "EXECUTION_INTERNAL_ERROR")
        return True

    def _fail(self, run, code):
        with self.store._write() as conn:
            journal.mark_unfinished(conn, run, "FAILED", code)

    def _start_node(self, run, source, node_id):
        with self.store._write() as conn:
            self._require_current(conn, source)
            node = conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?",
                                (run["id"], node_id)).fetchone()
            attempt = {"id": new_id(), "agent_id": new_id()}
            journal.append(conn, run, "node.ready", {}, node=node)
            conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id=? AND node_id=?", (run["id"], node_id))
            conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) VALUES (?,?,?,?,'RUNNING')",
                         (attempt["id"], run["id"], node_id, attempt["agent_id"]))
            journal.append(conn, run, "node.started", {"status": "RUNNING"}, node=node, attempt=attempt)
            journal.append(conn, run, "attempt.started", {}, node=node, attempt=attempt)
            journal.append(conn, run, "agent.started", {"profile": PROFILE}, node=node, attempt=attempt)
            return node, attempt

    def _finish_node(self, run, node, attempt, evidence):
        with self.store._write() as conn:
            for artifact in evidence:
                conn.execute("""INSERT INTO execution_evidence (id,run_id,node_id,deliverable_id,path,sha256,size_bytes)
                                VALUES (?,?,?,?,?,?,?)""", (artifact["id"], run["id"], node["node_id"],
                                                            artifact["deliverable_id"], artifact["path"],
                                                            artifact["sha256"], artifact["size_bytes"]))
                journal.append(conn, run, "artifact.registered", {"artifact_id": artifact["id"],
                               "deliverable_id": artifact["deliverable_id"]}, node=node, attempt=attempt)
            status = {"status": "SUCCEEDED"}
            artifact_ids = [item["id"] for item in evidence]
            journal.append(conn, run, "verification.completed", {**status, "evidence_refs": artifact_ids},
                           node=node, attempt=attempt)
            conn.execute("UPDATE execution_attempts SET status='SUCCEEDED' WHERE id=?", (attempt["id"],))
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED' WHERE run_id=? AND node_id=?",
                         (run["id"], node["node_id"]))
            journal.append(conn, run, "agent.completed", status, node=node, attempt=attempt)
            journal.append(conn, run, "attempt.completed", status, node=node, attempt=attempt)
            journal.append(conn, run, "node.succeeded", {**status, "artifact_ids": artifact_ids},
                           node=node, attempt=attempt)

    def _execute(self, run, ir):
        source = ir["source"]
        spec = self.services.specs.get(run["project_id"], source["spec_revision_id"])
        if content_hash(spec["content"]) != source["spec_hash"]:
            raise ApiError("EXECUTION_BINDING_CHANGED", "签收规格内容与绑定摘要不符")
        requirements = {item["id"]: item for item in spec["content"]["requirements"]}
        workspace = prepare_workspace(self.root, run["id"])
        nodes = {node["node_id"]: node for node in ir["nodes"]}
        verified = {}
        for node_id in ordered_nodes(ir):
            ir_node = nodes[node_id]
            refs = [ref for ref in ir["data_bindings"] if ref["to_node"] == node_id]
            requirement_ids = set(ir_node["requirement_refs"])
            requirement_ids.update(ref["requirement_id"] for ref in refs if ref["type"] == "spec_ref")
            inputs = [verified[(ref["from_node"], ref["from_port"])] for ref in refs if ref["type"] == "artifact_ref"]
            node, attempt = self._start_node(run, source, node_id)

            def emit(event_type, payload, activity_id=None):
                with self.store._write() as conn:
                    journal.append(conn, run, event_type, payload, node=node, attempt=attempt, activity_id=activity_id)

            evidence = execute_node(workspace, node=ir_node, source=source,
                                    requirements={key: requirements[key] for key in sorted(requirement_ids)},
                                    input_artifacts=inputs, emit=emit)
            expected = {port["id"] for port in ir_node["output_ports"] if port["required"]}
            if {item["deliverable_id"] for item in evidence} != expected or len(evidence) != len(expected):
                raise ApiError("VERIFICATION_MISSING_EVIDENCE", "未验证全部必需产物")
            self._finish_node(run, node, attempt, evidence)
            verified.update({(node_id, item["deliverable_id"]): {**item, "node_id": node_id} for item in evidence})
        with self.store._write() as conn:
            self._require_current(conn, source)
            journal.update_run(conn, run, "SUCCEEDED")
