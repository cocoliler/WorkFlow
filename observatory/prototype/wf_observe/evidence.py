"""E 的只读证据视图：证据包、瓶颈、失败树和产物谱系。

契约来源：

- ``docs/OBSERVATION_MODEL.md`` §9 定义 ``GET /api/v1/runs/{id}/export``（导出事件、报告和清单）；
- 同文档 §10.1 要求 ``artifact_validation_failures`` 等基础指标；
- ``docs/SOLUTION.md`` §6.5 要求复盘提供「关键路径与瓶颈」「失败树」「产物谱系」。

所有结果只从**已保存的事件**和**创建 Run 时冻结的输入**推导：

- 不重新执行任何模型、工具或集成动作；
- 不写事件、不改快照，因此可以直接用于归档和验收证据；
- 无法从事实推导的字段保持 ``None``，不猜测（与 ``runtime.report_events`` 同一原则）。
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from typing import Any, Iterable

from .models import RunState
from .postmortem import render_markdown
from .reducer import reduce_events

BUNDLE_SCHEMA_VERSION = "1.0"
FAILED_ATTEMPT_TYPES = frozenset({"attempt.failed", "attempt.timed_out", "attempt.abandoned"})

# 错误码前缀到失败类别的映射，顺序即优先级。
_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("BUDGET", "budget"),
    ("APPROVAL", "approval"),
    ("EXECUTOR", "executor"),
    ("CHECK", "environment"),
    ("TEST", "verification"),
    ("TIMEOUT", "timeout"),
    ("TIMED", "timeout"),
    ("SOURCE", "source"),
    ("BASE", "source"),
    ("ARTIFACT", "artifact"),
    ("MISSING", "artifact"),
    ("WORKSPACE", "runtime"),
    ("STALE", "contract"),
    ("INVALID", "contract"),
    ("ORIGIN", "contract"),
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _ms(started_at: Any, ended_at: Any) -> int:
    start, end = _parse_time(started_at), _parse_time(ended_at)
    if start is None or end is None:
        return 0
    return max(0, int((end - start).total_seconds() * 1000))


def categorize(code: Any) -> str:
    """把错误码归到稳定类别，供失败树分组和前端着色使用。"""
    text = code if isinstance(code, str) else ""
    for prefix, category in _CATEGORIES:
        if text.startswith(prefix):
            return category
    return "unknown"


def _usage_by_task(events: Iterable[dict[str, Any]]) -> dict[str, int]:
    """按任务累计 Token（输入 + 输出）。缺失或不合法时不计入，不补零猜测。"""
    totals: dict[str, int] = {}
    for event in events:
        task_id = event.get("task_id")
        usage = (event.get("payload") or {}).get("usage")
        if not isinstance(task_id, str) or not isinstance(usage, dict):
            continue
        tokens = 0
        observed = False
        for field in ("input_tokens", "output_tokens"):
            value = usage.get(field)
            if type(value) is int and value >= 0:
                tokens += value
                observed = True
        if observed:
            totals[task_id] = totals.get(task_id, 0) + tokens
    return totals


def _task_wait_ms(state: RunState) -> dict[str, int]:
    """任务等待时长：依赖（或 Run 启动）结束到该任务真正开始的间隔。"""
    waits: dict[str, int] = {}
    run_started = _parse_time(state.started_at or state.created_at)
    if run_started is None:
        return waits
    for task in state.tasks.values():
        started = _parse_time(task.started_at)
        if started is None:
            continue
        boundary = run_started
        for dependency_id in task.dependencies:
            dependency = state.tasks.get(dependency_id)
            ended = _parse_time(dependency.ended_at) if dependency is not None else None
            if ended is not None:
                boundary = max(boundary, ended)
        waits[task.task_id] = max(0, int((started - boundary).total_seconds() * 1000))
    return waits


def _argmax(rows: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    """取最大项；并列时保持输入顺序（先发生者），全部为零也返回首项。"""
    best: dict[str, Any] | None = None
    for row in rows:
        value = row.get(key)
        if type(value) is not int:
            continue
        if best is None or value > best[key]:
            best = row
    return best


def bottlenecks(state: RunState, events: list[dict[str, Any]]) -> dict[str, Any]:
    """关键路径与瓶颈：最长等待、最长执行、最多重试、最高成本（按 Token）。"""
    waits = _task_wait_ms(state)
    tokens = _usage_by_task(events)
    per_task: list[dict[str, Any]] = []
    for task in state.tasks.values():
        attempts = state.attempts_for(task.task_id)
        failed = sum(attempt.status != "SUCCEEDED" for attempt in attempts)
        per_task.append(
            {
                "task_id": task.task_id,
                "name": task.name,
                "status": task.status,
                "wait_ms": waits.get(task.task_id),
                "execution_ms": sum(attempt.duration_ms or 0 for attempt in attempts),
                "attempt_count": len(attempts),
                "failed_attempts": failed,
                "retries": max(0, len(attempts) - 1),
                "tokens": tokens.get(task.task_id),
            }
        )

    attempt_rows = [
        {
            "task_id": attempt.task_id,
            "attempt_id": attempt.attempt_id,
            "attempt_no": attempt.attempt_no,
            "status": attempt.status,
            "duration_ms": attempt.duration_ms,
        }
        for attempt in state.attempts.values()
        if type(attempt.duration_ms) is int
    ]
    slowest = _argmax(attempt_rows, "duration_ms")

    approval_rows = [
        {
            "approval_id": approval.approval_id,
            "task_id": approval.task_id,
            "status": approval.status,
            "waited_ms": _ms(approval.requested_at, approval.resolved_at),
        }
        for approval in state.approvals.values()
        if approval.resolved_at is not None
    ]

    return {
        "longest_wait": _argmax([row for row in per_task if row["wait_ms"] is not None], "wait_ms"),
        "longest_execution": slowest,
        "most_retries": _argmax(
            [row for row in per_task if row["retries"]], "retries"
        ),
        "highest_cost": _argmax(
            [row for row in per_task if row["tokens"] is not None], "tokens"
        ),
        "longest_approval": _argmax(approval_rows, "waited_ms"),
        "per_task": per_task,
    }


def _attempt_events(events: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按任务收集尝试失败与任务终态事件，作为失败树的证据来源。"""
    by_task: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        if event["type"] in FAILED_ATTEMPT_TYPES or event["type"] in {
            "task.failed", "task.blocked", "task.canceled",
        }:
            task_id = event.get("task_id")
            if isinstance(task_id, str):
                by_task.setdefault(task_id, []).append(event)
    return by_task


def _terminal_error(related: list[dict[str, Any]]) -> dict[str, Any] | None:
    """任务级终态事件里的错误对象；``task.blocked`` 不写进快照，只能从事件取。"""
    for event in reversed(related):
        error = (event.get("payload") or {}).get("error")
        if isinstance(error, dict):
            return error
    return None


def _disposition(status: str, failed_attempts: int) -> str:
    if status == "SUCCEEDED":
        return "recovered" if failed_attempts else "completed"
    return {
        "BLOCKED": "blocked",
        "FAILED": "failed",
        "CANCELED": "canceled",
        "SKIPPED": "skipped",
    }.get(status, "open")


def failure_tree(state: RunState, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """失败树：根因事件 → 上游依赖 → 错误类别 → 最终处置。

    只收「有失败 Attempt 或最终非成功」的任务，成功且无失败的节点不入树。
    """
    evidence_by_task = _attempt_events(events)

    def error_code(task_id: str) -> str | None:
        """任务错误码：优先取快照，``BLOCKED`` 等只存在于事件的再从事件补。"""
        task_state = state.tasks.get(task_id)
        stored = task_state.error if task_state is not None else None
        if isinstance(stored, dict) and isinstance(stored.get("code"), str):
            return stored["code"]
        for event in reversed(evidence_by_task.get(task_id, [])):
            payload_error = (event.get("payload") or {}).get("error")
            if isinstance(payload_error, dict) and isinstance(payload_error.get("code"), str):
                return payload_error["code"]
        return None

    nodes: list[dict[str, Any]] = []
    for task in state.tasks.values():
        attempts = state.attempts_for(task.task_id)
        failed_attempts = [attempt for attempt in attempts if attempt.status != "SUCCEEDED"]
        if not failed_attempts and task.status == "SUCCEEDED":
            continue
        if not failed_attempts and task.status not in {"FAILED", "BLOCKED", "CANCELED"}:
            continue
        root = failed_attempts[-1] if failed_attempts else None
        related = evidence_by_task.get(task.task_id, [])
        error = (root.error if root is not None and root.error else None) \
            or _terminal_error(related) or task.error or {}
        code = error.get("code") if isinstance(error.get("code"), str) else None
        root_event = next(
            (
                event["event_id"]
                for event in reversed(related)
                if root is None or event.get("attempt_id") == root.attempt_id
            ),
            related[-1]["event_id"] if related else None,
        )
        upstream = [
            {
                "task_id": dependency_id,
                "status": state.tasks[dependency_id].status,
                "code": error_code(dependency_id),
            }
            for dependency_id in task.dependencies
            if dependency_id in state.tasks
        ]
        nodes.append(
            {
                "task_id": task.task_id,
                "name": task.name,
                "status": task.status,
                "category": categorize(code),
                "code": code,
                "message": error.get("message") if isinstance(error.get("message"), str) else None,
                "retryable": error.get("retryable") is True,
                "root_cause_attempt_id": root.attempt_id if root is not None else None,
                "root_cause_attempt_no": root.attempt_no if root is not None else None,
                "root_cause_event_id": root_event,
                "failed_attempt_ids": [attempt.attempt_id for attempt in failed_attempts],
                "upstream": upstream,
                "root_upstream_task_id": next(
                    (item["task_id"] for item in upstream if item["status"] in {"FAILED", "BLOCKED"}),
                    None,
                ),
                "disposition": _disposition(task.status, len(failed_attempts)),
                "evidence_event_ids": [event["event_id"] for event in related],
            }
        )
    return nodes


def _plan_inputs(frozen: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """从冻结计划取出「任务 → 声明的输入」，用于推导产物消费者。"""
    consumers: dict[str, list[dict[str, Any]]] = {}
    for task in (frozen or {}).get("tasks", []) or []:
        if not isinstance(task, dict):
            continue
        task_id = task.get("task_id")
        inputs = task.get("inputs")
        if not isinstance(task_id, str) or not isinstance(inputs, list):
            continue
        for item in inputs:
            if not isinstance(item, dict):
                continue
            for key in ("artifact_id", "deliverable_id"):
                reference = item.get(key)
                if isinstance(reference, str) and reference:
                    consumers.setdefault(f"{key}:{reference}", []).append(
                        {"task_id": task_id, "via": key}
                    )
    return consumers


def artifact_lineage(
    state: RunState, frozen: dict[str, Any] | None, events: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """产物谱系：内容摘要、校验结果、生产者 Attempt 和计划声明的消费者。"""
    declared = _plan_inputs(frozen)
    created_refs: dict[str, dict[str, Any]] = {}
    validation_events: dict[str, list[str]] = {}
    for event in events:
        payload = event.get("payload") or {}
        artifact_id = payload.get("artifact_id")
        if not isinstance(artifact_id, str):
            continue
        if event["type"] == "artifact.created":
            reference = payload.get("ref")
            created_refs[artifact_id] = reference if isinstance(reference, dict) else {}
        elif event["type"] in {"artifact.validated", "artifact.rejected"}:
            validation_events.setdefault(artifact_id, []).append(event["event_id"])

    lineage: list[dict[str, Any]] = []
    for artifact in state.artifacts.values():
        reference = created_refs.get(artifact.artifact_id, {})
        consumers: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for key in (f"artifact_id:{artifact.artifact_id}", f"deliverable_id:{artifact.deliverable_id}"):
            for item in declared.get(key, []):
                identity = (item["task_id"], item["via"])
                if identity in seen or item["task_id"] == artifact.producer_task_id:
                    continue
                seen.add(identity)
                task = state.tasks.get(item["task_id"])
                consumers.append(
                    {
                        "task_id": item["task_id"],
                        "via": item["via"],
                        "status": task.status if task is not None else None,
                    }
                )
        lineage.append(
            {
                "artifact_id": artifact.artifact_id,
                "deliverable_id": artifact.deliverable_id,
                "kind": artifact.schema_id,
                "producer_task_id": artifact.producer_task_id,
                "producer_attempt_id": artifact.producer_attempt_id,
                "content_hash": artifact.content_hash,
                "uri": artifact.uri,
                "filename": reference.get("filename"),
                "size_bytes": reference.get("size_bytes"),
                "source_commit": reference.get("source_commit"),
                "validation_status": artifact.validation_status,
                "created_at": artifact.created_at,
                "validation_event_ids": validation_events.get(artifact.artifact_id, []),
                "consumers": consumers,
            }
        )
    return lineage


def build_evidence(
    run_id: str,
    events: list[dict[str, Any]],
    *,
    frozen: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    at_seq: int | None = None,
) -> dict[str, Any]:
    """汇总一次 Run（或某个事件位置）的观测衍生视图。"""
    state = reduce_events(events)
    replay_matches = state.as_snapshot() == snapshot if snapshot is not None else None
    rejected = [event for event in events if event["type"] == "artifact.rejected"]
    by_status: dict[str, int] = {}
    for task in state.tasks.values():
        by_status[task.status] = by_status.get(task.status, 0) + 1
    mode = (frozen or {}).get("context", {}).get("mode")
    return {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "run_id": run_id,
        "at_seq": at_seq,
        "generated_at": now_iso(),
        "mode": mode if mode in {"MOCK", "REAL"} else None,
        "summary": {
            "events": len(events),
            "unknown_event_types": state.unknown_event_count,
            "tasks": {"total": len(state.tasks), "by_status": by_status},
            "attempts": {
                "total": len(state.attempts),
                "failed": sum(
                    attempt.status in {"FAILED", "TIMED_OUT", "ABANDONED"}
                    for attempt in state.attempts.values()
                ),
            },
            "artifacts": {
                "created": len(state.artifacts),
                "validated": sum(
                    artifact.validation_status == "VALID" for artifact in state.artifacts.values()
                ),
                "validation_failures": len(rejected),
            },
            "approvals": {
                "total": len(state.approvals),
                "pending": sum(
                    approval.status == "PENDING" for approval in state.approvals.values()
                ),
            },
            "replay_matches_snapshot": replay_matches,
        },
        "bottlenecks": bottlenecks(state, events),
        "failure_tree": failure_tree(state, events),
        "artifact_lineage": artifact_lineage(state, frozen, events),
    }


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def archive_bundle(bundle: dict[str, Any]) -> tuple[str, bytes]:
    """把证据包打成可归档的 ZIP：事件、快照、报告、衍生视图和清单。"""
    events = bundle.get("events") or []
    files: list[tuple[str, bytes]] = [
        (
            "events.jsonl",
            "".join(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
                    for event in events).encode("utf-8"),
        ),
        (
            "run-snapshot.json",
            json.dumps(bundle.get("snapshot") or {}, ensure_ascii=False, indent=2).encode("utf-8"),
        ),
        (
            "report.json",
            json.dumps(bundle.get("report") or {}, ensure_ascii=False, indent=2).encode("utf-8"),
        ),
        ("report.md", render_markdown(bundle.get("report") or {}).encode("utf-8")),
        (
            "evidence.json",
            json.dumps(bundle.get("evidence") or {}, ensure_ascii=False, indent=2).encode("utf-8"),
        ),
    ]
    manifest = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "run_id": bundle.get("run_id"),
        "at_seq": bundle.get("at_seq"),
        "generated_at": bundle.get("generated_at"),
        "files": [
            {"name": name, "size_bytes": len(payload), "sha256": _sha256(payload)}
            for name, payload in files
        ],
    }
    files.append(
        ("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files:
            archive.writestr(name, payload)
    return f"wf-evidence-{bundle.get('run_id')}.zip", buffer.getvalue()
