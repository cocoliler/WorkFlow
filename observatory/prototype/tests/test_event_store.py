"""E1 持久化门面的契约测试：原子提交、游标、去重、投影与可复算导出。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from prototype.wf_observe.event_store import EventStore
from prototype.wf_observe.execution.journal import ExecutionJournal, JournalConflict
from prototype.wf_observe.models import StateTransitionError
from prototype.wf_observe.reducer import reduce_events


def frozen_run(mode: str = "MOCK") -> dict:
    return {
        "context": {
            "mode": mode,
            "correlation_id": "discussion-001",
            "plan_revision_id": "plan-001",
            "plan_hash": "a" * 64,
            "profile_id": "desktop-software-v1",
            "profile_version": "1.0.0",
            "binding_id": "binding-001",
            "target_id": "desktop-todo",
        },
        "tasks": [
            {"task_id": "T01", "name": "实现存储层", "stage": "implement", "dependencies": []},
            {"task_id": "T02", "name": "集成补丁", "stage": "integrate", "dependencies": ["T01"]},
        ],
        "bindings": {},
        "ordered_task_ids": ["T01", "T02"],
        "max_concurrency": 1,
        "max_attempts": 2,
        "timeout_seconds": 60,
        "source": {},
    }


def draft(event_type: str, payload: dict | None = None, **fields: str) -> dict:
    return {"type": event_type, "payload": payload or {}, **fields}


ATTEMPT = "attempt-0000000000000000000000000000001"


class EventStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data_dir = Path(directory.name)
        self.journal = ExecutionJournal(self.data_dir)
        self.store = EventStore(self.journal)
        self.request = {"mode": "MOCK", "plan_revision_id": "plan-001"}

    def create_run(self, mode: str = "MOCK") -> str:
        snapshot, created = self.store.create_run(frozen_run(mode), key="create", request=self.request)
        self.assertTrue(created)
        self.assertEqual(snapshot["run"]["snapshot_seq"], 2)
        return snapshot["run"]["id"]

    def start_attempt(self, run_id: str) -> dict:
        return self.store.append_events(run_id, 2, [
            draft("task.ready", task_id="T01"),
            draft("task.started", task_id="T01"),
            draft("attempt.started", {"attempt_no": 1, "executor_id": "coding.codex"},
                  task_id="T01", attempt_id=ATTEMPT),
        ])

    def test_create_freezes_input_and_append_projects_in_one_transaction(self) -> None:
        run_id = self.create_run()
        snapshot = self.start_attempt(run_id)

        self.assertEqual(snapshot["run"]["snapshot_seq"], 5)
        self.assertEqual(snapshot["tasks"][0]["status"], "RUNNING")
        self.assertEqual(snapshot["attempts"][0]["status"], "STARTED")
        # 冻结输入在创建后仍可读，且 mode 能直接用于列表摘要与复盘
        self.assertEqual(self.store.frozen(run_id)["context"]["binding_id"], "binding-001")
        self.assertEqual(self.store.mode(run_id), "MOCK")
        # 门面读到的快照与纯事件重放完全一致
        self.assertEqual(
            reduce_events(self.store.history(run_id)).as_snapshot(),
            self.store.snapshot(run_id),
        )

    def test_projection_failure_rolls_back_events_and_command_receipt(self) -> None:
        run_id = self.create_run()
        before = self.store.snapshot(run_id)["run"]["snapshot_seq"]
        # PENDING -> SUCCEEDED 不是合法迁移，投影必须在事务内失败
        with self.assertRaises(StateTransitionError):
            self.store.append_events(
                run_id, before,
                [draft("task.succeeded", task_id="T01")],
                command=(f"{run_id}/tasks/T01/retry", "key-rollback", {"action": "retry"}),
            )
        self.assertEqual(self.store.snapshot(run_id)["run"]["snapshot_seq"], before)
        self.assertEqual(len(self.store.history(run_id)), before)
        self.assertIsNone(self.journal.replay_command(f"{run_id}/tasks/T01/retry", "key-rollback",
                                                     {"action": "retry"}))

    def test_stale_cursor_is_rejected_and_duplicate_event_ids_do_not_advance(self) -> None:
        run_id = self.create_run()
        with self.assertRaises(JournalConflict) as stale:
            self.store.append_events(run_id, 1, [draft("task.ready", task_id="T01")])
        self.assertEqual(stale.exception.code, "STALE_SNAPSHOT")

        ready = {**draft("task.ready", task_id="T01"), "event_id": "evt-ready-fixed"}
        snapshot = self.store.append_events(run_id, 2, [ready])
        self.assertEqual(snapshot["run"]["snapshot_seq"], 3)

        # 同一 event_id 的相同草稿重复提交：不推进游标、不产生重复事实
        repeated = self.store.append_events(run_id, 3, [dict(ready)])
        self.assertEqual(repeated["run"]["snapshot_seq"], 3)
        self.assertEqual(len(self.store.history(run_id)), 3)
        self.assertEqual(repeated["tasks"][0]["status"], "READY")

    def test_event_id_reuse_with_different_body_is_a_conflict(self) -> None:
        run_id = self.create_run()
        self.store.append_events(run_id, 2, [{**draft("task.ready", task_id="T01"),
                                             "event_id": "evt-fixed"}])
        with self.assertRaises(JournalConflict) as conflict:
            self.store.append_events(run_id, 3, [{**draft("task.ready", task_id="T02"),
                                                 "event_id": "evt-fixed"}])
        self.assertEqual(conflict.exception.code, "EVENT_ID_CONFLICT")

    def test_artifact_projection_exposes_only_validated_artifacts(self) -> None:
        run_id = self.create_run()
        self.start_attempt(run_id)
        created = draft(
            "artifact.created",
            {"artifact_id": "art-1", "deliverable_id": "storage-patch", "schema_id": "patch",
             "content_hash": "sha256:" + "b" * 64, "uri": f"/api/v1/runs/{run_id}/artifacts/art-1"},
            task_id="T01", attempt_id=ATTEMPT,
        )
        self.store.append_events(run_id, 5, [created])
        entries = self.store.artifacts(run_id)
        self.assertEqual([entry["artifact_id"] for entry in entries], ["art-1"])
        self.assertFalse(entries[0]["validated"])
        self.assertEqual(entries[0]["producer_task_id"], "T01")
        self.assertEqual(entries[0]["kind"], "patch")

        self.store.append_events(run_id, 6, [draft("artifact.validated", {"artifact_id": "art-1"},
                                                   task_id="T01")])
        validated = self.store.artifacts(run_id)[0]
        self.assertTrue(validated["validated"])
        self.assertIsNotNone(validated["validated_at"])
        self.assertNotIn("size_bytes", validated)  # 模拟事件没有真实字节，不伪造

    def test_export_replays_to_the_same_snapshot_at_every_cursor(self) -> None:
        run_id = self.create_run()
        self.start_attempt(run_id)
        export = self.store.export(run_id)
        self.assertEqual(export["run_id"], run_id)
        self.assertEqual(len(export["events"]), 5)
        self.assertTrue(self.store.verify(run_id))

        history = self.store.history(run_id)
        for at_seq in (1, 2, 5):
            with self.subTest(at_seq=at_seq):
                partial = self.store.export(run_id, at_seq=at_seq)
                self.assertEqual(len(partial["events"]), at_seq)
                self.assertEqual(partial["snapshot"], self.store.snapshot(run_id, at_seq=at_seq))
                self.assertEqual(
                    reduce_events(history[:at_seq]).as_snapshot(),
                    partial["snapshot"],
                )

    def test_reopened_store_sees_the_same_facts(self) -> None:
        run_id = self.create_run()
        self.start_attempt(run_id)
        reopened = EventStore.open(self.data_dir)
        self.assertTrue(reopened.exists(run_id))
        self.assertEqual(reopened.ids(), [run_id])
        self.assertEqual(reopened.mode(run_id), "MOCK")
        self.assertTrue(reopened.verify(run_id))

    def test_malformed_drafts_are_rejected_before_the_transaction(self) -> None:
        run_id = self.create_run()
        for bad in (
            [{"payload": {}}],
            [{"type": "task.ready", "payload": "not-an-object"}],
            ["not-an-event"],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.store.append_events(run_id, 2, bad)  # type: ignore[arg-type]
        self.assertEqual(len(self.store.history(run_id)), 2)

    def test_frozen_input_requirements_are_checked_before_writing(self) -> None:
        with self.assertRaises(ValueError):
            self.store.create_run({"tasks": [{"task_id": "T01"}]}, key="k", request=self.request)
        broken = frozen_run()
        broken["tasks"] = []
        with self.assertRaises(ValueError):
            self.store.create_run(broken, key="k", request=self.request)
        self.assertEqual(self.store.ids(), [])


if __name__ == "__main__":
    unittest.main()
