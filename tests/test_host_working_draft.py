import json
import asyncio
import time
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.agent_execution import AgentExecution
from backend.discussions.routes import build_service, create_app, install
from backend.roles.provider import Completion, ProviderError
from backend.roles.simulation import SimulationProvider

IDEA = "名称：会议室预约。用户：行政人员。目标：预约不得冲突。约束：首版只覆盖总部。"


def headers():
    return {"Idempotency-Key": str(uuid4())}


class HostWorkingDraftTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DISCUSSION_AGENT_MODE": "simulation", "DISCUSSION_INITIAL_DRAFT_MODE": "draft_first", "DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT": "1",
            "DISCUSSION_INITIAL_CONSTRAINTS": "[]",
        }))
        directory = self.enterContext(TemporaryDirectory())
        self.db = Path(directory) / "discussion.sqlite3"
        self.service = build_service(self.db)
        app = FastAPI()
        install(app, self.service, with_agents=True, with_export=True)
        self.client = self.enterContext(TestClient(app))

    def create(self, idea=IDEA):
        response = self.client.post(f"/api/v1/projects/{uuid4()}/discussions", json={"idea": idea}, headers=headers())
        self.assertEqual(response.status_code, 201, response.text)
        session_id = response.json()["id"]
        return session_id, f"/api/v1/discussions/{session_id}"

    def wait_for_agents(self, path):
        # The server may return the creation response before the worker finishes.
        deadline = time.monotonic() + 15
        state = self.client.get(path).json()
        while state["status"] in {"discussing", "reviewing"} and time.monotonic() < deadline:
            if any(row["status"] == "failed" for row in state["participants"]):
                break
            time.sleep(0.1)
            state = self.client.get(path).json()
        return state

    def supplement(self, path, state, text, *, reply=None):
        response = self.client.post(f"{path}/messages", json={
            "text": text, "substantive": True, "reply_to_seq": reply,
            "input_version": state["input_version"], "expected_state_version": state["state_version"],
        }, headers=headers())
        response.raise_for_status()
        return self.client.get(path).json()

    def test_default_publishes_only_a_minimal_draft_then_explicitly_starts_discussion(self):
        original = SimulationProvider.complete
        kinds = []

        async def outline_only(provider, request, messages):
            kinds.append(request.kind)
            response = await original(provider, request, messages)
            if request.kind != "initial_outline":
                return response
            output = json.loads(response.content)
            for field in ("scenarios", "boundaries", "risks", "external_dependencies", "suggestions"):
                output["content"][field] = []
            output["content"]["assumptions"] = [{"id": "unverified", "text": "可能有访客", "status": "assumed"}]
            output["text"] = "冗长重复概览"
            output["plain_summary"] = "重复模型摘要"
            return Completion(json.dumps(output), response.usage)

        clause = "FR-09 审批后显示审批流水号。"
        with patch.dict(os.environ, {"DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT": "0"}), patch.object(
            SimulationProvider, "complete", outline_only
        ):
            _, path = self.create(f"{IDEA}\n{clause}" + "\n普通背景介绍。" * 350)
            before = self.client.get(path).json()
            self.assertEqual(kinds, ["initial_outline"])
            self.assertTrue(before["awaiting_draft_direction"])
            self.assertFalse(before["pending_tasks"])
            self.assertIsNone(before["active_draft"])
            artifact = before["initial_draft"]
            self.assertEqual(artifact["generation_strategy"], "single")
            content = artifact["working_draft"]["content"]
            self.assertEqual(content["scenarios"], [])
            self.assertEqual(content["boundaries"], [])
            self.assertEqual(content["assumptions"][0]["status"], "assumed")
            self.assertEqual(content["constraints"][0]["text"], "首版只覆盖总部")
            self.assertIn(clause, {row["text"] for row in content["scope_in"]})
            gap_response = self.client.post(path + "/spec-gaps", headers=headers(), json={
                "kind": "working_draft", "depth": "outline", "expected_state_version": before["state_version"],
            })
            self.assertEqual(gap_response.status_code, 200, gap_response.text)
            self.assertFalse({"template.boundaries", "template.scenarios"} & {
                item["rule_id"] for item in gap_response.json()["gaps"]
            })
            stored, _ = self.service._load(before["id"])
            self.assertTrue(any(message.text == "已发布「会议室预约」工作草稿。" for message in stored.messages))
            self.assertFalse(any(message.plain_summary == "重复模型摘要" for message in stored.messages))

            restarted = build_service(self.db)
            with TestClient(create_app(restarted)) as client:
                persisted = client.get(path).json()
                self.assertTrue(persisted["awaiting_draft_direction"])
                resumed = client.post(path + "/actions", headers=headers(), json={
                    "type": "run_agents", "expected_state_version": persisted["state_version"],
                }).json()
                self.assertTrue(resumed["decision"]["ok"], resumed)
                self.assertFalse(resumed["session"]["awaiting_draft_direction"])
                self.assertTrue(resumed["session"]["pending_tasks"])

    def test_local_change_is_durable_and_submits_through_existing_input_flow(self):
        _, path = self.create()
        before = self.client.get(path).json()
        draft = before["initial_draft"]
        item = draft["working_draft"]["content"]["modules"][0]["id"]
        body = {
            "base_draft_id": draft["draft_id"], "base_revision": draft["revision"],
            "input_version": before["input_version"], "expected_state_version": before["state_version"],
            "source": "requirement_change", "change_type": "update", "scope": "local",
            "target": {"kind": "working_draft", "item_id": item},
            "description": "会议室预约需要支持撤销。", "source_seqs": [1],
        }
        key = headers()
        def prepare():
            return self.client.post(f"{path}/changes", json=body, headers=key)

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.submit(prepare), executor.submit(prepare)
            proposal, duplicate = first.result(), second.result()
        self.assertEqual(proposal.status_code, 201, proposal.text)
        self.assertEqual(duplicate.status_code, 201, duplicate.text)
        self.assertEqual(duplicate.json(), proposal.json())
        conflict = self.client.post(f"{path}/changes", json={**body, "description": "另一项修改"}, headers=key)
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(self.client.get(path).json(), before)
        change = proposal.json()
        self.assertEqual(change["status"], "proposed")
        change_path = f"{path}/changes/{change['change_id']}"
        with TestClient(create_app(build_service(self.db))) as restarted:
            self.assertEqual(restarted.get(change_path).json(), change)
            self.assertIn(change, restarted.get(f"{path}/changes").json()["items"])
            command = {"action": "submit", "expected_state_version": before["state_version"]}
            submit_key = headers()
            submitted = restarted.post(f"{change_path}/actions", json=command, headers=submit_key)
            self.assertEqual(submitted.status_code, 200, submitted.text)
            result = submitted.json()
            self.assertEqual(result["session"]["input_version"], before["input_version"] + 1)
            self.assertEqual([event["status"] for event in result["change"]["history"]], ["proposed", "submitted"])
            self.assertEqual(result["new_messages"][0]["interaction_id"], change["change_id"])
            self.assertEqual(restarted.post(f"{change_path}/actions", json=command, headers=submit_key).json(), result)
            command["expected_state_version"] = result["session"]["state_version"]
            duplicate = restarted.post(f"{change_path}/actions", json=command, headers=headers())
            self.assertEqual(duplicate.status_code, 409, duplicate.text)

    def test_candidate_change_validates_targets_and_stale_bases(self):
        _, path = self.create()
        _, other_path = self.create()
        before = self.client.get(path).json()
        draft = before["active_draft"]
        foreign = self.client.get(other_path).json()["active_draft"]
        body = {
            "base_draft_id": draft["draft_id"], "base_revision": draft["version"],
            "input_version": before["input_version"], "expected_state_version": before["state_version"],
            "source": "candidate_revision", "scope": "local",
            "target": {"kind": "candidate", "item_id": draft["content"]["requirements"][0]["id"]},
            "description": "补充验收条件", "source_seqs": [1],
        }
        for changes, expected in [
            ({"base_draft_id": foreign["draft_id"]}, 422),
            ({"target": {"kind": "candidate", "item_id": "unknown"}}, 422),
            ({"source_seqs": [before["last_seq"] + 1]}, 422),
            ({"base_revision": draft["version"] + 1}, 409),
        ]:
            invalid = self.client.post(f"{path}/changes", json={**body, **changes}, headers=headers())
            self.assertEqual(invalid.status_code, expected, invalid.text)
        created = self.client.post(f"{path}/changes", json=body, headers=headers())
        self.assertEqual(created.status_code, 201, created.text)
        change_path = f"{path}/changes/{created.json()['change_id']}"
        self.assertEqual(self.client.get(path).json(), before)
        self.assertEqual(self.client.get(change_path.replace(path, other_path)).status_code, 404)
        after = self.supplement(path, before, "强制补充：所有预约都需要审批。")
        command = {"action": "submit", "expected_state_version": after["state_version"]}
        stale = self.client.post(f"{change_path}/actions", json=command, headers=headers())
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(self.client.get(change_path).json()["status"], "proposed")
        withdrawn = self.client.post(f"{change_path}/actions", json={**command, "action": "withdraw"}, headers=headers())
        self.assertEqual(withdrawn.status_code, 200, withdrawn.text)
        self.assertEqual(withdrawn.json()["status"], "withdrawn")
        self.assertEqual(self.client.get(path).json(), after)

    def test_review_remediation_submits_without_advancing_input_version(self):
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
            _, path = self.create()
        before = self.client.get(path).json()
        draft = before["active_draft"]
        changes = self.client.get(f"{path}/changes").json()["items"]
        review = next(item for item in changes if item["source"] == "review_remediation")
        self.assertEqual(review["base_draft_id"], draft["draft_id"])
        self.assertEqual(review["status"], "proposed")
        with TestClient(create_app(build_service(self.db))) as client:
            result = client.post(f"{path}/changes/{review['change_id']}/actions", headers=headers(),
                                 json={"action": "submit", "expected_state_version": before["state_version"]})
            self.assertEqual(result.status_code, 200, result.text)
            result = result.json()
            self.assertEqual(result["change"]["status"], "submitted")
            self.assertEqual(result["session"]["input_version"], before["input_version"])
            self.assertEqual(result["session"]["round_kind"], "revision")

    def test_initial_outline_retry_removes_nested_unknown_field(self):
        original = SimulationProvider.complete
        prompts = []

        async def simulate(provider, request, messages):
            result = await original(provider, request, messages)
            if request.kind != "initial_outline":
                return result
            prompts.append(messages)
            if len(prompts) == 1:
                output = json.loads(result.content)
                output["content"]["server_generated_key"] = "internal text"
                return Completion(json.dumps(output), result.usage)
            feedback = json.loads(messages[-1]["content"])
            self.assertEqual(feedback["previous_validation_error"], "extra_forbidden at content")
            self.assertIn("保留合法的父字段", feedback["format_instruction"])
            self.assertNotIn("server_generated_key", messages[-1]["content"])
            return result

        with patch.object(SimulationProvider, "complete", simulate):
            _, path = self.create()
        state = self.client.get(path).json()
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[1][:-1], prompts[0])
        self.assertEqual(state["status"], "awaiting_confirmation", state)
        self.assertTrue(state["initial_draft"]["working_draft"]["content"]["modules"])

    def test_initial_outline_repairs_json_and_filters_optional_routing_hints(self):
        original = SimulationProvider.complete
        for valid_hints in (True, False):
            with self.subTest(valid_hints=valid_hints):
                prompts = []
                observed_refs = []

                async def simulate(provider, request, messages):
                    result = await original(provider, request, messages)
                    if request.kind == "statement" and not observed_refs:
                        session, _ = self.service.repo.load_state(request.session_id)
                        observed_refs.extend(session.current_item().draft_refs)
                    if request.kind != "initial_outline":
                        return result
                    prompts.append(messages)
                    if len(prompts) == 1:
                        return Completion(result.content[:-1] + ",}", result.usage)
                    feedback = json.loads(messages[-1]["content"])
                    self.assertIn("invalid_json at ", feedback["previous_validation_error"])
                    self.assertIn("可选的 discussion_targets", feedback["format_instruction"])
                    output = json.loads(result.content)
                    output["discussion_targets"] = ["missing-id"]
                    if valid_hints:
                        output["discussion_targets"] += ["boundary", "boundary"]
                    return Completion(json.dumps(output), result.usage)

                with patch.object(SimulationProvider, "complete", simulate):
                    _, path = self.create()
                    state = self.wait_for_agents(path)
                self.assertEqual(state["status"], "awaiting_confirmation", state)
                self.assertEqual(len(prompts), 2)
                if valid_hints:
                    self.assertEqual(observed_refs, ["boundary"])
                else:
                    self.assertIn("flow", observed_refs)
                    self.assertNotIn("missing-id", observed_refs)

    def test_complex_idea_publishes_validated_skeleton_before_specialist_enrichment(self):
        original = SimulationProvider.complete
        seen = []

        async def inspect_stages(provider, request, messages):
            writes = request.kind == "initial_outline" or (
                request.kind == "statement" and request.working_review and not request.focus and not request.directed
                and not request.peer_review_refs
            )
            self.assertEqual(messages[0]["content"].count("允许继续推进不等于确认假设"), int(bool(writes)))
            if request.kind == "initial_outline":
                self.assertEqual(request.initial_task.strategy, "staged")
                self.assertEqual(request.initial_task.policy.output_token_budget, 3500)
                self.assertIn("骨架阶段", messages[0]["content"])
            if request.kind == "statement":
                session, _ = self.service.repo.load_state(request.session_id)
                self.assertTrue(session.initial_draft.quality_gate_result["can_publish"])
                self.assertIsNone(session.current_draft)
                self.assertTrue(request.working_review.from_staged_outline)
                seen.append(request.role)
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", inspect_stages):
            _, path = self.create(IDEA + "\n" + "\n".join(f"FR-{i} 独立业务能力 {i}" for i in range(16)))
        self.assertTrue(seen)
        state = self.client.get(path).json()
        self.assertEqual(state["initial_draft"]["generation_strategy"], "staged")
        self.assertIsNone(state["working_draft_checkpoint"])

    def test_supplement_merges_typed_changes_and_keeps_validated_base_visible(self):
        sid, path = self.create()
        initial = self.client.get(path).json()
        base = initial["initial_draft"]["working_draft"]
        original = SimulationProvider.complete
        attempts = []

        async def update(provider, request, messages):
            if request.kind != "initial_outline":
                return await original(provider, request, messages)
            self.assertEqual(request.initial_task.strategy, "incremental")
            self.assertEqual(messages[0]["content"].count("允许继续推进不等于确认假设"), 1)
            self.assertEqual(request.initial_task.base_draft.draft_id, base["draft_id"])
            prompt = json.loads(messages[1]["content"])
            self.assertIn("related_items", prompt["initial_task"]["base_draft"])
            self.assertNotIn("content", prompt["initial_task"]["base_draft"])
            state = self.service.view(sid)
            self.assertIsNone(state["initial_draft"])
            self.assertEqual(state["working_draft_checkpoint"]["input_version"], base["input_version"])
            fresh, = request.initial_task.new_source_seqs
            attempts.append(fresh)
            change = dict(operation="add", section="scope_in", item_id="cancel-own",
                          source_seqs=[fresh if len(attempts) == 2 else 9999],
                          item=dict(id="cancel-own", text="员工可以取消自己的预约", status="proposed"))
            return Completion(json.dumps(dict(
                action="UPDATE_OUTLINE", base_draft_id=base["draft_id"],
                text="新增取消本人预约", source_seqs=[fresh], changes=[change],
                target_roles=["product"], discussion_focus="核对取消条件",
            )))

        with patch.object(SimulationProvider, "complete", update):
            current = self.supplement(path, initial, "员工可以取消自己的预约")
        self.assertEqual(len(attempts), 2)
        published = current["initial_draft"]["working_draft"]
        self.assertEqual(published["generation_strategy"], "incremental")
        self.assertEqual(published["content"]["modules"], base["content"]["modules"])
        self.assertEqual(published["content"]["constraints"], base["content"]["constraints"])
        self.assertEqual(published["content"]["scope_in"][-1]["id"], "cancel-own")
        self.assertIsNone(current["working_draft_checkpoint"])
        session, _ = self.service.repo.load_state(sid)
        self.assertEqual(session.initial_draft.parent_id, base["draft_id"])

    def test_simulated_explicit_scope_addition_uses_incremental_flow(self):
        _, path = self.create()
        before = self.client.get(path).json()
        after = self.supplement(path, before, "新增范围：员工可以取消自己的预约。")
        self.assertEqual(after["initial_draft"]["generation_strategy"], "incremental")
        content = after["initial_draft"]["working_draft"]["content"]
        self.assertEqual(content["scope_in"][-1]["text"], "员工可以取消自己的预约")

    def test_single_host_job_publishes_linked_modules_and_warning_before_statements(self):
        original = SimulationProvider.complete
        observed = []

        async def simulate(provider, request, messages):
            if request.kind == "statement":
                session, _ = self.service.repo.load_state(request.session_id)
                observed.append((session.initial_draft, session.current_draft))
            result = await original(provider, request, messages)
            if request.kind == "initial_outline":
                output = json.loads(result.content)
                output["content"]["open_questions"].append({
                    "question_id": "office-hours", "question": "会议室预订时段是否需要限制？",
                    "category": "important", "reason": "会影响工作时段之外的使用",
                })
                return Completion(json.dumps(output), result.usage)
            return result

        with patch.object(SimulationProvider, "complete", simulate):
            sid, path = self.create()
        state = self.client.get(path).json()
        self.assertEqual(state["status"], "awaiting_confirmation", state)
        draft = state["initial_draft"]
        self.assertEqual(draft["schema_version"], 2)
        body = draft["working_draft"]
        self.assertEqual((body["session_id"], body["input_version"], body["lifecycle"]), (sid, 1, "working"))
        self.assertTrue(body["snapshot_ref"])
        self.assertEqual(body["content"]["constraints"][0]["text"], "首版只覆盖总部")
        modules = body["content"]["modules"]
        self.assertGreaterEqual(len(modules), 3)
        self.assertEqual(modules[1]["depends_on"], [modules[0]["id"]])
        self.assertEqual(draft["quality_gate_result"]["status"], "PASS_WITH_WARNINGS")
        self.assertTrue(observed)
        self.assertTrue(all(stored.draft_id == draft["draft_id"] and frozen is None for stored, frozen in observed))
        metrics = self.client.get(f"{path}/draft-metrics").json()
        boundary = next(m for m in metrics["milestones"] if m["stage"] == "outline_committed")
        calls = [item for item in metrics["attempts"] if item["id"] <= boundary["attempt_high_water"]]
        self.assertEqual([item["task_kind"] for item in calls], ["initial_outline"])
        self.assertIsNone(calls[0]["prompt_tokens"])
        self.assertEqual((calls[0]["session_id"], calls[0]["role"], calls[0]["mode"]), (sid, "host", "simulation"))
        self.assertGreater(calls[0]["prompt"]["components"]["json_schema"]["bytes"], 0)
        self.assertIsNone(calls[0]["estimated_cost_usd"])
        self.assertIsNone(metrics["cost_usage"]["total"]["cache_hit_rate"])
        reread = build_service(self.db).working_draft(sid, draft["draft_id"])
        self.assertEqual(reread["working_draft"], body)
        self.assertEqual(self.client.get(f"{path}/drafts/{draft['draft_id']}").status_code, 404)
        denied = self.client.post(f"{path}/confirm", json={
            "draft_id": draft["draft_id"], "input_version": 1, "expected_state_version": state["state_version"],
        }, headers=headers())
        self.assertEqual(denied.json()["decision"]["code"], "STALE_DRAFT")

    def test_clarifies_then_rebuilds_for_new_input(self):
        sid, path = self.create("想做个工具")
        state = self.client.get(path).json()
        self.assertEqual((state["status"], state["waiting_for"], state["round_no"]), ("clarifying", "user_input", 0))
        self.assertIsNone(state["initial_draft"])
        self.assertEqual(state["clarification"]["questions"], ["首版要解决哪个业务问题？"])
        state = self.supplement(path, state, IDEA, reply=state["clarification"]["message_seq"])
        working = state["initial_draft"]["working_draft"]
        self.assertEqual(working["input_version"], 2)
        metrics = self.client.get(f"{path}/draft-metrics").json()
        self.assertEqual([turn["asked_count"] for turn in metrics["initial_clarifications"]], [1])
        self.assertEqual([row["input_version"] for row in metrics["attempts"] if row["task_kind"] == "initial_outline"],
                         [1, 2])

    def test_parallel_specialists_publish_auditable_revision_then_independent_review(self):
        original = SimulationProvider.complete
        requests = {}
        waiting = 0
        peak = 0
        gate = None
        observed_drafts = []
        old_jobs = {}

        async def simulate(provider, request, messages):
            nonlocal waiting, peak, gate
            result = await original(provider, request, messages)
            output = json.loads(result.content)
            if request.kind == "initial_outline":
                output["target_roles"] = ["product", "architect", "designer"]
                output["discussion_targets"] = [output["content"]["modules"][0]["id"], "flow", "boundary"]
            elif request.kind == "statement":
                requests[request.role] = request
                session, _ = self.service.repo.load_state(request.session_id)
                old_jobs[request.role] = next(job for job in AgentExecution()._jobs(session)
                                              if job.request.logical_task_id == request.logical_task_id)
                if gate is None:
                    gate = asyncio.Event()
                waiting += 1
                peak = max(waiting, peak)
                if waiting >= 2:
                    gate.set()
                await asyncio.wait_for(gate.wait(), timeout=2)
                waiting -= 1
                section = "modules" if request.role == "product" else "boundaries"
                target = next((entry.target_id for entry in request.working_review.entries if entry.section == section), None)
                if target and request.role != "designer":
                    output["draft_suggestions"] = [{
                        "target_id": target, "operation": "update", "proposed_change": f"Updated {section} detail",
                        "rationale": "Address a concrete gap", "source_seqs": [1],
                    }]
                else:
                    output["disposition"] = "no_new_input"
            elif request.kind == "challenge":
                output = {"text": "未发现新的阻断问题。", "no_new_issues": True, "source_seqs": [1]}
            elif request.kind == "integration":
                output["draft_decisions"] = [
                    {"suggestion_id": item.suggestion_id, "decision": "accept", "reason": "补全现有设计。"}
                    for item in request.working_review.suggestions
                ]
            elif request.kind in {"draft", "review"}:
                observed_drafts.append((request.kind, request.initial_outline, request.working_review, request.draft))
            return Completion(json.dumps(output), result.usage)

        with patch.object(SimulationProvider, "complete", simulate):
            sid, path = self.create()
        state = self.client.get(path).json()
        self.assertEqual(state["status"], "awaiting_confirmation", state)
        current = state["initial_draft"]
        self.assertEqual(current["revision"], 2)
        self.assertTrue(current["professional_reviewed"])
        self.assertIn(current["formal_review"], {"pass", "revise", "needs_input"})
        self.assertGreaterEqual(peak, 2)
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(request.initial_outline is None and request.draft is None for request in requests.values()))
        self.assertTrue(all(entry.section != "boundaries" for entry in requests["product"].working_review.entries))
        audit = current["working_changes"]
        old = build_service(self.db).working_draft(sid, audit["base_draft_id"])
        self.assertEqual(old["revision"], 1)
        history = self.client.get(f"{path}/working-drafts").json()["items"]
        self.assertTrue(state["has_working_draft_history"])
        self.assertEqual([(item["revision"], item["current"]) for item in history], [(2, True), (1, False)])
        self.assertIsNone(self.client.get(f"{path}/working-drafts/{old['draft_id']}").json()["formal_review"])
        self.assertEqual({request.working_review.draft_id for request in requests.values()}, {old["draft_id"]})
        self.assertEqual(requests["product"].working_review.topic_refs,
                         (old["working_draft"]["content"]["modules"][0]["id"], "flow", "boundary"))
        old_content = old["working_draft"]["content"]
        new_content = current["working_draft"]["content"]
        self.assertEqual([item["decision"] for item in audit["edits"]], ["accept", "accept"])
        changes = self.client.get(f"{path}/changes").json()["items"]
        suggestions = [change for change in changes if change["source"] == "agent_suggestion"]
        self.assertEqual(len(suggestions), 2)
        for suggestion in suggestions:
            self.assertEqual(suggestion["base_draft_id"], old["draft_id"])
            self.assertEqual([event["status"] for event in suggestion["history"]], ["proposed", "accepted"])
        self.assertEqual(new_content["modules"][0]["id"], old_content["modules"][0]["id"])
        self.assertEqual(new_content["modules"][0]["text"], "Updated modules detail")
        self.assertEqual(new_content["boundaries"][0]["text"], "Updated boundaries detail")
        self.assertEqual(new_content["constraints"], old_content["constraints"])
        self.assertEqual(new_content["business_flows"], old_content["business_flows"])
        self.assertEqual([entry[0] for entry in observed_drafts], ["draft", "review", "draft", "review"])
        for _, outline, working_review, candidate in observed_drafts[1::2]:
            self.assertIsNone(outline)
            self.assertIsNone(working_review)
            self.assertIsNotNone(candidate)
        self.assertEqual(observed_drafts[1][3].id, state["active_draft"]["parent_id"])
        self.assertEqual(observed_drafts[3][3].id, state["active_draft"]["draft_id"])
        self.assertEqual(state["active_draft"]["based_on_working_draft_id"], current["draft_id"])
        self.assertEqual(self.client.get(f"{path}/drafts/{current['draft_id']}").status_code, 404)
        old_job = old_jobs["product"]
        self.assertFalse(AgentExecution._apply(self.service, old_job, {
            "text": "Old result", "source_seqs": [1], "disposition": "suggestion",
        }, "expired-run"))
        self.assertEqual(self.client.get(path).json()["initial_draft"]["draft_id"], current["draft_id"])

    def test_mutually_exclusive_writes_score_and_do_not_overwrite_the_working_draft(self):
        self._check_same_object_proposals(mutually_exclusive=True)

    def test_complementary_suggestions_do_not_add_specialist_or_scoring_calls(self):
        self._check_same_object_proposals(mutually_exclusive=False)

    def test_same_target_union_in_both_modes_keeps_individual_authors(self):
        for mode in ("0", "1"):
            with self.subTest(mode=mode):
                self._check_same_object_proposals(mutually_exclusive=False, merge=True, mode=mode)

    def test_same_target_union_can_use_originals_without_transcribing(self):
        self._check_same_object_proposals(mutually_exclusive=False, merge=True, use_originals=True)

    def test_incompatible_union_defers_without_stopping_discussion(self):
        self._check_same_object_proposals(mutually_exclusive=True, merge=True, use_originals=True)

    def _check_same_object_proposals(self, *, mutually_exclusive, merge=False, mode="1", use_originals=False):
        original = SimulationProvider.complete
        checked = []

        async def simulate(provider, request, messages):
            result = await original(provider, request, messages)
            output = json.loads(result.content)
            if request.kind == "initial_outline":
                output["target_roles"] = ["product", "architect", "designer"]
                output["discussion_targets"] = [output["content"]["modules"][0]["id"]]
            elif request.peer_review_refs:
                checked.append(request)
            elif request.kind == "statement" and request.role == "designer":
                output["disposition"] = "no_new_input"
            elif request.kind == "statement":
                output["draft_suggestions"] = [{
                    "target_id": request.working_review.topic_refs[0],
                    "operation": "delete" if mutually_exclusive and request.role == "product" else "update",
                    "proposed_change": "保留操作日志" if request.role == "architect" else "注明开始和结束时间",
                    "rationale": "补齐验收条件。", "source_seqs": [1],
                }]
            elif request.kind == "challenge":
                output = {"text": "已检查草稿。", "source_seqs": [1], "no_new_issues": True}
            elif request.kind == "integration":
                output["draft_decisions"] = [
                    {"suggestion_id": item.suggestion_id, "decision": "accept", "reason": "尝试合并。"}
                    for item in request.working_review.suggestions
                ]
                if merge and output["draft_decisions"]:
                    if use_originals:
                        output["draft_decisions"][0]["merge_originals"] = True
                    else:
                        output["draft_decisions"][0]["merged_text"] = "保留操作日志；注明开始和结束时间"
            return Completion(json.dumps(output), result.usage)

        with patch.dict(os.environ, {"DISCUSSION_FOCUSED_COLLABORATION": mode}), \
                patch.object(SimulationProvider, "complete", simulate):
            sid, path = self.create()
            state = self.wait_for_agents(path)
        self.assertEqual(state["status"], "awaiting_confirmation", state["participants"])
        if merge and not mutually_exclusive:
            current = state["initial_draft"]
            edits = current["working_changes"]["edits"]
            self.assertEqual({item["suggestion"]["agent_role"] for item in edits}, {"product", "architect"})
            self.assertEqual([item["decision"] for item in edits], ["accept", "accept"])
            text = current["working_draft"]["content"]["modules"][0]["text"]
            if use_originals:
                self.assertCountEqual(text.split("；"), ["保留操作日志", "注明开始和结束时间"])
            else:
                self.assertEqual(text, "保留操作日志；注明开始和结束时间")
        if not mutually_exclusive:
            self.assertEqual(checked, [])
            self.assertIsNone(state["scorecard"])
            self.assertGreaterEqual(state["usage"]["by_task"]["challenge"]["calls"], 1)
            return
        peer, = checked
        self.assertEqual(peer.role, "designer")
        self.assertEqual({item.agent_role for item in peer.working_review.suggestions}, {"product", "architect"})
        self.assertLessEqual(set(peer.working_review.suggestion_message_seqs.values()),
                             {message.seq for message in peer.messages})
        self.assertIsNotNone(state["scorecard"])
        current = state["initial_draft"]
        audit = current["working_changes"]
        self.assertEqual([entry["decision"] for entry in audit["edits"]], ["defer", "defer"])
        session, _ = self.service.repo.load_state(sid)
        issue = next(issue for issue in session.issues.values() if issue.kind.value == "tradeoff")
        self.assertEqual(issue.status.value, "closed")
        self.assertEqual(self.client.get(f"{path}/issues/{issue.issue_id}").json()["draft_refs"], list(issue.draft_refs))
        self.assertEqual(current["working_draft"]["content"], session.previous_outlines[-1].content["content"])

    def test_working_draft_preference_requires_user_confirmation(self):
        original = SimulationProvider.complete

        async def simulate(provider, request, messages):
            result = await original(provider, request, messages)
            output = json.loads(result.content)
            if request.kind == "initial_outline":
                output["target_roles"] = ["product"]
            elif request.kind == "statement":
                target = request.working_review.topic_refs[0]
                output["disposition"] = "needs_clarification"
                output["draft_suggestions"] = [{
                    "target_id": target, "operation": "update", "proposed_change": "向普通员工开放管理入口。",
                    "rationale": "取决于会议室管理制度。", "source_seqs": [1], "requires_user_confirmation": True,
                }]
                output["objections"] = [{
                    "description": "日常管理权限有两种方案。", "owner_role": "product", "source_seqs": [1],
                    "verification": "记录用户选择的管理权限。", "divergence": "value",
                    "user_question": "普通员工可以管理会议室吗？", "user_decision_scope": "business_policy",
                    "draft_refs": [target],
                }]
            elif request.kind == "challenge":
                output = {"text": "暂无其他问题。", "source_seqs": [1], "no_new_issues": True}
            return Completion(json.dumps(output), result.usage)

        with patch.object(SimulationProvider, "complete", simulate):
            _, path = self.create()
        state = self.client.get(path).json()
        self.assertEqual(state["waiting_for"], "user_input")
        self.assertIn("普通员工可以管理会议室吗？", state["clarification"]["questions"])
        self.assertEqual(state["initial_draft"]["revision"], 1)
        self.assertEqual(state["open_issues"][0]["kind"], "value")
        self.assertTrue(state["open_issues"][0]["draft_refs"])

    def test_invalid_delete_preserves_previous_revision_and_records_gate_failure(self):
        original = SimulationProvider.complete

        async def simulate(provider, request, messages):
            result = await original(provider, request, messages)
            output = json.loads(result.content)
            if request.kind == "initial_outline":
                output["target_roles"] = ["architect"]
            elif request.kind == "statement":
                output["draft_suggestions"] = [{
                    "target_id": request.working_review.topic_refs[0], "operation": "delete",
                    "proposed_change": "Remove the module", "rationale": "Simulate a broken flow reference",
                    "source_seqs": [1],
                }]
            elif request.kind == "challenge":
                output = {"text": "已检查草稿。", "source_seqs": [1], "no_new_issues": True}
            elif request.kind == "integration":
                output["draft_decisions"] = [
                    {"suggestion_id": item.suggestion_id, "decision": "accept", "reason": "尝试删除。"}
                    for item in request.working_review.suggestions
                ]
            return Completion(json.dumps(output), result.usage)

        with patch.object(SimulationProvider, "complete", simulate):
            sid, path = self.create()
        session, _ = self.service.repo.load_state(sid)
        state = self.client.get(path).json()
        self.assertEqual(state["status"], "awaiting_confirmation", state)
        self.assertEqual(state["initial_draft"]["revision"], 1)
        self.assertFalse(session.previous_outlines)
        integration = next(message for message in session.messages if message.rejected_working_revision)
        accepted = integration.rejected_working_revision
        self.assertEqual(accepted["quality_gate_result"]["status"], "INVALID")
        self.assertIn("reference.unknown_id", {item["rule_id"] for item in accepted["quality_gate_result"]["findings"]})

    def test_clarification_budget_and_unresolved_questions_are_enforced(self):
        original = SimulationProvider.complete

        async def ask(provider, request, messages):
            if request.kind == "initial_outline":
                return Completion(json.dumps({
                    "action": "ASK_USER", "text": "需要核对关键边界。", "source_seqs": [1],
                    "questions": [{"question_id": f"q-{i}", "question": f"请确认第 {i} 项边界？",
                                   "category": "blocking", "reason": f"缺少第 {i} 项业务事实"}
                                  for i in range(1, 5)],
                }), None)
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", ask):
            _, path = self.create()
            first = self.client.get(path).json()
            self.assertEqual(len(first["clarification"]["questions"]), 3)
            self.assertTrue(first["clarification"]["details"])
            last = self.supplement(path, first, "相关业务事实目前仍然未知。")
        self.assertEqual(last["waiting_for"], "user_input")
        self.assertEqual(last["clarification"]["questions"], [])
        self.assertIsNone(last["initial_draft"])
        metrics = self.client.get(f"{path}/draft-metrics").json()
        self.assertEqual([item["asked_count"] for item in metrics["initial_clarifications"]], [3, 0])
        self.assertIn("额度", metrics["initial_clarifications"][-1]["pause_reason"])

    def test_invalid_json_is_bounded_and_explicit_retry_recovers(self):
        original = SimulationProvider.complete
        count = 0

        async def malformed(provider, request, messages):
            nonlocal count
            if request.kind == "initial_outline":
                count += 1
                if count <= 2:
                    return Completion("{", {"prompt_tokens": 11, "completion_tokens": 1, "total_tokens": 12})
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", malformed):
            _, path = self.create()
            state = self.client.get(path).json()
            self.assertEqual(count, 2)
            self.assertIsNone(state["initial_draft"])
            self.assertEqual(state["waiting_for"], "host_agenda")
            self.assertIn("invalid_output", [role.get("error_code") for role in state["participants"]])
            retry = self.client.post(f"{path}/actions", json={"type": "run_agents", "expected_state_version": state["state_version"]},
                                     headers=headers())
            self.assertTrue(retry.json()["decision"]["ok"], retry.text)
            self.assertIsNotNone(self.client.get(path).json()["initial_draft"])
        metrics = self.client.get(f"{path}/draft-metrics").json()
        attempts = [entry for entry in metrics["attempts"] if entry["task_kind"] == "initial_outline"]
        self.assertEqual([entry["status"] for entry in attempts], ["FAILED", "FAILED", "SUCCEEDED"])
        self.assertEqual([entry["prompt_tokens"] for entry in attempts[:2]], [11, 11])
        self.assertTrue(attempts[1]["diagnostic"].startswith("invalid_json"))

    def test_truncated_initial_outline_retries_with_compact_feedback(self):
        original = SimulationProvider.complete
        for failures in (1, 2):
            with self.subTest(failures=failures):
                prompts = []
                budgets = []

                async def truncate(provider, request, messages):
                    if request.kind == "initial_outline":
                        prompts.append(messages)
                        budgets.append(request.initial_task.policy.output_token_budget)
                        if len(prompts) > 1:
                            feedback = json.loads(messages[-1]["content"])
                            self.assertEqual(feedback["previous_validation_error"], "output_truncated")
                            self.assertIn("保留用户明确要求、硬约束", feedback["format_instruction"])
                            self.assertEqual(messages[:-1], prompts[0])
                        if len(prompts) <= failures:
                            raise ProviderError("output_truncated", usage={"completion_tokens": budgets[-1]})
                    return await original(provider, request, messages)

                with patch.object(SimulationProvider, "complete", truncate):
                    _, path = self.create()
                    state = self.client.get(path).json()
                    self.assertEqual(len(prompts), 2)
                    if failures == 2:
                        self.assertIsNone(state["initial_draft"])
                        self.assertEqual(state["waiting_for"], "host_agenda")
                        self.assertIn("output_truncated", [role.get("error_code") for role in state["participants"]])
                        retry = self.client.post(f"{path}/actions", json={
                            "type": "run_agents", "expected_state_version": state["state_version"],
                        }, headers=headers())
                        self.assertTrue(retry.json()["decision"]["ok"], retry.text)
                    state = self.client.get(path).json()
                    self.assertIsNotNone(state["initial_draft"])

                self.assertEqual(budgets, [3500] + [6144] * failures)
                metrics = self.client.get(f"{path}/draft-metrics").json()
                attempts = [entry for entry in metrics["attempts"] if entry["task_kind"] == "initial_outline"]
                self.assertEqual([entry["status"] for entry in attempts], ["FAILED"] * failures + ["SUCCEEDED"])
                self.assertEqual([entry["completion_tokens"] for entry in attempts[:failures]], budgets[:failures])

    def test_invalid_graph_is_repaired_before_publishing(self):
        original = SimulationProvider.complete
        count = 0

        async def break_first_graph(provider, request, messages):
            nonlocal count
            result = await original(provider, request, messages)
            if request.kind == "initial_outline":
                count += 1
                if count == 1:
                    output = json.loads(result.content)
                    output["content"]["modules"][1]["depends_on"] = ["missing"]
                    return Completion(json.dumps(output), result.usage)
                self.assertIn("reference.unknown_id", json.loads(messages[2]["content"])["previous_validation_error"])
            return result

        with patch.object(SimulationProvider, "complete", break_first_graph):
            _, path = self.create()
        self.assertEqual(count, 2)
        self.assertIsNotNone(self.client.get(path).json()["initial_draft"])
        metrics = self.client.get(f"{path}/draft-metrics").json()
        attempts = [attempt for attempt in metrics["attempts"] if attempt["task_kind"] == "initial_outline"]
        self.assertEqual([attempt["status"] for attempt in attempts], ["FAILED", "SUCCEEDED"])

    def test_duplicate_and_stale_results_cannot_replace_current_outline(self):
        complete = SimulationProvider.complete
        captured = []

        async def observe(provider, request, messages):
            response = await complete(provider, request, messages)
            if request.kind == "initial_outline" and request.input_version == 1:
                session, _ = self.service.repo.load_state(request.session_id)
                captured.append((AgentExecution()._jobs(session)[0], json.loads(response.content)))
            return response

        with patch.object(SimulationProvider, "complete", observe):
            sid, path = self.create()
        job, output = captured[0]
        first = self.client.get(path).json()
        self.assertFalse(AgentExecution._apply(self.service, job, output, "obsolete"))
        second = self.supplement(path, first, "约束：支持按天查询会议室。")
        self.assertEqual(second["initial_draft"]["input_version"], 2)
        self.assertFalse(AgentExecution._apply(self.service, job, output, "obsolete"))
        state = self.client.get(path).json()
        self.assertEqual(state["initial_draft"], second["initial_draft"])
        old = first["initial_draft"]
        self.assertEqual(self.client.get(f"{path}/working-drafts/{old['draft_id']}").json(), old)
