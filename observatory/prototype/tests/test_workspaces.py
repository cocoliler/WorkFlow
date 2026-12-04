"""E2 统一工作台视图：三态 availability、计划图、Run 关联与只读约束。"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from prototype.fixtures.mock_upstream import MockUpstream
from prototype.tests.test_http import QuietApiHandler
from prototype.wf_observe.execution.service import ExecutionService
from prototype.wf_observe.server import Application
from prototype.wf_observe.workspaces import WorkspaceReader


class WorkspaceReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = MockUpstream(a_port=0, b_port=0).start()
        self.addCleanup(self.upstream.stop)
        self.case = self.upstream.cases[0]
        self.config = self.upstream.execution_config()

    def reader(self, **kwargs) -> WorkspaceReader:
        return WorkspaceReader(self.config, **kwargs)

    def test_assembles_discussion_plan_graph_and_links(self) -> None:
        view = self.reader().read(self.case.session_id, plan_revision_id=self.case.plan_id,
                                  binding_id=self.case.binding_id)
        self.assertEqual(view["correlation_id"], self.case.session_id)

        discussion = view["discussion"]
        self.assertEqual(discussion["availability"], "AVAILABLE")
        self.assertEqual(discussion["status"], "SIGNED_OFF")
        self.assertEqual(discussion["draft_id"], self.case.draft_id)
        self.assertEqual(discussion["summary"], {"title": "桌面待办", "requirement_count": 3})
        self.assertTrue(discussion["view_url"].endswith(f"/sessions/{self.case.session_id}"))

        plan = view["plan"]
        self.assertEqual(plan["availability"], "AVAILABLE")
        self.assertEqual(plan["plan_revision_id"], self.case.plan_id)
        self.assertEqual(plan["plan_hash"], "sha256:" + self.case.plan["hash"])
        self.assertTrue(plan["validation_valid"])
        self.assertEqual(plan["binding_id"], self.case.binding_id)
        self.assertEqual(plan["spec_revision_id"], self.case.spec_id)

        graph = plan["graph"]
        self.assertEqual([task["task_id"] for task in graph["tasks"]], ["T01", "T02", "T03", "T04", "T05", "T06"])
        self.assertEqual(len(graph["edges"]), 8)
        self.assertIn({"source": "T01", "target": "T03"}, graph["edges"])
        self.assertEqual(graph["parallel_batches"], [["T01", "T02"], ["T03"], ["T04"], ["T05"], ["T06"]])
        self.assertEqual(view["runs"], [])

    def test_without_plan_selection_the_plan_section_is_pending(self) -> None:
        view = self.reader().read(self.case.session_id)
        self.assertEqual(view["plan"], {"availability": "PENDING"})
        self.assertEqual(view["discussion"]["availability"], "AVAILABLE")

    def test_unreadable_upstreams_degrade_to_unavailable_instead_of_failing(self) -> None:
        self.upstream.stop()
        view = self.reader(timeout=1).read(self.case.session_id, plan_revision_id=self.case.plan_id)
        self.assertEqual(view["discussion"], {"availability": "UNAVAILABLE"})
        self.assertEqual(view["plan"], {"availability": "UNAVAILABLE"})

    def test_upstream_5xx_is_reported_as_unavailable(self) -> None:
        degraded = MockUpstream(a_port=0, b_port=0, a_unavailable=("/api/v1/discussions/",),
                                b_unavailable=("/api/v1/plan-revisions/",))
        degraded.start()
        self.addCleanup(degraded.stop)
        view = WorkspaceReader(degraded.execution_config()).read(self.case.session_id)
        self.assertEqual(view["discussion"]["availability"], "UNAVAILABLE")

    def test_slow_upstream_respects_the_configured_timeout(self) -> None:
        slow = MockUpstream(a_port=0, b_port=0, delay=2.0).start()
        self.addCleanup(slow.stop)
        started = time.monotonic()
        view = WorkspaceReader(slow.execution_config(), timeout=0.2).read(slow.cases[0].session_id)
        elapsed = time.monotonic() - started
        self.assertEqual(view["discussion"]["availability"], "UNAVAILABLE")
        self.assertLess(elapsed, 1.5)

    def test_unsafe_identifiers_are_rejected_before_any_request(self) -> None:
        for value in ("..", "a/b", "a b", "a?x=1", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.reader().read(value)

    def test_runs_are_filtered_by_session_and_plan(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        engine = ExecutionService(temporary.name, self.config)
        self.addCleanup(engine.close)
        from prototype.wf_observe.event_store import EventStore

        store = EventStore(engine.journal)
        run_id = engine.create_run(self.case.request("MOCK"), "workspace-runs")["run"]["id"]
        reader = WorkspaceReader(self.config, event_store=store)

        view = reader.read(self.case.session_id, plan_revision_id=self.case.plan_id)
        self.assertEqual([run["run_id"] for run in view["runs"]], [run_id])
        self.assertEqual(view["runs"][0]["mode"], "MOCK")

        lite = self.upstream.cases[1]
        other = reader.read(self.case.session_id, plan_revision_id=lite.plan_id)
        self.assertEqual(other["runs"], [])
        self.assertEqual(reader.read("another-session")["runs"], [])


class WorkspaceRouteTests(unittest.TestCase):
    def start(self, application) -> int:
        handler = type("BoundWorkspaceHandler", (QuietApiHandler,), {"app": application})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def request(self, port: int, path: str):
        connection = HTTPConnection("127.0.0.1", port, timeout=8)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_route_serves_the_view_and_rejects_unsafe_ids(self) -> None:
        import json

        upstream = MockUpstream(a_port=0, b_port=0).start()
        self.addCleanup(upstream.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        application = Application(data_dir=temporary.name, execution_config=upstream.execution_config())
        self.addCleanup(application.execution.close)
        port = self.start(application)
        case = upstream.cases[0]

        status, body = self.request(
            port, f"/api/v1/workspaces/{case.session_id}?plan_revision_id={case.plan_id}")
        self.assertEqual(status, 200)
        view = json.loads(body)
        self.assertEqual(view["plan"]["availability"], "AVAILABLE")

        status, body = self.request(port, "/api/v1/workspaces/..%2Fetc")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "INVALID_REQUEST")

    def test_route_explains_missing_configuration(self) -> None:
        import json

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        port = self.start(Application(data_dir=temporary.name))
        status, body = self.request(port, "/api/v1/workspaces/desktop-todo-001")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["error"]["code"], "EXECUTION_NOT_CONFIGURED")


if __name__ == "__main__":
    unittest.main()
