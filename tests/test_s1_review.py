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
