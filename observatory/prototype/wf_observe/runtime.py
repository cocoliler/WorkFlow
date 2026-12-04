from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .event_log import load_events, validate_event
from .models import ContractError, RunState
from .reducer import reduce_events


class RunNotFound(LookupError):
    pass


class RunConflict(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def duration_ms(started_at: str | None, ended_at: str | None) -> int:
    start = parse_time(started_at)
    end = parse_time(ended_at)
    if start is None or end is None:
        return 0
    return max(0, int((end - start).total_seconds() * 1000))


def _positive_int(value: Any) -> int | None:
    """只接受确切的整数；未知或非法配置保持 None，不推测。"""
    return value if type(value) is int and value >= 1 else None


def summarize_run(snapshot: dict[str, Any]) -> dict[str, Any]:
    """从同一种快照生成真实运行和演示运行的列表条目。"""
    run, counters = snapshot["run"], snapshot["counters"]
    finished = counters["completed"] + counters["failed"] + counters["blocked"]
    return {
        "id": run["id"], "status": run["status"], "profile_id": run["profile_id"],
        "plan_revision_id": run["plan_revision_id"], "plan_hash": run["plan_hash"],
        "created_at": run["created_at"], "started_at": run.get("started_at"),
        "ended_at": run.get("ended_at"), "correlation_id": run["correlation_id"],
        "snapshot_seq": run["snapshot_seq"],
        "progress": round(100 * finished / counters["total"]) if counters["total"] else 0,
        "counters": counters,
    }


WORKFLOW_PLANS: dict[str, list[dict[str, Any]]] = {
    "lightweight-service-v1": [
        {
            "task_id": "prepare",
            "name": "准备场地与输入",
            "stage_id": "prepare",
            "dependencies": [],
        },
        {
            "task_id": "validate_availability",
            "name": "校验可用时段",
            "stage_id": "validate",
            "dependencies": ["prepare"],
        },
        {
            "task_id": "validate_conflict",
            "name": "校验重叠规则",
            "stage_id": "validate",
            "dependencies": ["prepare"],
        },
        {
            "task_id": "summarize",
            "name": "汇总验证证据",
            "stage_id": "deliver",
            "dependencies": ["validate_availability", "validate_conflict"],
        },
    ],
    "software-feature-v1": [
        {
            "task_id": "scope",
            "name": "澄清需求范围",
            "stage_id": "discover",
            "dependencies": [],
        },
        {
            "task_id": "design_revision",
            "name": "完成技术设计",
            "stage_id": "design",
            "dependencies": ["scope"],
        },
        {
            "task_id": "implement_api",
            "name": "实现服务接口",
            "stage_id": "implement",
            "dependencies": ["design_revision"],
        },
        {
            "task_id": "implement_ui",
            "name": "实现交互界面",
            "stage_id": "implement",
            "dependencies": ["design_revision"],
        },
        {
            "task_id": "verify_release",
            "name": "运行发布验证",
            "stage_id": "verify",
            "dependencies": ["implement_api", "implement_ui"],
        },
        {
            "task_id": "summarize",
            "name": "汇总发布证据",
            "stage_id": "release",
            "dependencies": ["verify_release"],
        },
    ],
}


@dataclass(slots=True)
class SimulationControl:
    run_id: str
    scenario: str
    tasks: list[dict[str, Any]]
    approval_required: bool
    step_delay: float
    play_gate: threading.Event = field(default_factory=threading.Event)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    retry_gate: threading.Event = field(default_factory=threading.Event)
    decision_event: threading.Event = field(default_factory=threading.Event)
    approval_decision: str | None = None

    def __post_init__(self) -> None:
        self.play_gate.set()


class RunStore:
    """Append-only event store with snapshots derived by the pure reducer."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        seed_events_path: str | Path | None = None,
    ) -> None:
        prototype_dir = Path(__file__).resolve().parents[1]
        repo_root = prototype_dir.parent
        self.data_dir = Path(data_dir or prototype_dir / ".data")
        self.seed_events_path = Path(
            seed_events_path or repo_root / "contracts" / "examples" / "run-events.jsonl"
        )
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._events: dict[str, list[dict[str, Any]]] = {}
        self._load()
        if not self._events:
            self._seed_completed_run()

    def _event_path(self, run_id: str) -> Path:
        if not run_id or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in run_id):
            raise RunNotFound(f"invalid run id: {run_id}")
        return self.data_dir / f"{run_id}.jsonl"

    def _load(self) -> None:
        for path in sorted(self.data_dir.glob("*.jsonl")):
            try:
                events = load_events(path)
                if events:
                    run_id = str(events[0]["run_id"])
                    reduce_events(events)
                    self._events[run_id] = events
            except (ContractError, OSError, json.JSONDecodeError):
                continue
        self._mark_interrupted_after_restart()

    def _mark_interrupted_after_restart(self) -> None:
        for run_id, events in list(self._events.items()):
            snapshot = reduce_events(events).as_snapshot()
            if snapshot["run"]["status"] in {"RUNNING", "PAUSED", "PAUSING", "CANCELING"}:
                self.append_event(
                    run_id,
                    "run.interrupted",
                    {"reason": "runtime restarted"},
                    actor_kind="system",
                    actor_id="runtime-recovery",
                    severity="warning",
                )

    def _seed_completed_run(self) -> None:
        events = load_events(self.seed_events_path)
        reduce_events(events)
        run_id = str(events[0]["run_id"])
        destination = self._event_path(run_id)
        if self.seed_events_path.resolve() != destination.resolve():
            shutil.copyfile(self.seed_events_path, destination)
        self._events[run_id] = events

    def exists(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._events

    def append_event(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
        attempt_id: str | None = None,
        actor_kind: str = "runtime",
        actor_id: str = "executor-local-1",
        severity: str = "info",
        correlation_id: str | None = None,
        event_id: str | None = None,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            history = self._events.get(run_id)
            if history is None:
                raise RunNotFound(run_id)
            state = reduce_events(history)
            seq = state.last_seq + 1
            event = {
                "schema_version": "1.0",
                "event_id": event_id or str(uuid.uuid4()),
                "run_id": run_id,
                "seq": seq,
                "type": event_type,
                "occurred_at": occurred_at or now_iso(),
                "recorded_at": now_iso(),
                "correlation_id": correlation_id or state.correlation_id,
                "actor": {"kind": actor_kind, "id": actor_id},
                "severity": severity,
                "payload": payload or {},
            }
            if task_id is not None:
                event["task_id"] = task_id
            if attempt_id is not None:
                event["attempt_id"] = attempt_id
            validate_event(event)
            # Reject an event that would break the state machine before persistence.
            reduce_events([*history, event])
            with self._event_path(run_id).open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
                stream.flush()
            history.append(event)
            return dict(event)

    def create_run(
        self,
        *,
        profile_id: str,
        profile_version: str,
        scenario: str,
        tasks: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any]]:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        run_id = f"run_{stamp}_{uuid.uuid4().hex[:6]}"
        plan_revision_id = f"plan_demo_{uuid.uuid4().hex[:8]}"
        plan_hash = "sha256:" + uuid.uuid4().hex + uuid.uuid4().hex
        correlation_id = f"prj_demo_{uuid.uuid4().hex[:8]}"
        event = {
            "schema_version": "1.0",
            "event_id": str(uuid.uuid4()),
            "run_id": run_id,
            "seq": 1,
            "type": "run.created",
            "occurred_at": now_iso(),
            "recorded_at": now_iso(),
            "correlation_id": correlation_id,
            "actor": {"kind": "user", "id": "local-user"},
            "severity": "info",
            "payload": {
                "plan_revision_id": plan_revision_id,
                "plan_hash": plan_hash,
                "profile_id": profile_id,
                "profile_version": profile_version,
                "scenario": scenario,
                "tasks": tasks,
            },
        }
        validate_event(event)
        with self._lock:
            if run_id in self._events:
                raise RunConflict(f"run already exists: {run_id}")
            self._events[run_id] = [event]
            with self._event_path(run_id).open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
                stream.flush()
        return run_id, self.snapshot(run_id)

    def events(self, run_id: str, after_seq: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            history = self._events.get(run_id)
            if history is None:
                raise RunNotFound(run_id)
            return [
                dict(event)
                for event in history
                if event["seq"] > after_seq
            ][: max(1, min(limit, 5000))]

    def state(self, run_id: str, at_seq: int | None = None) -> RunState:
        with self._lock:
            history = self._events.get(run_id)
            if history is None:
                raise RunNotFound(run_id)
            selected = history if at_seq is None else [
                event for event in history if event["seq"] <= at_seq
            ]
            if not selected and history:
                selected = [history[0]]
            return reduce_events(selected)

    def snapshot(self, run_id: str, at_seq: int | None = None) -> dict[str, Any]:
        return self.state(run_id, at_seq).as_snapshot()

    def list_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            summaries = [summarize_run(self.snapshot(run_id)) for run_id in self._events]
        return sorted(
            summaries,
            key=lambda item: parse_time(item["created_at"]) or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )

    def profiles(self) -> list[dict[str, Any]]:
        paths = sorted(self.seed_events_path.parent.glob("workflow-profile.*.json"))
        return [json.loads(path.read_text(encoding="utf-8")) for path in paths]

    def report(self, run_id: str) -> dict[str, Any]:
        return self.report_events(self.events(run_id, limit=5000))

    @staticmethod
    def report_events(
        events: list[dict[str, Any]], *, frozen: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """从一段事件生成复盘报告。

        ``frozen`` 传入创建 Run 时冻结的输入（``context`` / ``max_concurrency`` 等），
        可补出执行模式、Profile 摘要与实际执行参数；缺省时只保留事件本身可推导的事实，
        未知项一律保持 ``None``，不推测。
        """
        state = reduce_events(events)
        run_id = state.id
        snapshot = state.as_snapshot()
        run = snapshot["run"]
        context = (frozen or {}).get("context") or {}
        event_mode = events[0]["payload"].get("mode") if events else None
        mode = context.get("mode") or event_mode
        mode = mode if mode in {"MOCK", "REAL"} else None
        profile_hash = context.get("profile_hash")
        if isinstance(profile_hash, str) and profile_hash and not profile_hash.startswith("sha256:"):
            profile_hash = f"sha256:{profile_hash}"
        attempts_by_task = {
            task.task_id: state.attempts_for(task.task_id)
            for task in state.tasks.values()
        }
        execution_ms = sum(
            attempt.duration_ms or 0
            for attempts in attempts_by_task.values()
            for attempt in attempts
        )
        failed_attempts = [
            attempt
            for attempts in attempts_by_task.values()
            for attempt in attempts
            if attempt.status != "SUCCEEDED"
        ]
        queue_wait_ms = 0
        run_started = parse_time(run.get("started_at") or run["created_at"])
        if run_started is not None:
            for task in state.tasks.values():
                task_started = parse_time(task.started_at)
                if task_started is None:
                    continue
                dependency_end = run_started
                for dependency_id in task.dependencies:
                    dependency_end_at = parse_time(state.tasks[dependency_id].ended_at)
                    if dependency_end_at is not None:
                        dependency_end = max(dependency_end, dependency_end_at)
                queue_wait_ms += max(
                    0,
                    int((task_started - dependency_end).total_seconds() * 1000),
                )
        approval_wait_ms = 0
        for approval in state.approvals.values():
            approval_wait_ms += duration_ms(approval.requested_at, approval.resolved_at)

        weights = {
            task_id: sum(attempt.duration_ms or 0 for attempt in attempts)
            for task_id, attempts in attempts_by_task.items()
        }
        memo: dict[str, tuple[int, int]] = {}

        def path_key(task_id: str) -> tuple[int, int]:
            """(累计执行耗时, 路径深度)：耗时并列时取更长的链，避免全部 0ms 时只剩一个节点。"""
            if task_id in memo:
                return memo[task_id]
            task = state.tasks[task_id]
            best = max((path_key(dependency) for dependency in task.dependencies), default=(0, 0))
            memo[task_id] = (weights.get(task_id, 0) + best[0], 1 + best[1])
            return memo[task_id]

        critical_end = max(state.tasks, key=path_key, default=None)
        critical_path: list[str] = []
        current = critical_end
        while current:
            critical_path.append(current)
            dependencies = state.tasks[current].dependencies
            current = max(dependencies, key=path_key, default=None)
        critical_path.reverse()

        # 逐任务执行耗时（与 metrics.execution_ms 同口径：该任务全部 Attempt 之和）
        task_rows = [
            {
                "task_id": task.task_id,
                "name": task.name,
                "stage_id": task.stage_id,
                "status": task.status,
                "attempt_count": len(attempts_by_task[task.task_id]),
                "started_at": task.started_at,
                "ended_at": task.ended_at,
                "duration_ms": sum(attempt.duration_ms or 0 for attempt in attempts_by_task[task.task_id]),
            }
            for task in state.tasks.values()
        ]

        # 人工决策明细：等待时长只在已裁决时有意义
        decisions: list[dict[str, Any]] = []
        for approval in state.approvals.values():
            approval_events = [
                event["event_id"] for event in events
                if event["type"].startswith("approval.")
                and (event.get("payload") or {}).get("approval_id") == approval.approval_id
            ]
            decisions.append({
                "approval_id": approval.approval_id,
                "task_id": approval.task_id,
                "status": approval.status,
                "requested_at": approval.requested_at,
                "resolved_at": approval.resolved_at,
                "resolved_by": approval.resolved_by,
                "reason": approval.reason,
                "waited_ms": (duration_ms(approval.requested_at, approval.resolved_at)
                              if approval.resolved_at else None),
                "evidence_event_ids": approval_events,
            })

        # 阻断与失败：按 (范围, 任务, 错误码) 归并，保留每个证据事件
        blocks: list[dict[str, Any]] = []
        block_index: dict[tuple[str, str | None, str], dict[str, Any]] = {}
        for event in events:
            scope = {"task.failed": "task", "task.blocked": "task", "task.canceled": "task",
                     "run.failed": "run"}.get(event["type"])
            if scope is None:
                continue
            payload = event.get("payload") or {}
            error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            code = error.get("code") if isinstance(error.get("code"), str) else event["type"].upper()
            message = error.get("message") if isinstance(error.get("message"), str) else code
            task_id = event.get("task_id") if scope == "task" else None
            key = (scope, task_id, code)
            entry = block_index.get(key)
            if entry is None:
                entry = {
                    "scope": scope, "task_id": task_id, "code": code, "message": message,
                    "retryable": error.get("retryable") is True,
                    "attempt_count": (len(attempts_by_task.get(task_id, [])) if task_id else None),
                    "evidence_event_ids": [],
                }
                block_index[key] = entry
                blocks.append(entry)
            entry["evidence_event_ids"].append(event["event_id"])

        findings: list[dict[str, Any]] = []
        if failed_attempts:
            findings.append(
                {
                    "id": "PM-RETRY",
                    "severity": "warning",
                    "summary": f"检测到 {len(failed_attempts)} 次失败或中断的 Attempt。",
                    "evidence_event_ids": [
                        event["event_id"]
                        for event in events
                        if event["type"] in {"attempt.failed", "attempt.timed_out", "attempt.abandoned"}
                    ],
                    "action": "检查失败根因、重试策略和输入 Hash 是否一致。",
                }
            )
        if approval_wait_ms:
            findings.append(
                {
                    "id": "PM-APPROVAL",
                    "severity": "info",
                    "summary": f"人工审批等待共 {approval_wait_ms} ms。",
                    "evidence_event_ids": [
                        event["event_id"]
                        for event in events
                        if event["type"].startswith("approval.")
                    ],
                    "action": "评估审批 SLA，并确认门禁是否与风险等级匹配。",
                }
            )
        if blocks:
            run_level = any(block["scope"] == "run" for block in blocks)
            findings.append(
                {
                    "id": "PM-BLOCK",
                    "severity": "critical" if run_level else "warning",
                    "summary": f"检测到 {len(blocks)} 处阻断或失败（{'含运行级异常' if run_level else '仅任务级'}）。",
                    "evidence_event_ids": [
                        event_id for block in blocks for event_id in block["evidence_event_ids"]
                    ],
                    "action": "按 blocks 定位到具体任务与错误码，确认应重试、补输入还是调整计划。",
                }
            )
        if any(block["code"] == "BUDGET_EXCEEDED" for block in blocks):
            findings.append(
                {
                    "id": "PM-BUDGET",
                    "severity": "warning",
                    "summary": "本次 Run 的尝试次数或编程 Agent 启动额度已用尽。",
                    "evidence_event_ids": [
                        event_id for block in blocks if block["code"] == "BUDGET_EXCEEDED"
                        for event_id in block["evidence_event_ids"]
                    ],
                    "action": "核对 max_attempts 与 max_agent_launches，必要时显式新建 Run 授权。",
                }
            )
        interrupted = [event for event in events if event["type"] == "run.interrupted"]
        if interrupted:
            findings.append(
                {
                    "id": "PM-INTERRUPT",
                    "severity": "warning",
                    "summary": f"Run 被中断 {len(interrupted)} 次，未确认的尝试已标记为中断。",
                    "evidence_event_ids": [event["event_id"] for event in interrupted],
                    "action": "确认中断原因（服务重启或人工停止），再由用户决定恢复或新建 Run。",
                }
            )
        if not findings:
            findings.append(
                {
                    "id": "PM-BASELINE",
                    "severity": "info",
                    "summary": "Run 按计划完成，未发现失败重试或人工审批等待。",
                    "evidence_event_ids": [events[-1]["event_id"]] if events else [],
                    "action": "保留该事件基线，用于后续真实工具执行的回归比较。",
                }
            )

        run_duration = duration_ms(run.get("started_at"), run.get("ended_at"))
        retried = sum(max(0, len(attempts) - 1) for attempts in attempts_by_task.values())
        human_interventions = sum(
            event["actor"]["kind"] == "user" and event["type"].startswith("approval.")
            for event in events
        )
        usage = [
            event["payload"]["usage"] for event in events
            if isinstance(event["payload"].get("usage"), dict)
        ]
        input_usage = [
            item["input_tokens"] for item in usage
            if type(item.get("input_tokens")) is int and item["input_tokens"] >= 0
        ]
        output_usage = [
            item["output_tokens"] for item in usage
            if type(item.get("output_tokens")) is int and item["output_tokens"] >= 0
        ]
        return {
            "schema_version": "1.1",
            "run_id": run_id,
            "generated_at": now_iso(),
            "mode": mode,
            "profile": {
                "id": run["profile_id"],
                "version": run["profile_version"],
                "hash": profile_hash if isinstance(profile_hash, str) else None,
            },
            "execution": {
                "max_concurrency": _positive_int((frozen or {}).get("max_concurrency")),
                "max_attempts": _positive_int((frozen or {}).get("max_attempts")),
                "approval_required": (context.get("approval_required")
                                      if isinstance(context.get("approval_required"), bool) else None),
                "max_agent_launches": _positive_int(context.get("max_agent_launches")),
            },
            "plan": {
                "revision_id": run["plan_revision_id"],
                "hash": run["plan_hash"],
            },
            "actual": {
                "status": run["status"],
                "started_at": run.get("started_at") or run["created_at"],
                "ended_at": run.get("ended_at") or now_iso(),
                "duration_ms": run_duration,
                "task_count": snapshot["counters"]["total"],
                "completed": snapshot["counters"]["completed"],
                "failed": snapshot["counters"]["failed"],
                "retried": retried,
                "human_interventions": human_interventions,
            },
            "metrics": {
                "queue_wait_ms": queue_wait_ms,
                "execution_ms": execution_ms,
                "approval_wait_ms": approval_wait_ms,
                "token_input": sum(input_usage) if input_usage else None,
                "token_output": sum(output_usage) if output_usage else None,
                "usage_coverage": {
                    "usage_events": len(usage),
                    "input_token_events": len(input_usage),
                    "output_token_events": len(output_usage),
                },
                # 当前没有按模型与可信价格表计费的实现，未知时必须留空。
                "estimated_cost": None,
            },
            "critical_path": critical_path,
            "tasks": task_rows,
            "decisions": decisions,
            "blocks": blocks,
            "event_range": {
                "first_seq": events[0]["seq"] if events else 1,
                "last_seq": events[-1]["seq"] if events else 1,
                "count": len(events),
            },
            "findings": findings,
            "artifact_lineage": [
                {
                    "artifact_id": artifact["artifact_id"],
                    "producer_task_id": artifact["producer_task_id"],
                    "content_hash": artifact["content_hash"],
                }
                for artifact in snapshot["artifacts"]
            ],
        }


class SimulationManager:
    def __init__(self, store: RunStore, step_delay: float = 0.35) -> None:
        self.store = store
        self.step_delay = step_delay
        self._controls: dict[str, SimulationControl] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.RLock()

    def create(
        self,
        profile_id: str,
        scenario: str,
    ) -> dict[str, Any]:
        profiles = {profile["id"]: profile for profile in self.store.profiles()}
        profile = profiles.get(profile_id)
        if profile is None:
            raise RunConflict(f"unknown workflow profile: {profile_id}")
        if scenario not in {"success", "retry", "approval"}:
            raise RunConflict(f"unsupported scenario: {scenario}")
        if scenario == "approval" and not profile["approvals"]:
            raise RunConflict(f"profile {profile_id} has no approval gate")
        tasks = WORKFLOW_PLANS.get(profile_id)
        if tasks is None:
            raise RunConflict(f"no task plan registered for profile: {profile_id}")
        run_id, snapshot = self.store.create_run(
            profile_id=profile_id,
            profile_version=profile["version"],
            scenario=scenario,
            tasks=tasks,
        )
        control = SimulationControl(
            run_id=run_id,
            scenario=scenario,
            tasks=tasks,
            approval_required=scenario == "approval" and bool(profile["approvals"]),
            step_delay=self.step_delay,
        )
        thread = threading.Thread(
            target=self._run,
            args=(control, profile),
            name=f"simulation-{run_id}",
            daemon=True,
        )
        with self._lock:
            self._controls[run_id] = control
            self._threads[run_id] = thread
        thread.start()
        return snapshot

    def _step(self, control: SimulationControl) -> bool:
        control.play_gate.wait()
        if control.cancel_event.is_set():
            return False
        if control.step_delay:
            control.cancel_event.wait(control.step_delay)
        return not control.cancel_event.is_set()

    def _emit(
        self,
        control: SimulationControl,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
        attempt_id: str | None = None,
        actor_kind: str = "runtime",
        actor_id: str = "executor-local-1",
        severity: str = "info",
    ) -> None:
        self.store.append_event(
            control.run_id,
            event_type,
            payload or {},
            task_id=task_id,
            attempt_id=attempt_id,
            actor_kind=actor_kind,
            actor_id=actor_id,
            severity=severity,
        )

    def _tool_round(
        self,
        control: SimulationControl,
        task_id: str,
        attempt_id: str,
        tool_name: str,
    ) -> None:
        tool_call_id = f"tc_{attempt_id}"
        self._emit(
            control,
            "tool.started",
            {"tool_call_id": tool_call_id, "tool_name": tool_name},
            task_id=task_id,
            attempt_id=attempt_id,
            actor_kind="tool",
            actor_id=tool_name,
        )
        if not self._step(control):
            raise RunConflict("canceled")
        self._emit(
            control,
            "tool.succeeded",
            {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "duration_ms": int(control.step_delay * 1000),
            },
            task_id=task_id,
            attempt_id=attempt_id,
            actor_kind="tool",
            actor_id=tool_name,
        )

    def _run_task(
        self,
        control: SimulationControl,
        task_id: str,
        task_name: str,
        attempt_no: int,
    ) -> None:
        attempt_id = f"att_{task_id}_{attempt_no}"
        self._emit(control, "task.ready", task_id=task_id)
        if not self._step(control):
            return
        self._emit(control, "task.started", task_id=task_id)
        self._emit(
            control,
            "attempt.started",
            {"attempt_no": attempt_no},
            task_id=task_id,
            attempt_id=attempt_id,
            actor_kind="agent",
            actor_id=f"agent-{task_id}",
        )
        if not self._step(control):
            return

        if (
            control.scenario == "retry"
            and task_id == "validate_conflict"
            and attempt_no == 1
        ):
            self._emit(
                control,
                "tool.started",
                {
                    "tool_call_id": f"tc_{attempt_id}",
                    "tool_name": "conflict_check",
                },
                task_id=task_id,
                attempt_id=attempt_id,
                actor_kind="tool",
                actor_id="conflict_check",
            )
            self._emit(
                control,
                "tool.failed",
                {
                    "tool_call_id": f"tc_{attempt_id}",
                    "tool_name": "conflict_check",
                    "error": {
                        "code": "DEPENDENCY_TIMEOUT",
                        "message": "冲突校验依赖响应超时",
                        "retryable": True,
                    },
                },
                task_id=task_id,
                attempt_id=attempt_id,
                actor_kind="tool",
                actor_id="conflict_check",
                severity="error",
            )
            error = {
                "code": "TOOL_TIMEOUT",
                "message": "首次冲突校验超时，可人工重试",
                "retryable": True,
            }
            self._emit(
                control,
                "attempt.failed",
                {"duration_ms": 230, "error": error},
                task_id=task_id,
                attempt_id=attempt_id,
                severity="error",
            )
            self._emit(control, "task.failed", {"error": error}, task_id=task_id, severity="error")
            control.retry_gate.wait()
            if control.cancel_event.is_set():
                return
            self._run_task(control, task_id, task_name, 2)
            return

        if control.tasks and task_id != control.tasks[0]["task_id"]:
            self._tool_round(control, task_id, attempt_id, f"{task_id}_check")

        artifact_id = "art_validation_report_v1"
        final_task_id = control.tasks[-1]["task_id"] if control.tasks else None
        if task_id == final_task_id:
            self._emit(
                control,
                "artifact.created",
                {
                    "artifact_id": artifact_id,
                    "deliverable_id": "validation_report",
                    "schema_id": "validation-report.v1",
                    "content_hash": "sha256:" + uuid.uuid4().hex + uuid.uuid4().hex,
                    "uri": f"artifact://{control.run_id}/{artifact_id}",
                },
                task_id=task_id,
                attempt_id=attempt_id,
                actor_kind="agent",
                actor_id="summary-agent",
            )
            if control.approval_required:
                self._emit(
                    control,
                    "approval.requested",
                    {
                        "approval_id": f"approval_{control.run_id}",
                        "reason": "验证报告需要人工确认后才能交付。",
                    },
                    task_id=task_id,
                    actor_kind="runtime",
                    actor_id="approval-gate",
                )
                control.decision_event.clear()
                control.decision_event.wait()
                if control.cancel_event.is_set():
                    return
                if control.approval_decision == "reject":
                    self._emit(
                        control,
                        "attempt.abandoned",
                        {
                            "error": {
                                "code": "APPROVAL_REJECTED",
                                "message": "人工驳回验证报告",
                                "retryable": False,
                            }
                        },
                        task_id=task_id,
                        attempt_id=attempt_id,
                        severity="error",
                    )
                    self._emit(
                        control,
                        "run.failed",
                        {
                            "error": {
                                "code": "APPROVAL_REJECTED",
                                "message": "审批驳回，工作流终止",
                                "retryable": False,
                            }
                        },
                        severity="error",
                    )
                    return
            self._emit(
                control,
                "artifact.validated",
                {"artifact_id": artifact_id},
                task_id=task_id,
                actor_kind="system",
                actor_id="artifact-validator",
            )

        self._emit(
            control,
            "attempt.finished",
            {
                "outcome": "succeeded",
                "duration_ms": int(control.step_delay * 2000),
            },
            task_id=task_id,
            attempt_id=attempt_id,
        )
        payload: dict[str, Any] = {}
        if task_id == "summarize":
            payload["artifact_ids"] = [artifact_id]
        self._emit(control, "task.succeeded", payload, task_id=task_id)

    def _cancel(self, control: SimulationControl) -> None:
        dashboard = self.store.snapshot(control.run_id)
        for task in dashboard["tasks"]:
            if task["status"] in {"PENDING", "READY", "RUNNING", "WAITING_APPROVAL"}:
                try:
                    self._emit(
                        control,
                        "task.canceled",
                        {"reason": "用户取消 Run"},
                        task_id=task["task_id"],
                        actor_kind="user",
                        actor_id="local-user",
                    )
                except ContractError:
                    pass
        current = self.store.snapshot(control.run_id)["run"]["status"]
        if current not in {"SUCCEEDED", "FAILED", "CANCELED"}:
            self._emit(
                control,
                "run.canceled",
                {"reason": "用户取消 Run"},
                actor_kind="user",
                actor_id="local-user",
            )

    def _run(self, control: SimulationControl, profile: dict[str, Any]) -> None:
        try:
            self._emit(
                control,
                "run.queued",
                {},
                actor_kind="user",
                actor_id="local-user",
            )
            if not self._step(control):
                self._cancel(control)
                return
            self._emit(control, "run.started")

            batches = topological_batches(control.tasks)
            names = {task["task_id"]: task["name"] for task in control.tasks}
            for batch in batches:
                control.play_gate.wait()
                if control.cancel_event.is_set():
                    self._cancel(control)
                    return
                max_workers = min(
                    int(profile["execution"]["max_concurrency"]),
                    len(batch),
                )
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    futures = [
                        executor.submit(
                            self._run_task,
                            control,
                            task_id,
                            names[task_id],
                            1,
                        )
                        for task_id in batch
                    ]
                    done, _ = wait(futures)
                    for future in done:
                        exception = future.exception()
                        if exception is not None:
                            raise exception
                if control.cancel_event.is_set():
                    self._cancel(control)
                    return
                current = self.store.snapshot(control.run_id)["run"]["status"]
                if current in {"FAILED", "CANCELED"}:
                    return
            self._emit(control, "run.succeeded")
        except RunConflict as exc:
            if str(exc) != "canceled":
                raise
            self._cancel(control)
        except Exception as exc:
            snapshot = self.store.snapshot(control.run_id)
            if snapshot["run"]["status"] not in {"SUCCEEDED", "FAILED", "CANCELED"}:
                self._emit(
                    control,
                    "run.failed",
                    {
                        "error": {
                            "code": "SIMULATION_ERROR",
                            "message": str(exc),
                            "retryable": False,
                        }
                    },
                    severity="critical",
                )

    def act(self, run_id: str, action: str, reason: str = "") -> dict[str, Any]:
        with self._lock:
            control = self._controls.get(run_id)
        if control is None:
            raise RunConflict("run is not controlled by this runtime")
        snapshot = self.store.snapshot(run_id)
        run_status = snapshot["run"]["status"]
        if action == "pause" and run_status == "RUNNING":
            control.play_gate.clear()
            self.store.append_event(
                run_id,
                "run.paused",
                {"reason": reason},
                actor_kind="user",
                actor_id="local-user",
            )
        elif action == "resume" and run_status == "PAUSED":
            self.store.append_event(
                run_id,
                "run.resumed",
                {"reason": reason},
                actor_kind="user",
                actor_id="local-user",
            )
            control.play_gate.set()
        elif action == "cancel" and run_status not in {"SUCCEEDED", "FAILED", "CANCELED"}:
            control.cancel_event.set()
            control.play_gate.set()
            control.retry_gate.set()
            control.decision_event.set()
        else:
            raise RunConflict(f"action {action} is not allowed from {run_status}")
        return self.store.snapshot(run_id)

    def act_task(self, run_id: str, task_id: str, action: str, reason: str = "") -> dict[str, Any]:
        with self._lock:
            control = self._controls.get(run_id)
        if control is None:
            raise RunConflict("run is not controlled by this runtime")
        snapshot = self.store.snapshot(run_id)
        tasks = {task["task_id"]: task for task in snapshot["tasks"]}
        task = tasks.get(task_id)
        if task is None:
            raise RunConflict(f"unknown task: {task_id}")
        if action == "retry":
            if task["status"] not in {"FAILED", "BLOCKED"}:
                raise RunConflict(f"task {task_id} is not retryable from {task['status']}")
            control.retry_gate.set()
        elif action in {"approve", "reject"}:
            pending = [
                approval
                for approval in snapshot["approvals"]
                if approval["task_id"] == task_id and approval["status"] == "PENDING"
            ]
            if not pending:
                raise RunConflict(f"task {task_id} has no pending approval")
            approval_id = pending[-1]["approval_id"]
            event_type = "approval.granted" if action == "approve" else "approval.rejected"
            self.store.append_event(
                run_id,
                event_type,
                {"approval_id": approval_id, "reason": reason},
                task_id=task_id,
                actor_kind="user",
                actor_id="local-user",
            )
            control.approval_decision = action
            control.decision_event.set()
        else:
            raise RunConflict(f"unsupported task action: {action}")
        return self.store.snapshot(run_id)


def topological_batches(tasks: list[dict[str, Any]]) -> list[list[str]]:
    remaining = {task["task_id"]: set(task["dependencies"]) for task in tasks}
    completed: set[str] = set()
    batches: list[list[str]] = []
    while remaining:
        batch = sorted(
            task_id
            for task_id, dependencies in remaining.items()
            if dependencies.issubset(completed)
        )
        if not batch:
            raise RunConflict("task plan contains a cycle")
        batches.append(batch)
        for task_id in batch:
            remaining.pop(task_id)
            completed.add(task_id)
    return batches
