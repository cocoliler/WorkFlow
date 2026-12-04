"""工程 Run 状态和事件在共享 SQLite 中提交。"""
import json

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from .compiler import dump
from .runtime import ExecutionFailure


ACTIVE = {"QUEUED", "RUNNING"}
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
            if status not in ACTIVE or (terminal_status == "SUCCEEDED" and status != "RUNNING"):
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


def update_run(conn, run, status, error_code=None):
    conn.execute("UPDATE execution_runs SET status=?,updated_at=?,error_code=? WHERE id=?",
                 (status, timestamp(), error_code, run["id"]))
    event_type = {"RUNNING": "run.started", "SUCCEEDED": "run.succeeded",
                  "FAILED": "run.failed", "INTERRUPTED": "run.interrupted"}[status]
    append(conn, run, event_type, {"status": status, **({"code": error_code} if error_code else {})})


def mark_unfinished(conn, run, status, code):
    """工作区副作用无法确认时终止当前 attempt，未执行节点留下阻塞记录。"""
    rows = conn.execute("""SELECT n.*, a.id AS attempt_id, a.agent_id FROM execution_nodes n
                           LEFT JOIN execution_attempts a ON a.run_id=n.run_id AND a.node_id=n.node_id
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
                    if session["status"] in ACTIVE:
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
    update_run(conn, run, status, code)


def cancel_requested(conn, run_id):
    return conn.execute("SELECT 1 FROM execution_cancel_requests WHERE run_id=?", (run_id,)).fetchone() is not None


def snapshot(conn, run):
    result = {key: run[key] for key in RUN_SUMMARY.split(", ")}
    result["snapshot_seq"] = run["seq"]
    result["cancel_requested"] = cancel_requested(conn, run["id"])
    result["nodes"] = [dict(row) for row in conn.execute("""
        SELECT node_id,stage_id,title,kind,outcome,
               CASE WHEN outcome='skipped' THEN 'SKIPPED' ELSE status END AS status,error_code
               FROM execution_nodes WHERE run_id=? ORDER BY node_id
    """, (run["id"],))]
    result["artifacts"] = artifacts(conn, run["id"])
    binding = conn.execute("SELECT binding_json FROM execution_bindings WHERE id=?", (run["binding_id"],)).fetchone()
    ir = json.loads(binding["binding_json"])["ir"]
    if ir["source"]["workflow_revision_id"]:
        result["stages"] = ir["stages"]
    sessions = conn.execute("""SELECT * FROM execution_agent_sessions WHERE run_id=?
                               ORDER BY node_id,parent_agent_id IS NOT NULL,agent_id""", (run["id"],))
    result["agents"] = [
        {"id": row["agent_id"], "parent_agent_id": row["parent_agent_id"], "node_id": row["node_id"],
         "status": row["status"], "profile": row["profile"], "budget": json.loads(row["budget_json"]),
         "error_code": row["error_code"], "usage": {field: row[field] for field in USAGE_FIELDS}}
        for row in sessions
    ]
    return result


def events(conn, run_id, after):
    rows = conn.execute("SELECT body_json FROM run_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 200",
                        (run_id, after))
    return [json.loads(row[0]) for row in rows]
