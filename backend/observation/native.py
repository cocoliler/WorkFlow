"""同一工程账本的只读投影，保留事件的 ID、顺序和证据归属。"""
from collections import Counter, defaultdict
from datetime import datetime
from graphlib import TopologicalSorter
import json

from backend.discussions.errors import ApiError
from backend.execution import journal
from backend.execution.graph_runner import edge_matches, review_routes

TERMINAL = {"SUCCEEDED", "FAILED", "INTERRUPTED", "CANCELED"}
KNOWN_EVENT_FAMILIES = {"run", "node", "attempt", "agent", "tool", "model", "artifact", "workflow",
                        "condition", "verification", "approval", "instruction", "delivery", "review"}
NODE_STATES = {
    "node.ready": "READY", "node.started": "RUNNING", "node.succeeded": "SUCCEEDED",
    "node.failed": "FAILED", "node.blocked": "BLOCKED", "node.skipped": "SKIPPED", "node.retrying": "PENDING",
}


def format_event(event):
    """映射到原观测事件信封，原生上下文作为附加 payload 保留。"""
    kind, payload = event["type"], event["payload"]
    actor = "user" if kind in {"instruction.received", "delivery.accepted"} else (
        "agent" if event["agent_id"] else "runtime")
    severity = "error" if kind.endswith(".failed") or payload.get("status") == "FAILED" else (
        "warning" if payload.get("code") or kind == "approval.requested" else "info")
    trace = {key: event[key] for key in ("activity_id", "agent_id", "parent_agent_id", "stage_id") if event.get(key)}
    return {
        "schema_version": "1.0", "event_id": event["event_id"], "run_id": event["run_id"], "seq": event["seq"],
        "type": kind, "occurred_at": event["timestamp"], "recorded_at": event["timestamp"],
        "correlation_id": event["correlation_id"], "actor": {"kind": actor, "id": event["agent_id"] or actor},
        "severity": severity, "payload": {**payload, **trace},
        **({"task_id": event["node_id"]} if event["node_id"] else {}),
        **({"attempt_id": event["attempt_id"]} if event["attempt_id"] else {}),
    }


def _duration(start, end):
    if not start or not end:
        return None
    return max(0, round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000))


def _artifact_path(run, artifact_id, at_seq):
    root = f"/api/v1/projects/{run['project_id']}/execution-runs/{run['id']}/artifacts"
    return f"{root}/{artifact_id}?download=true&at_seq={at_seq}"


def read_projection(conn, run, at_seq=None, *, compare_snapshot=False):
    head = run["seq"] if at_seq is None else at_seq
    if not 1 <= head <= run["seq"]:
        raise ApiError("VALIDATION_FAILED", "回放序号超出当前运行范围", status=422)
    binding = json.loads(conn.execute("SELECT binding_json FROM execution_bindings WHERE id=?",
                                      (run["binding_id"],)).fetchone()[0])
    events = journal.events(conn, run["id"], 0, limit=head, through=head)
    projection = Projection(run, binding, events, journal.artifacts(conn, run["id"]), at_seq)
    if compare_snapshot and head == run["seq"]:
        states = {row["node_id"]: row["status"] for row in journal.node_snapshots(conn, run["id"])}
        published = [event["payload"].get("artifact_id") for event in events if event["type"] == "artifact.registered"]
        projection.matches_snapshot = (
            projection.status == run["status"]
            and len(published) == len(projection.by_id) and set(published) == projection.by_id.keys()
            and {task_id: row["status"] for task_id, row in projection.tasks.items()} == states
        )
    return projection


class Projection:
    def __init__(self, run, binding, events, evidence, at_seq):
        self.run, self.binding, self.events, self.at_seq = run, binding, events, at_seq
        self.matches_snapshot = None
        self.by_id = {row["id"]: row for row in evidence}
        ir = binding["ir"]
        stage_id = {node_id: stage["stage_id"] for stage in ir["stages"] for node_id in stage["node_ids"]}
        dependencies = defaultdict(list)
        for edge in ir["control_edges"]:
            dependencies[edge["to"]].append(edge["from"])
        self.tasks = {node["node_id"]: {
            "task_id": node["node_id"], "name": node["title"], "kind": node["kind"],
            "stage_id": stage_id[node["node_id"]], "status": "PENDING", "dependencies": sorted(dependencies[node["node_id"]]),
            "attempt_count": 0, "active_attempt_id": None, "artifact_ids": [],
        } for node in ir["nodes"]}
        self.attempts, self.tools, self.approvals, self.artifacts, self.agents = {}, {}, {}, {}, {}
        self.status, self.start, self.end, self.code = "QUEUED", None, None, None
        self.tokens, self.model_calls, self.usage_events = Counter(), Counter(), 0
        self.efficiency = defaultdict(Counter)
        self.failures, self.validations, self.ready = {}, defaultdict(list), {}
        for event in events:
            self._apply(event)
        by_state = Counter(row["status"] for row in self.tasks.values())
        self.counters = {
            "total": len(self.tasks), "pending": by_state["PENDING"] + by_state["READY"], "running": by_state["RUNNING"],
            "waiting_approval": by_state["WAITING_APPROVAL"], "completed": by_state["SUCCEEDED"],
            "failed": by_state["FAILED"], "blocked": by_state["BLOCKED"], "retrying": 0,
            "skipped": by_state["SKIPPED"],
        }

    def _apply(self, event):
        kind, payload, time = event["type"], event["payload"], event["timestamp"]
        node_id, agent_id = event["node_id"], event["agent_id"]
        attempt_id, activity_id = event["attempt_id"], event["activity_id"]
        task = self.tasks.get(node_id)
        status = payload.get("status")
        if kind.startswith("run.") and kind != "run.cancel_requested" and status:
            self.status, self.code = status, payload.get("code")
            self.start = self.start or (time if kind == "run.started" else None)
            self.end = time if status in TERMINAL else None
        if kind in NODE_STATES and task:
            task["status"] = NODE_STATES[kind]
            if kind == "node.ready":
                self.ready[node_id] = time
            elif kind == "node.started":
                task.update(started_at=task.get("started_at", time), active_attempt_id=attempt_id, error=None, ended_at=None)
            elif kind == "node.retrying":
                task.update(error=None, ended_at=None)
            if kind == "node.succeeded":
                task["outcome"] = payload.get("outcome", "success")
            if task["status"] in TERMINAL | {"BLOCKED", "SKIPPED"}:
                task.update(active_attempt_id=None, ended_at=time)
                if payload.get("code") and task["status"] != "SKIPPED":
                    task["error"] = {"code": payload["code"]}
                    self.failures[node_id] = event
        if kind == "attempt.started" and task:
            task["attempt_count"] += 1
            self.attempts[attempt_id] = {"attempt_id": attempt_id, "task_id": node_id,
                "attempt_no": task["attempt_count"], "status": "STARTED", "started_at": time}
        elif kind == "attempt.completed" and attempt_id in self.attempts:
            attempt = self.attempts[attempt_id]
            attempt.update(status=status or "FAILED", ended_at=time, duration_ms=_duration(attempt["started_at"], time))
        if kind == "tool.started" and activity_id:
            self.tools[activity_id] = {"tool_call_id": activity_id, "tool_name": payload.get("tool", "tool"),
                "task_id": node_id, "attempt_id": attempt_id, "agent_id": agent_id, "status": "RUNNING", "started_at": time}
        elif kind == "tool.completed" and activity_id in self.tools:
            tool = self.tools[activity_id]
            tool.update(status=status, ended_at=time, duration_ms=payload.get("duration_ms"),
                        error={"code": payload["code"]} if payload.get("code") else None)
        if kind == "approval.requested":
            id_ = payload["approval_id"]
            self.approvals[id_] = {"approval_id": id_, "task_id": node_id, "status": "PENDING", "requested_at": time,
                                   "evidence_event_ids": [event["event_id"]]}
            task["status"] = "WAITING_APPROVAL"
        elif kind == "approval.resolved" and payload["approval_id"] in self.approvals:
            approval = self.approvals[payload["approval_id"]]
            approval.update(status=status, resolved_at=time)
            approval["evidence_event_ids"].append(event["event_id"])
            if task["status"] == "WAITING_APPROVAL":
                task["status"] = "PENDING"
        if kind in {"agent.spawned", "agent.started"} and agent_id:
            agent = self.agents.setdefault(agent_id, {"id": agent_id, "parent_agent_id": event["parent_agent_id"],
                "node_id": node_id, "attempt_id": attempt_id, "profile": payload.get("profile"), "artifacts": []})
            agent["status"] = "QUEUED" if kind == "agent.spawned" else "RUNNING"
        elif kind in journal.SESSION_END and agent_id in self.agents:
            self.agents[agent_id].update(status=journal.SESSION_END[kind], artifacts=payload.get("artifacts", []))
        metrics = self.efficiency[node_id]
        if kind == "model.started":
            self.model_calls[node_id] += 1
            prompt_bytes = payload.get("prompt_bytes")
            if type(prompt_bytes) is int and prompt_bytes >= 0:
                metrics["prompt_bytes"] += prompt_bytes
                metrics["peak_prompt_bytes"] = max(metrics["peak_prompt_bytes"], prompt_bytes)
                metrics["prompt_size_events"] += 1
        elif kind == "tool.started":
            metrics["tool_calls"] += 1
        elif kind == "agent.context.reused":
            metrics["repeated_reads"] += 1
            metrics["reused_read_results"] += int(payload.get("reference_only") is True)
        elif kind == "agent.context.compacted":
            metrics["compactions"] += 1
        elif kind == "agent.context.trimmed":
            metrics["context_trim_events"] += 1
            trimmed = payload.get("trimmed_results")
            metrics["trimmed_tool_results"] += trimmed if type(trimmed) is int and trimmed > 0 else 0
        elif kind == "agent.repair.requested":
            metrics["repairs"] += 1
        elif kind == "agent.spawned":
            metrics["delegations"] += 1
        if kind == "model.completed":
            counts = [payload.get(field) for field in ("input_tokens", "output_tokens", "total_tokens")]
            if all(type(count) is int and count >= 0 for count in counts) and sum(counts[:2]) == counts[2]:
                self.usage_events += 1
                self.tokens["input"] += counts[0]
                self.tokens["output"] += counts[1]
                self.tokens[node_id, "total"] += counts[2]
                self.tokens[node_id, "rec"] += 1
                metrics["input_tokens"] += counts[0]
                metrics["output_tokens"] += counts[1]
                metrics["usage_events"] += 1
                hit, miss = payload.get("cache_hit_tokens"), payload.get("cache_miss_tokens")
                if type(hit) is int and type(miss) is int and min(hit, miss) >= 0 and hit + miss == counts[0]:
                    metrics["cache_hit_tokens"] += hit
                    metrics["cache_miss_tokens"] += miss
                    metrics["cache_usage_events"] += 1
                if event["parent_agent_id"] is not None:
                    metrics["child_tokens"] += counts[2]
                    metrics["child_usage_events"] += 1
        if kind == "artifact.registered":
            artifact_id = payload["artifact_id"]
            row = self.by_id.get(artifact_id)
            if row:
                task["artifact_ids"].append(artifact_id)
                self.artifacts[artifact_id] = {"artifact_id": artifact_id, "producer_task_id": node_id,
                    "producer_attempt_id": attempt_id, "created_at": time, "deliverable_id": row["deliverable_id"],
                    "schema_id": "execution-artifact/v1", "validation_status": "VALIDATED", "content_hash": row["sha256"],
                    "uri": _artifact_path(self.run, artifact_id, event["seq"])}
                self.validations[artifact_id].append(event["event_id"])
        if kind == "verification.completed":
            for artifact_id in payload.get("evidence_refs", []):
                self.validations[artifact_id].append(event["event_id"])

    def snapshot(self):
        source = self.binding["ir"]["source"]
        head = self.events[-1]
        return {"schema_version": "observation.native-snapshot/v1", "native": True, "at_seq": self.at_seq,
                "as_of_time": head["timestamp"],
                "run": {"id": self.run["id"], "status": self.status, "snapshot_seq": head["seq"],
                        "last_event_id": head["event_id"], "plan_revision_id": self.run["plan_revision_id"],
                        "plan_hash": source.get("plan_hash"), "profile_id": self.binding["configuration"]["profile_revision"],
                        "correlation_id": self.run["correlation_id"], "created_at": self.run["created_at"],
                        "started_at": self.start, "ended_at": self.end, "error": {"code": self.code} if self.code else None},
                "tasks": list(self.tasks.values()), "attempts": list(self.attempts.values()),
                "tools": list(self.tools.values()), "approvals": list(self.approvals.values()),
                "artifacts": list(self.artifacts.values()), "agents": list(self.agents.values()),
                "counters": self.counters, "control_edges": self.binding["ir"]["control_edges"]}

    def report(self):
        tasks = [{**task, "duration_ms": _duration(task.get("started_at"), task.get("ended_at")),
                  "execution_efficiency": {**self.efficiency[node_id], "model_calls": self.model_calls[node_id]}}
                 for node_id, task in self.tasks.items()]
        efficiency = Counter()
        for stats in self.efficiency.values():
            efficiency.update(stats)
        cache_known = efficiency["cache_usage_events"] > 0
        decisions = [{**row, "waited_ms": _duration(row["requested_at"], row.get("resolved_at"))}
                     for row in self.approvals.values()]
        blocks = [{"scope": "task", "task_id": node_id, "code": event["payload"]["code"],
                   "message": self.tasks[node_id]["status"], "count": 1, "evidence_event_ids": [event["event_id"]]}
                  for node_id, event in self.failures.items() if self.tasks[node_id]["status"] in {"FAILED", "BLOCKED"}]
        labels = {"agent.repair.requested": "Agent 请求修复", "run.reconciled": "人工核对工具影响",
                  "instruction.applied": "应用用户指导", "delivery.accepted": "用户验收交付"}
        findings = [{"kind": row["type"], "title": labels[row["type"]], "detail": row["payload"].get("code", ""),
                     "evidence_event_ids": [row["event_id"]]} for row in self.events
                    if row["type"] in labels]
        return {"schema_version": "observation.native-report/v1", "run_id": self.run["id"],
                "generated_at": self.events[-1]["timestamp"], "mode": self.binding["configuration"]["profile_revision"],
                "profile": {"id": self.binding["configuration"]["profile_revision"], "version": "1",
                            "hash": self.binding["configuration_hash"]},
                "plan": {"revision_id": self.run["plan_revision_id"], "hash": self.binding["ir"]["source"]["plan_hash"]},
                "actual": {"status": self.status, "started_at": self.start, "ended_at": self.end,
                           "duration_ms": _duration(self.start, self.end), "task_count": len(tasks),
                           "completed": self.counters["completed"], "failed": self.counters["failed"],
                           "retried": sum(max(0, row["attempt_count"] - 1) for row in tasks),
                           "human_interventions": sum("resolved_at" in row for row in decisions)},
                "metrics": {"queue_wait_ms": _duration(self.run["created_at"], self.start),
                            "execution_ms": sum(row.get("duration_ms") or 0 for row in self.attempts.values()),
                            "approval_wait_ms": sum(row["waited_ms"] or 0 for row in decisions),
                            "token_input": self.tokens["input"] if self.usage_events else None,
                            "token_output": self.tokens["output"] if self.usage_events else None,
                            "token_total": self.tokens["input"] + self.tokens["output"] if self.usage_events else None,
                            "estimated_cost": None,
                            "model_calls": self.model_calls.total(), "tool_calls": len(self.tools),
                            "token_cache_hit": efficiency["cache_hit_tokens"] if cache_known else None,
                            "token_cache_miss": efficiency["cache_miss_tokens"] if cache_known else None,
                            "cache_usage_events": efficiency["cache_usage_events"],
                            "delegated_tokens": (efficiency["child_tokens"] if efficiency["child_usage_events"] else None),
                            "usage_coverage": {"usage_events": self.model_calls.total(),
                                "input_token_events": self.usage_events, "output_token_events": self.usage_events}},
                "critical_path": self._critical_path(tasks), "tasks": tasks, "decisions": decisions, "blocks": blocks, "findings": findings,
                "event_range": {"first_seq": self.events[0]["seq"], "last_seq": self.events[-1]["seq"],
                                "count": len(self.events)}, "artifact_lineage": self._lineage()}

    def _critical_path(self, tasks):
        """从实际开始和结束的节点计算有用量的最长控制链。"""
        durations = {row["task_id"]: row["duration_ms"] for row in tasks
                     if row["duration_ms"] is not None and row["status"] != "SKIPPED"}
        parents = {node_id: set() for node_id in durations}
        ir = self.binding["ir"]
        review_ids = {row["task_id"] for row in tasks if row["kind"] == "review"}
        routers = review_routes(ir, review_ids)
        for edge in ir["control_edges"]:
            source, target = edge["from"], edge["to"]
            if (source in durations and target in durations
                    and edge_matches(edge, self.tasks[source].get("outcome"), review_ids, routers)):
                parents[target].add(source)
        measured = {}
        for node_id in TopologicalSorter(parents).static_order():
            duration, path = max((measured[parent] for parent in parents[node_id]), default=(0, []))
            measured[node_id] = (duration + durations[node_id], [*path, node_id])
        return max(measured.values(), default=(0, []))[1]

    def _lineage(self):
        links = self.binding["ir"]["data_bindings"]
        return [{**row, "validation_event_ids": self.validations[row["artifact_id"]],
                 "consumers": [{"task_id": link["to_node"], "status": self.tasks[link["to_node"]]["status"]}
                               for link in links if link.get("from_node") == row["producer_task_id"]
                               and link.get("from_port") == row["deliverable_id"]]}
                for row in self.artifacts.values()]

    @staticmethod
    def _largest(rows, key):
        return max((row for row in rows if row.get(key) is not None),
                   key=lambda row: row[key], default=None)

    def _bottlenecks(self, tasks, decisions):
        return {"longest_wait": self._largest(tasks, "wait_ms"),
                "longest_execution": self._largest(self.attempts.values(), "duration_ms"),
                "most_retries": self._largest((row for row in tasks if row["retries"]), "retries"),
                "highest_cost": self._largest(tasks, "tokens"),
                "longest_approval": self._largest(decisions, "waited_ms"),
                "per_task": tasks}

    def evidence(self):
        tasks = [{"task_id": id_, "name": row["name"], "status": row["status"],
                  "wait_ms": _duration(self.ready.get(id_), row.get("started_at")),
                  "execution_ms": _duration(row.get("started_at"), row.get("ended_at")),
                  "attempt_count": row["attempt_count"], "retries": max(0, row["attempt_count"] - 1),
                  "failed_attempts": sum(a["task_id"] == id_ and a["status"] == "FAILED" for a in self.attempts.values()),
                  "tokens": self.tokens[id_, "total"] if self.tokens[id_, "rec"] else None}
                 for id_, row in self.tasks.items()]
        report = self.report()
        return {"schema_version": "observation.run-evidence/v1", "run_id": self.run["id"], "at_seq": self.at_seq,
                "generated_at": report["generated_at"],
                "evidence": {"mode": report["mode"], "summary": {
                    "events": len(self.events), "unknown_event_types": sum(
                        not row["type"].split(".", 1)[0] in KNOWN_EVENT_FAMILIES for row in self.events),
                    "tasks": {"total": len(tasks), "by_status": dict(Counter(task["status"] for task in tasks))},
                    "attempts": {"total": len(self.attempts), "failed": sum(task["failed_attempts"] for task in tasks)},
                    "artifacts": {"created": len(self.artifacts), "validated": len(self.artifacts), "validation_failures": 0},
                    "approvals": {"total": len(self.approvals),
                                  "pending": sum(row["status"] == "PENDING" for row in self.approvals.values())},
                    "replay_matches_snapshot": self.matches_snapshot,
                }, "bottlenecks": self._bottlenecks(tasks, report["decisions"]), "artifact_lineage": self._lineage(),
                    "failure_tree": [{"task_id": item["task_id"], "name": self.tasks[item["task_id"]]["name"],
                        "status": self.tasks[item["task_id"]]["status"], "code": item["code"],
                        "disposition": "failed", "evidence_event_ids": item["evidence_event_ids"]}
                        for item in report["blocks"]]}}
