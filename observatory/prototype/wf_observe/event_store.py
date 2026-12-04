"""E1 的持久化门面：包装 C 的 ``ExecutionJournal``，补 E 负责的只读投影与导出。

设计约束（见 docs/main-control/drafts/ef-decision-requests.md R-01）：

- 写语义完全由 ``ExecutionJournal`` 决定，本模块只做**转发**与信封校验，
  不改变事务、游标或幂等行为；
- 若主控采纳「把 ``journal.py`` 移到 ``wf_observe/event_store.py``」的方案，
  本门面的方法签名可直接落到迁移后的实现上，调用方无需修改；
- 只读投影（``artifacts`` / ``mode`` / ``export``）来自已保存事件，
  不重新产生副作用，也不进入 ``RunSnapshot 1.0`` 的严格结构。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .event_log import validate_event
from .execution.journal import ExecutionJournal, JournalConflict  # noqa: F401 - 对外透出错误类型
from .reducer import reduce_events

PROJECTION_SCHEMA_VERSION = "1.0"


def _artifact_entry(event: dict[str, Any]) -> dict[str, Any]:
    """把 ``artifact.created`` 的 payload 归一化成产物索引条目。"""
    payload = event["payload"]
    reference = payload.get("ref") if isinstance(payload.get("ref"), dict) else {}
    entry = {
        "artifact_id": payload.get("artifact_id"),
        "producer_task_id": event.get("task_id"),
        "producer_attempt_id": event.get("attempt_id"),
        "deliverable_id": payload.get("deliverable_id"),
        "kind": payload.get("schema_id") or reference.get("kind"),
        "content_hash": payload.get("content_hash"),
        "uri": payload.get("uri"),
        "validated": False,
        "validated_at": None,
    }
    # 真实执行器登记的产物带字节数与源提交，模拟事件没有这两项。
    if reference:
        entry["filename"] = reference.get("filename")
        entry["size_bytes"] = reference.get("size_bytes")
        entry["source_commit"] = reference.get("source_commit")
    return entry


class EventStore:
    """一个 Run 账本的读取投影层，与写入入口共用同一份 SQLite 事实。"""

    def __init__(self, journal: ExecutionJournal) -> None:
        self.journal = journal

    # ------------------------------------------------------------------ 写入口
    def create_run(
        self, frozen: dict[str, Any], *, key: str, request: dict[str, Any]
    ) -> tuple[dict[str, Any], bool]:
        """转发 ``ExecutionJournal.create_run``，并核对冻结输入的必备字段。"""
        context = frozen.get("context")
        if not isinstance(context, dict) or not isinstance(context.get("correlation_id"), str):
            raise ValueError("frozen run input must carry context.correlation_id")
        if not isinstance(frozen.get("tasks"), list) or not frozen["tasks"]:
            raise ValueError("frozen run input must carry a non-empty task list")
        return self.journal.create_run(frozen, key=key, request=request)

    def append_events(
        self,
        run_id: str,
        expected_seq: int,
        events: list[dict[str, Any]],
        *,
        command: tuple[str, str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """转发 ``ExecutionJournal.append_events``，先做事件信封自检。

        信封校验在进入事务前完成，避免半批事件因格式问题回滚后才暴露问题；
        真正的投影与提交语义仍由账本负责。
        """
        for event in events:
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError("each event draft requires a type")
            if not isinstance(event.get("payload", {}), dict):
                raise ValueError("each event draft requires object payload")
        return self.journal.append_events(run_id, expected_seq, events, command=command)

    # -------------------------------------------------------------------- 读
    def exists(self, run_id: str) -> bool:
        return self.journal.exists(run_id)

    def ids(self) -> list[str]:
        return self.journal.ids()

    def frozen(self, run_id: str) -> dict[str, Any]:
        return self.journal.frozen(run_id)

    def snapshot(self, run_id: str, at_seq: int | None = None) -> dict[str, Any]:
        return self.journal.snapshot(run_id, at_seq=at_seq)

    def events(self, run_id: str, after_seq: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        return self.journal.events(run_id, after_seq=after_seq, limit=limit)

    def history(self, run_id: str) -> list[dict[str, Any]]:
        return self.journal.history(run_id)

    # ------------------------------------------------------------ 只读投影
    def mode(self, run_id: str) -> str | None:
        """``MOCK`` / ``REAL``；旧账本或模拟 Run 没有该字段时返回 ``None``。"""
        context = self.frozen(run_id).get("context") or {}
        mode = context.get("mode")
        return mode if mode in {"MOCK", "REAL"} else None

    def artifacts(self, run_id: str) -> list[dict[str, Any]]:
        """从事件投影「已验证产物索引」，顺序与产生顺序一致。"""
        index: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for event in self.history(run_id):
            payload = event.get("payload") or {}
            artifact_id = payload.get("artifact_id")
            if not isinstance(artifact_id, str):
                continue
            if event["type"] == "artifact.created":
                if artifact_id not in index:
                    index[artifact_id] = {**_artifact_entry(event), "created_at": event["occurred_at"]}
                    order.append(artifact_id)
            elif event["type"] == "artifact.validated" and artifact_id in index:
                index[artifact_id]["validated"] = True
                index[artifact_id]["validated_at"] = event["occurred_at"]
            elif event["type"] == "artifact.rejected" and artifact_id in index:
                index[artifact_id]["validated"] = False
                index[artifact_id]["rejected_at"] = event["occurred_at"]
        return [index[artifact_id] for artifact_id in order]

    def export(self, run_id: str, at_seq: int | None = None) -> dict[str, Any]:
        """导出一段可复算的事件区间与快照，供证据归档与重建测试。"""
        snapshot = self.snapshot(run_id, at_seq=at_seq)
        history = self.history(run_id)
        if at_seq is not None:
            history = [event for event in history if event["seq"] <= max(1, at_seq)]
        return {
            "schema_version": PROJECTION_SCHEMA_VERSION,
            "run_id": run_id,
            "at_seq": at_seq,
            "events": history,
            "snapshot": snapshot,
        }

    def verify(self, run_id: str, at_seq: int | None = None) -> bool:
        """用导出的纯事件重放，核对是否与已提交快照逐字段一致。"""
        export = self.export(run_id, at_seq=at_seq)
        if not export["events"]:
            return False
        return reduce_events(export["events"]).as_snapshot() == export["snapshot"]

    # ------------------------------------------------------------------ 辅助
    @classmethod
    def open(cls, data_dir: str | Path) -> "EventStore":
        """给只需要读投影的进程（如归档脚本）开一个门面。"""
        return cls(ExecutionJournal(Path(data_dir)))

    def validate_draft(self, event: dict[str, Any]) -> dict[str, Any]:
        """按 RunEvent 1.0 信封校验一个完整事件（测试与归档用）。"""
        return validate_event(event)
