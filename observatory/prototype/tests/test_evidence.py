"""E 观测衍生视图的契约测试：证据包、瓶颈、失败树、产物谱系与归档。

对应 ``docs/OBSERVATION_MODEL.md`` §9/§10 与 ``docs/SOLUTION.md`` §6.5。
所有断言只依赖已保存事件与冻结输入，不启动执行器。
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from prototype.wf_observe.event_store import EventStore
from prototype.wf_observe.evidence import archive_bundle, build_evidence, categorize
from prototype.wf_observe.execution.journal import ExecutionJournal

def stamp(base: datetime, seconds: float) -> str:
    """相对本次用例开始时刻的时间戳，避免套件整体耗时影响等待时长。"""
    return (base + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def frozen_run() -> dict:
    return {
        "context": {
            "mode": "MOCK",
            "correlation_id": "discussion-001",
            "plan_revision_id": "plan-001",
            "plan_hash": "a" * 64,
            "profile_id": "desktop-software-v1",
            "profile_version": "1.0.0",
            "binding_id": "binding-001",
            "target_id": "desktop-todo",
        },
        "tasks": [
            {"task_id": "T01", "name": "实现存储层", "stage": "implement", "dependencies": [],
             "inputs": []},
            {"task_id": "T02", "name": "实现界面", "stage": "implement", "dependencies": [],
             "inputs": []},
            {"task_id": "T03", "name": "集成补丁", "stage": "integrate",
             "dependencies": ["T01", "T02"],
             "inputs": [
                 {"kind": "patch", "task_id": "T01", "deliverable_id": "storage-patch"},
                 {"kind": "patch", "task_id": "T02", "deliverable_id": "ui-patch"},
             ]},
        ],
        "bindings": {},
        "ordered_task_ids": ["T01", "T02", "T03"],
        "max_concurrency": 2,
        "max_attempts": 2,
        "timeout_seconds": 60,
        "source": {},
    }


def draft(event_type: str, payload: dict | None = None, **fields: object) -> dict:
    return {"type": event_type, "payload": payload or {}, **fields}


FAILED = {"code": "TEST_FAILED", "message": "存储测试失败", "retryable": True}
BUDGET = {"code": "BUDGET_EXCEEDED", "message": "启动额度用尽", "retryable": False}


class EvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = EventStore(ExecutionJournal(Path(directory.name)))
        # 时间基准取在创建 Run 之前，保证 task.started 一定晚于 run.started
        self.base = datetime.now(timezone.utc) - timedelta(seconds=1)
        snapshot, _ = self.store.create_run(
            frozen_run(), key="create", request={"mode": "MOCK", "plan_revision_id": "plan-001"}
        )
        self.run_id = snapshot["run"]["id"]
        self.seq = snapshot["run"]["snapshot_seq"]
        self.append(self.ledger_events())

    # ------------------------------------------------------------------ 夹具
    def append(self, events: list[dict]) -> None:
        snapshot = self.store.append_events(self.run_id, self.seq, events)
        self.seq = snapshot["run"]["snapshot_seq"]

    def ledger_events(self) -> list[dict]:
        """T01 失败一次后重试成功；T02 成功；T03 因预算阻断。"""
        events: list[dict] = []

        def add(event_type: str, payload: dict, at: float, **fields: object) -> None:
            events.append(draft(event_type, payload, occurred_at=stamp(self.base, at), **fields))

        # T01：先失败 1 次（100ms），2.5s 后重试成功（200ms），再等 1s 下游才启动
        add("task.ready", {}, 0.1, task_id="T01")
        add("task.started", {}, 0.2, task_id="T01")
        add("attempt.started", {"attempt_no": 1, "executor_id": "coding.codex"}, 0.2,
            task_id="T01", attempt_id="att-1")
        add("attempt.failed", {"error": FAILED, "duration_ms": 100}, 0.4,
            task_id="T01", attempt_id="att-1")
        add("task.failed", {"error": FAILED}, 0.4, task_id="T01")
        add("task.ready", {}, 2.5, task_id="T01")
        add("task.started", {}, 2.6, task_id="T01")
        add("attempt.started", {"attempt_no": 2, "executor_id": "coding.codex"}, 2.6,
            task_id="T01", attempt_id="att-2")
        add("artifact.created", {
            "artifact_id": "art-1", "deliverable_id": "storage-patch", "schema_id": "patch",
            "content_hash": "sha256:" + "b" * 64,
            "uri": f"/api/v1/runs/{self.run_id}/artifacts/art-1",
        }, 2.7, task_id="T01", attempt_id="att-2")
        add("artifact.validated", {"artifact_id": "art-1"}, 2.8, task_id="T01")
        add("attempt.finished", {
            "outcome": "succeeded", "duration_ms": 200,
            "usage": {"input_tokens": 30, "output_tokens": 12},
        }, 2.9, task_id="T01", attempt_id="att-2")
        add("task.succeeded", {"artifact_ids": ["art-1"]}, 2.9, task_id="T01")

        # T02：并行成功，产物随后被拒绝一次，用于验证校验失败计数
        add("task.ready", {}, 0.1, task_id="T02")
        add("task.started", {}, 0.2, task_id="T02")
        add("attempt.started", {"attempt_no": 1, "executor_id": "coding.codex"}, 0.2,
            task_id="T02", attempt_id="att-3")
        add("artifact.created", {
            "artifact_id": "art-2", "deliverable_id": "ui-patch", "schema_id": "patch",
            "content_hash": "sha256:" + "c" * 64,
            "uri": f"/api/v1/runs/{self.run_id}/artifacts/art-2",
        }, 1.1, task_id="T02", attempt_id="att-3")
        add("artifact.rejected", {"artifact_id": "art-2"}, 1.2, task_id="T02")
        add("artifact.created", {
            "artifact_id": "art-3", "deliverable_id": "ui-patch", "schema_id": "patch",
            "content_hash": "sha256:" + "d" * 64,
            "uri": f"/api/v1/runs/{self.run_id}/artifacts/art-3",
        }, 1.3, task_id="T02", attempt_id="att-3")
        add("artifact.validated", {"artifact_id": "art-3"}, 1.4, task_id="T02")
        add("attempt.finished", {"outcome": "succeeded", "duration_ms": 50}, 1.5,
            task_id="T02", attempt_id="att-3")
        add("task.succeeded", {"artifact_ids": ["art-3"]}, 1.5, task_id="T02")

        # T03：依赖结束后等 2s 才开始，随后预算阻断，Run 失败
        add("task.ready", {}, 2.9, task_id="T03")
        add("task.started", {}, 4.9, task_id="T03")
        add("attempt.started", {"attempt_no": 1, "executor_id": "delivery.integrate"}, 4.9,
            task_id="T03", attempt_id="att-4")
        add("task.blocked", {"error": BUDGET}, 5.0, task_id="T03")
        add("run.failed", {"error": BUDGET}, 5.0)
        return events

    def evidence(self, **kwargs: object) -> dict:
        events = self.store.history(self.run_id)
        return build_evidence(
            self.run_id, events, frozen=self.store.frozen(self.run_id),
            snapshot=self.store.snapshot(self.run_id), **kwargs,
        )

    # ------------------------------------------------------------------ 用例
    def test_summary_reuses_ledger_facts_and_replay_matches_snapshot(self) -> None:
        evidence = self.evidence()
        summary = evidence["summary"]
        self.assertEqual(evidence["mode"], "MOCK")
        self.assertEqual(summary["tasks"]["total"], 3)
        self.assertEqual(summary["tasks"]["by_status"], {"SUCCEEDED": 2, "BLOCKED": 1})
        self.assertEqual(summary["attempts"], {"total": 4, "failed": 1})
        self.assertEqual(summary["artifacts"], {
            "created": 3, "validated": 2, "validation_failures": 1,
        })
        self.assertEqual(summary["approvals"], {"total": 0, "pending": 0})
        self.assertTrue(summary["replay_matches_snapshot"])

    def test_bottlenecks_rank_wait_execution_retries_and_tokens(self) -> None:
        bottlenecks = self.evidence()["bottlenecks"]
        self.assertEqual(bottlenecks["longest_wait"]["task_id"], "T03")
        self.assertGreaterEqual(bottlenecks["longest_wait"]["wait_ms"], 1900)
        self.assertEqual(bottlenecks["longest_execution"]["attempt_id"], "att-2")
        self.assertEqual(bottlenecks["longest_execution"]["duration_ms"], 200)
        self.assertEqual(bottlenecks["most_retries"]["task_id"], "T01")
        self.assertEqual(bottlenecks["most_retries"]["retries"], 1)
        self.assertEqual(bottlenecks["highest_cost"]["task_id"], "T01")
        self.assertEqual(bottlenecks["highest_cost"]["tokens"], 42)
        self.assertIsNone(bottlenecks["longest_approval"])
        # 逐任务明细可直接复算，不依赖报告层的裁剪
        rows = {row["task_id"]: row for row in bottlenecks["per_task"]}
        self.assertEqual(rows["T01"]["failed_attempts"], 1)
        self.assertEqual(rows["T02"]["execution_ms"], 50)

    def test_zero_token_usage_is_observed_instead_of_treated_as_missing(self) -> None:
        events = self.store.history(self.run_id)
        attempt_finished = next(event for event in events
                                if event["type"] == "attempt.finished" and event.get("task_id") == "T02")
        attempt_finished["payload"]["usage"] = {"input_tokens": 0, "output_tokens": 0}
        evidence = build_evidence(self.run_id, events, frozen=self.store.frozen(self.run_id),
                                  snapshot=self.store.snapshot(self.run_id))
        rows = {row["task_id"]: row for row in evidence["bottlenecks"]["per_task"]}
        self.assertEqual(rows["T02"]["tokens"], 0)

    def test_failure_tree_keeps_root_cause_upstream_and_disposition(self) -> None:
        tree = {node["task_id"]: node for node in self.evidence()["failure_tree"]}
        self.assertEqual(sorted(tree), ["T01", "T03"])

        recovered = tree["T01"]
        self.assertEqual(recovered["status"], "SUCCEEDED")
        self.assertEqual(recovered["category"], "verification")
        self.assertEqual(recovered["code"], "TEST_FAILED")
        self.assertEqual(recovered["disposition"], "recovered")
        self.assertEqual(recovered["root_cause_attempt_no"], 1)
        self.assertEqual(recovered["root_cause_attempt_id"], "att-1")
        self.assertEqual(recovered["failed_attempt_ids"], ["att-1"])
        self.assertTrue(recovered["root_cause_event_id"])

        blocked = tree["T03"]
        self.assertEqual(blocked["category"], "budget")
        self.assertEqual(blocked["disposition"], "blocked")
        self.assertFalse(blocked["retryable"])
        # 上游均已成功，因此没有「上游失败」根节点
        self.assertEqual(
            [item["status"] for item in blocked["upstream"]], ["SUCCEEDED", "SUCCEEDED"]
        )
        self.assertIsNone(blocked["root_upstream_task_id"])

    def test_artifact_lineage_links_declared_consumers_and_validation(self) -> None:
        lineage = {row["artifact_id"]: row for row in self.evidence()["artifact_lineage"]}
        self.assertEqual(sorted(lineage), ["art-1", "art-2", "art-3"])

        storage = lineage["art-1"]
        self.assertEqual(storage["producer_task_id"], "T01")
        self.assertEqual(storage["producer_attempt_id"], "att-2")
        self.assertEqual(storage["deliverable_id"], "storage-patch")
        self.assertEqual(storage["validation_status"], "VALID")
        self.assertEqual(
            storage["consumers"], [{"task_id": "T03", "via": "deliverable_id", "status": "BLOCKED"}]
        )
        # MOCK 事件没有真实字节，不伪造文件名和大小
        self.assertIsNone(storage["size_bytes"])
        self.assertIsNone(storage["source_commit"])

        rejected = lineage["art-2"]
        self.assertEqual(rejected["validation_status"], "REJECTED")
        self.assertTrue(rejected["validation_event_ids"])
        # 同一交付物被重新登记后，只有被批准的那一份作为下游输入
        self.assertEqual(lineage["art-3"]["consumers"][0]["task_id"], "T03")

    def test_history_export_can_be_scoped_to_one_cursor(self) -> None:
        history = self.store.history(self.run_id)
        cut = next(
            index for index, event in enumerate(history) if event["type"] == "task.failed"
        )
        partial = build_evidence(
            self.run_id, history[: cut + 1], frozen=self.store.frozen(self.run_id),
            snapshot=None, at_seq=history[cut]["seq"],
        )
        self.assertEqual(partial["at_seq"], history[cut]["seq"])
        self.assertEqual(partial["summary"]["artifacts"]["created"], 0)
        self.assertIsNone(partial["summary"]["replay_matches_snapshot"])
        self.assertEqual([node["task_id"] for node in partial["failure_tree"]], ["T01"])

    def test_archive_bundle_carries_manifest_and_matching_digests(self) -> None:
        events = self.store.history(self.run_id)
        evidence = self.evidence()
        bundle = {
            "run_id": self.run_id,
            "at_seq": None,
            "generated_at": evidence["generated_at"],
            "events": events,
            "snapshot": self.store.snapshot(self.run_id),
            "report": {"run_id": self.run_id, "schema_version": "1.1", "actual": {},
                       "metrics": {}, "findings": [], "artifact_lineage": [],
                       "critical_path": [], "plan": {}, "event_range": {},
                       "generated_at": evidence["generated_at"]},
            "evidence": evidence,
        }
        filename, payload = archive_bundle(bundle)
        self.assertEqual(filename, f"wf-evidence-{self.run_id}.zip")

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = archive.namelist()
            self.assertEqual(
                names,
                ["events.jsonl", "run-snapshot.json", "report.json", "report.md",
                 "evidence.json", "manifest.json"],
            )
            manifest = json.loads(archive.read("manifest.json"))
            listed = {item["name"]: item for item in manifest["files"]}
            self.assertEqual(sorted(listed), sorted(set(names) - {"manifest.json"}))
            for name, item in listed.items():
                body = archive.read(name)
                self.assertEqual(item["size_bytes"], len(body))
                self.assertEqual(item["sha256"], hashlib.sha256(body).hexdigest())
            lines = archive.read("events.jsonl").decode("utf-8").splitlines()
            self.assertEqual(len(lines), len(events))
            self.assertEqual(json.loads(lines[-1])["type"], "run.failed")

    def test_error_codes_map_to_stable_categories(self) -> None:
        cases = {
            "TEST_FAILED": "verification",
            "BUDGET_EXCEEDED": "budget",
            "APPROVAL_REJECTED": "approval",
            "EXECUTOR_UNAVAILABLE": "executor",
            "SOURCE_MISMATCH": "source",
            "BASE_MISMATCH": "source",
            "ARTIFACT_INVALID": "artifact",
            "MISSING_INPUT": "artifact",
            "STALE_SNAPSHOT": "contract",
            "TIMED_OUT": "timeout",
            "SOMETHING_ELSE": "unknown",
            None: "unknown",
        }
        for code, category in cases.items():
            with self.subTest(code=code):
                self.assertEqual(categorize(code), category)


if __name__ == "__main__":
    unittest.main()
