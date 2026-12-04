"""工程 Run 状态和事件在共享 SQLite 中提交。"""
import json

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from .compiler import dump


ACTIVE = {"QUEUED", "RUNNING"}
RUN_SUMMARY = "id, binding_id, plan_revision_id, status, created_at, updated_at, error_code"


def require_run(conn, pid, run_id):
    row = conn.execute("SELECT * FROM execution_runs WHERE project_id=? AND id=?", (pid, run_id)).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "找不到当前项目的工程运行")
    return row


def artifacts(conn, run_id):
    rows = conn.execute("""SELECT id,node_id,deliverable_id,path,sha256,size_bytes FROM execution_evidence
                           WHERE run_id=? ORDER BY node_id,deliverable_id""", (run_id,))
    return [dict(row) for row in rows]


def append(conn, run, event_type, payload, *, node=None, attempt=None, activity_id=None):
    """Run 内序号和关键状态使用调用方事务，流订阅只读已提交记录。"""
    seq = conn.execute("UPDATE execution_runs SET seq=seq+1 WHERE id=? RETURNING seq", (run["id"],)).fetchone()[0]
    event_id = new_id()
    event = {
        "schema_version": "run-event/v1", "event_id": event_id, "project_id": run["project_id"], "run_id": run["id"],
        "seq": seq, "timestamp": timestamp(), "type": event_type, "correlation_id": run["correlation_id"],
        "stage_id": node["stage_id"] if node else None, "node_id": node["node_id"] if node else None,
        "agent_id": attempt["agent_id"] if attempt else None, "parent_agent_id": None,
        "attempt_id": attempt["id"] if attempt else None, "activity_id": activity_id, "payload": payload,
    }
    conn.execute("INSERT INTO run_events VALUES (?,?,?,?)", (run["id"], seq, event_id, dump(event)))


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
            attempt = {"id": row["attempt_id"], "agent_id": row["agent_id"]}
            conn.execute("UPDATE execution_attempts SET status=? WHERE id=?", (status, attempt["id"]))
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
        SELECT node_id,stage_id,title,status,error_code FROM execution_nodes WHERE run_id=? ORDER BY node_id
    """, (run["id"],))]
    result["artifacts"] = artifacts(conn, run["id"])
    return result


def events(conn, run_id, after):
    rows = conn.execute("SELECT body_json FROM run_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 200",
                        (run_id, after))
    return [json.loads(row[0]) for row in rows]
