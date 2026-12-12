import json
import os
import unittest
from contextlib import ExitStack
from time import monotonic, sleep
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions import routes
from backend.main import create_app
from backend.roles.contracts import SPEC_VALIDATOR
from backend.roles.provider import Completion
from backend.roles.simulation import SimulationProvider
from spec_handoff import content_hash, dump_text


class SignedSpecExportTests(unittest.TestCase):
    def start_workbench(self):
        app = create_app(self.database)
        self.service = app.state.discussion
        self.workbench_stack = self.enterContext(ExitStack())
        self.workbench = self.workbench_stack.enter_context(TestClient(app))

    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"DISCUSSION_AGENT_MODE": "simulation"}))
        self.database = Path(temp) / "sessions.sqlite"
        self.start_workbench()
        project = self.workbench.post("/api/v1/projects", json={"name": "预约项目"},
                                     headers={"Idempotency-Key": str(uuid4())})
        self.assertEqual(project.status_code, 201, project.text)
        self.project_id = project.json()["id"]
        result = self.workbench.post(
            f"/api/v1/projects/{self.project_id}/discussions",
            json={"idea": "名称：会议室预约。用户：行政人员。目标：预约会议室。"},
            headers={"Idempotency-Key": str(uuid4())},
        )
        self.assertEqual(result.status_code, 201)
        self.sid = result.json()["id"]
        self.path = f"/api/v1/discussions/{self.sid}"
        state = self.wait_for_new_review(self.path, None)
        self.assertEqual(state["status"], "awaiting_confirmation")
        if state["active_draft"]["review_verdict"] == "revise":
            returned = self.workbench.post(self.path + "/actions", headers={"Idempotency-Key": str(uuid4())}, json={
                "type": "require_changes", "payload": {"draft_id": state["active_draft"]["draft_id"]},
                "expected_state_version": state["state_version"],
            })
            self.assertTrue(returned.json()["decision"]["ok"], returned.text)
            state = self.wait_for_new_review(self.path, state["active_draft"]["draft_id"])
        self.assertEqual(state["active_draft"]["review_verdict"], "pass")
        self.confirm = {"draft_id": state["active_draft"]["draft_id"], "input_version": state["input_version"],
                        "expected_state_version": state["state_version"]}
        self.headers = {"Idempotency-Key": str(uuid4())}

    def wait_for_new_review(self, path, parent_id):
        # 以新稿完成评审为准。
        deadline = monotonic() + 12
        while monotonic() < deadline:
            state = self.workbench.get(path).json()
            if state["awaiting_draft_direction"]:
                started = self.workbench.post(path + "/actions", headers={"Idempotency-Key": str(uuid4())}, json={
                    "type": "run_agents", "expected_state_version": state["state_version"],
                })
                self.assertTrue(started.json()["decision"]["ok"], started.text)
                continue
            draft = state.get("active_draft") or {}
            if state["status"] == "awaiting_confirmation" and draft.get("draft_id") != parent_id:
                return state
            sleep(0.05)
        self.fail(f"修订稿未完成评审：{state['status']} / {state['waiting_for']}")

    def assert_download(self):
        url = self.workbench.get(self.path).json()["export_url"]
        self.assertEqual(url, self.path + "/export")
        download = self.workbench.get(url)
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["content-disposition"])
        content = json.loads(download.content.decode("utf-8"))
        SPEC_VALIDATOR.validate(content)
        self.assertEqual(content, json.loads(self.service.repo.get_handoff(self.sid)["content_json"]))
        # 导出文本必须就是 FlowStudio「导入规格 JSON」读取的那份正文。
        self.assertEqual(download.text, dump_text(content))
        self.assertTrue(download.text.startswith('{\n  "schema_version": "1.0"'))
        self.assertNotIn("source_seqs", download.text)
        self.assertNotIn("\r\n", download.text)
        self.assertEqual(download.headers["x-content-hash"], content_hash(content))
        self.assertLess(len(download.content), 1024 * 1024)
        revisions = self.workbench.get(f"/api/v1/projects/{self.project_id}/spec-revisions").json()
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["session_id"], self.sid)
        self.assertEqual(revisions[0]["content_hash"], download.headers["x-content-hash"])
        self.assertEqual(revisions[0]["content"], content)

    def test_export_any_draft_before_signoff(self):
        state = self.workbench.get(self.path).json()
        draft_id = state["active_draft"]["draft_id"]

        download = self.workbench.get(f"{self.path}/export?draft_id={draft_id}")

        self.assertEqual(download.status_code, 200)
        content = json.loads(download.content.decode("utf-8"))
        SPEC_VALIDATOR.validate(content)
        self.assertEqual(download.text, dump_text(content))
        self.assertNotIn("source_seqs", download.text)
        self.assertEqual(download.headers["x-content-hash"], content_hash(content))
        # 未签收时默认导出仍然拒绝；未知草稿版本返回 404。
        self.assertEqual(self.workbench.get(self.path + "/export").status_code, 409)
        self.assertEqual(self.workbench.get(self.path + "/export?draft_id=missing").status_code, 404)

    def test_demo_links_follow_six_role_and_legacy_message_numbers(self):
        from backend.scenario import scenario_draft, scenario_events

        for legacy, offset, architect_seq in ((False, 5, 4), (True, 7, 5)):
            with self.subTest(legacy=legacy):
                for stage in range(2, 6):
                    events = scenario_events(stage, offset, legacy)
                    if stage == 2:
                        self.assertEqual(events[0]["refs"], (architect_seq,))
                    for event in events:
                        self.assertTrue(all(0 < seq < event["seq"] for seq in event["refs"]))
                    offset = events[-1]["seq"]
                self.assertEqual(events[-1]["refs"], (offset - 1,))
                self.assertEqual(scenario_draft(1, legacy)["sources"]["FR-02"][0], architect_seq)

    def test_demo_export_is_importable(self):
        sid = str(uuid4())
        self.assertEqual(self.workbench.put(f"/api/demo/{sid}").status_code, 200)
        for stage in range(4):
            advanced = self.workbench.post(
                f"/api/demo/{sid}/advance", json={"expected_stage": stage}
            )
            self.assertEqual(advanced.status_code, 200)
        confirmed = self.workbench.post(f"/api/demo/{sid}/confirm", json={"revision": 2})
        self.assertEqual(confirmed.status_code, 200)

        download = self.workbench.get(f"/api/demo/{sid}/export")
        self.assertEqual(download.status_code, 200)
        content = json.loads(download.content.decode("utf-8"))
        SPEC_VALIDATOR.validate(content)
        self.assertEqual(download.text, dump_text(content))
        self.assertEqual(download.headers["x-content-hash"], content_hash(content))

    def test_workbench_downloads_only_the_signed_spec(self):
        self.assertIsNone(self.workbench.get(self.path).json().get("export_url"))
        self.assertEqual(self.workbench.get(self.path + "/export").status_code, 409)
        result = self.workbench.post(self.path + "/confirm", json=self.confirm, headers=self.headers)
        self.assertTrue(result.json()["decision"]["ok"])
        self.assertEqual(result.json()["handoff"]["export_url"], self.path + f"/export?draft_id={self.confirm['draft_id']}")
        self.assert_download()

    def test_embedded_signoff_shares_workbench_lease(self):
        # Route directly through the workbench service while it owns the lease.
        embedded = FastAPI()
        routes.install(embedded, self.service)
        with TestClient(embedded) as client:
            old = client.post(self.path + "/confirm", json=self.confirm, headers=self.headers)
            self.assertIsNone(old.json()["handoff"]["export_url"])
            self.assertEqual(client.get(self.path + "/export").status_code, 404)
        self.assert_replayed_download(old)

    def test_previous_signoff_and_replayed_receipt_can_download(self):
        # Each server must release the database lock before the next one starts.
        self.workbench_stack.close()
        with TestClient(routes.create_app(self.service)) as embedded:
            old = embedded.post(self.path + "/confirm", json=self.confirm, headers=self.headers)
            self.assertIsNone(old.json()["handoff"]["export_url"])
            self.assertEqual(embedded.get(self.path + "/export").status_code, 404)
        self.start_workbench()
        self.assert_replayed_download(old)

    def assert_replayed_download(self, old):
        self.assert_download()
        replay = self.workbench.post(self.path + "/confirm", json=self.confirm, headers=self.headers)
        self.assertEqual(replay.json()["handoff"]["confirmed_at"], old.json()["handoff"]["confirmed_at"])
        self.assertEqual(replay.json()["handoff"]["export_url"], self.path + f"/export?draft_id={self.confirm['draft_id']}")


    def test_sign_revise_reopen_and_keep_both_signed_downloads(self):
        original = SimulationProvider.complete

        async def advisory_review(provider, request, messages):
            result = await original(provider, request, messages)
            if request.kind != "review":
                return result
            output = json.loads(result.content)
            for finding in output["findings"]:
                if finding["severity"] == "blocking":
                    finding["severity"] = "advisory"
            return Completion(json.dumps(output), result.usage)

        with patch.object(SimulationProvider, "complete", advisory_review):
            created = self.workbench.post(
                f"/api/v1/projects/{self.project_id}/discussions",
                json={"idea": "名称：会议室预约。用户：行政人员。目标：预约会议室。"},
                headers={"Idempotency-Key": str(uuid4())},
            )
            self.assertEqual(created.status_code, 201, created.text)
            path = f"/api/v1/discussions/{created.json()['id']}"
            first = self.wait_for_new_review(path, None)
        self.assertEqual(first["active_draft"]["review_verdict"], "revise")
        old_id = first["active_draft"]["draft_id"]
        first_body = {"draft_id": old_id, "input_version": first["input_version"],
                      "expected_state_version": first["state_version"]}
        first_headers = {"Idempotency-Key": str(uuid4())}
        signed = self.workbench.post(path + "/confirm", json=first_body, headers=first_headers).json()
        self.assertTrue(signed["decision"]["ok"], signed)
        self.assertEqual(signed["handoff"]["review_verdict"], "revise")
        self.assertTrue(signed["session"]["drafts"][0]["signed"])
        old_url = signed["handoff"]["export_url"]
        old_file = self.workbench.get(old_url)
        self.assertEqual(old_file.status_code, 200)
        reopened = self.workbench.post(path + "/actions", headers={"Idempotency-Key": str(uuid4())}, json={
            "type": "require_changes", "payload": {"draft_id": old_id},
            "expected_state_version": signed["session"]["state_version"],
        })
        self.assertTrue(reopened.json()["decision"]["ok"], reopened.text)
        second = self.wait_for_new_review(path, old_id)
        self.assertEqual(second["active_draft"]["review_verdict"], "pass")
        self.assertEqual(self.workbench.get(path + "/export").content, old_file.content)
        latest = self.workbench.post(path + "/confirm", headers={"Idempotency-Key": str(uuid4())}, json={
            "draft_id": second["active_draft"]["draft_id"], "input_version": second["input_version"],
            "expected_state_version": second["state_version"],
        }).json()
        self.assertTrue(latest["decision"]["ok"], latest)
        self.assertEqual(sum(draft["signed"] for draft in latest["session"]["drafts"]), 2)
        self.assertNotEqual(latest["handoff"]["content_hash"], signed["handoff"]["content_hash"])
        replay = self.workbench.post(path + "/confirm", json=first_body, headers=first_headers).json()
        self.assertEqual(replay["handoff"]["export_url"], old_url)
        self.assertEqual(self.workbench.get(old_url).content, old_file.content)
