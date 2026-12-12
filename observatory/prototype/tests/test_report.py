"""E2 复盘报告扩展：可复算、可下钻，并同时支持 JSON 与 Markdown。"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from prototype.fixtures.mock_upstream import MockUpstream
from prototype.tests.test_http import QuietApiHandler
from prototype.wf_observe.execution.artifacts import mock_execute
from prototype.wf_observe.execution.service import ExecutionService
from prototype.wf_observe.postmortem import render_markdown
from prototype.wf_observe.runtime import RunStore
from prototype.wf_observe.server import Application

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "postmortem-report.schema.json"
try:  # 未装 jsonschema 时跳过格式一致性断言，其余测试照常运行
    from jsonschema import Draft202012Validator, FormatChecker
except ModuleNotFoundError:  # pragma: no cover
    Draft202012Validator = None


def validate(report: dict) -> None:
    if Draft202012Validator is None:
        return
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(report)


def wait_for(engine, run_id, predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    snapshot = engine.snapshot(run_id)
    while time.monotonic() < deadline:
        if predicate(snapshot):
            return snapshot
        time.sleep(0.05)
        snapshot = engine.snapshot(run_id)
    return snapshot


class SimulatedReportTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = RunStore(data_dir=temporary.name)
        self.application = Application(data_dir=temporary.name)

    def test_simulated_report_keeps_unknown_execution_facts_null(self) -> None:
        report = self.application.report("run_meeting_room_001")
        validate(report)
        self.assertEqual(report["schema_version"], "1.1")
        self.assertIsNone(report["mode"])
        self.assertIsNone(report["profile"]["hash"])
        self.assertEqual(
            set(report["execution"]),
            {"max_concurrency", "max_attempts", "approval_required", "max_agent_launches"},
        )
        self.assertIsNone(report["execution"]["max_concurrency"])
        self.assertEqual(report["decisions"], [])
        self.assertEqual(report["blocks"], [])
        self.assertEqual(len(report["tasks"]), 4)
        self.assertIsNone(report["metrics"]["token_input"])
        self.assertIsNone(report["metrics"]["token_output"])
        self.assertIsNone(report["metrics"]["estimated_cost"])
        self.assertEqual(report["metrics"]["usage_coverage"], {
            "usage_events": 0, "input_token_events": 0, "output_token_events": 0,
        })

    def test_report_distinguishes_missing_zero_and_partial_token_usage(self) -> None:
        events = json.loads(json.dumps(self.store.events("run_meeting_room_001", limit=5000)))
        events[0]["payload"]["usage"] = {"input_tokens": 0}
        events[1]["payload"]["usage"] = {"output_tokens": 17}
        report = RunStore.report_events(events)
        validate(report)
        self.assertEqual(report["metrics"]["token_input"], 0)
        self.assertEqual(report["metrics"]["token_output"], 17)
        self.assertIsNone(report["metrics"]["estimated_cost"])
        self.assertEqual(report["metrics"]["usage_coverage"], {
            "usage_events": 2, "input_token_events": 1, "output_token_events": 1,
        })

    def test_task_rows_match_the_snapshot_projection(self) -> None:
        report = self.application.report("run_meeting_room_001")
        snapshot = self.store.snapshot("run_meeting_room_001")
        by_id = {task["task_id"]: task for task in snapshot["tasks"]}
        self.assertEqual({row["task_id"] for row in report["tasks"]}, set(by_id))
        for row in report["tasks"]:
            task = by_id[row["task_id"]]
            self.assertEqual(row["status"], task["status"])
            self.assertEqual(row["attempt_count"], task["attempt_count"])
            self.assertEqual(
                row["duration_ms"],
                sum(attempt["duration_ms"] or 0 for attempt in snapshot["attempts"]
                    if attempt["task_id"] == row["task_id"]),
            )

    def test_markdown_renders_the_same_facts(self) -> None:
        report = self.application.report("run_meeting_room_001")
        markdown = render_markdown(report)
        self.assertIn("# 复盘报告 · run_meeting_room_001", markdown)
        self.assertIn("## 执行参数", markdown)
        self.assertIn("## 关键路径", markdown)
        self.assertIn("## 任务", markdown)
        self.assertIn("没有阻断或失败记录。", markdown)
        self.assertEqual(markdown, render_markdown(report))


class ExecutionReportTests(unittest.TestCase):
    def start(self, *, failing_task: str | None = None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.upstream = MockUpstream(a_port=0, b_port=0).start()
        self.addCleanup(self.upstream.stop)
        self.config = self.upstream.execution_config()

        def handler(request, cancel_event):
            if failing_task and request["task_id"] == failing_task:
                return {
                    **{key: request[key] for key in ("run_id", "task_id", "attempt_id")},
                    "status": "FAILED", "exit_code": None, "duration_ms": 7, "usage": None,
                    "artifacts": [],
                    "error": {"code": "TEST_FAILED", "message": "单元测试失败。", "retryable": True},
                }
            return mock_execute(request, cancel_event)

        self.engine = ExecutionService(temporary.name, self.config, mock_handler=handler)
        self.addCleanup(self.engine.close)
        self.application = Application(data_dir=temporary.name, execution=self.engine)

    def approve(self, run_id: str) -> None:
        snapshot = wait_for(self.engine, run_id, lambda value: bool(value["approvals"]))
        approval = snapshot["approvals"][0]
        self.engine.act(run_id, {
            "action": "approve", "approval_id": approval["approval_id"],
            "expected_seq": snapshot["run"]["snapshot_seq"], "reason": "证据齐全",
        }, "report-approve", task_id=approval["task_id"])

    def test_report_carries_mode_profile_and_execution_parameters(self) -> None:
        self.start()
        case = self.upstream.cases[0]
        run_id = self.engine.create_run(case.request("MOCK"), "report-create")["run"]["id"]
        self.approve(run_id)
        terminal = wait_for(self.engine, run_id, lambda value: value["run"]["status"] == "SUCCEEDED")
        self.assertEqual(terminal["run"]["status"], "SUCCEEDED")

        report = self.application.report(run_id)
        validate(report)
        self.assertEqual(report["mode"], "MOCK")
        self.assertEqual(report["profile"]["id"], "desktop-software-v1")
        self.assertEqual(report["profile"]["version"], "1.0.0")
        self.assertTrue(report["profile"]["hash"].startswith("sha256:"))
        self.assertEqual(report["execution"], {
            "max_concurrency": 2, "max_attempts": 2,
            "approval_required": True, "max_agent_launches": 3,
        })
        self.assertEqual(report["critical_path"][-1], "T06")
        self.assertEqual(report["critical_path"], ["T01", "T03", "T04", "T05", "T06"])
        self.assertEqual(len(report["decisions"]), 1)
        decision = report["decisions"][0]
        self.assertEqual(decision["status"], "APPROVED")
        self.assertEqual(decision["task_id"], "T05")
        self.assertIsInstance(decision["waited_ms"], int)
        self.assertTrue(decision["evidence_event_ids"])
        self.assertEqual(report["blocks"], [])

    def test_report_is_recomputable_and_decisions_match_raw_events(self) -> None:
        self.start()
        case = self.upstream.cases[0]
        run_id = self.engine.create_run(case.request("MOCK"), "report-recompute")["run"]["id"]
        self.approve(run_id)
        wait_for(self.engine, run_id, lambda value: value["run"]["status"] == "SUCCEEDED")

        events = self.engine.events(run_id, limit=5000)
        frozen = self.engine.journal.frozen(run_id)
        first = RunStore.report_events(events, frozen=frozen)
        second = RunStore.report_events(events, frozen=frozen)
        first.pop("generated_at")
        second.pop("generated_at")
        self.assertEqual(first, second)

        approval_events = [event for event in events if event["type"].startswith("approval.")]
        decision = first["decisions"][0]
        self.assertCountEqual(decision["evidence_event_ids"],
                              [event["event_id"] for event in approval_events])
        # 只有用户的批准动作计为人工介入，系统发起的 approval.requested 不算
        self.assertEqual(first["actual"]["human_interventions"], 1)

    def test_failure_path_produces_blocks_and_budget_finding(self) -> None:
        self.start(failing_task="T01")
        case = self.upstream.cases[0]
        run_id = self.engine.create_run(case.request("MOCK"), "report-failure")["run"]["id"]
        # 可恢复失败先停在 FAILED 等人工重试；用满两次尝试后由预算结束 Run
        failed = wait_for(self.engine, run_id, lambda value: any(
            task["task_id"] == "T01" and task["status"] == "FAILED" for task in value["tasks"]))
        self.assertEqual(failed["run"]["status"], "RUNNING")
        self.engine.act(run_id, {
            "action": "retry", "expected_seq": failed["run"]["snapshot_seq"], "reason": "重试一次",
        }, "report-retry", task_id="T01")
        terminal = wait_for(self.engine, run_id, lambda value: value["run"]["status"] == "FAILED")
        self.assertEqual(terminal["run"]["status"], "FAILED")

        report = self.application.report(run_id)
        validate(report)
        codes = {(block["scope"], block["task_id"], block["code"]) for block in report["blocks"]}
        self.assertIn(("task", "T01", "TEST_FAILED"), codes)
        self.assertIn(("run", None, "BUDGET_EXCEEDED"), codes)
        task_block = next(block for block in report["blocks"] if block["scope"] == "task")
        self.assertEqual(task_block["attempt_count"], 2)
        self.assertTrue(task_block["retryable"])
        finding_ids = {finding["id"] for finding in report["findings"]}
        self.assertIn("PM-BLOCK", finding_ids)
        self.assertIn("PM-BUDGET", finding_ids)
        self.assertEqual(len(report["decisions"]), 0)
        markdown = render_markdown(report)
        self.assertIn("TEST_FAILED", markdown)
        self.assertIn("阻断与失败", markdown)


class ContractExampleTests(unittest.TestCase):
    def test_v11_example_is_a_real_run_and_validates(self) -> None:
        path = SCHEMA_PATH.parent / "examples" / "postmortem-report.v1.1.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        validate(report)
        self.assertEqual(report["schema_version"], "1.1")
        self.assertEqual(report["mode"], "MOCK")
        self.assertEqual(report["profile"]["id"], "desktop-software-v1")
        self.assertEqual(len(report["tasks"]), 6)
        self.assertEqual(len(report["decisions"]), 1)
        self.assertEqual(report["blocks"], [])

    def test_legacy_v10_example_still_validates_against_the_extended_schema(self) -> None:
        legacy = json.loads((SCHEMA_PATH.parent / "examples" / "postmortem-report.json")
                            .read_text(encoding="utf-8"))
        validate(legacy)
        self.assertEqual(legacy["schema_version"], "1.0")
        self.assertNotIn("blocks", legacy)


class ReportRouteTests(unittest.TestCase):
    def start(self, application) -> int:
        handler = type("BoundReportHandler", (QuietApiHandler,), {"app": application})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def get(self, port: int, path: str):
        connection = HTTPConnection("127.0.0.1", port, timeout=8)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type", ""), dict(
                response.getheaders()), response.read()
        finally:
            connection.close()

    def test_json_and_markdown_are_both_served(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        port = self.start(Application(data_dir=temporary.name))

        status, content_type, _, body = self.get(port, "/api/v1/runs/run_meeting_room_001/report")
        self.assertEqual((status, content_type), (200, "application/json; charset=utf-8"))
        self.assertEqual(json.loads(body)["schema_version"], "1.1")

        status, content_type, headers, body = self.get(
            port, "/api/v1/runs/run_meeting_room_001/report?format=md")
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", content_type)
        self.assertIn("postmortem-run_meeting_room_001.md", headers.get("Content-Disposition", ""))
        text = body.decode("utf-8")
        self.assertIn("# 复盘报告 · run_meeting_room_001", text)
        self.assertIn("## 指标", text)


if __name__ == "__main__":
    unittest.main()
