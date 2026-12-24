"""Frozen S1 decisions. Never accept a valid prefix of a truncated review."""
import asyncio
import json

import pytest

from backend.roles.contracts import RoleRuleError, build_messages, validate_output
from backend.roles.provider import Completion, ProviderError
from backend.roles.runner import RoleRunner
from test_role_contracts import frozen, issue, message, task
from test_role_runner import Fake


def review_request(**overrides):
    draft = frozen()
    req = task("reviewer", kind="review", draft=draft, scribe_contract=1,
               messages=[message(7, role="user", text="同一时段最多一人成功。不能取消别人的预约。")])
    return req.model_copy(update=overrides)


def ballot(req):
    catalog = json.loads(build_messages(req)[1]["content"])["_task_constraints"]["quote_refs"]
    return dict(draft_id=req.draft.id, source_seqs=[7], verdict="REVISE", reassessments=[], checks=[dict(
        current_quote=catalog["FR-02"]["text"], severity="blocking", owner_role="architect",
        source_seqs=[7], user_quote="同一时段最多一人成功。", description="同时预约的失败结果不清楚。",
        closure_condition="规定竞争失败者的可见结果。", delivery_impact="acceptance",
    )])


def test_wire_projects_only_frozen_targets_and_keeps_the_review_decision():
    req = review_request()
    system, body = build_messages(req)
    assert "checks" in system["content"] and "plain_summary" not in system["content"]
    assert len(system["content"].encode()) < 7000
    assert "checks" not in build_messages(review_request(scribe_contract=0))[0]["content"]
    raw = json.dumps(ballot(req))
    out = validate_output(req, raw)
    finding, = out.findings
    assert out.verdict == "REVISE" and finding.target_item == "FR-02"
    assert finding.current_quote in [r["text"] for r in req.draft.content["requirements"]]
    assert finding.issue_id == validate_output(req, raw).findings[0].issue_id
    assert "同一时段最多一人成功" in finding.description
    assert json.loads(body["content"])["draft"]["id"] == out.draft_id


@pytest.mark.parametrize("change", [
    {"current_quote": "Q-no-such-entry"}, {"source_seqs": [42]}, {"user_quote": "必须采用分布式锁。"},
    {"user_quote": "取消别人的预约。"}, {"delivery_impact": "optimization"}, {"target_item": "FR-01"},
    {"issue_id": "I-2"}, {"current_quote": None},
])
def test_wire_fails_closed_on_untrusted_or_incomplete_evidence(change):
    req = review_request()
    reply = ballot(req)
    reply["checks"][0].update(change)
    with pytest.raises(ValueError):
        validate_output(req, json.dumps(reply))


def test_stale_duplicate_and_omitted_rechecks_are_never_accepted():
    req = review_request()
    data = ballot(req)
    for bad in (dict(data, verdict="PASS"), dict(data, draft_id="old"), dict(data, new_findings=[]),
                dict(data, checks=[]), dict(data, checks=data["checks"] * 2)):
        with pytest.raises(ValueError):
            validate_output(req, json.dumps(bad))
    old = task("reviewer", kind="review", draft=frozen(), scribe_contract=1,
               messages=[message(7, role="user")], issues=[{**issue(), "source_seqs": [7]}])
    simple = dict(draft_id="d2", verdict="PASS", checks=[], source_seqs=[7], reassessments=[])
    with pytest.raises(RoleRuleError):
        validate_output(old, json.dumps(simple))
    simple["reassessments"].append(dict(issue_id="I-2", status="closed", source_seqs=[7], description="已复核两人竞争同一时段的结果。"))
    assert validate_output(old, json.dumps(simple)).findings[0].status == "closed"
    with pytest.raises(ValueError):
        validate_output(review_request(scribe_contract=0), json.dumps(data))


def test_blocker_cannot_pair_a_write_failure_with_a_different_trigger():
    user = "保存失败时保留编辑。"
    req = task("reviewer", kind="review", draft=frozen(), scribe_contract=1,
               messages=[message(7, role="user", text=user)]).model_copy(deep=True)
    next(r for r in req.draft.content["requirements"] if r["id"] == "FR-02")["text"] = "刷新后显示原值。"
    body = ballot(req)
    body["checks"][0]["user_quote"] = user
    with pytest.raises(RoleRuleError, match="触发时点不同"):
        validate_output(req, json.dumps(body), live_review=True)


def test_unrelated_visible_source_does_not_authorize_a_new_blocker():
    req = task("reviewer", kind="review", draft=frozen(), scribe_contract=1,
               messages=[message(7, role="user", text="同一时段最多一人成功。"),
                         message(8, role="user", text="不得在标签中保存账号。")])
    body = ballot(req)
    body["checks"][0].update(source_seqs=[8], user_quote=req.messages[1].text)
    with pytest.raises(RoleRuleError, match="本条关联"):
        validate_output(req, json.dumps(body), live_review=True)


def test_distinct_user_counterexamples_keep_independent_ids():
    req = review_request()
    body = ballot(req)
    body["checks"].append(dict(body["checks"][0], user_quote="不能取消别人的预约。"))
    result = validate_output(req, json.dumps(body), live_review=True)
    assert len({item.issue_id for item in result.findings}) == 2


def test_truncation_reissues_one_compact_decision_with_no_partial_evidence():
    req = review_request()
    body = json.dumps(ballot(req))
    fake = Fake(ProviderError("output_truncated", partial='{"verdict":"PASS","secret_fragment":'),
                Completion(body))
    result = asyncio.run(RoleRunner("s", fake, mode="real").run(req))
    assert result.error is None and result.output["verdict"] == "REVISE"
    assert len(fake.prompts) == 2 and fake.prompts[1][:2] == fake.prompts[0]
    retry = fake.prompts[1][-1]["content"]
    assert "checks" in retry and "不写可选建议" in retry and "secret_fragment" not in retry
    assert [a.error for a in result.attempts] == ["output_truncated", None]
    assert all("question_options" not in p[0]["content"] for p in fake.prompts)


def test_legacy_envelope_is_only_for_trusted_replay_not_a_live_escape_hatch():
    req = review_request()
    old = json.dumps(dict(draft_id="d2", text="核对完成", source_seqs=[7], verdict="PASS",
                          questions=[], new_findings=[], reassessments=[]))
    assert validate_output(req, old).verdict == "PASS"
    fake = Fake(Completion(old), Completion(old))
    result = asyncio.run(RoleRunner("s", fake, mode="real").run(req))
    assert result.error == "invalid_output" and not result.output and fake.calls == 2


def test_segmented_review_validates_live_decisions_and_reuses_only_normalized_results():
    from backend.roles.design_stages import DesignStages
    from test_design_stages import Checkpoints

    draft = frozen()
    modules = [dict(id=f"M{i}", name=f"模块{i}") for i in range(4)]
    draft["design_context"] = {"module_index": modules, "requirement_scopes": {}}
    req = task("reviewer", kind="review", draft=draft, input_version=2, scribe_contract=1,
               messages=[message(7, role="user")])
    provider = Fake(ProviderError("output_truncated"), *[Completion(json.dumps(dict(draft_id="d2", verdict="PASS", source_seqs=[7],
                                                checks=[], reassessments=[]))) for _ in range(5)])
    class Repo(Checkpoints):
        def write_adaptive_draft(self, session, task, revision, key, owner, state, *, status):
            self.records[session, task, key] = json.loads(json.dumps(state))

    engine = DesignStages(provider, Repo(), "lease")
    for _ in range(2):
        response = asyncio.run(engine.complete(req, build_messages(req)))
        assert validate_output(req, response.content).verdict == "PASS"
    assert provider.calls == 6
    assert sum("不写可选建议" in prompt[-1]["content"] for prompt in provider.prompts) == 1


def test_simulation_cannot_seed_real_review_even_with_the_same_model_name():
    from backend.roles.design_stages import DesignStages
    from backend.roles.review_reuse import review_inputs
    from test_design_stages import Checkpoints

    req = review_request()
    modules = [dict(id=f"M{i}", name=f"模块{i}", source_seqs=[7]) for i in range(4)]
    scopes = {k: {"module_ids": ["M0"]} for k in req.draft.source_map}
    req.draft.design_context = dict(module_index=modules, module_details=modules, requirement_scopes=scopes,
                                    flow_index=[], design_decisions=[], ambiguous_ids=[])
    response = Completion(json.dumps(dict(draft_id="d2", source_seqs=[7], verdict="PASS",
                                          checks=[], reassessments=[])))
    provider = Fake(*[response] * 10)

    class Repo(Checkpoints):
        def write_adaptive_draft(self, session, task, revision, key, owner, state, *, status):
            self.records[session, task, key] = json.loads(json.dumps(state))

    repo = Repo()
    for real in (False, True, True):
        engine = DesignStages(provider, repo, "lease", real=real)
        asyncio.run(engine.complete(req, build_messages(req)))
    assert provider.calls == 10
    first = review_inputs(req, provider, real=True)
    assert first["shared"] != review_inputs(req, provider, real=False)["shared"]
    req.messages.append(req.messages[0].model_copy(update={"text": "改为个人预约。", "seq": 8}))
    assert first["shared"] != review_inputs(req, provider, real=True)["shared"]


def test_module_review_advertises_only_locally_valid_evidence():
    from backend.roles.design_stages import DesignStages
    from test_design_stages import Checkpoints

    req = review_request().model_copy(deep=True)
    modules = [dict(id=f"M{i}", name=f"模块{i}") for i in range(4)]
    req.draft.design_context = dict(module_index=modules, requirement_scopes={"FR-02": {"module_ids": ["M0"]}})
    req.draft.content["acceptance_criteria"] = ["全局验收"]
    passed = Completion(json.dumps(dict(draft_id="d2", source_seqs=[7], verdict="PASS",
                                        checks=[], reassessments=[])))
    provider = Fake(*[passed] * 5)

    class Repo(Checkpoints):
        def write_adaptive_draft(self, *args, **kwargs):
            pass

    asyncio.run(DesignStages(provider, Repo(), "lease").complete(req, build_messages(req)))
    seen = set()
    for prompt in provider.prompts:
        data = json.loads(prompt[1]["content"])
        refs = data["_task_constraints"]
        assert data["draft"]["content"]["acceptance_criteria"] == ["全局验收"]
        if ":module:" in data["logical_task_id"]:
            mid = data["logical_task_id"].split(":")[-1]
            expected = {mid, "FR-02"} if mid == "M0" else {mid}
            assert set(refs["review_target_ids"]) == set(refs["quote_refs"]) == expected
            seen.add(mid)
        else:
            assert "acceptance_criteria" in refs["quote_refs"]
            seen.add("global")
    assert seen == {"M0", "M1", "M2", "M3", "global"}


def test_numbered_user_sentence_preserves_exact_source_and_compares_like_events():
    from backend.roles.prompt_builder import ContextProblem, fit_role_prompt

    req = review_request()
    prompt = build_messages(req)
    body = json.loads(prompt[1]["content"])
    anchors = body["_task_constraints"]["user_refs"]
    assert anchors == {"U7-1": "同一时段最多一人成功。", "U7-2": "不能取消别人的预约。"}
    response = ballot(req)
    check = response["checks"][0]
    check.update(user_quote="U7-1", description=dict(scenario="两人抢一个时段", expected="一人成功", actual="两人都成功"))
    out = validate_output(req, json.dumps(response), live_review=True)
    assert "同一时段最多一人成功。" in out.findings[0].description
    assert "两人抢一个时段" in out.findings[0].description
    for invalid in (dict(user_quote="U7-42"), dict(source_seqs=[8]), dict(description="也许存在问题"),
                    dict(description=dict(scenario="同一输入", expected="无效。", actual="无效")),
                    dict(description=dict(scenario="重读", expected="保存失败提示", actual="刷新时恢复"))):
        with pytest.raises(ValueError):
            validate_output(req, json.dumps(dict(response, checks=[dict(check, **invalid)])), live_review=True)
    anchors["U7-1"] = "篡改"
    prompt[1]["content"] = json.dumps(body)
    with pytest.raises(ContextProblem, match="原文编号"):
        fit_role_prompt(req, prompt)


def test_source_anchor_cannot_borrow_another_messages_identical_clause():
    req = task("reviewer", kind="review", draft=frozen(), scribe_contract=1, messages=[
        message(i, role="user", text="同一时段最多一人成功。") for i in (7, 8)])
    reply = ballot(req)
    reply["checks"][0].update(user_quote="U8-1", source_seqs=[7, 8],
                              description=dict(scenario="竞争", expected="一个", actual="两个"))
    with pytest.raises(RoleRuleError, match="本条关联"):
        validate_output(req, json.dumps(reply), live_review=True)


def test_review_budget_and_timeout_have_one_compact_retry_without_changing_legacy():
    from backend.roles.provider import DeepSeekProvider

    req = review_request()
    provider = DeepSeekProvider(api_key="test-only", model="deepseek-chat", max_tokens=8192)
    assert provider.output_budget(req) == 2048
    assert provider.output_budget(review_request(scribe_contract=0)) == 8192
    assert provider.output_budget(req.model_copy(update={"issues": [issue()] * 20})) > 2048
    assert DeepSeekProvider(api_key="test", model="deepseek-chat", max_tokens=512).output_budget(req) == 512
    fake = Fake(ProviderError("timeout", True), Completion(json.dumps(ballot(req))))
    result = asyncio.run(RoleRunner("s", fake, mode="real").run(req))
    assert result.output["verdict"] == "REVISE"
    assert fake.prompts[0] == fake.prompts[1][:2]
    assert "不写可选建议" in fake.prompts[1][-1]["content"]
    assert [a.error for a in result.attempts] == ["timeout", None]


def test_truncated_prefix_never_passes_on_exhausted_retry():
    prefix = '{"draft_id":"d2","verdict":"PASS","source_seqs":[7],"checks":[],"reassessments":[]}'
    fake = Fake(*[ProviderError("output_truncated", usage={"total_tokens": 73}, partial=prefix) for _ in range(2)])
    result = asyncio.run(RoleRunner("s", fake, mode="real").run(review_request()))
    assert result.error == "output_truncated" and result.output is None
    assert len(result.attempts) == 2 and sum(a.usage["total_tokens"] for a in result.attempts) == 146


def test_numbered_delivery_quote_includes_terminator_but_respects_alternatives():
    from backend.roles.review_evidence import whole_clause

    source = "目标平台：Web。交付形式：可部署 Web 应用，单个自包含 index.html。运行环境：离线，Chrome。"
    for line in source.split("。")[:-1]:
        assert whole_clause(line + "。", source)
        assert whole_clause(line, source)
    assert not whole_clause("目标平台：Web。", "以下是备选方案。目标平台：Web。")
    assert not whole_clause("目标平台：Web。", "当前不支持目标平台：Web。")
    assert not whole_clause("交付形式：可部署 Web 应用。", source)


def test_retry_reconsiders_verdict_without_manufacturing_a_blocker():
    req = review_request()
    empty = dict(draft_id=req.draft.id, source_seqs=[7], checks=[], reassessments=[])
    provider = Fake(Completion(json.dumps(dict(empty, verdict="REVISE"))),
                    Completion(json.dumps(dict(empty, verdict="PASS"))))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(req))
    assert result.output["verdict"] == "PASS" and result.attempts[0].error == "invalid_output"
    assert "不能为维持退修结论" in provider.prompts[1][-1]["content"]
    assert "本阶段无需代码" in provider.prompts[0][0]["content"]
