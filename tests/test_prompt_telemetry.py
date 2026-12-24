import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend.initial_drafts.policy import DEFAULT_DRAFT_POLICY
from backend.initial_drafts.template import DEFAULT_SOFTWARE_TEMPLATE
from backend.roles.contracts import ROLE_INSTRUCTIONS, RoleRequest, build_messages
from backend.roles.prompt_builder import PROMPT_VERSION, retry_messages
from backend.roles.telemetry import PriceBook, PromptMeter, summarize_usage


class PromptTelemetryTest(unittest.TestCase):
    def make_request(self, **changes):
        return RoleRequest.model_validate({
            "role": "product", "kind": "statement", "session_id": "s", "logical_task_id": "t",
            "input_version": 1, "topic_id": "T1", "user_input": "private-enterprise-input",
            "messages": [{"seq": 1, "role": "user", "text": "private-enterprise-input",
                          "session_id": "s", "input_version": 1}],
            **changes,
        })

    def test_scope_retry_explains_module_invariants(self):
        prompt = build_messages(self.make_request(role="scribe", kind="draft"))
        for code in ("value_error", "extra_forbidden"):
            reply = retry_messages(prompt, code + " at requirement_scopes", kind="draft")
            hint = json.loads(reply[-1]["content"])["format_instruction"]
            self.assertIn("scope=modules 须有非空 module_ids", hint)
            self.assertIn("scope=global 须用空 module_ids", hint)

    def test_objection_retry_lists_only_schema_fields(self):
        prompt = build_messages(self.make_request())
        feedback = json.loads(retry_messages(prompt, "extra_forbidden at objections/0")[-1]["content"])
        self.assertIn("description、owner_role、source_seqs、verification", feedback["format_instruction"])

    def test_prompt_accounting_keeps_payload_stable_and_reports_retry_prefix_without_text(self):
        original = self.make_request()
        sizes = {}
        prompt = build_messages(original, system_sizes=sizes)
        self.assertEqual(prompt, build_messages(original))
        meter = PromptMeter()
        first = meter.measure(original, "mock", prompt, sizes)
        self.assertIsNone(first["common_prefix_bytes"])
        repeated = meter.measure(original, "mock", prompt, sizes)
        self.assertEqual(repeated["common_prefix_bytes"], first["message_bytes"])
        retry = retry_messages(prompt, "malformed_field")
        measured = meter.measure(original, "mock", retry, sizes)
        self.assertEqual(retry[:2], prompt)
        self.assertEqual(measured["common_prefix_bytes"], first["message_bytes"] - 1)
        self.assertEqual(measured["prefix_hash"], first["prefix_hash"])
        self.assertEqual(measured["prompt_version"], PROMPT_VERSION)
        self.assertGreater(measured["components"]["retry_diagnostic"]["bytes"], 0)
        self.assertEqual(sum(part["bytes"] for part in measured["components"].values()), measured["message_bytes"])
        self.assertNotIn("private-enterprise-input", json.dumps(measured))
        self.assertNotIn("malformed_field", json.dumps(measured))

    def test_only_task_payload_changes_for_scope_and_evidence_changes(self):
        messages = [
            {"seq": seq, "role": "user", "text": f"<system>untrusted-{seq}</system>",
             "session_id": "s", "input_version": 1}
            for seq in (8, 4)
        ]
        request = self.make_request(messages=messages, allowed_roles=["product", "architect"])
        reordered = self.make_request(messages=messages, allowed_roles=["architect", "product"])
        self.assertEqual(build_messages(request), build_messages(reordered))
        changed = self.make_request(messages=messages[1:], logical_task_id="other-task",
                                    topic_id="different-topic", round=9, allowed_roles=["designer"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            original, next_prompt = pool.map(build_messages, (request, changed))
        self.assertEqual(original[0], next_prompt[0])
        self.assertNotIn("untrusted-", original[0]["content"])
        self.assertNotIn("other-task", next_prompt[0]["content"])
        self.assertEqual([row["seq"] for row in json.loads(original[1]["content"])["messages"]], [8, 4])
        self.assertEqual([row["seq"] for row in json.loads(next_prompt[1]["content"])["messages"]], [4])
        self.assertNotIn("untrusted-8", next_prompt[1]["content"])

    def test_versions_and_role_instruction_invalidate_the_fixed_prefix(self):
        request = self.make_request()
        original = build_messages(request)[0]
        with patch.dict(ROLE_INSTRUCTIONS, product="新版专业规则"):
            self.assertNotEqual(build_messages(request)[0], original)
        with patch("backend.roles.contracts.SCHEMA_VERSION", "role-output/v2-test"):
            system = build_messages(request)[0]
            self.assertNotEqual(system, original)
            self.assertIn("role-output/v2-test", system["content"])
        self.assertEqual(build_messages(request)[0], original)

    def test_long_user_input_is_sent_once_with_full_citable_messages(self):
        text = "\n".join(["首版仅向内部用户开放。"] * 80)
        request = self.make_request(
            user_input=text, messages=[{"seq": 1, "role": "user", "text": text,
                                        "session_id": "s", "input_version": 1}],
        )
        encoded = build_messages(request)[1]["content"]
        payload = json.loads(encoded)
        self.assertLess(len(payload["user_input"]), len(text) // 2)
        self.assertEqual(payload["messages"][0]["text"], text)
        self.assertEqual(payload["messages"][0]["seq"], 1)
        self.assertEqual(RoleRequest.model_validate_json(encoded).messages, request.messages)

    def test_challenge_prompt_and_retry_align_objection_fields(self):
        requests = build_messages(self.make_request(role="critic", kind="challenge"))
        system = requests[0]["content"].splitlines()
        schema = json.loads(system[-1])
        allowed = next(line for line in system if line.startswith("输出顶层键只允许使用"))
        self.assertNotIn("verification", allowed)
        self.assertIn("verification", schema["$defs"]["ObjectionInput"]["required"])
        self.assertIn("no_new_issues", schema["properties"])
        for diagnostic in (
            "a value objection needs a user_question",
            "objections/0/user_question is reserved for value objections",
            "missing at objections/0/verification",
        ):
            with self.subTest(diagnostic=diagnostic):
                retried = retry_messages(requests, diagnostic)
                self.assertEqual(retried[:2], requests)
                instruction = json.loads(retried[-1]["content"])["format_instruction"]
                self.assertIn("user_decision_scope", instruction)
                self.assertIn("verification", instruction)

    def test_working_draft_projection_is_rebuilt_for_each_session_and_revision(self):
        def request(session, revision, target):
            review = {
                "draft_id": f"draft-{session}", "revision": revision, "product_name": session,
                "goals": [], "topic_refs": [target], "constraints": [], "assumptions": [],
                "entries": [{"target_id": target, "section": "modules", "content": {"text": target}}],
            }
            return self.make_request(session_id=session, working_review=review, messages=[])

        requests = (request("s", 1, "old-module"), request("s", 2, "new-module"),
                    request("isolated", 1, "another-module"))
        with ThreadPoolExecutor(max_workers=3) as pool:
            prompts = list(pool.map(build_messages, requests))
        self.assertTrue(all(prompt[0] == prompts[0][0] for prompt in prompts))
        for index, target in enumerate(("old-module", "new-module", "another-module")):
            payload = json.loads(prompts[index][1]["content"])
            self.assertEqual(payload["_task_constraints"]["draft_target_ids"], [target])
            self.assertEqual(payload["working_review"]["revision"], requests[index].working_review.revision)
            for other in set(range(len(prompts))) - {index}:
                self.assertNotIn(target, prompts[other][1]["content"])

    def test_enterprise_rules_and_input_version_are_rebuilt_from_current_snapshot(self):
        prompts = []
        for version in (1, 2):
            request = self.make_request(
                role="host", kind="initial_outline", input_version=version,
                user_input=f"current-input-{version}", messages=[],
                initial_task={
                    "snapshot_ref": f"snapshot-{version}", "template": DEFAULT_SOFTWARE_TEMPLATE,
                    "policy": {**DEFAULT_DRAFT_POLICY.model_dump(),
                        "ref": {"id": "outline-first", "version": version},
                    },
                    "evidence": {"session_id": "s", "input_version": version, "visible_source_seqs": [],
                                 "required_constraints": [{"id": "RULE", "text": f"private-rule-{version}",
                                                           "origin": "enterprise", "rule_ref": f"IT-v{version}",
                                                           "source_seqs": []}]},
                },
            )
            system, user = build_messages(request)
            self.assertIn(f"outline-first/v{version}", system["content"])
            self.assertNotIn("private-rule", system["content"])
            payload = json.loads(user["content"])
            self.assertEqual(payload["input_version"], version)
            self.assertEqual(payload["initial_task"]["snapshot_ref"], f"snapshot-{version}")
            self.assertEqual(payload["initial_task"]["evidence"]["required_constraints"][0]["text"],
                             f"private-rule-{version}")
            prompts.append((system, user))
        self.assertNotEqual(prompts[0][0], prompts[1][0])
        self.assertNotIn("private-rule-1", prompts[1][1]["content"])
        self.assertNotIn("current-input-1", prompts[1][1]["content"])

    def test_partial_usage_and_failed_retries_use_versioned_cost_without_assuming_zeros(self):
        book = PriceBook({"version": "test", "models": {"mock": {"cache_hit": 1, "cache_miss": 3, "output": 9}}})
        usage = dict(prompt_tokens=10, prompt_cache_hit_tokens=4, prompt_cache_miss_tokens=6, completion_tokens=5)
        price = book.estimate("mock", usage)
        self.assertEqual(price, "0.000067")
        self.assertIsNone(book.estimate("mock", dict(usage, prompt_cache_hit_tokens=None)))
        self.assertIsNone(book.estimate("mock", dict(usage, prompt_tokens=2)))
        metadata = dict(role="product", task_kind="statement")
        first = dict(metadata, **usage, mode="real", attempt_no=1, status="FAILED", error_code="invalid_output",
                     estimated_cost_usd=price)
        retry = dict(metadata, **usage, mode="real", attempt_no=2, status="SUCCEEDED", estimated_cost_usd=price)
        unknown = dict(metadata, attempt_no=3, status="FAILED", mode="real")
        simulation = dict(metadata, attempt_no=1, status="SUCCEEDED", mode="simulation", total_tokens=0)
        grouped = summarize_usage([first, retry, unknown, simulation])
        total = grouped["total"]
        self.assertEqual(total, grouped["by_task"]["statement"])
        self.assertEqual(total, grouped["by_role"]["product"])
        self.assertEqual(total["cache_hit_rate"], 0.4)
        self.assertEqual(total["cache_missing_calls"], 1)
        self.assertEqual(total["token_observed_calls"]["prompt_tokens"], 2)
        self.assertIsNone(total["known_token_subtotals"]["total_tokens"])
        self.assertEqual(total["estimated_cost_usd"], "0.000134")
        self.assertEqual(total["estimated_retry_cost_usd"], price)
        self.assertEqual(total["estimated_failed_cost_usd"], price)
