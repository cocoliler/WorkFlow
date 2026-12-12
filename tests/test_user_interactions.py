"""Exercise typed interactions through the existing HTTP, engine and model paths."""

import asyncio
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, install
from backend.discussions.agent_execution import AgentExecution
from backend.discussions.schemas import UserInteraction
from backend.roles.provider import ProviderError
from backend.discussions.agent_execution import AgentExecution
from backend.discussions.schemas import UserInteraction
from backend.roles.provider import ProviderError
from backend.roles.simulation import SimulationProvider
from discussion_orchestration.models import SpeakerOutput
from discussion_orchestration.enums import ReasonCode


class UserInteractionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DISCUSSION_AGENT_MODE": "simulation",
            "DISCUSSION_INITIAL_DRAFT_MODE": "draft_first", "DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT": "1",
            "DISCUSSION_INITIAL_CONSTRAINTS": "[]",
            "DISCUSSION_ROUTING_MODE": "shadow",
        }))
        directory = self.enterContext(TemporaryDirectory())
        self.service = build_service(Path(directory) / "interactions.sqlite3")
        app = FastAPI()
        install(app, self.service, with_agents=True, with_export=True)
        self.client = self.enterContext(TestClient(app))
        self.project = str(uuid4())

    def create(self):
        response = self.client.post(f"/api/v1/projects/{self.project}/discussions", json={
            "idea": "名称：会议室预约。用户：行政人员。目标：预约会议室。约束：首版只覆盖总部。",
        }, headers={"Idempotency-Key": str(uuid4())})
        response.raise_for_status()
        return self.path(response.json()["id"])

    @staticmethod
    def path(session_id):
        return f"/api/v1/discussions/{session_id}"

    def get(self, path):
        response = self.client.get(path)
        response.raise_for_status()
        return response.json()

    def post(self, path, state, kind, content, *, key=None, **data):
        return self.client.post(f"{path}/interactions", json={
            "interaction_type": kind, "content": content,
            "expected_input_version": state["input_version"], "expected_state_version": state["state_version"],
            **data,
        }, headers={"Idempotency-Key": key or str(uuid4())})

    def test_reads_cost_no_calls_question_answers_once_and_directed_analysis_preserves_review(self):
        path = self.create()
        pre = self.get(path)
        before = self.get(f"{path}/draft-metrics")["attempts"]
        reference = next(item for item in self.get(f"{path}/messages")["items"] if item["kind"] == "statement")
        self.assertEqual(self.get(path)["state_version"], pre["state_version"])
        self.assertEqual(self.get(f"{path}/draft-metrics")["attempts"], before)

        draft = pre["active_draft"]
        key = str(uuid4())
        fields = {"target_message_seq": reference["seq"], "target_draft_id": draft["draft_id"]}
        first = self.post(path, pre, "question", "这条发言是什么意思？", key=key, **fields)
        first.raise_for_status()
        self.assertEqual(self.post(path, pre, "question", "这条发言是什么意思？", key=key, **fields).json(),
                         first.json())
        self.assertEqual(len(self.get(f"{path}/draft-metrics")["attempts"]), len(before) + 1)
        thread = self.get(f"{path}/messages?limit=100")["items"]
        question, answer = [item for item in thread if item.get("interaction_id") == key]
        self.assertEqual((question["interaction_type"], answer["interaction_type"]), ("question", "question"))
        self.assertFalse(question["substantive"])
        self.assertFalse(answer["substantive"])
        self.assertEqual(answer["role"], reference["role"])
        self.assertEqual(answer["reply_to_seq"], question["seq"])
        self.assertEqual(answer["source_seqs"], [reference["seq"]])
        self.assertIn(reference["text"][:100], answer["text"])

        state = self.get(path)
        analysis = self.post(path, state, "directed_analysis", "分析重复预约的冲突条件",
                             target_role="architect", target_draft_id=draft["draft_id"])
        analysis.raise_for_status()
        result = self.get(f"{path}/messages?limit=100")["items"][-1]
        self.assertEqual((result["interaction_type"], result["role"]), ("directed_analysis", "architect"))
        self.assertEqual(result["reply_to_seq"], analysis.json()["tasks"][0]["focus_seq"])
        state = self.get(path)
        for key in ("input_version", "status", "active_draft", "initial_draft", "reviews"):
            self.assertEqual(state[key], pre[key])
        self.assertFalse(state["pending_tasks"])

    def test_question_during_specialist_run_preserves_pending_work(self):
        entered = threading.Event()
        release = threading.Event()
        session_ids = set()
        complete = SimulationProvider.complete

        async def hold(provider, request, messages):
            if request.kind == "statement" and not request.focus:
                session_ids.add(request.session_id)
                entered.set()
                if not await asyncio.to_thread(release.wait, 10):
                    raise RuntimeError("test failed to release in-flight task")
            return await complete(provider, request, messages)

        with patch.object(SimulationProvider, "complete", hold), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.create)
            try:
                self.assertTrue(entered.wait(10))
                session_id, = session_ids
                path = self.path(session_id)
                state = self.get(path)
                response = self.post(path, state, "question", "这版的设计目标是什么？")
                response.raise_for_status()
                next_state = response.json()["session"]
                self.assertEqual(next_state["input_version"], state["input_version"])
                self.assertEqual(next_state["initial_draft"], state["initial_draft"])
                self.assertTrue(set(task["task_id"] for task in state["pending_tasks"]) <
                                set(task["task_id"] for task in next_state["pending_tasks"]))
            finally:
                release.set()
            path = future.result(timeout=20)
        messages = self.get(f"{path}/messages")["items"]
        question, answer = [item for item in messages if item.get("interaction_type") == "question"]
        self.assertEqual(answer["reply_to_seq"], question["seq"])
        self.assertEqual(self.get(path)["status"], "awaiting_confirmation")
        self.assertFalse(self.get(path)["pending_tasks"])

    def test_requirement_change_increments_input_and_rejects_old_question_result(self):
        path = self.create()
        pre = self.get(path)
        sid = pre["id"]
        session, meta = self.service.repo.load_state(sid)
        queued = self.service.engine.request_analysis(session, session.current_item().required_roles[0],
                                                     "为什么？", question=True)
        old, = queued.tasks
        self.service.repo.save_after_decision(session, meta["state_version"])
        pre = self.get(path)
        changed = self.post(path, pre, "requirement_change", "改为允许各分部预约", change_scope="local")
        changed.raise_for_status()
        self.assertIn("在途任务已失效", changed.json()["decision"]["message"])
        self.assertEqual(changed.json()["new_messages"][0]["change_scope"], "local")
        recorded = self.client.get(f"{path}/changes").json()["items"]
        change = next(item for item in recorded if item["source"] == "requirement_change")
        self.assertEqual(change["status"], "submitted")
        self.assertEqual(change["input_version"], pre["input_version"])
        self.assertEqual(change["source_seqs"], [changed.json()["new_messages"][0]["seq"]])
        state = self.get(path)
        self.assertEqual(state["input_version"], pre["input_version"] + 1)
        self.assertNotEqual(state["initial_draft"]["draft_id"], pre["initial_draft"]["draft_id"])
        state, _ = self.service.repo.load_state(sid)
        late = self.service.engine.submit_output(state, SpeakerOutput(
            old.task_id, sid, old.role, old.kind, old.input_version, old.snapshot_ref, old.round_no,
            old.topic_id, text="旧回答", source_seqs=(1,),
        ))
        self.assertEqual(late.code, ReasonCode.STALE_INPUT_VERSION)
        self.assertNotIn("旧回答", [message.text for message in state.messages])

    def test_invalid_context_and_paused_requests_return_clear_errors(self):
        path = self.create()
        state = self.get(path)
        self.assertEqual(self.post(path, state, "question", "说明范围", target_draft_id="stale").status_code, 409)
        self.assertEqual(self.post(path, state, "question", "说明范围", expected_input_version=2).status_code, 409)
        self.assertEqual(self.post(path, state, "directed_analysis", "继续").status_code, 422)
        self.assertEqual(self.post(path, state, "question", "说明范围", target_role="architect").status_code, 422)
        paused = self.client.post(f"{path}/actions", headers={"Idempotency-Key": str(uuid4())}, json={
            "type": "pause", "expected_state_version": state["state_version"],
        })
        paused.raise_for_status()
        rejected = self.post(path, self.get(path), "question", "说明范围")
        self.assertEqual(rejected.status_code, 409, rejected.text)

    def directed_action(self, path, state, action, interaction_id):
        return self.client.post(f"{path}/actions", json={
            "type": action, "expected_state_version": state["state_version"],
            "payload": {"interaction_id": interaction_id, "expected_input_version": state["input_version"]},
        }, headers={"Idempotency-Key": str(uuid4())})

    def test_directed_types_dispatch_to_one_expert_and_host_submission_does_not_adopt(self):
        path = self.create()
        baseline = self.get(path)
        thread = self.get(f"{path}/messages")["items"]
        reference = next(item for item in thread if item["kind"] == "statement" and item["role"] != "architect")
        review = next(item for item in reversed(thread) if item["kind"] == "review")
        original = SimulationProvider.complete
        captured = []

        async def record(provider, request, messages):
            captured.append(request)
            return await original(provider, request, messages)

        cases = [
            ("ask_agent", {"target_role": "architect", "target_message_seq": reference["seq"]}),
            ("focused_analysis", {"target_role": "architect"}),
            ("request_second_opinion", {"target_role": "architect", "target_message_seq": reference["seq"]}),
            ("compare_options", {"target_role": "architect", "options": ["按资源排序", "按开始时段排序"]}),
            ("team_delegation", {"target_message_seq": review["seq"]}),
        ]
        with patch.object(SimulationProvider, "complete", record):
            for kind, options in cases:
                with self.subTest(kind=kind):
                    before = self.get(path)
                    key = str(uuid4())
                    response = self.post(path, before, kind, "请核对并发和事务影响", key=key, **options)
                    response.raise_for_status()
                    replay = self.post(path, before, kind, "请核对并发和事务影响", key=key, **options)
                    self.assertEqual(replay.json(), response.json())
                    state = self.get(path)
                    task = state["directed_tasks"][-1]
                    self.assertEqual((task["execution_status"], task["target_role"]), ("COMPLETED", "architect"))
                    self.assertEqual(task["interaction_type"], kind)
                    self.assertEqual(captured[-1].directed.kind, kind)
                    self.assertLess(len(captured[-1].messages), len(thread))
                    self.assertEqual(state["active_draft"], baseline["active_draft"])
                    self.assertEqual(state["initial_draft"], baseline["initial_draft"])
                    self.assertEqual(state["input_version"], baseline["input_version"])
                    self.assertEqual(state["reviews"], baseline["reviews"])
                    self.assertEqual(state["status"], baseline["status"])
            self.assertEqual(len(captured), len(cases))
            sent = self.directed_action(path, state, "submit_directed_to_host", task["interaction_id"])
            sent.raise_for_status()
            state = self.get(path)
            self.assertIsNotNone(state["directed_tasks"][-1]["submitted_message_seq"])
            self.assertEqual(state["open_issues"], baseline["open_issues"])
            self.assertEqual(state["active_draft"], baseline["active_draft"])
            self.assertEqual(len(captured), len(cases))
        usage = self.get(f"{path}/draft-metrics")["cost_usage"]["by_task"]
        self.assertEqual(usage["ask_agent"]["simulation_calls"], 1)
        self.assertEqual(usage["request_second_opinion"]["simulation_calls"], 1)

    def test_active_main_batch_queues_specials_and_can_cancel_before_dispatch(self):
        entered = threading.Event()
        release = threading.Event()
        session_ids = set()
        calls = []
        original = SimulationProvider.complete

        async def hold(provider, request, messages):
            if request.kind == "statement" and not request.focus:
                session_ids.add(request.session_id)
                entered.set()
                if not await asyncio.to_thread(release.wait, 12):
                    raise RuntimeError("main task was not released")
            if request.directed:
                calls.append(request.focus)
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", hold), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.create)
            try:
                self.assertTrue(entered.wait(10))
                session_id, = session_ids
                path = self.path(session_id)
                baseline = self.get(path)
                self.post(path, baseline, "focused_analysis", "保留的专项", target_role="architect").raise_for_status()
                self.post(path, self.get(path), "focused_analysis", "取消的专项", target_role="architect").raise_for_status()
                state = self.get(path)
                self.assertEqual(state["pending_tasks"], baseline["pending_tasks"])
                self.assertEqual([task["execution_status"] for task in state["directed_tasks"]], ["QUEUED", "QUEUED"])
                self.directed_action(path, state, "cancel_directed",
                                     state["directed_tasks"][-1]["interaction_id"]).raise_for_status()
                self.assertEqual(self.get(path)["directed_tasks"][-1]["execution_status"], "CANCELED")
                self.assertFalse(calls)
            finally:
                release.set()
            future.result(timeout=25)
        state = self.get(path)
        self.assertEqual(state["input_version"], baseline["input_version"])
        self.assertEqual(state["status"], "awaiting_confirmation")
        self.assertEqual([task["execution_status"] for task in state["directed_tasks"]], ["COMPLETED", "CANCELED"])
        self.assertEqual(calls, ["保留的专项"])

    def test_invalid_role_source_and_item_and_failure_with_bounded_retry(self):
        path = self.create()
        state = self.get(path)
        for target in ({"target_role": "reviewer"}, {"target_message_seq": 9999}, {"draft_item_id": "missing"}):
            params = {"target_role": "architect", **target}
            response = self.post(path, state, "ask_agent", "解释依据", **params)
            self.assertEqual(response.status_code, 422, response.text)
        self.service.directed_authorizer = lambda _session, _action: False
        try:
            self.assertEqual(self.post(path, state, "ask_agent", "解释依据", target_role="architect").status_code, 403)
        finally:
            self.service.directed_authorizer = None
        original = SimulationProvider.complete

        async def fail(provider, request, messages):
            if request.directed:
                raise ProviderError("fixture_failure")
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", fail):
            self.post(path, state, "ask_agent", "解释依据", target_role="architect").raise_for_status()
        state = self.get(path)
        task, = state["directed_tasks"]
        self.assertEqual((task["execution_status"], task["error_code"]), ("FAILED", "fixture_failure"))
        self.directed_action(path, state, "retry_directed", task["interaction_id"]).raise_for_status()
        state = self.get(path)
        self.assertEqual(state["directed_tasks"][0]["execution_status"], "COMPLETED")
        self.assertEqual(self.get(f"{path}/draft-metrics")["cost_usage"]["by_task"]["ask_agent"]["measured_calls"], 2)

    def test_running_special_is_discarded_after_input_change(self):
        path = self.create()
        baseline = self.get(path)
        entered = threading.Event()
        release = threading.Event()
        complete = SimulationProvider.complete

        async def hold(provider, request, messages):
            if request.directed:
                entered.set()
                if not await asyncio.to_thread(release.wait, 12):
                    raise RuntimeError("directed task was not released")
            return await complete(provider, request, messages)

        with patch.object(SimulationProvider, "complete", hold), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.post, path, baseline, "ask_agent", "解释依据", target_role="architect")
            try:
                self.assertTrue(entered.wait(10))
                running = self.get(path)
                self.assertEqual(running["directed_tasks"][0]["execution_status"], "RUNNING")
                self.post(path, running, "requirement_change", "首版增加会议室取消通知。").raise_for_status()
                self.assertEqual(self.get(path)["directed_tasks"][0]["execution_status"], "STALE")
            finally:
                release.set()
            future.result(timeout=25).raise_for_status()
        task, = self.get(path)["directed_tasks"]
        self.assertEqual(task["execution_status"], "STALE")
        self.assertIsNone(task["result_message_seq"])

    def test_cancel_running_special_stops_followup_attempt_and_keeps_measurement(self):
        path = self.create()
        entered = threading.Event()
        release = threading.Event()
        calls = []
        original = SimulationProvider.complete

        async def invalid(provider, request, messages):
            if not request.directed:
                return await original(provider, request, messages)
            calls.append(request.logical_task_id)
            entered.set()
            if not await asyncio.to_thread(release.wait, 12):
                raise RuntimeError("directed task was not released")
            result = await original(provider, request, messages)
            return type(result)('{"text":"越界", "source_seqs":[9999]}', result.usage)

        baseline = self.get(path)
        with patch.object(SimulationProvider, "complete", invalid), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.post, path, baseline, "ask_agent", "核对证据", target_role="architect")
            try:
                self.assertTrue(entered.wait(10))
                running = self.get(path)
                task, = running["directed_tasks"]
                self.directed_action(path, running, "cancel_directed", task["interaction_id"]).raise_for_status()
                self.assertEqual(self.get(path)["directed_tasks"][0]["execution_status"], "CANCELING")
            finally:
                release.set()
            future.result(timeout=25).raise_for_status()
        task, = self.get(path)["directed_tasks"]
        self.assertEqual(task["execution_status"], "CANCELED")
        self.assertIsNone(task["result_message_seq"])
        self.assertEqual(len(calls), 1)
        attempts = self.get(f"{path}/draft-metrics")["cost_usage"]["by_task"]["ask_agent"]
        self.assertEqual(attempts["measured_calls"], 1)

    def test_queued_special_is_recovered_from_sqlite(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "restarted.sqlite3"
            service = build_service(db)
            app = FastAPI()
            install(app, service)
            with TestClient(app) as client:
                created = client.post(f"/api/v1/projects/{self.project}/discussions", json={
                    "idea": "名称：会议室预约。用户：行政人员。目标：预约会议室。",
                }, headers={"Idempotency-Key": str(uuid4())})
                created.raise_for_status()
            session = created.json()
            service.agent_mode = "simulation"
            service.interact(session["id"], UserInteraction(
                interaction_type="ask_agent", content="请核对范围", target_role="product",
                expected_input_version=session["input_version"], expected_state_version=session["state_version"],
            ), key=str(uuid4()), request_hash="fixture", scope="fixture", request_id="fixture")
            restored = build_service(db)
            entry, = restored._load(session["id"])[0].directed_tasks.values()
            self.assertIsNone(entry.result_message_seq)
            asyncio.run(AgentExecution().run(restored, session["id"]))
            entry, = restored._load(session["id"])[0].directed_tasks.values()
            self.assertIsNotNone(entry.result_message_seq)

    def test_special_does_not_retry_a_failed_main_batch(self):
        original = SimulationProvider.complete
        calls = []

        async def fail_challenge(provider, request, messages):
            calls.append(request.directed.kind if request.directed else request.kind)
            if request.kind == "challenge":
                raise ProviderError("fixture_main_failure")
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", fail_challenge):
            path = self.create()
            before = self.get(path)
            self.assertTrue(before["pending_tasks"])
            self.assertEqual(calls.count("challenge"), 1)
            self.post(path, before, "ask_agent", "解释当前方案依据", target_role="architect").raise_for_status()
        state = self.get(path)
        self.assertEqual(state["directed_tasks"][0]["execution_status"], "COMPLETED")
        self.assertEqual(state["pending_tasks"], before["pending_tasks"])
        self.assertEqual(calls.count("challenge"), 1)

    def directed_action(self, path, state, action, interaction_id):
        return self.client.post(f"{path}/actions", json={
            "type": action, "expected_state_version": state["state_version"],
            "payload": {"interaction_id": interaction_id, "expected_input_version": state["input_version"]},
        }, headers={"Idempotency-Key": str(uuid4())})

    def test_directed_types_dispatch_to_one_expert_and_host_submission_does_not_adopt(self):
        path = self.create()
        baseline = self.get(path)
        thread = self.get(f"{path}/messages")["items"]
        reference = next(item for item in thread if item["kind"] == "statement" and item["role"] != "architect")
        review = next(item for item in reversed(thread) if item["kind"] == "review")
        original = SimulationProvider.complete
        captured = []

        async def record(provider, request, messages):
            captured.append(request)
            return await original(provider, request, messages)

        cases = [
            ("ask_agent", {"target_role": "architect", "target_message_seq": reference["seq"]}),
            ("focused_analysis", {"target_role": "architect"}),
            ("request_second_opinion", {"target_role": "architect", "target_message_seq": reference["seq"]}),
            ("compare_options", {"target_role": "architect", "options": ["按资源排序", "按开始时段排序"]}),
            ("team_delegation", {"target_message_seq": review["seq"]}),
        ]
        with patch.object(SimulationProvider, "complete", record):
            for kind, options in cases:
                with self.subTest(kind=kind):
                    before = self.get(path)
                    key = str(uuid4())
                    response = self.post(path, before, kind, "请核对并发和事务影响", key=key, **options)
                    response.raise_for_status()
                    replay = self.post(path, before, kind, "请核对并发和事务影响", key=key, **options)
                    self.assertEqual(replay.json(), response.json())
                    state = self.get(path)
                    task = state["directed_tasks"][-1]
                    self.assertEqual((task["execution_status"], task["target_role"]), ("COMPLETED", "architect"))
                    self.assertEqual(task["interaction_type"], kind)
                    self.assertEqual(captured[-1].directed.kind, kind)
                    self.assertLess(len(captured[-1].messages), len(thread))
                    self.assertEqual(state["active_draft"], baseline["active_draft"])
                    self.assertEqual(state["initial_draft"], baseline["initial_draft"])
                    self.assertEqual(state["input_version"], baseline["input_version"])
                    self.assertEqual(state["reviews"], baseline["reviews"])
                    self.assertEqual(state["status"], baseline["status"])
            self.assertEqual(len(captured), len(cases))
            sent = self.directed_action(path, state, "submit_directed_to_host", task["interaction_id"])
            sent.raise_for_status()
            state = self.get(path)
            self.assertIsNotNone(state["directed_tasks"][-1]["submitted_message_seq"])
            self.assertEqual(state["open_issues"], baseline["open_issues"])
            self.assertEqual(state["active_draft"], baseline["active_draft"])
            self.assertEqual(len(captured), len(cases))
        usage = self.get(f"{path}/draft-metrics")["cost_usage"]["by_task"]
        self.assertEqual(usage["ask_agent"]["simulation_calls"], 1)
        self.assertEqual(usage["request_second_opinion"]["simulation_calls"], 1)

    def test_active_main_batch_queues_specials_and_can_cancel_before_dispatch(self):
        entered = threading.Event()
        release = threading.Event()
        session_ids = set()
        calls = []
        original = SimulationProvider.complete

        async def hold(provider, request, messages):
            if request.kind == "statement" and not request.focus:
                session_ids.add(request.session_id)
                entered.set()
                if not await asyncio.to_thread(release.wait, 12):
                    raise RuntimeError("main task was not released")
            if request.directed:
                calls.append(request.focus)
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", hold), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.create)
            try:
                self.assertTrue(entered.wait(10))
                session_id, = session_ids
                path = self.path(session_id)
                baseline = self.get(path)
                self.post(path, baseline, "focused_analysis", "保留的专项", target_role="architect").raise_for_status()
                self.post(path, self.get(path), "focused_analysis", "取消的专项", target_role="architect").raise_for_status()
                state = self.get(path)
                self.assertEqual(state["pending_tasks"], baseline["pending_tasks"])
                self.assertEqual([task["execution_status"] for task in state["directed_tasks"]], ["QUEUED", "QUEUED"])
                self.directed_action(path, state, "cancel_directed",
                                     state["directed_tasks"][-1]["interaction_id"]).raise_for_status()
                self.assertEqual(self.get(path)["directed_tasks"][-1]["execution_status"], "CANCELED")
                self.assertFalse(calls)
            finally:
                release.set()
            future.result(timeout=25)
        state = self.get(path)
        self.assertEqual(state["input_version"], baseline["input_version"])
        self.assertEqual(state["status"], "awaiting_confirmation")
        self.assertEqual([task["execution_status"] for task in state["directed_tasks"]], ["COMPLETED", "CANCELED"])
        self.assertEqual(calls, ["保留的专项"])

    def test_invalid_role_source_and_item_and_failure_with_bounded_retry(self):
        path = self.create()
        state = self.get(path)
        for target in ({"target_role": "reviewer"}, {"target_message_seq": 9999}, {"draft_item_id": "missing"}):
            params = {"target_role": "architect", **target}
            response = self.post(path, state, "ask_agent", "解释依据", **params)
            self.assertEqual(response.status_code, 422, response.text)
        self.service.directed_authorizer = lambda _session, _action: False
        try:
            self.assertEqual(self.post(path, state, "ask_agent", "解释依据", target_role="architect").status_code, 403)
        finally:
            self.service.directed_authorizer = None
        original = SimulationProvider.complete

        async def fail(provider, request, messages):
            if request.directed:
                raise ProviderError("fixture_failure")
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", fail):
            self.post(path, state, "ask_agent", "解释依据", target_role="architect").raise_for_status()
        state = self.get(path)
        task, = state["directed_tasks"]
        self.assertEqual((task["execution_status"], task["error_code"]), ("FAILED", "fixture_failure"))
        self.directed_action(path, state, "retry_directed", task["interaction_id"]).raise_for_status()
        state = self.get(path)
        self.assertEqual(state["directed_tasks"][0]["execution_status"], "COMPLETED")
        self.assertEqual(self.get(f"{path}/draft-metrics")["cost_usage"]["by_task"]["ask_agent"]["measured_calls"], 2)

    def test_running_special_is_discarded_after_input_change(self):
        path = self.create()
        baseline = self.get(path)
        entered = threading.Event()
        release = threading.Event()
        complete = SimulationProvider.complete

        async def hold(provider, request, messages):
            if request.directed:
                entered.set()
                if not await asyncio.to_thread(release.wait, 12):
                    raise RuntimeError("directed task was not released")
            return await complete(provider, request, messages)

        with patch.object(SimulationProvider, "complete", hold), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.post, path, baseline, "ask_agent", "解释依据", target_role="architect")
            try:
                self.assertTrue(entered.wait(10))
                running = self.get(path)
                self.assertEqual(running["directed_tasks"][0]["execution_status"], "RUNNING")
                self.post(path, running, "requirement_change", "首版增加会议室取消通知。").raise_for_status()
                self.assertEqual(self.get(path)["directed_tasks"][0]["execution_status"], "STALE")
            finally:
                release.set()
            future.result(timeout=25).raise_for_status()
        task, = self.get(path)["directed_tasks"]
        self.assertEqual(task["execution_status"], "STALE")
        self.assertIsNone(task["result_message_seq"])

    def test_queued_special_is_recovered_from_sqlite(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "restarted.sqlite3"
            service = build_service(db)
            app = FastAPI()
            install(app, service)
            with TestClient(app) as client:
                created = client.post(f"/api/v1/projects/{self.project}/discussions", json={
                    "idea": "名称：会议室预约。用户：行政人员。目标：预约会议室。",
                }, headers={"Idempotency-Key": str(uuid4())})
                created.raise_for_status()
            session = created.json()
            service.agent_mode = "simulation"
            service.interact(session["id"], UserInteraction(
                interaction_type="ask_agent", content="请核对范围", target_role="product",
                expected_input_version=session["input_version"], expected_state_version=session["state_version"],
            ), key=str(uuid4()), request_hash="fixture", scope="fixture", request_id="fixture")
            restored = build_service(db)
            entry, = restored._load(session["id"])[0].directed_tasks.values()
            self.assertIsNone(entry.result_message_seq)
            asyncio.run(AgentExecution().run(restored, session["id"]))
            entry, = restored._load(session["id"])[0].directed_tasks.values()
            self.assertIsNotNone(entry.result_message_seq)
