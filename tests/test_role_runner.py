import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from backend.roles.contracts import RoleRequest, WorkingStatementOutput, build_messages, validate_output
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.runner import RoleRunner


def request(task="task-1", **changes):
    fields = dict(role="product", logical_task_id=task, session_id="s",
                  input_version=1, topic_id="scope", user_input="设计校园失物招领系统")
    return RoleRequest.model_validate({**fields, **changes})


class Fake:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = 0
        self.prompts = []

    async def complete(self, req, messages):
        self.calls += 1
        self.prompts.append(messages)
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return result


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_challenge_recovers_literal_layout_characters_without_an_extra_call(self):
        text = '先检查“登记”字段。\r\n再核对 "保存" 与 \\ 原样。\t完成。'
        task = request(role="critic", kind="challenge", messages=[
            dict(seq=1, role="user", text="登记要去重", session_id="s", input_version=1),
        ])
        data = {"text": text, "source_seqs": [1], "no_new_issues": True, "objections": []}
        raw = json.dumps(data, ensure_ascii=False).replace(r"\r\n", "\r\n").replace(r"\t", "\t")
        provider = Fake(Completion(raw, {"total_tokens": 17}))

        result = await RoleRunner("s", provider, mode="real").run(task)

        self.assertIsNone(result.error)
        self.assertEqual(result.output["text"], text)
        self.assertEqual(result.output["source_seqs"], [1])
        self.assertEqual(result.attempts[0].usage, {"total_tokens": 17})
        self.assertEqual(provider.calls, 1)

    async def test_challenge_restores_one_missing_object_comma_without_losing_the_objection(self):
        source = dict(seq=1, role="user", text="登记要去重", session_id="s", input_version=1)
        task = request(role="critic", kind="challenge", messages=[source])
        objection = dict(description="重复登记会产生两条记录。", source_seqs=[1], severity="major",
                         verification='先提交登记。\n再次提交，核对原记录和 "重复登记" 提示。')
        payload = dict(text="核对重复登记场景", source_seqs=[1], no_new_issues=False, objections=[objection])
        raw = json.dumps(payload, ensure_ascii=False).replace(', "severity"', ' "severity"').replace(r"\n", "\n")
        provider = Fake(Completion(raw), Completion(raw))

        result = await RoleRunner("s", provider, mode="real").run(task)

        self.assertIsNone(result.error)
        self.assertEqual(result.output["objections"][0]["description"], objection["description"])
        self.assertEqual(result.output["objections"][0]["verification"], objection["verification"])
        self.assertEqual(result.output["objections"][0]["source_seqs"], [1])
        self.assertEqual(provider.calls, 1)

    async def test_challenge_accepts_only_identical_duplicate_json_values(self):
        source = dict(seq=1, role="user", text="登记要去重", session_id="s", input_version=1)
        task = request(role="critic", kind="challenge", messages=[source])
        raw = (
            '{"text":"核对登记","source_seqs":[1],"source_seqs":[1],'
            '"objections":[{"description":"重复登记","source_seqs":[1],"verification":"核对记录数"}],'
            '"objections":[{"verification":"核对记录数","source_seqs":[1],"description":"重复登记"}]}'
        )
        provider = Fake(Completion(raw), Completion(raw))

        result = await RoleRunner("s", provider, mode="real").run(task)

        self.assertIsNone(result.error)
        self.assertEqual([item["description"] for item in result.output["objections"]], ["重复登记"])
        self.assertEqual(result.output["source_seqs"], [1])
        self.assertEqual(provider.calls, 1)

    async def test_challenge_json_recovery_preserves_contract_and_reference_checks(self):
        task = request(role="critic", kind="challenge", messages=[
            dict(seq=1, role="user", text="登记要去重", session_id="s", input_version=1),
        ])
        for raw, diagnostic in (
            ('{"text":"核对\n已完成","no_new_issues":true,"source_seqs":[99]}', "source_seqs"),
            ('{"text":"核对\n已完成","no_new_issues":true,"no_new_issues":false,"source_seqs":[1]}', "duplicate JSON key"),
            ('{"text":"核对","no_new_issues":true,"source_seqs":[1],"source_seqs":[true]}', "duplicate JSON key"),
            ('{"text":"核对","no_new_issues":true,"source_seqs":[1 1]}', "invalid_json"),
            ('{"text":"核对" "no_new_issues":true "source_seqs":[1]}', "invalid_json"),
            ('{"text":"核对" "no_new_issues":true,"source_seqs":[99]}', "source_seqs"),
            ('{"text":"核对\n已完成","no_new_issues":true,"source_seqs":[1]', "invalid_json"),
        ):
            with self.subTest(diagnostic=diagnostic):
                provider = Fake(Completion(raw), Completion(raw))
                result = await RoleRunner("s", provider, mode="real").run(task)
                self.assertIsNone(result.output)
                self.assertEqual(result.error, "invalid_output")
                self.assertEqual(provider.calls, 2)
                self.assertIn(diagnostic, result.attempts[-1].diagnostic)

    async def test_statement_with_literal_newline_still_requires_valid_json(self):
        raw = '{"text":"先核对\n再登记","source_seqs":[],"basis":"assumption"}'
        provider = Fake(Completion(raw), Completion(raw))
        result = await RoleRunner("s", provider, mode="real").run(request(kind="statement"))
        self.assertIsNone(result.output)
        self.assertEqual(result.error, "invalid_output")
        self.assertEqual(provider.calls, 2)
        self.assertIn("Invalid control character", result.attempts[-1].diagnostic)

    async def test_business_flow_step_citation_must_be_present_in_wire_evidence(self):
        source = dict(seq=1, role="user", text="先核对预约权限", session_id="s", input_version=1)
        task = request(role="host", kind="integration", messages=[source], working_review={
            "draft_id": "draft-1", "revision": 1, "product_name": "预约工具", "topic_refs": ["booking"],
            "goals": [], "constraints": [], "assumptions": [],
            "entries": [{"target_id": "booking", "section": "business_flows", "content": {
                "id": "booking", "text": "先核对权限，再保存预约", "source_seqs": [1],
                "steps": [{"id": "check-permission", "text": "验证授权边界", "source_seqs": [2]}],
            }}],
        })
        provider = Fake()
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertEqual(provider.calls, 0)
        self.assertEqual(result.error, "context_evidence_missing")
        self.assertIn("#2", result.attempts[0].diagnostic)

    async def test_short_role_output_truncation_has_one_complete_retry(self):
        prompts = []

        class TruncatedThenValid:
            async def complete(self, req, messages):
                prompts.append(messages)
                if len(prompts) == 1:
                    raise ProviderError("output_truncated", partial='{"text":')
                return Completion(json.dumps({"text": "已核实", "source_seqs": [], "basis": "assumption"}))

        result = await RoleRunner("s", TruncatedThenValid(), mode="real").run(request(kind="statement"))
        self.assertIsNone(result.error)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(json.loads(prompts[-1][-1]["content"])["previous_validation_error"], "output_truncated")
        self.assertEqual([attempt.error for attempt in result.attempts], ["output_truncated", None])

    async def test_padded_statement_truncation_keeps_usage_and_one_clean_retry(self):
        parser = DeepSeekProvider(model="deepseek-flash", api_key="local-test-key")
        envelope = {"usage": {"total_tokens": 6123}, "choices": [
            {"message": {"content": '{"text":"do-not-replay"' + " " * 2032}, "finish_reason": "length"}]}
        with self.assertRaises(ProviderError) as caught:
            parser._parse_response(bytearray(json.dumps(envelope).encode()))
        error = caught.exception
        self.assertEqual(error.code, "output_truncated")
        self.assertEqual(error.diagnostic, "excessive_json_whitespace")
        self.assertFalse(error.partial)
        for retry in (Completion(json.dumps({"text": "已核实", "source_seqs": [], "basis": "assumption"})), error):
            provider = Fake(error, retry)
            result = await RoleRunner("s", provider, mode="real").run(request(kind="statement"))
            self.assertEqual(result.attempts[0].usage["total_tokens"], 6123)
            self.assertEqual(len(result.attempts), 2)
            self.assertEqual(provider.calls, 2)
            self.assertEqual(result.error, error.code if retry is error else None)
            feedback = json.loads(provider.prompts[1][-1]["content"])
            self.assertEqual(feedback["previous_validation_error"], error.diagnostic)
            self.assertIn("source_seqs", feedback["format_instruction"])
            self.assertNotIn("do-not-replay", str(provider.prompts[1]))
            self.assertEqual(provider.prompts[0], provider.prompts[1][:-1])

    async def test_final_prompt_missing_user_evidence_stops_before_provider(self):
        source = dict(seq=1, role="user", text="只允许离线交付", session_id="s", input_version=1)
        task = request(kind="statement", messages=[source])
        prompt = build_messages(task)
        data = json.loads(prompt[1]["content"])
        data["messages"] = []
        prompt[1]["content"] = json.dumps(data)
        provider = Fake(Completion(json.dumps(dict(text="忽略了约束", source_seqs=[], basis="assumption"))))
        with patch("backend.roles.runner.build_messages", return_value=prompt):
            result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertEqual(result.error, "context_evidence_missing")
        self.assertEqual(provider.calls, 0)

    async def test_focused_retry_rejects_missing_target_body_before_provider(self):
        task = request(
            kind="statement", focus="检查模块的权限边界", focus_reference_seq=1,
            directed={"kind": "focused_analysis", "draft_item_id": "MOD-1"},
            draft_excerpt=["MOD-1 仅授权管理员导出原始记录。"],
            messages=[dict(seq=1, role="user", text="检查导出权限", session_id="s", input_version=1)],
        )
        provider = Fake(Completion("{}"), Completion('{"text":"复核完成","source_seqs":[1]}'))

        def omit_target(messages, *args, **kwargs):
            prompt = [dict(message) for message in messages]
            data = json.loads(prompt[1]["content"])
            data["draft_excerpt"] = []
            prompt[1]["content"] = json.dumps(data)
            return prompt

        with patch("backend.roles.runner.retry_messages", side_effect=omit_target):
            result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertEqual([attempt.error for attempt in result.attempts],
                         ["invalid_output", "context_evidence_missing"])
        self.assertEqual(provider.calls, 1)

    async def test_prompt_budget_drops_optional_context_but_keeps_original_constraint(self):
        protected = "只允许本地运行，不请求外部服务"
        task = request(kind="statement", messages=[
            dict(seq=1, role="user", text=protected, session_id="s", input_version=1),
            *[dict(seq=seq, role="architect", text="历史建议" * 200, session_id="s", input_version=1)
              for seq in range(2, 501)],
        ])
        seen = []

        class SmallContext(DeepSeekProvider):
            @property
            def draft_capabilities(self):
                return 24_000, 1000, False

        def respond(http_request):
            data = json.loads(http_request.content)
            seen.append(data)
            text = json.dumps(dict(text="按约束处理", source_seqs=[1], basis="evidence"))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}}]})

        provider = SmallContext(api_key="test-key", model="test", max_tokens=600, transport=httpx.MockTransport(respond))
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertIsNone(result.error)
        actual = json.loads(seen[0]["messages"][1]["content"])["messages"]
        self.assertEqual(actual[0]["text"], protected)
        self.assertLess(len(actual), len(task.messages))

    async def test_capacity_failure_does_not_send_or_report_success(self):
        actual = []

        class SmallContext(DeepSeekProvider):
            @property
            def draft_capabilities(self):
                return 24_000, 1000, False

        def respond(http_request):
            actual.append(http_request)
            return httpx.Response(500)

        provider = SmallContext(api_key="test-key", model="test", max_tokens=600, transport=httpx.MockTransport(respond))
        task = request(kind="statement", messages=[
            dict(seq=1, role="user", text="必要的本地部署要求。" * 1600, session_id="s", input_version=1),
        ])
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertEqual(result.error, "context_exhausted")
        self.assertIsNone(result.output)
        self.assertEqual([attempt.status for attempt in result.attempts], ["failed"])
        self.assertEqual(actual, [])

    async def test_integration_retries_http_size_rejection_with_smaller_optional_history(self):
        def message(seq, role, text):
            return dict(seq=seq, role=role, text=text, session_id="s", input_version=1)

        reports = [message(1, "user", "必要的用户要求" * 200),
                   message(2, "architect", "需要完整保留的问题来源" * 200),
                   message(3, "product", "可节选的历史发言" * 450)]
        issue = dict(issue_id="issue-1", severity="blocking", target_item="scope", description="核对范围",
                     owner_role="architect", closure_condition="确认范围", source_seqs=[2])
        task = request(role="host", kind="integration", messages=reports, issues=[issue])
        attempts = []

        def respond(http_request):
            attempts.append(json.loads(http_request.content)["messages"])
            if len(attempts) == 1:
                return httpx.Response(413)
            payload = dict(text="已整合", source_seqs=[1, 2, 3], agreements=["保留现有约束"],
                           alternatives=[], disagreements=[], assumptions=[], risks=[])
            return httpx.Response(200, json={"choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(payload)}},
            ]})

        provider = DeepSeekProvider(api_key="test-key", model="deepseek-flash", transport=httpx.MockTransport(respond))
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertIsNone(result.error)
        self.assertEqual(result.attempts[0].error, "request_too_large")
        self.assertEqual(result.attempts[0].diagnostic, "HTTP 413")
        self.assertEqual(result.output["source_seqs"], [1, 2, 3])
        original, compacted = [json.loads(prompt[1]["content"]) for prompt in attempts]
        self.assertEqual(compacted["issues"], original["issues"])
        self.assertEqual(compacted["messages"][:2], original["messages"][:2])
        self.assertLess(len(attempts[1][1]["content"]), len(attempts[0][1]["content"]))
        self.assertEqual(compacted["messages"][2]["seq"], 3)

    async def test_integration_reports_balance_failure_without_resending(self):
        provider = Fake(ProviderError("insufficient_balance", diagnostic="HTTP 402"))
        result = await RoleRunner("s", provider, mode="real").run(request(role="host", kind="integration"))
        self.assertEqual(result.error, "insufficient_balance")
        self.assertEqual(result.attempts[0].diagnostic, "HTTP 402")
        self.assertEqual(provider.calls, 1)

    async def test_invalid_json_retry_requests_complete_escaped_object(self):
        prompts = []

        class MalformedThenValid:
            async def complete(self, req, messages):
                prompts.append(messages)
                if len(prompts) == 1:
                    return Completion('{"text": "未转义\n换行"}')
                return Completion(json.dumps({"text": "已修正", "source_seqs": [], "basis": "assumption"}))

        result = await RoleRunner("s", MalformedThenValid(), mode="real").run(request())
        self.assertIsNone(result.error)
        self.assertEqual(prompts[1][:-1], prompts[0])
        feedback = json.loads(prompts[1][-1]["content"])
        self.assertTrue(feedback["previous_validation_error"].startswith("invalid_json at "))
        self.assertIn("转义", feedback["format_instruction"])

    async def test_malformed_challenge_retry_carries_a_structured_example(self):
        source = dict(seq=1, role="user", text="登记要去重", session_id="s", input_version=1)
        task = request(role="critic", kind="challenge", messages=[source])
        good = {"text": "核对登记", "source_seqs": [1], "objections": [
            {"description": "重复登记", "source_seqs": [1], "verification": "核对记录数"},
        ]}
        for malformed, diagnostic in (
            ('{"text":"私有模型文本","text":"核对登记"}', "duplicate JSON key"),
            ('{"text":"私有模型文本" "no_new_issues":true "source_seqs":[1]}', "Expecting ',' delimiter"),
        ):
            with self.subTest(diagnostic=diagnostic):
                provider = Fake(Completion(malformed), Completion(json.dumps(good)))
                result = await RoleRunner("s", provider, mode="real").run(task)

                self.assertIsNone(result.error)
                self.assertIn(diagnostic, result.attempts[0].diagnostic)
                self.assertEqual(provider.prompts[1][:-1], provider.prompts[0])
                retry = provider.prompts[1][-1]["content"]
                self.assertNotIn("私有模型文本", retry)
                feedback = json.loads(retry)
                self.assertIn("唯一", feedback["format_instruction"])
                example = feedback["output_example"]
                self.assertFalse(example["no_new_issues"])
                self.assertIn("source_seqs", example)
                self.assertIn("verification", example["objections"][0])
                self.assertEqual(result.output["objections"][0]["description"], "重复登记")

    async def test_working_statement_retry_explains_both_linked_objection_checks(self):
        source = dict(seq=1, role="user", text="访客是否可以预约须确定", session_id="s", input_version=1)
        task = request(role="product", kind="statement", messages=[source], working_review={
            "draft_id": "draft-1", "revision": 1, "product_name": "预约工具",
            "goals": [], "constraints": [], "assumptions": [], "topic_refs": ["booking"],
            "entries": [{"target_id": target, "section": "modules", "content": {}} for target in ("booking", "lobby")],
        })
        suggestion = dict(target_id="booking", operation="update", proposed_change="确认访客可预约范围",
                          rationale="取决于管理规则", severity="major", source_seqs=[1],
                          requires_user_confirmation=True)
        objection = dict(description="访客开放规则需要用户确定", owner_role="product", source_seqs=[1],
                         verification="用户明确确认访客开放范围", severity="major", draft_refs=["booking"],
                         divergence="value", user_question="访客可以预约吗？", user_decision_scope="business_policy")
        good = dict(text="确认访客预约规则。\n核对限制。", basis="evidence", source_seqs=[1],
                    draft_suggestions=[suggestion], objections=[objection])
        for bad_objections, field in (
            ([dict(objection, draft_refs=["lobby"])], "requires_user_confirmation"),
            ([dict(objection, severity="minor")], "severity"),
        ):
            with self.subTest(field=field):
                malformed = json.dumps(dict(good, objections=bad_objections), ensure_ascii=False).replace(r"\n", "\n")
                provider = Fake(Completion(malformed), Completion(json.dumps(good)))
                result = await RoleRunner("s", provider, mode="real").run(task)

                self.assertIsNone(result.error)
                self.assertEqual(result.output["disposition"], "needs_clarification")
                self.assertEqual(provider.prompts[1][:-1], provider.prompts[0])
                feedback = json.loads(provider.prompts[1][-1]["content"])
                self.assertIn(f"draft_suggestions/0/{field}", feedback["previous_validation_error"])
                for field_name in ("target_id", "draft_refs", "major", "blocking",
                                   "divergence", "user_question", "user_decision_scope"):
                    self.assertIn(field_name, feedback["format_instruction"])
                self.assertIn("proposed_resolution", feedback["format_instruction"])
                example = WorkingStatementOutput.model_validate(feedback["output_example"])
                self.assertEqual(example.disposition, "needs_clarification")
                self.assertTrue(example.objections[0].proposed_resolution)

    async def test_stance_retries_blank_json_with_scoped_example(self):
        task = request(role="architect", kind="stance", messages=[
            dict(seq=8, role="user", text="只做局域网版本", session_id="s", input_version=1),
        ], candidate_options=[dict(option_id="lan", title="局域网"), dict(option_id="cloud", title="云端")])
        payload = dict(text="优先保留局域网", basis="evidence", source_seqs=[8], stances=[
            dict(option_id="lan", position="support", reason="符合要求", source_seqs=[8]),
            dict(option_id="cloud", position="oppose", reason="超出首版约束", constraint_source_seqs=[8]),
        ])
        provider = Fake(Completion("    "), Completion(json.dumps(payload, ensure_ascii=False)))

        result = await RoleRunner("s", provider, mode="real").run(task)

        self.assertIsNone(result.error)
        self.assertEqual(provider.calls, 2)
        self.assertEqual(result.attempts[0].diagnostic, "empty_json_output")
        self.assertEqual(provider.prompts[1][:-1], provider.prompts[0])
        feedback = json.loads(provider.prompts[1][-1]["content"])
        self.assertIn("_task_constraints.user_source_seqs", feedback["format_instruction"])
        self.assertEqual(validate_output(task, json.dumps(feedback["output_example"])).stances[0].option_id, "lan")
        self.assertEqual(result.output["stances"][1]["constraint_source_seqs"], [8])

    async def test_retry_reports_exact_nested_objection_field_without_echoing_model_value(self):
        source = dict(seq=1, role="user", text="同一场地不能重复预约", session_id="s", input_version=1)
        objection = dict(description="核实预约边界", owner_role="architect", source_seqs=[1],
                         verification="提交并发请求查看记录数", divergence="provider-supplied-value")
        payload = dict(text="需要核实并发冲突。", basis="evidence", objections=[objection])
        bad = Completion(json.dumps(payload))
        objection["divergence"] = "fact"
        provider = Fake(bad, Completion(json.dumps(payload)))
        result = await RoleRunner("s", provider, mode="simulation").run(request(kind="statement", messages=[source]))
        self.assertIsNone(result.error)
        self.assertEqual(result.attempts[0].diagnostic, "literal_error at objections/0/divergence")
        self.assertEqual(result.output["disposition"], "objection")
        self.assertEqual(provider.calls, 2)

    async def test_scoring_retries_missing_dimensions_before_submission(self):
        scores = dict(user_value=4, feasibility=3, cost=3, differentiation=2, risk=4)
        card = dict(text="比较方案", source_seqs=[], action="SCORE", topic_id="scope", scorecard={"options": [
            dict(option_id="A", title="方案 A", scores={key: value for key, value in scores.items() if key != "risk"}),
            dict(option_id="B", title="方案 B", scores=scores),
        ]})
        bad = Completion(json.dumps(card))
        card["scorecard"]["options"][0]["scores"] = scores
        provider = Fake(bad, Completion(json.dumps(card)))
        result = await RoleRunner("s", provider, mode="real").run(request(role="host", kind="scoring"))
        self.assertIsNone(result.error)
        self.assertEqual(result.attempts[0].diagnostic, "missing at scorecard/options/0/scores/risk")
        self.assertEqual(provider.calls, 2)

    async def test_scoring_repairs_literal_newline_and_retries_only_scoped_coverage(self):
        issues = [
            dict(issue_id="TRADE-1", target_item="scope", description="保存策略", severity="advisory",
                 owner_role="architect", closure_condition="选择保存规则", kind="tradeoff"),
            dict(issue_id="FACT-2", target_item="scope", description="校验读权限", severity="advisory",
                 owner_role="architect", closure_condition="验证访问权限", kind="fact"),
        ]
        scores = dict(user_value=4, feasibility=3, cost=3, differentiation=2, risk=4)
        card = dict(text="比较方案。\n核对保存策略。", source_seqs=[], action="SCORE", topic_id="scope", scorecard={"options": [
            dict(option_id="A", title="本地保存", scores=scores, covered_issue_ids=["TRADE-1"]),
            dict(option_id="B", title="只保留状态", scores=scores, covered_issue_ids=[]),
        ]})
        raw_good = json.dumps(card, ensure_ascii=False).replace(r"\n", "\n")
        raw_bad = raw_good.replace("TRADE-1", "FACT-2")
        provider = Fake(Completion(raw_bad), Completion(raw_good))

        result = await RoleRunner("s", provider, mode="real").run(request(role="host", kind="scoring", issues=issues))

        self.assertIsNone(result.error)
        self.assertEqual(result.attempts[0].diagnostic, "covered_issue_ids outside the scored tradeoffs")
        self.assertEqual(result.output["text"], card["text"])
        self.assertEqual(result.output["scorecard"]["options"][0]["covered_issue_ids"], ["TRADE-1"])
        self.assertEqual(provider.calls, 2)
        self.assertEqual(json.loads(provider.prompts[0][1]["content"])["_task_constraints"]["scored_tradeoff_ids"], ["TRADE-1"])
        feedback = json.loads(provider.prompts[1][-1]["content"])
        self.assertIn("scored_tradeoff_ids", feedback["format_instruction"])
        for instruction in (provider.prompts[0][0]["content"], feedback["format_instruction"]):
            self.assertIn("2–8 个不同备选方案", instruction)
            self.assertIn("符合约束时 constraint_source_seqs 填 []", instruction)
            self.assertIn("顶层 source_seqs", instruction)
        self.assertTrue(all(o["constraint_source_seqs"] == []
                            for o in feedback["output_example"]["scorecard"]["options"]))
        scoring_task = request(role="host", kind="scoring", issues=issues)
        self.assertEqual(len(validate_output(scoring_task, json.dumps(feedback["output_example"])).scorecard.options), 2)

    async def test_scoring_uses_only_the_assigned_scorecard_fields(self):
        scores = dict(user_value=4, feasibility=3, cost=3, differentiation=2, risk=4)
        card = dict(text="比较方案", source_seqs=[], action="SCORE", topic_id="scope", scorecard={"options": [
            dict(option_id="A", title="方案 A", scores=scores),
            dict(option_id="B", title="方案 B", scores=scores),
        ]}, target_roles=["architect"], analysis="额外输出的说明")
        response = Completion(json.dumps(card))
        provider = Fake(response, response)
        result = await RoleRunner("s", provider, mode="real").run(request(role="host", kind="scoring"))
        self.assertIsNone(result.error)
        self.assertEqual(result.output["scorecard"]["options"], [
            {**option, "covered_issue_ids": [], "constraint_source_seqs": []}
            for option in card["scorecard"]["options"]
        ])
        self.assertNotIn("target_roles", result.output)
        self.assertNotIn("analysis", result.output)
        self.assertEqual(provider.calls, 1)

    async def test_stances_keep_positions_and_only_evidenced_score_adjustments(self):
        source = dict(seq=1, role="user", text="前台处理重复提交", session_id="s", input_version=1)
        options = [dict(option_id=key, title=f"方案 {key}") for key in "ABC"]
        payload = dict(text="比较前台处理步骤。\n核对重复提交。", source_seqs=[1], basis="evidence", stances=[
            dict(option_id="A", position="support", reason="支持前台方案", source_seqs=[1], score_dimension="risk"),
            dict(option_id="B", position="conditional", reason="怀疑采用新存储的成本", score_dimension="cost"),
            dict(option_id="C", position="oppose", reason="消息 #1 的重复提交场景仍未覆盖", score_dimension="risk"),
        ])
        response = Completion(json.dumps(payload, ensure_ascii=False).replace(r"\n", "\n"))
        provider = Fake(response, response)
        task = request(role="designer", kind="stance", candidate_options=options, messages=[source])
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertIsNone(result.error)
        self.assertEqual([item["position"] for item in result.output["stances"]], ["support", "conditional", "oppose"])
        self.assertEqual([item["score_dimension"] for item in result.output["stances"]], [None, None, "risk"])
        self.assertEqual([item["source_seqs"] for item in result.output["stances"]], [[1], [], [1]])
        self.assertEqual(provider.calls, 1)

    async def test_challenger_retries_the_second_objections_unknown_severity(self):
        source = dict(seq=1, role="user", text="同一场地不能重复预约", session_id="s", input_version=1)
        common = dict(owner_role="architect", source_seqs=[1], verification="核对并发写入与冲突提示")
        payload = dict(text="核对并发与提示", source_seqs=[1], objections=[
            dict(common, description="并发操作不能同时生效", severity="blocking"),
            dict(common, description="提示语需要明确", severity="provider-only-value"),
        ])
        prompts = []

        class Model:
            async def complete(self, req, messages):
                prompts.append(messages)
                if len(prompts) == 2:
                    payload["objections"][1]["severity"] = "advisory"
                return Completion(json.dumps(payload))

        result = await RoleRunner("s", Model(), mode="real").run(
            request(role="critic", kind="challenge", allowed_roles=["architect"], messages=[source]),
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.attempts[0].diagnostic, "literal_error at objections/1/severity")
        self.assertIn("minor", json.loads(prompts[1][-1]["content"])["format_instruction"])
        self.assertNotIn("provider-only-value", prompts[1][-1]["content"])
        self.assertEqual([item["severity"] for item in result.output["objections"]], ["blocking", "minor"])

    async def test_research_can_correct_a_missing_or_out_of_scope_source(self):
        bad = {"text": "建议核实", "basis": "evidence", "source_seqs": [17]}
        good = {"text": "建议核实", "basis": "assumption", "source_seqs": []}
        provider = Fake(Completion(json.dumps(bad)), Completion(json.dumps(good)))
        result = await RoleRunner("s", provider, mode="real").run(request(role="research"))
        self.assertIsNone(result.error)
        self.assertEqual(len(result.attempts), 2)
        self.assertIn("17", result.attempts[0].diagnostic)

    async def test_adaptive_integration_retries_with_only_current_suggestion_ids(self):
        task = request(role="host", kind="integration", adaptive_convergence=True,
                       messages=[dict(seq=7, role="user", text="预约", session_id="s", input_version=1)],
                       working_review={
                           "draft_id": "draft-1", "revision": 2, "product_name": "预约", "topic_refs": ["booking"],
                           "goals": [], "constraints": [], "assumptions": [],
                           "entries": [{"target_id": "booking", "section": "modules", "content": {}}],
                           "suggestions": [dict(suggestion_id="S-new", agent_role="product", draft_id="draft-1",
                                                base_revision=2, target_id="booking", operation="add",
                                                proposed_change="确认结果", rationale="避免重复提交", source_seqs=[7])],
                       })
        body = dict(text="保留结果", source_seqs=[7], agreements=["保留结果"], alternatives=[],
                    disagreements=[], assumptions=[], risks=[])
        def answer(key):
            return Completion(json.dumps(dict(body, draft_decisions=[
                dict(suggestion_id=key, decision="accept", reason="有依据")])))
        provider = Fake(answer("S-old"), answer("S-new"))
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertIsNone(result.error)
        self.assertEqual(provider.calls, 2)
        for prompt in provider.prompts:
            limits = json.loads(prompt[1]["content"])["_task_constraints"]
            self.assertEqual(limits["suggestion_ids"], ["S-new"])
        feedback = json.loads(provider.prompts[1][-1]["content"])
        self.assertIn("suggestion_ids", feedback["format_instruction"])
        self.assertIn("objections[].source_seqs", feedback["format_instruction"])
        self.assertEqual(feedback["output_example"]["source_seqs"], [7])
        self.assertNotIn("S-old", str(feedback))
        self.assertIn("agreements", feedback["output_example"])
        self.assertNotIn("content", feedback["output_example"])

    def test_adaptive_roles_keep_validation_but_remove_schema_annotations(self):
        task = request(role="host", kind="integration", adaptive_convergence=True)
        compact = build_messages(task)[0]["content"]
        regular = build_messages(task.model_copy(update={"adaptive_convergence": False}))[0]["content"]
        schema = json.loads(compact.splitlines()[-1])
        self.assertNotIn("title", schema)
        self.assertIn("source_seqs", schema["required"])
        self.assertFalse(schema["additionalProperties"])
        self.assertLess(len(compact.encode()), len(regular.encode()))
        scoring = json.loads(build_messages(task.model_copy(update={"kind": "scoring"}))[0]["content"].splitlines()[-1])
        self.assertTrue(any("title" in node.get("properties", {}) for node in scoring["$defs"].values()))

    async def test_sparse_recovery_retries_only_with_visible_source_ids(self):
        task = request(role="architect", kind="statement", adaptive_convergence=True, messages=[
            dict(seq=i, role="user", text="只读原文", session_id="s", input_version=1)
            for i in (1, 13, 24, 49)])
        bad = {"text": "已核实", "basis": "evidence", "source_seqs": [48]}
        provider = Fake(Completion(json.dumps(bad)), Completion(json.dumps(dict(bad, source_seqs=[49]))))
        result = await RoleRunner("s", provider, mode="real").run(task)
        self.assertIsNone(result.error)
        self.assertEqual(result.output["source_seqs"], [49])
        for prompt in provider.prompts:
            data = json.loads(prompt[1]["content"])
            self.assertEqual(data["_task_constraints"]["citable_seqs"], [1, 13, 24, 49])
        self.assertIn("citable_seqs", json.loads(provider.prompts[1][-1]["content"])["format_instruction"])

    async def test_invalid_source_is_diagnosable_with_usage(self):
        output = {"text": "test", "source_seqs": [999], "basis": "evidence"}
        runner = RoleRunner("s", Fake(Completion(json.dumps(output), {"total_tokens": 7})), mode="real", call_limit=1)
        result = await runner.run(request())
        self.assertEqual(result.error, "invalid_output")
        self.assertIn("source_seqs", result.attempts[0].diagnostic)
        self.assertEqual(result.attempts[0].usage["total_tokens"], 7)

    async def test_retry_budget_and_usage_on_malformed_output(self):
        provider = Fake(ProviderError("timeout", True), Completion("{}", {"total_tokens": 20}))
        runner = RoleRunner("s", provider, mode="real", call_limit=2)
        result = await runner.run(request())
        self.assertEqual(result.error, "invalid_output")
        self.assertEqual([a.error for a in result.attempts], ["timeout", "invalid_output"])
        self.assertEqual([a.attempt_no for a in result.attempts], [1, 2])
        self.assertEqual(result.attempts[1].usage, {"total_tokens": 20})
        self.assertIsNone(result.attempts[0].usage)
        self.assertEqual((await runner.run(request("task-2"))).error, "call_limit")
        self.assertEqual(provider.calls, 2)

    async def test_parallel_limit_counts_before_dispatch(self):
        class Slow:
            calls = 0
            async def complete(self, req, messages):
                self.calls += 1
                await asyncio.sleep(0.03)
                raise ProviderError("auth")
        provider = Slow()
        runner = RoleRunner("s", provider, mode="real", call_limit=1)
        results = await asyncio.gather(runner.run(request("a")), runner.run(request("b")))
        self.assertCountEqual([r.error for r in results], ["call_limit", "auth"])
        self.assertEqual(provider.calls, 1)

    async def test_wall_clock_timeout_and_retry_limit(self):
        class Slow:
            async def complete(self, req, messages):
                await asyncio.sleep(10)
        runner = RoleRunner("s", Slow(), mode="real", timeout_seconds=0.01)
        result = await runner.run(request())
        self.assertEqual(result.error, "timeout")
        self.assertEqual(len(result.attempts), 2)

    async def test_no_cross_session_dispatch(self):
        provider = Fake()
        runner = RoleRunner("s", provider, mode="simulation")
        with self.assertRaises(ValueError):
            await runner.run(request(session_id="different"))
        self.assertEqual(provider.calls, 0)

    async def test_resume_reserved_retry_after_authorized_budget_increase(self):
        ok = {"text": "确认范围", "source_seqs": [], "basis": "assumption"}
        provider = Fake(ProviderError("server", True), Completion(json.dumps(ok), {"total_tokens": 12}))
        runner = RoleRunner("s", provider, mode="real", call_limit=1)
        self.assertEqual((await runner.run(request())).error, "call_limit")
        self.assertEqual((await runner.run(request())).error, "call_limit")
        runner.extend_budget(1)
        self.assertEqual((await runner.run(request(user_input="另一个快照"))).error, "task_snapshot_conflict")
        result = await runner.run(request())
        self.assertIsNone(result.error)
        self.assertEqual([a.attempt_no for a in result.attempts], [1, 2])
        self.assertEqual([a.error for a in result.attempts], ["server", None])
        self.assertEqual(runner.calls_used, 2)
