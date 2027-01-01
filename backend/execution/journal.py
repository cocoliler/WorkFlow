"""工程 Run 状态和事件在共享 SQLite 中提交。"""
from collections import defaultdict
from collections.abc import Mapping
import json

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from .compiler import PROFILE, RUN_MODEL_CALLS_FLOOR, RUN_TOKENS_FLOOR, dump
from .runtime import ExecutionFailure


ACTIVE = {"QUEUED", "RUNNING", "PAUSING", "PAUSED", "WAITING_USER"}
EXECUTING = {"RUNNING", "PAUSING"}
RUN_EVENTS = {
    "RUNNING": "run.started", "SUCCEEDED": "run.succeeded", "FAILED": "run.failed",
    "INTERRUPTED": "run.interrupted", "QUEUED": "run.requeued", "PAUSED": "run.paused",
    "PAUSING": "run.pause_requested", "WAITING_USER": "run.waiting_user",
}
RUN_TRANSITIONS = {
    "QUEUED": {"RUNNING", "PAUSED", "FAILED", "INTERRUPTED"},
    "RUNNING": {"PAUSING", "QUEUED", "WAITING_USER", "SUCCEEDED", "FAILED", "INTERRUPTED"},
    "PAUSING": {"PAUSED", "FAILED", "INTERRUPTED"},
    "WAITING_USER": {"QUEUED", "PAUSED", "INTERRUPTED"},
    "PAUSED": {"INTERRUPTED"},
}
TRANSITION_EVENTS = {
    "run.resumed": {("PAUSED", "QUEUED")},
    "run.retry_requested": {("FAILED", "QUEUED"), ("INTERRUPTED", "QUEUED")},
    "run.checkpoint_restored": {("RUNNING", "QUEUED"), ("PAUSING", "PAUSED")},
}
MAX_RETRIES = 2
REBIND_REQUIRED_ERRORS = frozenset({
    "APPROVAL_DENIED", "APPROVAL_EXPIRED", "CHECKPOINT_EVIDENCE_INVALID", "EXECUTION_SOURCE_NOT_CURRENT",
    "REVIEW_CHANGES_REQUIRED", "REVIEW_REPAIRED_INPUT_STALE", "REVIEW_REPAIR_EVIDENCE_INVALID", "GIT_BASE_MOVED",
})
RECOVERABLE_RETRY_ERRORS = frozenset({
    "NODE_DEADLINE_EXCEEDED", "TOKEN_BUDGET_EXCEEDED", "MODEL_CALL_BUDGET_EXCEEDED",
    "CANDIDATE_NO_PROGRESS", "MODEL_NO_TOOL_PROGRESS",
})
SESSION_ACTIVE = {"QUEUED", "RUNNING"}
RUN_SUMMARY = "id, binding_id, plan_revision_id, status, created_at, updated_at, error_code"
SESSION_END = {
    "agent.completed": "SUCCEEDED", "agent.failed": "FAILED",
    "agent.canceled": "CANCELED", "agent.interrupted": "INTERRUPTED",
}
USAGE_FIELDS = (
    "input_tokens", "output_tokens", "total_tokens", "model_calls", "tool_calls", "unknown_model_calls",
)


def require_run(conn, pid, run_id):
    row = conn.execute("SELECT * FROM execution_runs WHERE project_id=? AND id=?", (pid, run_id)).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "找不到当前项目的工程运行")
    return row


def artifacts(conn, run_id):
    rows = conn.execute("""SELECT id,node_id,deliverable_id,path,sha256,size_bytes FROM execution_evidence
                           WHERE run_id=? ORDER BY node_id,deliverable_id""", (run_id,))
    return [dict(row) for row in rows]


def append(conn, run, event_type, payload, *, node=None, attempt=None, activity_id=None,
           agent_id=None, parent_agent_id=None):
    """Run 内序号和关键状态使用调用方事务，流订阅只读已提交记录。"""
    seq = conn.execute("UPDATE execution_runs SET seq=seq+1 WHERE id=? RETURNING seq", (run["id"],)).fetchone()[0]
    event_id = new_id()
    event = {
        "schema_version": "run-event/v1", "event_id": event_id, "project_id": run["project_id"], "run_id": run["id"],
        "seq": seq, "timestamp": timestamp(), "type": event_type, "correlation_id": run["correlation_id"],
        "stage_id": node["stage_id"] if node else None, "node_id": node["node_id"] if node else None,
        "agent_id": agent_id if agent_id is not None else (attempt["agent_id"] if attempt else None),
        "parent_agent_id": parent_agent_id,
        "attempt_id": attempt["id"] if attempt else None, "activity_id": activity_id, "payload": payload,
    }
    conn.execute("INSERT INTO run_events VALUES (?,?,?,?)", (run["id"], seq, event_id, dump(event)))
    return seq


def _session(conn, scope, agent_id):
    return conn.execute("""SELECT parent_agent_id,status FROM execution_agent_sessions
                           WHERE run_id=? AND node_id=? AND attempt_id=? AND agent_id=?""",
                        (*scope, agent_id)).fetchone()


def _track_model_usage(conn, agent_id, payload):
    counts = tuple(payload.get(field) for field in USAGE_FIELDS[:3])
    # 保留可核对的整数用量；没有可信回执时记录未知次数，不能将其当作免费调用。
    if all(type(count) is int and 0 <= count <= 2**53 - 1 for count in counts) and sum(counts[:2]) == counts[2]:
        conn.execute("""UPDATE execution_agent_sessions SET input_tokens=input_tokens+?,
                        output_tokens=output_tokens+?,total_tokens=total_tokens+? WHERE agent_id=?""",
                     (*counts, agent_id))
    else:
        conn.execute("""UPDATE execution_agent_sessions SET unknown_model_calls=unknown_model_calls+1
                        WHERE agent_id=?""", (agent_id,))


def agent_event(conn, run, node, attempt, *, agent_id, parent_agent_id, event_type, payload, activity_id=None):
    """按唯一的 Run 序列同时记录会话状态和活动，父子均绑定当前节点与尝试。"""
    scope = (run["id"], node["node_id"], attempt["id"])
    session = _session(conn, scope, agent_id)
    root = parent_agent_id is None
    if root != (agent_id == attempt["agent_id"]) or (not root and parent_agent_id != attempt["agent_id"]):
        raise ExecutionFailure("AGENT_SESSION_SCOPE_INVALID")
    spawn = event_type == "agent.spawned"
    if spawn or (root and event_type == "agent.started"):
        if root:
            owning_attempt = conn.execute("""SELECT 1 FROM execution_attempts
                                             WHERE run_id=? AND node_id=? AND id=? AND agent_id=?""",
                                          (*scope, agent_id)).fetchone()
            if spawn or owning_attempt is None:
                raise ExecutionFailure("AGENT_SESSION_SCOPE_INVALID")
        else:
            parent = _session(conn, scope, parent_agent_id)
            if parent is None or parent["status"] != "RUNNING":
                raise ExecutionFailure("AGENT_SESSION_SCOPE_INVALID")
        if session is not None:
            raise ExecutionFailure("AGENT_SESSION_SCOPE_INVALID")
        profile, budget = payload.get("profile"), payload.get("budget")
        if not isinstance(profile, str) or not profile or not isinstance(budget, dict):
            raise ExecutionFailure("AGENT_SESSION_CONFIGURATION_INVALID")
        conn.execute("""INSERT INTO execution_agent_sessions
                        (agent_id,run_id,node_id,attempt_id,parent_agent_id,profile,budget_json,status)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (agent_id, *scope, parent_agent_id, profile, dump(budget), "QUEUED" if spawn else "RUNNING"))
    else:
        if session is None or session["parent_agent_id"] != parent_agent_id:
            raise ExecutionFailure("AGENT_SESSION_SCOPE_INVALID")
        status = session["status"]
        if event_type == "agent.started":
            parent = _session(conn, scope, parent_agent_id)
            if status != "QUEUED" or parent is None or parent["status"] != "RUNNING":
                raise ExecutionFailure("AGENT_SESSION_STATE_INVALID")
            conn.execute("UPDATE execution_agent_sessions SET status='RUNNING' WHERE agent_id=?", (agent_id,))
        elif event_type in SESSION_END:
            terminal_status = SESSION_END[event_type]
            if status == terminal_status:
                return
            if status not in SESSION_ACTIVE or (terminal_status == "SUCCEEDED" and status != "RUNNING"):
                raise ExecutionFailure("AGENT_SESSION_STATE_INVALID")
            if conn.execute("""SELECT 1 FROM execution_agent_sessions
                               WHERE parent_agent_id=? AND status IN ('QUEUED','RUNNING')""", (agent_id,)).fetchone():
                raise ExecutionFailure("AGENT_CHILDREN_ACTIVE")
            conn.execute("UPDATE execution_agent_sessions SET status=?,error_code=? WHERE agent_id=?",
                         (terminal_status, payload.get("code"), agent_id))
        elif event_type in {"model.started", "tool.started", "model.completed"}:
            if status != "RUNNING":
                raise ExecutionFailure("AGENT_SESSION_STATE_INVALID")
            if event_type == "model.completed":
                _track_model_usage(conn, agent_id, payload)
            elif event_type == "model.started":
                conn.execute("""UPDATE execution_agent_sessions SET model_calls=model_calls+1 WHERE agent_id=?""",
                             (agent_id,))
            else:
                conn.execute("""UPDATE execution_agent_sessions SET tool_calls=tool_calls+1 WHERE agent_id=?""",
                             (agent_id,))
    append(conn, run, event_type, payload, node=node, attempt=attempt, activity_id=activity_id,
           agent_id=agent_id, parent_agent_id=parent_agent_id)


def update_run(conn, run, status, error_code=None, *, event_type=None):
    previous = run["status"]
    if event_type is None:
        if status not in RUN_TRANSITIONS.get(previous, ()):
            raise ExecutionFailure("RUN_STATE_INVALID")
        event_type = RUN_EVENTS[status]
    elif (previous, status) not in TRANSITION_EVENTS.get(event_type, ()):
        raise ExecutionFailure("RUN_STATE_INVALID")
    changed = conn.execute("""UPDATE execution_runs SET status=?,updated_at=?,error_code=?,
                              control_revision=control_revision+1 WHERE id=? AND project_id=? AND status=?""",
                           (status, timestamp(), error_code, run["id"], run["project_id"], previous)).rowcount
    if changed != 1:
        raise ExecutionFailure("RUN_STATE_INVALID")
    append(conn, run, event_type, {"status": status, **({"code": error_code} if error_code else {})})


def require_active_attempt(conn, run, node, attempt):
    match = conn.execute("""SELECT 1 FROM execution_attempts AS a
        JOIN execution_nodes AS n ON n.run_id=a.run_id AND n.node_id=a.node_id
        JOIN execution_runs AS r ON r.id=a.run_id
        WHERE r.project_id=? AND a.run_id=? AND a.node_id=? AND a.id=?
          AND r.status IN ('RUNNING','PAUSING') AND n.status='RUNNING' AND a.status='RUNNING'""",
        (run["project_id"], run["id"], node["node_id"], attempt["id"])).fetchone()
    if match is None:
        raise ExecutionFailure("ATTEMPT_NOT_ACTIVE")


def approvals(conn, run_id):
    approvals = conn.execute("""SELECT * FROM execution_approvals WHERE run_id=?
                              ORDER BY rowid""", (run_id,)).fetchall()
    return [approval_data(row) for row in approvals]


def approval_data(row):
    return {"id": row["id"], "node_id": row["node_id"], "status": row["status"],
            "subject_hash": row["subject_hash"], "subject": json.loads(row["subject_json"]),
            "expires_at": row["expires_at"]}


def expire_approvals(conn, run, *, cancel=False):
    """解除不会再继续的审批，避免历史授权被用于新的执行。"""
    pending = conn.execute("""SELECT * FROM execution_approvals WHERE run_id=? AND
                              status='PENDING' AND (expires_at<=? OR ?)""",
                           (run["id"], timestamp(), int(cancel))).fetchall()
    for row in pending:
        set_approval(conn, run, row, "CANCELED" if cancel else "EXPIRED")
    return bool(pending)


def set_approval(conn, run, row, status):
    conn.execute("UPDATE execution_approvals SET status=? WHERE id=?", (status, row["id"]))
    append(conn, run, "approval.resolved", {"approval_id": row["id"],
                   "subject_hash": row["subject_hash"], "status": status},
                   node=get_node(conn, run["id"], row["node_id"]))


def get_node(conn, run_id, node_id):
    return conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?", (run_id, node_id)).fetchone()


def close_instructions(conn, run):
    """最后一次模型调用已经开始时收到的指导仍需得到明确反馈。"""
    unapplied = conn.execute("""SELECT i.id FROM execution_instructions i
        WHERE i.run_id=? AND i.kind='guidance' AND NOT EXISTS (
           SELECT 1 FROM execution_instruction_receipts r WHERE r.run_id=i.run_id AND r.instruction_id=i.id
        ) AND NOT EXISTS (SELECT 1 FROM run_events e WHERE e.run_id=i.run_id
           AND json_extract(e.body_json,'$.type')='instruction.rejected'
           AND json_extract(e.body_json,'$.payload.instruction_id')=i.id) ORDER BY i.seq""",
        (run["id"],)).fetchall()
    for row in unapplied:
        append(conn, run, "instruction.rejected", {"instruction_id": row["id"], "code": "NO_SAFE_MODEL_TURN"})


def mark_unfinished(conn, run, status, code):
    """工作区副作用无法确认时终止当前 attempt，未执行节点留下阻塞记录。"""
    rows = conn.execute("""SELECT n.*, a.id AS attempt_id, a.agent_id FROM execution_nodes n
                           LEFT JOIN execution_attempts a ON a.run_id=n.run_id AND a.node_id=n.node_id AND a.status='RUNNING'
                           WHERE n.run_id=? AND n.status IN ('RUNNING','PENDING') ORDER BY n.node_id""", (run["id"],))
    for row in rows.fetchall():
        payload = {"code": code}
        if row["attempt_id"]:
            attempt = {"id": row["attempt_id"], "agent_id": row["agent_id"] if row["kind"] == "agent" else None}
            conn.execute("UPDATE execution_attempts SET status=? WHERE id=?", (status, attempt["id"]))
            sessions = conn.execute("""SELECT agent_id,parent_agent_id,status FROM execution_agent_sessions
                                       WHERE run_id=? AND node_id=? AND attempt_id=?
                                       ORDER BY parent_agent_id IS NULL,agent_id""",
                                    (run["id"], row["node_id"], attempt["id"])).fetchall()
            if sessions:
                terminal_event = ("agent.canceled" if code == "EXECUTION_CANCELED" else
                                  "agent.interrupted" if status == "INTERRUPTED" else "agent.failed")
                for session in sessions:
                    if session["status"] in SESSION_ACTIVE:
                        agent_event(conn, run, row, attempt, agent_id=session["agent_id"],
                                    parent_agent_id=session["parent_agent_id"], event_type=terminal_event,
                                    payload=payload)
            elif row["kind"] == "agent":
                append(conn, run, "agent.failed", payload, node=row, attempt=attempt)
            append(conn, run, "attempt.completed", {**payload, "status": status}, node=row, attempt=attempt)
            append(conn, run, "node.failed", payload, node=row, attempt=attempt)
            node_status = "FAILED"
        else:
            append(conn, run, "node.blocked", payload, node=row)
            node_status = "BLOCKED"
        conn.execute("UPDATE execution_nodes SET status=?,error_code=? WHERE run_id=? AND node_id=?",
                     (node_status, code, run["id"], row["node_id"]))
    expire_approvals(conn, run, cancel=True)
    close_instructions(conn, run)
    update_run(conn, run, status, code)


def cancel_requested(conn, run_id):
    return conn.execute("SELECT 1 FROM execution_cancel_requests WHERE run_id=?", (run_id,)).fetchone() is not None


def node_snapshots(conn, run_id):
    return [dict(row) for row in conn.execute("""
        SELECT node_id,stage_id,title,kind,outcome,
               CASE WHEN outcome='skipped' THEN 'SKIPPED'
                    WHEN status='PENDING' AND EXISTS (SELECT 1 FROM execution_approvals a
                        WHERE a.run_id=n.run_id AND a.node_id=n.node_id AND a.status='PENDING')
                    THEN 'WAITING_APPROVAL' ELSE status END AS status,error_code
               FROM execution_nodes n WHERE run_id=? ORDER BY node_id
    """, (run_id,))]


def snapshot(conn, run):
    result = {key: run[key] for key in RUN_SUMMARY.split(", ")}
    result["snapshot_seq"] = run["seq"]
    result["control_revision"] = run["control_revision"]
    result["approvals"] = approvals(conn, run["id"])
    result["reconciliation_required"] = run["status"] == "INTERRUPTED" and bool(unknown_intents(conn, run["id"]))
    result["cancel_requested"] = cancel_requested(conn, run["id"])
    result["nodes"] = node_snapshots(conn, run["id"])
    result["artifacts"] = artifacts(conn, run["id"])
    binding = conn.execute("SELECT binding_json FROM execution_bindings WHERE id=?", (run["binding_id"],)).fetchone()
    bound = json.loads(binding["binding_json"])
    ir = bound["ir"]
    definitions = {node["node_id"]: node for node in ir.get("nodes", [])}
    inputs_by_node = defaultdict(list)
    for ref in ir.get("data_bindings", []):
        if ref.get("type") == "artifact_ref":
            inputs_by_node[ref["to_node"]].append({
                "node_id": ref["from_node"], "deliverable_id": ref["from_port"], "port": ref["to_port"],
            })
    for node in result["nodes"]:
        definition = definitions.get(node["node_id"])
        if definition is None:
            continue
        context = definition.get("task_context") or {}
        node["details"] = {
            "source_task_id": definition.get("source_task_id"),
            "objective": definition.get("objective"),
            "task_contract_hash": (
                (definition.get("task_context") or {}).get("contract") or {}
            ).get("contract_hash"),
            "requirement_refs": definition.get("requirement_refs", []),
            "acceptance_criteria": definition.get("acceptance_criteria", []),
            "input_artifacts": inputs_by_node[node["node_id"]],
            "work_packages": [{"id": module["id"], "title": module["name"]}
                              for module in context.get("modules", []) if module.get("kind") == "WORK_PACKAGE"],
        }
    result["accepts_guidance"] = bound["configuration"].get("profile_revision", PROFILE) != PROFILE if "configuration" in bound else False
    retries = conn.execute("SELECT COUNT(*) FROM execution_commands WHERE run_id=? AND action='retry'",
                           (run["id"],)).fetchone()[0]
    retryable = (
        bool(ir["source"]["workflow_revision_id"])
        or run["error_code"] in RECOVERABLE_RETRY_ERRORS
    )
    result["retry_available"] = (retryable and run["status"] in {"FAILED", "INTERRUPTED"}
        and not result["cancel_requested"] and retries < MAX_RETRIES and run["error_code"] not in REBIND_REQUIRED_ERRORS)
    if ir["source"]["workflow_revision_id"]:
        result["stages"] = ir["stages"]
    if ir.get("template"):
        result["template"] = ir["template"]
    if ir.get("template_bindings"):
        result["template_bindings"] = ir["template_bindings"]
    sessions = conn.execute("""SELECT * FROM execution_agent_sessions WHERE run_id=?
                               ORDER BY node_id,parent_agent_id IS NOT NULL,agent_id""", (run["id"],))
    result["agents"] = [
        {"id": row["agent_id"], "parent_agent_id": row["parent_agent_id"], "node_id": row["node_id"],
         "status": row["status"], "profile": row["profile"], "budget": json.loads(row["budget_json"]),
         "error_code": row["error_code"], "usage": {field: row[field] for field in USAGE_FIELDS}}
        for row in sessions
    ]
    result["acceptance"] = acceptance_record(conn, run["id"])
    result["repair_tasks"] = repair_task_records(conn, run["id"])
    result["usage"] = usage_summary(conn, run["id"])
    return result


def usage_summary(conn, run_id):
    """汇总一次运行内全部 model.completed 回执：token、调用次数与估算成本。"""
    from . import token_meter

    try:
        rows = conn.execute(
            """SELECT json_extract(body_json,'$.payload') AS payload FROM run_events
               WHERE run_id=? AND json_extract(body_json,'$.type')='model.completed'""",
            (run_id,)).fetchall()
    except Exception:
        return token_meter.summarize_usage([])
    payloads = []
    for row in rows:
        value = row["payload"] if isinstance(row, Mapping) else row[0]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (ValueError, TypeError):
                continue
        if isinstance(value, dict):
            payloads.append(value)
    return token_meter.summarize_usage(payloads)


def acceptance_record(conn, run_id):
    try:
        row = conn.execute("SELECT attempt,status,report_json,updated_at FROM execution_acceptance WHERE run_id=?",
                           (run_id,)).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    try:
        report = json.loads(row["report_json"])
    except (ValueError, TypeError):
        return None
    if isinstance(report, dict):
        report = {**report, "attempt": row["attempt"], "recorded_status": row["status"],
                  "updated_at": row["updated_at"]}
    return report


def repair_task_records(conn, run_id):
    try:
        rows = conn.execute("""SELECT task_id,attempt,layer,node_id,module,status,code,reason,failures_json,
                                      created_at,updated_at FROM execution_repair_tasks
                               WHERE run_id=? ORDER BY attempt,task_id""", (run_id,)).fetchall()
    except Exception:
        return []
    result = []
    for row in rows:
        try:
            failures = json.loads(row["failures_json"])
        except (ValueError, TypeError):
            failures = []
        result.append({"task_id": row["task_id"], "attempt": row["attempt"], "layer": row["layer"],
                       "node_id": row["node_id"], "module": row["module"], "status": row["status"],
                       "code": row["code"], "reason": row["reason"], "failures": failures,
                       "created_at": row["created_at"], "updated_at": row["updated_at"]})
    return result


def unknown_intents(conn, run_id):
    return conn.execute("""SELECT activity_id, attempt_id, tool FROM execution_tool_intents
                           WHERE run_id=? AND completion_status IS NULL ORDER BY activity_id""", (run_id,)).fetchall()


def repeated_completion(conn, run, attempt, kind, activity_id, payload, agent_id):
    if activity_id is None or kind not in {"tool.completed", "model.completed"}:
        return False
    row = conn.execute("""SELECT body_json FROM run_events
        WHERE run_id=? AND json_extract(body_json,'$.activity_id')=?
          AND json_extract(body_json,'$.type')=? LIMIT 1""", (run["id"], activity_id, kind)).fetchone()
    if row is None:
        return False
    event = json.loads(row["body_json"])
    if (event["attempt_id"], event["agent_id"], event["payload"]) != (attempt["id"], agent_id, payload):
        raise ExecutionFailure("ACTIVITY_EVENT_CONFLICT")
    return True


def track_intent(conn, run, attempt, event_type, payload, activity_id):
    if event_type == "tool.started":
        conn.execute("INSERT INTO execution_tool_intents VALUES (?,?,?,?,NULL)",
                     (run["id"], activity_id, attempt["id"], payload["tool"]))
    elif event_type == "tool.completed" and payload.get("code") != "PROCESS_EXIT_UNCONFIRMED":
        conn.execute("""UPDATE execution_tool_intents SET completion_status=?
                        WHERE run_id=? AND attempt_id=? AND activity_id=?""",
                     (payload["status"], run["id"], attempt["id"], activity_id))


def track_model_reservation(conn, run, event_type, payload, activity_id, limits=None):
    if event_type == "model.started" and "reservation_tokens" in payload:
        # Only active-reservation rows consume the current attempt ceiling;
        # settled rows from a failed attempt can be released by explicit retry.
        count, tokens = conn.execute("""SELECT COUNT(*), COALESCE(SUM(COALESCE(settled_tokens,reservation_tokens)),0)
            FROM execution_model_reservations WHERE run_id=? AND released=0""", (run["id"],)).fetchone()
        reservation = payload["reservation_tokens"]
        ceiling_calls, ceiling_tokens = ((limits["model_calls"], limits["total_tokens"]) if limits
                                        else (RUN_MODEL_CALLS_FLOOR, RUN_TOKENS_FLOOR))
        if count >= ceiling_calls or tokens + reservation > ceiling_tokens:
            raise ExecutionFailure("RUN_MODEL_BUDGET_EXCEEDED")
        conn.execute(
            """INSERT INTO execution_model_reservations
               (run_id,activity_id,reservation_tokens,settled_tokens,released)
               VALUES (?,?,?,NULL,0)""",
            (run["id"], activity_id, reservation),
        )
    elif event_type == "model.completed" and type(payload.get("total_tokens")) is int:
        if limits:
            current = conn.execute(
                """SELECT COALESCE(SUM(
                     CASE WHEN activity_id=? THEN 0
                          ELSE COALESCE(settled_tokens,reservation_tokens) END
                   ),0)
                   FROM execution_model_reservations
                   WHERE run_id=? AND released=0""",
                (activity_id, run["id"]),
            ).fetchone()[0]
            if current + payload["total_tokens"] > limits["total_tokens"]:
                raise ExecutionFailure("RUN_MODEL_BUDGET_EXCEEDED")
        conn.execute(
            """UPDATE execution_model_reservations SET settled_tokens=?
               WHERE run_id=? AND activity_id=? AND released=0""",
            (payload["total_tokens"], run["id"], activity_id),
        )


def release_settled_reservations(conn, run_id):
    """Release only reservations whose actual usage was settled by a receipt."""
    rows = conn.execute(
        """SELECT activity_id,settled_tokens FROM execution_model_reservations
           WHERE run_id=? AND released=0 AND settled_tokens IS NOT NULL""",
        (run_id,),
    ).fetchall()
    if rows:
        conn.executemany(
            "UPDATE execution_model_reservations SET released=1 WHERE run_id=? AND activity_id=?",
            [(run_id, row["activity_id"]) for row in rows],
        )
    unknown = conn.execute(
        """SELECT COUNT(*),COALESCE(SUM(reservation_tokens),0)
           FROM execution_model_reservations
           WHERE run_id=? AND released=0 AND settled_tokens IS NULL""",
        (run_id,),
    ).fetchone()
    return {
        "released_calls": len(rows),
        "recovered_tokens": sum(row["settled_tokens"] for row in rows),
        "unknown_calls_retained": unknown[0],
        "unknown_tokens_reserved": unknown[1],
    }


def events(conn, run_id, after, limit=200, *, through=None):
    run = conn.execute("SELECT project_id,seq FROM execution_runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        raise ApiError("NOT_FOUND", "找不到工程运行")
    head = run["seq"] if through is None else through
    rows = conn.execute("""SELECT seq,event_id,body_json FROM run_events
                           WHERE run_id=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?""",
                        (run_id, after, head, limit)).fetchall()
    try:
        result = [json.loads(row["body_json"]) for row in rows]
        valid = len(result) == min(limit, max(0, head - after)) and all(
            (event["seq"], event["event_id"], event["run_id"], event["project_id"])
            == (expected, row["event_id"], run_id, run["project_id"]) and row["seq"] == expected
            for expected, (row, event) in enumerate(zip(rows, result), after + 1)
        )
    except (ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        raise ApiError("EXECUTION_JOURNAL_INVALID", "运行事件序列或事件归属与账本不一致", status=500)
    return result
