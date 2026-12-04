from __future__ import annotations

import hashlib
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from prototype.wf_observe.server import ApiHandler, Application


class QuietApiHandler(ApiHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


class HttpIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.application = Application(data_dir=cls.temp_dir.name, step_delay=0)
        handler = type(
            "TestApiHandler",
            (QuietApiHandler,),
            {"app": cls.application},
        )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls._join()
        cls.temp_dir.cleanup()

    @classmethod
    def _join(cls) -> None:
        cls.thread.join(timeout=2)

    def request(self, method: str, path: str, body: dict | None = None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if payload else {}
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        content_type = response.getheader("Content-Type", "")
        data = response.read()
        connection.close()
        if "application/json" in content_type:
            return response.status, json.loads(data)
        return response.status, data

    def test_health_runs_snapshot_events_and_report(self) -> None:
        status, health = self.request("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")

        status, runs = self.request("GET", "/api/v1/runs")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(runs["runs"]), 1)
        self.assertIn(
            "run_meeting_room_001",
            {run["id"] for run in runs["runs"]},
        )

        status, snapshot = self.request(
            "GET",
            "/api/v1/runs/run_meeting_room_001",
        )
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["run"]["status"], "SUCCEEDED")

        status, events = self.request(
            "GET",
            "/api/v1/runs/run_meeting_room_001/events?after_seq=26",
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["events"][0]["seq"], 27)

        status, report = self.request(
            "GET",
            "/api/v1/runs/run_meeting_room_001/report",
        )
        self.assertEqual(status, 200)
        self.assertEqual(report["event_range"]["count"], 29)

    def test_create_run_and_follow_it_to_completion(self) -> None:
        status, created = self.request(
            "POST",
            "/api/v1/runs",
            {"profile_id": "lightweight-service-v1", "scenario": "success"},
        )
        self.assertEqual(status, 201)
        run_id = created["run"]["id"]
        deadline = time.monotonic() + 3
        snapshot = created
        while time.monotonic() < deadline:
            status, snapshot = self.request("GET", f"/api/v1/runs/{run_id}")
            if snapshot["run"]["status"] == "SUCCEEDED":
                break
            time.sleep(0.02)
        self.assertEqual(snapshot["run"]["status"], "SUCCEEDED")
        self.assertEqual(snapshot["counters"]["completed"], 4)

    def test_static_frontend_is_served(self) -> None:
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"WF Observatory", body)

    # ---------------------------------------------------------------- E1-b/c 追加
    def test_list_summaries_publish_source_for_simulation_runs(self) -> None:
        status, runs = self.request("GET", "/api/v1/runs")
        self.assertEqual(status, 200)
        demo = next(run for run in runs["runs"] if run["id"] == "run_meeting_room_001")
        self.assertEqual(demo["source"], "simulation")
        self.assertIsNone(demo["mode"])

    def test_error_envelope_always_carries_four_fields(self) -> None:
        cases = [
            ("GET", "/api/v1/runs/run_meeting_room_001?at_seq=abc", None, 400, "INVALID_REQUEST"),
            ("GET", "/api/v1/runs/run_does_not_exist", None, 404, "RUN_NOT_FOUND"),
            ("POST", "/api/v1/runs/run_meeting_room_001/actions",
             {"action": "pause", "reason": "too late"}, 409, "RUN_CONFLICT"),
            ("GET", "/api/v1/not-a-route", None, 404, "NOT_FOUND"),
        ]
        for method, path, body, status_code, code in cases:
            with self.subTest(path=path):
                status, payload = self.request(method, path, body)
                self.assertEqual(status, status_code)
                self.assertEqual(set(payload["error"]), {"code", "message", "retryable", "path"})
                self.assertEqual(payload["error"]["code"], code)
                self.assertIsInstance(payload["error"]["retryable"], bool)
                self.assertTrue(payload["error"]["path"] is None
                                or isinstance(payload["error"]["path"], str))

    def test_stream_replays_from_cursor_and_ends_at_terminal_state(self) -> None:
        frame_text = self.stream("/api/v1/runs/run_meeting_room_001/stream?after_seq=25")
        self.assertIn("id: run_meeting_room_001:26", frame_text)
        self.assertIn("id: run_meeting_room_001:29", frame_text)
        self.assertNotIn("id: run_meeting_room_001:25", frame_text)
        self.assertIn("event: stream-end", frame_text)
        # 断线重连：服务端优先采用更高的 Last-Event-ID
        resumed = self.stream("/api/v1/runs/run_meeting_room_001/stream?after_seq=1",
                              headers={"Last-Event-ID": "run_meeting_room_001:28"})
        self.assertIn("id: run_meeting_room_001:29", resumed)
        self.assertNotIn("id: run_meeting_room_001:27", resumed)
        self.assertIn("event: stream-end", resumed)

    def test_stream_keeps_interrupted_runs_open(self) -> None:
        run_id, _ = self.application.store.create_run(
            profile_id="lightweight-service-v1", profile_version="1.0.0", scenario="success",
            tasks=[{"task_id": "only", "name": "唯一任务", "stage_id": "deliver", "dependencies": []}],
        )
        for event_type, payload in (("run.queued", {}), ("run.started", {}),
                                    ("run.interrupted", {"reason": "test restart"})):
            self.application.store.append_event(run_id, event_type, payload)
        status, snapshot = self.request("GET", f"/api/v1/runs/{run_id}")
        self.assertEqual((status, snapshot["run"]["status"]), (200, "INTERRUPTED"))

        frame_text = self.stream(f"/api/v1/runs/{run_id}/stream?after_seq=0", wait=1.0)
        self.assertIn("event: run-event", frame_text)
        self.assertNotIn("event: stream-end", frame_text)
        # 中断不是终态：事件仍可增量查询，游标之后没有新事件
        status, events = self.request("GET", f"/api/v1/runs/{run_id}/events?after_seq=4")
        self.assertEqual((status, events["events"]), (200, []))
        status, tail = self.request("GET", f"/api/v1/runs/{run_id}/events?after_seq=3")
        self.assertEqual([event["type"] for event in tail["events"]], ["run.interrupted"])

    def test_export_returns_bundle_and_archivable_zip(self) -> None:
        status, bundle = self.request("GET", "/api/v1/runs/run_meeting_room_001/export")
        self.assertEqual(status, 200)
        self.assertEqual(bundle["run_id"], "run_meeting_room_001")
        self.assertEqual(len(bundle["events"]), 29)
        self.assertEqual(bundle["report"]["event_range"]["count"], 29)
        evidence = bundle["evidence"]
        self.assertEqual(evidence["summary"]["events"], 29)
        self.assertTrue(evidence["summary"]["replay_matches_snapshot"])
        self.assertTrue(evidence["bottlenecks"]["per_task"])

        # 历史位置导出：事件、快照和衍生视图都停在同一游标
        status, partial = self.request(
            "GET", "/api/v1/runs/run_meeting_room_001/export?at_seq=17"
        )
        self.assertEqual(status, 200)
        self.assertEqual(partial["events"][-1]["seq"], 17)
        self.assertEqual(partial["snapshot"]["run"]["snapshot_seq"], 17)
        self.assertEqual(partial["evidence"]["at_seq"], 17)

        # ZIP 归档：清单列出每个文件，摘要与实际字节一致
        status, payload = self.request(
            "GET", "/api/v1/runs/run_meeting_room_001/export?format=zip"
        )
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, {
                "events.jsonl", "run-snapshot.json", "report.json", "report.md",
                "evidence.json", "manifest.json",
            })
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual({item["name"] for item in manifest["files"]},
                             names - {"manifest.json"})
            for item in manifest["files"]:
                self.assertEqual(
                    item["sha256"], hashlib.sha256(archive.read(item["name"])).hexdigest()
                )

        status, missing = self.request("GET", "/api/v1/runs/run_does_not_exist/export")
        self.assertEqual((status, missing["error"]["code"]), (404, "RUN_NOT_FOUND"))
        self.assertEqual(
            self.request("GET", "/api/v1/runs/run_meeting_room_001/export?format=xml")[0], 400
        )

    def stream(self, path: str, headers: dict | None = None, wait: float = 3.0) -> str:
        connection = HTTPConnection("127.0.0.1", self.port, timeout=wait)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        lines: list[str] = []
        deadline = time.monotonic() + wait
        try:
            while time.monotonic() < deadline:
                try:
                    line = response.readline()
                except (TimeoutError, OSError):
                    break
                if not line:
                    break
                decoded = line.decode("utf-8", "replace")
                lines.append(decoded)
                if decoded.strip() == "event: stream-end":
                    break
        finally:
            connection.close()
        return "".join(lines)


class ExecutionListingTests(unittest.TestCase):
    """真实/Mock 运行在列表摘要里必须可与演示运行区分（EF §5.2a）。"""

    def test_listing_marks_execution_runs_with_their_mode(self) -> None:
        from prototype.fixtures.mock_upstream import MockUpstream
        from prototype.wf_observe.execution.service import ExecutionService

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        upstream = MockUpstream(a_port=0, b_port=0).start()
        self.addCleanup(upstream.stop)
        engine = ExecutionService(temporary.name, upstream.execution_config())
        self.addCleanup(engine.close)
        application = Application(data_dir=temporary.name, execution=engine)

        snapshot = engine.create_run(upstream.cases[0].request("MOCK"), "listing-create")
        run_id = snapshot["run"]["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and engine.snapshot(run_id)["run"]["status"] == "RUNNING":
            time.sleep(0.05)

        summaries = {run["id"]: run for run in application.list_runs()}
        self.assertEqual(summaries[run_id]["source"], "execution")
        self.assertEqual(summaries[run_id]["mode"], "MOCK")
        demo = [run for run in summaries.values() if run["source"] == "simulation"]
        self.assertTrue(demo)
        self.assertTrue(all(run["mode"] is None for run in demo))

        # 真实/Mock 执行的证据包要带冻结输入：mode、产物谱系与消费者
        bundle = application.export(run_id)
        evidence = bundle["evidence"]
        self.assertEqual(evidence["mode"], "MOCK")
        self.assertEqual(bundle["report"]["mode"], "MOCK")
        self.assertTrue(evidence["summary"]["replay_matches_snapshot"])
        self.assertTrue(evidence["artifact_lineage"])
        self.assertTrue(
            any(row["consumers"] for row in evidence["artifact_lineage"]),
            "冻结计划里的下游输入应出现在产物谱系中",
        )


if __name__ == "__main__":
    unittest.main()
