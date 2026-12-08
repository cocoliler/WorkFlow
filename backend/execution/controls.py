"""持久化指令和具体审批项。所有状态转换均在执行账本事务内。"""
from datetime import datetime, timedelta, timezone
import json

from backend.discussions.errors import ApiError
from backend.platform.contracts import new_id, timestamp
from . import journal
from .compiler import digest, dump
from .runtime import ExecutionFailure


APPROVAL_LIFETIME = timedelta(hours=24)
MAX_APPROVALS = 128
MAX_INSTRUCTIONS = 16
MAX_RETRIES = 2
REBIND_REQUIRED_ERRORS = frozenset({
    "APPROVAL_DENIED", "APPROVAL_EXPIRED", "CHECKPOINT_EVIDENCE_INVALID", "EXECUTION_SOURCE_NOT_CURRENT",
    "REVIEW_CHANGES_REQUIRED", "REVIEW_REPAIRED_INPUT_STALE", "REVIEW_REPAIR_EVIDENCE_INVALID", "GIT_BASE_MOVED",
})


class Deferred(Exception):
    """当前节点仍在等待审批或运行进入暂停，调度器可继续其他分支。"""

    def __init__(self, reason, approval_id=None):
        self.reason = reason
        self.approval_id = approval_id


def rows(conn, run_id):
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
        _set_approval(conn, run, row, "CANCELED" if cancel else "EXPIRED")
    return bool(pending)


def _set_approval(conn, run, row, status):
    conn.execute("UPDATE execution_approvals SET status=? WHERE id=?", (status, row["id"]))
    journal.append(conn, run, "approval.resolved", {"approval_id": row["id"],
                   "subject_hash": row["subject_hash"], "status": status},
                   node=_node(conn, run["id"], row["node_id"]))


def _node(conn, run_id, node_id):
    return conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?", (run_id, node_id)).fetchone()


def gate(conn, run, node, subject):
    request_hash = "sha256:" + digest(subject)
    row = conn.execute("""SELECT * FROM execution_approvals WHERE run_id=? AND node_id=? AND subject_hash=?""",
                       (run["id"], node["node_id"], request_hash)).fetchone()
    if row is None:
        if conn.execute("SELECT COUNT(*) FROM execution_approvals WHERE run_id=?",
                        (run["id"],)).fetchone()[0] >= MAX_APPROVALS:
            raise ExecutionFailure("APPROVAL_LIMIT")
        approval_id = new_id()
        expires = (datetime.now(timezone.utc) + APPROVAL_LIFETIME).isoformat(timespec="microseconds").replace("+00:00", "Z")
        conn.execute("INSERT INTO execution_approvals VALUES (?,?,?,?,?,?,'PENDING')",
                     (approval_id, run["id"], node["node_id"], request_hash, dump(subject), expires))
        journal.append(conn, run, "approval.requested", {"approval_id": approval_id, "subject_hash": request_hash,
                       "subject": subject, "expires_at": expires, "status": "PENDING"}, node=node)
        return Deferred("WAITING_USER", approval_id)
    if row["status"] == "PENDING":
        return Deferred("WAITING_USER", row["id"])
    if row["status"] != "APPROVED" or row["expires_at"] <= timestamp():
        raise ExecutionFailure("APPROVAL_DENIED" if row["status"] == "DENIED" else "APPROVAL_EXPIRED")
    return None


def resolve(conn, run, approval_id, subject_hash, decision):
    row = conn.execute("SELECT * FROM execution_approvals WHERE run_id=? AND id=?",
                       (run["id"], approval_id)).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "找不到当前运行的审批")
    status = "APPROVED" if decision == "approve" else "DENIED"
    if row["subject_hash"] != subject_hash:
        raise ApiError("REVISION_CONFLICT", "审批对应的参数或证据摘要已变化")
    if row["status"] == status:
        return
    if row["status"] != "PENDING" or row["expires_at"] <= timestamp():
        raise ApiError("REVISION_CONFLICT", "审批已经处理或过期")
    if run["status"] not in journal.ACTIVE or journal.cancel_requested(conn, run["id"]):
        raise ApiError("REVISION_CONFLICT", "当前运行无法处理审批")
    _set_approval(conn, run, row, status)
    if run["status"] == "WAITING_USER":
        journal.update_run(conn, run, "QUEUED")


def instruction(conn, run, body):
    request_hash = digest(body)
    instruction_id = body["instruction_id"]
    prior = conn.execute("SELECT request_hash FROM execution_instructions WHERE run_id=? AND id=?",
                         (run["id"], instruction_id)).fetchone()
    if prior:
        if prior["request_hash"] != request_hash:
            raise ApiError("IDEMPOTENCY_CONFLICT", "此指令编号已用于其他内容")
        return
    if run["status"] not in journal.ACTIVE or journal.cancel_requested(conn, run["id"]):
        raise ApiError("REVISION_CONFLICT", "当前运行不接受补充指令")
    if conn.execute("SELECT COUNT(*) FROM execution_instructions WHERE run_id=?",
                    (run["id"],)).fetchone()[0] >= MAX_INSTRUCTIONS:
        raise ApiError("EXECUTION_INSTRUCTION_LIMIT", "本次运行的指令数量达到上限", status=409)
    scope, target = body["scope"], body["target_id"]
    node = None
    if scope == "node":
        node = _node(conn, run["id"], target)
        if node is None or node["kind"] != "agent" or node["status"] not in {"PENDING", "RUNNING"}:
            raise ApiError("NOT_FOUND", "找不到可接收指令的节点")
    if scope == "agent":
        agent = conn.execute("""SELECT node_id FROM execution_agent_sessions WHERE run_id=?
                             AND agent_id=? AND status IN ('RUNNING','QUEUED')""", (run["id"], target)).fetchone()
        if agent is None:
            raise ApiError("NOT_FOUND", "找不到可接收指令的会话")
        node = _node(conn, run["id"], agent["node_id"])
    payload = {"instruction_id": instruction_id, "scope": scope, "target_id": target, "text": body["text"]}
    seq = journal.append(conn, run, "instruction.received", payload, node=node)
    if body["kind"] == "change_request":
        journal.append(conn, run, "instruction.rejected", {"instruction_id": instruction_id,
                       "code": "EXECUTION_REBIND_REQUIRED"}, node=node)
    conn.execute("INSERT INTO execution_instructions VALUES (?,?,?,?,?,?,?,?)",
                 (seq, run["id"], instruction_id, scope, target, body["text"], body["kind"], request_hash))


def take_instructions(conn, run, node, attempt, agent_id, parent_id):
    if agent_id is None:
        return []
    pending = conn.execute("""SELECT i.id, i.text FROM execution_instructions i
        LEFT JOIN execution_instruction_receipts r ON r.run_id=i.run_id AND r.instruction_id=i.id AND r.agent_id=?
        WHERE i.run_id=? AND r.agent_id IS NULL AND i.kind='guidance' AND
          ((i.scope='agent' AND i.target_id=?) OR (? IS NULL AND
            (i.scope='run' OR (i.scope='node' AND i.target_id=?))))
          AND NOT EXISTS (SELECT 1 FROM run_events e WHERE e.run_id=i.run_id
            AND json_extract(e.body_json,'$.type')='instruction.rejected'
            AND json_extract(e.body_json,'$.payload.instruction_id')=i.id)
          ORDER BY i.seq""",
        (agent_id, run["id"], agent_id, parent_id, node["node_id"])).fetchall()
    for row in pending:
        conn.execute("INSERT INTO execution_instruction_receipts VALUES (?,?,?)", (run["id"], row["id"], agent_id))
        journal.append(conn, run, "instruction.applied", {"instruction_id": row["id"]},
                       node=node, attempt=attempt, agent_id=agent_id, parent_agent_id=parent_id)
    return [row["text"] for row in pending]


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
        journal.append(conn, run, "instruction.rejected", {"instruction_id": row["id"], "code": "NO_SAFE_MODEL_TURN"})
