import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.discussions import gap_service as gaps
from backend.discussions.semantic_evidence import UnverifiedConflict, bind_claim, event_pairs, resolve_checks
from backend.roles.provider import Completion, ProviderError


RULE = "写入被完全拒绝时提示“保存失败”，保留当前编辑，若原值未变，刷新恢复原文。"
EXAMPLE = "验收：保存甲后输入乙，模拟写入被拒绝，仍显示乙与错误，恢复读取后刷新显示甲。"
READ = "读回异常时提示“读取失败”，不覆盖存储值。"
IMMEDIATE = "错误发生时，文本框内保留用户输入的未保存内容（乙）。"
RELOAD = "用户刷新页面后，系统重新读取存储，若上一步保存失败且原值未变，显示原值（甲）。"


def projection(*, reload=RELOAD, immediate=IMMEDIATE, source=RULE + EXAMPLE + READ):
    obj = {"id": "R", "title": "本地保存", "description": "", "evidence": [1],
           "acceptance_criteria": [immediate, reload]}
    sources = [{"seq": 1, "text": source}, {"seq": 2, "text": "不得删除用户文件。"}]
    return {"objects": [obj], "sources": sources, "constraints": [], "event_comparisons": event_pairs([obj], sources)}


def claim(**changes):
    fields = dict(object_id="R", quote=EXAMPLE, draft_field="acceptance_criteria/1", basis="opposite")
    return SimpleNamespace(**{**fields, **changes})


def verdict(**changes):
    row = dict(id="C1", relation="same_result", expected="恢复读取后刷新显示甲",
               actual="显示原值（甲）", value="甲", reason="失败的是后一次写入，原值未变，刷新读取已保存的甲。")
    return {**row, **changes}


def decide(data, row, finding=None):
    return resolve_checks({"C1": bind_claim(finding or claim(), data)}, {"decisions": [row]})["C1"]


def test_corroborated_outcomes_do_not_depend_on_literal_names():
    assert decide(projection(), verdict()).agrees
    other = projection(source=(RULE + EXAMPLE).replace("甲", "blue").replace("乙", "red"),
                       reload=RELOAD.replace("甲", "blue"), immediate=IMMEDIATE.replace("乙", "red"))
    row = {k: v.replace("甲", "blue") for k, v in verdict().items()}
    assert decide(other, row, claim(quote=EXAMPLE.replace("甲", "blue").replace("乙", "red"))).agrees


def test_unrelated_conditions_or_ambiguous_trace_cannot_clear_a_finding():
    for data in (projection(reload=RELOAD.replace("原值未变", "原值已改变")),
                 projection(reload=RELOAD.replace("且原值未变", "且并非原值未变")),
                 projection(source=RULE + EXAMPLE + EXAMPLE)):
        with pytest.raises(UnverifiedConflict):
            decide(data, verdict())
    user = "订单已取消时，状态显示已关闭。"
    row = verdict(expected="状态显示已关闭", actual="返回已关闭", value="已关闭", reason="已取消订单状态一致")
    assert decide(projection(source=user, reload="订单已取消时，返回已关闭。"), row, claim(quote=user)).agrees
    with pytest.raises(UnverifiedConflict):
        decide(projection(source=user, reload="订单未取消时，返回已关闭。"), row, claim(quote=user))


@pytest.mark.parametrize("change", [
    {"quote": None}, {"quote": "刷新恢复原文。"}, {"quote": READ}, {"quote": "不得删除用户文件。"},
    {"object_id": "absent"}, {"draft_field": "acceptance_criteria/55"}, {"draft_field": None},
    {"basis": None}, {"basis": "calculation"}, {"basis": "invention"},
])
def test_unrelated_or_incomplete_evidence_is_not_a_conflict_or_a_pass(change):
    with pytest.raises(UnverifiedConflict):
        bind_claim(claim(**change), projection())


def test_other_conflicts_still_need_two_bound_sides():
    user = "其他员工不得取消他人预约。"
    data = projection(source=user)
    data["objects"][0]["title"] = "允许其他员工取消。"
    finding = claim(quote=user, draft_field="title")
    proof = decide(data, verdict(relation="conflict", expected=user, actual="允许其他员工取消。",
                                  value=None, reason="员工权限相反"), finding)
    assert not proof.agrees and user in proof.detail and "允许其他员工取消" in proof.detail
    data["objects"][0]["title"] = user
    with pytest.raises(UnverifiedConflict):
        bind_claim(claim(basis="omission", quote=user, draft_field="title"), data)
    with pytest.raises(UnverifiedConflict):
        bind_claim(finding, data)


@pytest.mark.parametrize("change", [
    {"relation": "uncertain"}, {"id": "C2"}, {"expected": "显示甲"}, {"actual": "显示原值（乙）"},
    {"value": "乙"}, {"value": None}, {"actual": "用户刷新页面后"}, {"relation": "conflict"},
])
def test_unsupported_agreement_is_not_a_pass(change):
    with pytest.raises(UnverifiedConflict):
        decide(projection(), verdict(**change))


@pytest.mark.parametrize("original,changed,value", [
    ("15", "-15", "15"), ("115", "15", "15"), ("甲", "甲", "甲"),
])
def test_matching_suffix_or_negation_is_not_agreement(original, changed, value):
    text = f"保存时，应显示{original}。"
    result = ("不" if original == "甲" else "") + f"显示{changed}。"
    data = projection(source=text, reload="保存时，" + result)
    with pytest.raises(UnverifiedConflict):
        decide(data, verdict(expected=f"应显示{original}", actual=result, value=value),
               claim(quote=text))


def run_semantic(monkeypatch, findings, second=None, data=None):
    from contextlib import nullcontext

    obj = SimpleNamespace(object_id="R", source_seqs=(1,), model_dump=lambda **kw: {"id": "R"})
    index = SimpleNamespace(objects={"R": obj}, links=[])
    session = SimpleNamespace(session_id="s", scribe_contract=1)
    service = SimpleNamespace(model_settings=SimpleNamespace(model="test"))
    draft = SimpleNamespace(draft_id="d", input_version=1, content={"title": "便签"})
    data = data or projection()
    monkeypatch.setattr(gaps, "_risk_selection", lambda *_: ([obj], set()))
    monkeypatch.setattr(gaps, "draft_revision", lambda _: 1)
    sources = [{"seq": row["seq"], "text": "".join(row["sentences"].values())}
               if "sentences" in row else row for row in data["sources"]]
    monkeypatch.setattr(gaps, "_semantic_input", lambda *a, **kw: (
        "product", sources, [{"content": ""}, {"content": json.dumps(data)}], 1000, False))
    monkeypatch.setattr(gaps, "analysis_context", lambda *a, **kw: nullcontext())
    calls = []

    async def model(service, sid, messages, size, **kw):
        calls.append(messages)
        assert len(calls) <= 2 and kw["output_tokens"] == 900 and size <= 12500
        if isinstance(findings, Exception):
            if len(calls) == 1:
                raise findings
            assert "紧凑 JSON" in messages[0]["content"] and messages[1:] == calls[0][1:]
            assert "BAD_PARTIAL" not in str(messages)
            if isinstance(second, Exception):
                raise second
            return Completion(json.dumps({"findings": second}), {"prompt_tokens": 15, "completion_tokens": 10})
        if len(calls) == 1:
            first = findings if isinstance(findings, dict) else {"findings": findings}
            return Completion(json.dumps(first), {"prompt_tokens": 33, "completion_tokens": 22})
        if "错放在 kind" in messages[0]["content"]:
            assert messages[1:] == calls[0][1:] and "前一次保存也失败" not in str(messages)
            assert second is not None
            return Completion(json.dumps({"findings": second}), {"prompt_tokens": 15, "completion_tokens": 10})
        assert second is not None and "前一次保存也失败" not in str(messages)
        assert json.loads(messages[1]["content"])["focus"][0]["quote"] == EXAMPLE
        if isinstance(second, Exception):
            raise second
        return Completion(json.dumps({"decisions": second}), {"prompt_tokens": 15, "completion_tokens": 10})

    monkeypatch.setattr(gaps, "_model_call", model)
    return asyncio.run(gaps._semantic(service, session, draft, "candidate", "handoff_ready",
                                      None, "real", index, True, {}))


def conflict(**changes):
    return dict(kind="CONFLICT", description="模型声称前一次保存也失败。", action="修改要求", **vars(claim(**changes)))


@pytest.mark.parametrize("wrong", [False, True])
def test_semantic_conflict_is_resolved_by_evidence_and_charges_both_calls(monkeypatch, wrong):
    data = projection(reload=RELOAD.replace("甲", "乙") if wrong else RELOAD)
    row = verdict(relation="conflict", actual="显示原值（乙）", value=None, reason="刷新后读回内容不同") if wrong else verdict()
    checks, usage = run_semantic(monkeypatch, [conflict()], [row], data)
    assert usage["semantic_status"] == "complete" and usage["model_calls"] == 2
    assert usage["completion_tokens"] == 32 and usage["prompt_tokens"] == 48
    assert len(checks) == 2 and "前一次保存也失败" not in checks[1].details
    if wrong:
        assert checks[1].rule.rule_id == "semantic.conflict" and checks[1].outcome == "fail"
        assert checks[1].rule.severity == "blocking"
    else:
        assert checks[1].rule.rule_id == "semantic.verified_match" and checks[1].outcome == "pass"


def test_normal_pass_and_incomplete_anchors_never_make_an_extra_call(monkeypatch):
    checks, usage = run_semantic(monkeypatch, [])
    assert usage["semantic_status"] == "complete" and usage["model_calls"] == 1
    checks, usage = run_semantic(monkeypatch, [conflict(basis=None)])
    assert usage["model_calls"] == 1 and usage["semantic_error"] == "semantic_unverified_conflict"
    assert usage["semantic_status"] == "failed" and checks[0].outcome == "pending"


@pytest.mark.parametrize("response", [
    [verdict(), verdict()], [], [verdict(id="C2")], [verdict(relation="uncertain")],
    ProviderError("output_truncated"), TimeoutError(), ProviderError("discussion_budget_exhausted"),
])
def test_unverified_results_block_signoff_and_preserve_accounting(monkeypatch, response):
    from backend.discussions.spec_gaps import incomplete_semantic_check
    checks, usage = run_semantic(monkeypatch, [conflict()], response)
    assert incomplete_semantic_check(SimpleNamespace(**usage))
    assert checks[0].outcome == "pending" and len(checks) == 1
    assert usage["completion_tokens"] >= 22
    assert usage["model_calls"] == (1 if usage["semantic_status"] == "budget_exhausted" else 2)


def test_two_findings_one_independent_pass_no_missing_or_merged_decisions(monkeypatch):
    findings = [conflict(), conflict(draft_field="acceptance_criteria/0", quote=RULE)]
    _, incomplete = run_semantic(monkeypatch, findings, [verdict()])
    assert incomplete["semantic_status"] == "failed"
    data = projection(immediate="写入失败时，清空当前编辑。")
    other = verdict(id="C2", relation="conflict", expected="保留当前编辑", actual="清空当前编辑",
                    reason="错误发生时的保留要求被清空操作违反。", value=None)
    checks, usage = run_semantic(monkeypatch, findings, [other, verdict()], data)
    assert usage["semantic_status"] == "complete" and usage["model_calls"] == 2
    assert [check.outcome for check in checks] == ["pass", "pass", "fail"]


def test_sentence_references_preserve_full_source_and_secondary_nonblocking_location(monkeypatch):
    from backend.discussions.semantic_evidence import numbered_sources
    data = projection()
    sources = numbered_sources(data["sources"])
    assert "".join(sources[0]["sentences"].values()) == RULE + EXAMPLE + READ
    assert sources[0]["sentences"]["U1-2"] == EXAMPLE
    data["sources"] = sources
    suggestion = dict(kind="UNDERSPECIFIED", description="读取提示可补充", action="说明提示位置",
                      object_id="R", quote="U1-3", basis="omission", draft_field="acceptance_criteria/0")
    checks, usage = run_semantic(monkeypatch, [conflict(quote="U1-2"), suggestion], [verdict()], data)
    assert usage["semantic_status"] == "complete" and len(checks) == 3
    assert checks[1].outcome == "pass" and checks[2].rule.severity != "blocking"
    assert READ in checks[2].details and "acceptance_criteria/0" in checks[2].details
    for bad in (conflict(quote="U2-1"), conflict(quote="U1-9"), dict(suggestion, draft_field="unknown")):
        _, usage = run_semantic(monkeypatch, [bad], data=data)
        assert usage["semantic_status"] == "failed" and usage["model_calls"] == 1


def test_declared_rule_may_be_checked_against_its_unique_linked_example():
    assert decide(projection(), verdict(), claim(quote=RULE)).agrees
    with pytest.raises(UnverifiedConflict):
        decide(projection(source=RULE + EXAMPLE + EXAMPLE), verdict(), claim(quote=RULE))


def test_independent_verifier_explicitly_requests_json_for_object_mode():
    data = projection()
    messages, size = gaps.verification_input({"C1": bind_claim(claim(), data)}, data)
    assert "json" in messages[0]["content"].lower()
    assert len(json.dumps(messages, ensure_ascii=False).encode()) == size <= 12500
    assert "example" not in json.loads(messages[1]["content"])["focus"][0]
    assert "模型声称" not in str(messages)


def test_bound_result_pair_replaces_free_form_transcription_but_never_accepts_user_as_draft():
    data = projection()
    finding = claim(quote=RULE)
    messages, _ = gaps.verification_input({"C1": bind_claim(finding, data)}, data)
    assert "JSON" in messages[0]["content"] and "same_result" in messages[0]["content"]
    assert json.loads(messages[1]["content"])["sources"] == data["sources"]
    focus, = json.loads(messages[1]["content"])["focus"]
    assert focus["candidate"] == RELOAD
    assert focus["results"] == {"user": "恢复读取后刷新显示甲", "candidate": "显示原值（甲）"}
    row = dict(id="C1", relation="same_result", reason="保存甲之后写乙失败，原值未变，刷新显示甲。")
    assert decide(data, row, finding).agrees
    # Qwen reproduced the example as the draft text. Do not trust this malformed response.
    wrong_side = dict(row, expected="若原值未变，刷新恢复原文。", actual="恢复读取后刷新显示甲。")
    with pytest.raises(UnverifiedConflict):
        decide(data, wrong_side, finding)
    for unsafe in (projection(reload=RELOAD.replace("甲", "乙")), projection(source=RULE),
                   projection(reload=RELOAD.replace("显示原值", "不显示原值")),
                   projection(reload=RELOAD.replace("原值未变", "原值已变")),
                   projection(source=RULE + EXAMPLE + EXAMPLE)):
        with pytest.raises(UnverifiedConflict):
            decide(unsafe, row, finding)
    for bad in (dict(row, relation="conflict"), dict(row, value="错误"), dict(row, actual="显示原值（甲）")):
        with pytest.raises(UnverifiedConflict):
            decide(data, bad, finding)


def test_single_nested_evidence_pair_preserves_the_same_strict_conflict(monkeypatch):
    from backend.discussions.gap_service import CandidateFinding
    from pydantic import ValidationError

    source = conflict()
    nested = {**source, "evidence": [{"field": source["draft_field"], "basis": source["basis"]}]}
    del nested["draft_field"], nested["basis"]
    assert CandidateFinding.model_validate(nested) == CandidateFinding.model_validate(source)
    for bad in (dict(nested, basis="omission"), dict(nested, evidence=[]),
                dict(nested, evidence=nested["evidence"] * 2),
                dict(nested, evidence=[{"field": "title", "basis": "opposite", "unexpected": "x"}])):
        with pytest.raises(ValidationError):
            CandidateFinding.model_validate(bad)
    checks, usage = run_semantic(monkeypatch, [nested], [verdict()])
    assert usage["model_calls"] == 2 and checks[1].rule.rule_id == "semantic.verified_match"
    invalid = dict(nested, evidence=[{"field": "not_in_projection", "basis": "opposite"}])
    checks, usage = run_semantic(monkeypatch, [invalid])
    assert usage["semantic_status"] == "failed" and checks[0].outcome == "pending"


@pytest.mark.parametrize("strict", [True, False])
def test_semantic_json_mode_has_an_explicit_json_instruction(strict):
    session = SimpleNamespace(messages=[])
    index = SimpleNamespace(objects={}, adjacency={})
    _, _, prompt, _, _ = gaps._semantic_input(session, index, [], set(), strict=strict)
    assert "json" in prompt[0]["content"].lower()


@pytest.mark.parametrize("strict", [True, False])
def test_constraint_context_preserves_text_but_only_sources_provide_user_ids(strict):
    obj = SimpleNamespace(object_id="@development_constraints:constraint:0", protected=True,
                          title="必须离线运行", source_seqs=[1])
    session = SimpleNamespace(messages=[SimpleNamespace(seq=1, replaces_answer_seq=None, substantive=True,
                                                        kind=SimpleNamespace(value="user_input"), text="必须离线运行。")])
    index = SimpleNamespace(objects={obj.object_id: obj}, adjacency={})
    _, _, prompt, _, missing = gaps._semantic_input(session, index, [], set(), strict=strict)
    info = json.loads(prompt[-1]["content"])
    context, = info["constraints"]
    assert not missing and context["text"] == obj.title and context["evidence"] == [1]
    if strict:
        assert "id" not in context and "sources[].sentences" in prompt[0]["content"]
        assert info["sources"][0]["sentences"] == {"U1-1": "必须离线运行。"}
    else:
        assert context["id"] == obj.object_id and info["sources"][0]["text"] == "必须离线运行。"


def test_semantic_context_shares_global_rules_without_promoting_an_example_to_a_user_quote():
    rules = {"goals": ["只接受三位以内数字，原样校验。"], "acceptance_criteria": ["输入空格需报错。"]}
    index = SimpleNamespace(objects={}, adjacency={}, draft=SimpleNamespace(content=rules))
    session = SimpleNamespace(messages=[])
    _, _, rows, size, missing = gaps._semantic_input(session, index, [], set(), strict=True)
    payload = json.loads(rows[1]["content"])
    assert not missing and size <= 12500 and payload["candidate_rules"] == rules
    assert not payload["sources"] and not payload["objects"]
    data = dict(projection(), candidate_rules=rules)
    test_claim = bind_claim(claim(), data)
    verify, _ = gaps.verification_input({"C1": test_claim}, data)
    assert json.loads(verify[1]["content"])["candidate_rules"] == rules
    with pytest.raises(UnverifiedConflict):
        bind_claim(claim(quote=rules["acceptance_criteria"][0]), data)
    index.draft.content = {"goals": ["只允许保留全句。" * 1000]}
    _, _, rows, size, _ = gaps._semantic_input(session, index, [], set(), strict=True)
    assert size <= 12500 and "candidate_rules" not in json.loads(rows[1]["content"])


@pytest.mark.parametrize("second,status", [([], "complete"), ([conflict()], "failed"),
                                            (ProviderError("output_truncated"), "failed")])
def test_truncated_first_pass_retains_all_evidence_two_call_limit_and_usage(monkeypatch, second, status):
    first = ProviderError("output_truncated", usage={"prompt_tokens": 21, "completion_tokens": 900},
                          partial="BAD_PARTIAL")
    checks, usage = run_semantic(monkeypatch, first, second)
    assert usage["model_calls"] == 2 and usage["semantic_status"] == status
    assert usage["completion_tokens"] == (900 if isinstance(second, Exception) else 910)
    assert usage["prompt_tokens"] == (21 if isinstance(second, Exception) else 36)
    assert checks[0].outcome == ("pass" if status == "complete" else "pending")


def test_no_automatic_reload_is_a_failed_step_not_a_trigger_and_unchanged_storage_is_explicit():
    failed = "模拟写入被拒绝场景下，系统显示“保存失败”提示，文本框保留当前输入的未保存内容，页面不自动刷新。"
    reload = "在写入被拒绝且原值未变的场景下，刷新页面后文本框显示原值（即上次成功保存的内容）。"
    data = projection(immediate=failed, reload=reload)
    assert [p["when"] for p in data["event_comparisons"]] == ["failure", "reload"]
    row = dict(id="C1", relation="same_result", reason="拒绝写入，原持久值不变，刷新时恢复上次保存内容。")
    finding = claim(quote=RULE)
    assert decide(data, row, finding).agrees
    for bad in (reload.replace("原值未变", "原值已变"), reload.replace("显示", "不显示"),
                reload.replace("上次成功保存", "当前未保存"), reload.replace("拒绝", "成功")):
        with pytest.raises(UnverifiedConflict):
            decide(projection(immediate=failed, reload=bad), row, finding)
    with pytest.raises(UnverifiedConflict):
        decide(data, dict(row, relation="uncertain"), finding)


def test_error_banner_at_reload_is_a_precondition_and_does_not_prove_storage():
    failure = "模拟写入被拒绝场景，点击保存后界面显示“保存失败”提示，文本框保留用户输入的乙内容。"
    reload = "在显示“保存失败”且内容为乙的状态下刷新页面，文本框恢复为甲（上次成功保存的值）。"
    data = projection(immediate=failure, reload=reload)
    pairs = data["event_comparisons"]
    assert [(p["when"], p["criterion"]) for p in pairs] == [("failure", failure), ("reload", reload)]
    assert "shared_precondition" not in pairs[1]
    with pytest.raises(UnverifiedConflict):
        decide(data, verdict(), claim())
    assert not projection(immediate=failure, reload="保存失败时刷新并再次保存失败。")["event_comparisons"]


def test_semantic_wire_exposes_each_criterion_path_without_guessing_an_array_index():
    from backend.discussions.semantic_evidence import draft_line
    obj = SimpleNamespace(object_id="R", title="输入限制", description="", protected=False,
                          source_seqs=[1], kind="requirement")
    entries = {f"ac{i}": SimpleNamespace(title=txt, protected=False)
               for i, txt in enumerate(("输入整数。", "输入含空格时，提示无效。"))}
    links = [(key, SimpleNamespace(relation="acceptance", source_id="R")) for key in entries]
    index = SimpleNamespace(objects={"R": obj, **entries}, adjacency={"R": links})
    session = SimpleNamespace(messages=[SimpleNamespace(seq=1, replaces_answer_seq=None, substantive=True,
                                kind=SimpleNamespace(value="user_input"), text="仅接收数字，不去空格。")])
    for strict in (True, False):
        _, _, msg, size, missing = gaps._semantic_input(session, index, [obj], set(), strict=strict)
        row, = json.loads(msg[1]["content"])["objects"]
        assert not missing and size <= 12500
        assert ("acceptance_criteria/1" in row) is strict
        assert draft_line(row, "acceptance_criteria/1") == entries["ac1"].title
        with pytest.raises(UnverifiedConflict):
            draft_line(row, "acceptance_criteria")
        with pytest.raises(UnverifiedConflict):
            draft_line(row, "acceptance_criteria/2")


def test_singleton_quote_still_requires_a_real_cited_sentence(monkeypatch):
    from backend.roles.review_evidence import numbered_sources
    data = projection()
    data["sources"] = numbered_sources(data["sources"])
    _, ok = run_semantic(monkeypatch, [conflict(quote=["U1-2"])], [verdict()], data)
    assert ok["semantic_status"] == "complete" and ok["model_calls"] == 2
    for refs in (["U2-1"], ["U1-2", "U1-3"], [], ["U1-99"]):
        _, failed = run_semantic(monkeypatch, [conflict(quote=refs)], data=data)
        assert failed["semantic_status"] == "failed"


def test_raw_grammar_comparison_preserves_literals_and_never_decides_the_finding():
    from backend.discussions.semantic_evidence import input_comparisons

    user = {"text": "只接受可选负号和1至3位半角数字，允许前导零，不去空格。", "seq": 1}
    obj = dict(id="a", evidence=[1], title="输入", description="",
               acceptance_criteria=["输入包含空格（如 1 0）时视为无效。", "含空格（如' 5'或'5 '）时判为有效。"])
    entries = input_comparisons([user], [obj])
    assert [e["raw_samples"] for e in entries] == [["1 0"], [" 5", "5 "]]
    assert all(not e["is_ascii_digit"] and not e["is_minus"] and "verdict" not in e for e in entries)
    assert all("accepted_by_source" not in e for e in entries)
    assert not input_comparisons([user], [dict(obj, evidence=[3])])
    assert not input_comparisons([user, {"text": "允许前导空格。", "seq": 2}], [obj])
    assert not input_comparisons([{"text": "接收文本，保留原始空格。", "seq": 1}], [obj])


DOMAIN = "一个文本框和提交按钮，点击时只接受 -25 到 120 的十进制整数，格式为可选半角负号和1至4位半角数字，允许前导零，不去空格。"
VALIDATION = "提供文本框和提交按钮，点击时校验输入为 -25 至 120 的十进制整数，格式为可选半角负号和 1 至 4 位半角数字，允许前导零，不去空格。"
EQUAL = {"id": "C1", "relation": "same_result", "reason": "提交时字符、范围、空格与前导零的约束一致。"}


def _domain_projection(line=VALIDATION):
    data = projection(source=DOMAIN)
    data["sources"] = data["sources"][:1]
    data["objects"][0].update(title=line, acceptance_criteria=["空串提示错误。"])
    return data, claim(quote=DOMAIN, draft_field="title", basis="omission")


def test_compact_predicate_proof_requires_independent_agreement():
    from backend.discussions.semantic_evidence import input_comparisons, verification_input

    data, item = _domain_projection()
    assert not input_comparisons(data["sources"], data["objects"])
    bound = bind_claim(item, data)
    messages, size = verification_input({"C1": bound}, data)
    assert json.loads(messages[1]["content"])["focus"][0]["results"] == {"user": DOMAIN, "candidate": VALIDATION}
    assert decide(data, EQUAL, item).agrees and size <= 12500
    for relation in ("uncertain", "conflict"):
        with pytest.raises(UnverifiedConflict):
            decide(data, dict(EQUAL, relation=relation), item)
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, claim(quote=DOMAIN, draft_field="acceptance_criteria/0", basis="omission"))


@pytest.mark.parametrize("before,after", [
    ("-25", "25"), ("120", "12 0"), ("4 位", "3 位"), ("点击时", "提交时"),
    ("提交按钮", "取消按钮"), ("不去空格", "去空格"), ("允许前导零", "不允许前导零"),
    ("可选半角负号", "必填半角负号"), ("半角数字", "全角数字"), ("。", "，但空格也有效。"),
])
def test_compact_answer_never_clears_a_changed_input_rule(before, after):
    data, item = _domain_projection(VALIDATION.replace(before, after))
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)


@pytest.mark.parametrize("conflict", ["自动去除首尾空格。", "范围 -25 至 220。", "允许前导空格。", "禁止前导零。"])
def test_compact_answer_cannot_overrule_competing_constraints(conflict):
    data, item = _domain_projection()
    data["constraints"] = [{"text": conflict}]
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)


def test_input_character_semantics_are_shared_but_never_supply_a_verdict():
    from backend.discussions.semantic_evidence import input_principle, verification_input

    data, item = _domain_projection()
    note = input_principle(data["sources"])
    assert "U+0020" in note and "U+0030" in note and DOMAIN not in note
    msgs, _ = verification_input({"C1": bind_claim(item, data)}, data)
    assert note in msgs[0]["content"]
    assert not input_principle([*data["sources"], {"seq": 2, "text": "允许前导空格。"}])
    assert not input_principle([{"seq": 1, "text": "请输入文本，不去空格。"}])
    opposite, item = _domain_projection(VALIDATION.replace("不去空格", "允许前导空格"))
    with pytest.raises(UnverifiedConflict):
        decide(opposite, EQUAL, item)


def test_indexed_omission_can_request_a_fresh_review_but_never_erase_a_conflict(monkeypatch):
    from backend.discussions.semantic_evidence import clause_index, numbered_sources
    data, _ = _domain_projection()
    data["sources"] = numbered_sources(data["sources"])
    index = clause_index(data["sources"], data["objects"])
    assert len(index) == 1 and index[0]["quote"] == "U1-1" and index[0]["draft_field"] == "title"
    wrong, _ = _domain_projection(VALIDATION.replace("-25", "-20"))
    assert not clause_index(data["sources"], wrong["objects"])
    misplaced = dict(conflict(quote="U1-1", basis="omission", draft_field="acceptance_criteria/0"), kind="OMISSION")
    del misplaced["action"]
    _, usage = run_semantic(monkeypatch, [misplaced], data=data)
    assert usage["semantic_status"] == "failed" and usage["model_calls"] == 1
    data["clause_index"] = index
    _, usage = run_semantic(monkeypatch, [misplaced], [], data)
    assert usage["semantic_status"] == "complete" and usage["model_calls"] == 2
    assert usage["prompt_tokens"] == 48 and usage["completion_tokens"] == 32
    valid = conflict(quote="U1-1", basis="omission", draft_field="title")
    for second in ([misplaced], [valid]):
        _, usage = run_semantic(monkeypatch, [misplaced], second, data)
        assert usage["semantic_status"] == "failed" and usage["model_calls"] == 2
    for first in ([misplaced, valid], [dict(misplaced, quote="U3-4")], [dict(misplaced, draft_field="missing")]):
        _, usage = run_semantic(monkeypatch, first, data=data)
        assert usage["semantic_status"] == "failed" and usage["model_calls"] == 1


def test_padded_literal_requires_its_own_rule_error_and_independent_agreement():
    from backend.discussions.semantic_evidence import input_comparisons
    data, _ = _domain_projection(VALIDATION.replace("校验输入为", "校验输入是否为"))
    data["sources"][0]["text"] += "输入空、a、x 均清空结果并显示“格式错误”。"
    item = claim(quote=DOMAIN, draft_field="acceptance_criteria/0", basis="opposite")
    line = "输入含空格（如' 9 '）直接判定无效并显示“格式错误”。"
    obj = data["objects"][0]
    obj["acceptance_criteria"] = [line]
    anchors = input_comparisons(data["sources"], [obj])
    assert anchors[0]["raw_samples"] == [" 9 "]
    assert decide(data, EQUAL, item).agrees
    for changed in (line.replace(" 9 ", "9"), line.replace("无效", "有效"), line.replace("格式错误", "已接受"),
                    line.replace("直接", "不直接"), line + "但是允许首尾空格。"):
        obj["acceptance_criteria"] = [changed]
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    obj["acceptance_criteria"] = [line]
    obj["title"] = obj["title"].replace("-25", "-26")
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)


def test_omission_rebuttal_needs_complete_consecutive_acceptance_and_matching_local_result():
    source = "验收：输入 2 显示 6，4 显示 12，空、bad、9.1、99 均清空结果并显示“格式错误”，再次成功清除提示。"
    item = claim(quote=source, draft_field="acceptance_criteria/0", basis="omission")
    data = projection(source=source)
    data["sources"] = data["sources"][:1]
    local = "输入空字符串、bad、9.1 或 99 时清空结果并显示“格式错误”。"
    data["objects"][0]["acceptance_criteria"] = [local]
    first = "输入 2 显示 6，4 显示 12。"
    last = "输入空、bad、9.1、99 均清空结果并显示“格式错误”，再次成功清除提示。"
    data["candidate_rules"] = {"acceptance_criteria": [first, last]}
    assert decide(data, EQUAL, item).agrees
    with pytest.raises(UnverifiedConflict):
        decide(data, dict(EQUAL, relation="uncertain"), item)
    for entries in ([last], [last, first], [first, "例外。", last], [first, last.replace("99", "9")],
                    [first.replace("12", "11"), last], [first, last.replace("清除", "不清除")]):
        data["candidate_rules"]["acceptance_criteria"] = entries
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    data["candidate_rules"]["acceptance_criteria"] = [first, last]
    for changed in (local.replace("错误", "成功"), local.replace("9.1", "91"), local.replace("清空", "保留")):
        data["objects"][0]["acceptance_criteria"] = [changed]
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)


def test_classified_literals_are_recomputed_even_when_model_reports_no_defect(monkeypatch):
    from backend.discussions.semantic_evidence import input_checks

    data, _ = _domain_projection()
    obj = data["objects"][0]
    positive = "输入 '0'、'-25'、'120'、'0005' 视为有效并进入计算。"
    negative = """输入 'abc'、'1.5'、'121'、'-26'、'00005'、'+5'、空字符串或含空格（如' 10'）视为无效。"""
    obj["acceptance_criteria"] = [positive, negative]
    item = claim(quote=DOMAIN, draft_field="acceptance_criteria/1", basis="omission")
    checks, = input_checks(data["sources"], [obj])
    valid, invalid = checks["examples"]
    assert valid["computed"] == dict.fromkeys(["0", "-25", "120", "0005"], True)
    assert invalid["computed"] == dict.fromkeys(["abc", "1.5", "121", "-26", "00005", "+5", "", " 10"], False)
    assert decide(data, EQUAL, item).agrees
    with pytest.raises(UnverifiedConflict):
        decide(data, dict(EQUAL, relation="uncertain"), item)
    _, usage = run_semantic(monkeypatch, [], data=data)
    assert usage["semantic_status"] == "complete" and usage["model_calls"] == 1
    # Neither stale projected examples nor an empty ballot can override the raw evidence.
    data["input_checks"] = [checks]
    for wrong in (negative.replace("121", "120"), negative.replace("无效", "有效"), negative.replace("00005", "0005")):
        obj["acceptance_criteria"] = [positive, wrong]
        _, usage = run_semantic(monkeypatch, [], data=data)
        assert usage["semantic_status"] == "failed"
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    for unknown in (negative.replace("abc", "甲"), negative.replace(" 10", "10"), negative + "但允许空格。",
                    negative.replace("空字符串", "其他"), negative.replace("无效", "无效并进入计算")):
        obj["acceptance_criteria"] = [positive, unknown]
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    obj["acceptance_criteria"] = [positive.replace("-25", "-26"), negative]
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)
    assert not input_checks(data["sources"], [dict(obj, evidence=[2])])
    assert not input_checks(data["sources"], [dict(obj, title=VALIDATION.replace("-25", "-26"))])


def test_closed_input_tasks_compare_before_reporting_and_keep_both_sources():
    obj = SimpleNamespace(object_id="R", title=VALIDATION.replace("和提交", "与提交"), description="", protected=False,
                          source_seqs=[1], kind="requirement")
    index = SimpleNamespace(objects={"R": obj}, adjacency={"R": []})
    msg = SimpleNamespace(seq=1, replaces_answer_seq=None, substantive=True,
                          kind=SimpleNamespace(value="user_input"), text=DOMAIN)
    session = SimpleNamespace(messages=[msg])
    for strict in (True, False):
        _, _, rows, size, missing = gaps._semantic_input(session, index, [obj], set(), strict=strict)
        body = json.loads(rows[1]["content"])
        assert ("input_checks" in body) is strict
        assert not missing and size <= 12500
        if strict:
            assert body["audit_objects"] == ["R"]
            check, = body["input_checks"]
            assert check["range"] == [-25, 120] and check["digits"] == [1, 4]
            assert check["trim"] is False and check["leading_zero_counts"] is True
            assert body["clause_index"][0]["draft_field"] == "title"
            assert body["sources"][0]["sentences"]["U1-1"] == DOMAIN
            assert "computed" in rows[0]["content"] and "findings" in rows[0]["content"]
            assert '"draft_field":' in rows[0]["content"] and '"basis":"opposite"' in rows[0]["content"]
    msg.text = "自由输入文本，保留空格。"
    _, _, rows, *_ = gaps._semantic_input(session, index, [obj], set(), strict=True)
    assert "input_checks" not in json.loads(rows[1]["content"])


def test_click_and_error_examples_require_the_same_action_rule_and_explicit_error():
    from backend.discussions.semantic_evidence import input_checks

    title = ("点击提交按钮时，仅接受 -25 到 120 的十进制整数，格式为可选半角负号和 1 至 4 位半角数字，"
             "允许前导零，不去空格；若输入包含空格、非整数、超出范围或为空，则判定为无效。")
    data, _ = _domain_projection(title)
    data["sources"][0]["text"] += "验收：空、x、1.1、121 均清空结果并显示“错误”。"
    line = "输入空值、'x'、'1.1'、'121' 或包含任何空格（如' 5'或'5 '）点击时，清空结果显示区域并显示“错误”。"
    obj = data["objects"][0]
    obj["acceptance_criteria"] = [line]
    data["objects"].append(dict(id="M", title="校验模块", evidence=[1],
                                description="保留空格（空格视为非法字符），不先 trim 空格。若输入包含空格，则判定为无效。"))
    data["candidate_rules"] = {"goals": ["对无效输入（非整数、越界、含空格等）进行拦截。"],
                               "acceptance_criteria": ["输入空、x、1.1、121 或含空格均清空结果并显示“错误”。"]}
    item = claim(quote=DOMAIN, draft_field="acceptance_criteria/0")
    assert decide(data, EQUAL, item).agrees
    audit, = input_checks(data["sources"], data["objects"])
    assert audit["examples"][0]["computed"] == dict.fromkeys(["", "x", "1.1", "121", " 5", "5 "], False)
    for changed in (line.replace("121", "120"), line.replace("5 '", "5'"), line.replace("错误", "成功"),
                    line.replace("点击", "提交"), line.replace("清空", "不清空"), line + "不提示错误。"):
        obj["acceptance_criteria"] = [changed]
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    obj["acceptance_criteria"] = [line]
    for wrong in (title.replace("提交按钮", "取消按钮"), title.replace("点击", "提交"), title.replace("-25", "25"),
                  title.replace("无效", "有效"), title.replace("4 位", "3 位")):
        obj["title"] = wrong
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    obj["title"] = title
    rules = data["candidate_rules"]["acceptance_criteria"]
    rules[0] = rules[0].replace("错误", "通过")
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)
    rules[0] = rules[0].replace("通过", "错误")
    data["constraints"] = [{"text": "允许前导空格。"}]
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)


def test_object_audit_requires_full_coverage_and_verifiable_findings(monkeypatch):
    data, _ = _domain_projection()
    data["audit_objects"] = ["R"]
    ballot = {"checks": {"R": "match"}, "findings": []}
    checks, usage = run_semantic(monkeypatch, ballot, data=data)
    assert usage["semantic_status"] == "complete" and usage["model_calls"] == 1
    assert checks[0].outcome == "pass"
    wrong = conflict(quote=DOMAIN, draft_field="goals")
    for invalid in (dict(findings=[]), dict(ballot, checks={}), dict(ballot, checks={"R": "uncertain"}),
                    dict(ballot, checks={"R": "issue"}), dict(ballot, checks={"R": "match", "bad": "match"}),
                    dict(ballot, findings=[wrong]), dict(checks={"R": "issue"}, findings=[wrong])):
        checks, usage = run_semantic(monkeypatch, invalid, data=data)
        assert usage["semantic_status"] == "failed" and checks[0].outcome == "pending"
    advisory = dict(object_id="R", kind="AMBIGUOUS", description="需区分编辑与提交", action="补充约定")
    checks, usage = run_semantic(monkeypatch, dict(checks={"R": "issue"}, findings=[advisory]), data=data)
    assert usage["semantic_status"] == "complete" and checks[1].rule.rule_id == "semantic.ambiguous"


def test_reload_explicit_storage_and_editor_must_match_the_linked_scenario():
    reload = "用户刷新页面，因原存储值未变（仍为甲），输入框恢复显示甲。"
    finding = claim(quote=RULE)
    equal = dict(EQUAL, reason="失败后编辑框先显示乙，原值为甲，刷新恢复甲。")
    data = projection(reload=reload)
    assert decide(data, equal, finding).agrees
    renamed = projection(reload=reload.replace("甲", "blue"), immediate=IMMEDIATE.replace("乙", "red"),
                         source=(RULE + EXAMPLE).replace("甲", "blue").replace("乙", "red"))
    assert decide(renamed, dict(equal, reason="刷新时读到已保存的 blue。"), finding).agrees
    with pytest.raises(UnverifiedConflict):
        decide(projection(reload=reload, immediate=IMMEDIATE.replace("乙", "甲")), equal, finding)
    for changed in (reload.replace("原存储值", "原编辑值"), reload.replace("未变", "已变"),
                    reload.replace("仍为甲", "仍为乙"), reload.replace("显示甲", "显示乙"),
                    reload.replace("恢复显示", "不恢复显示"), reload.replace("刷新", "未刷新")):
        with pytest.raises(UnverifiedConflict):
            decide(projection(reload=changed), equal, finding)
    for source in (RULE, RULE + EXAMPLE + EXAMPLE, RULE + EXAMPLE.replace("保存甲", "保存丙"),
                   RULE + EXAMPLE.replace("刷新显示甲", "刷新显示乙")):
        with pytest.raises(UnverifiedConflict):
            decide(projection(reload=reload, source=source), equal, finding)
    with pytest.raises(UnverifiedConflict):
        decide(data, dict(equal, relation="uncertain"), finding)


@pytest.mark.parametrize("strict", [True, False])
def test_explicit_acceptance_separates_shared_state_from_view_refresh(strict):
    obj = SimpleNamespace(object_id="R", title="取消成功后释放时段。", description="", protected=False,
                          source_seqs=[1], kind="requirement")
    index = SimpleNamespace(objects={"R": obj}, adjacency={"R": []})
    msg = SimpleNamespace(seq=1, replaces_answer_seq=None, substantive=True,
                          kind=SimpleNamespace(value="user_input"),
                          text="员工预约。验收：取消后释放时段，刷新显示当时最新状态。")
    session = SimpleNamespace(messages=[msg])
    _, _, rows, size, missing = gaps._semantic_input(session, index, [obj], set(), strict=strict)
    body = json.loads(rows[1]["content"])
    assert not missing and size <= 12500
    assert ("audit_objects" in body) is strict
    if strict:
        assert body["audit_objects"] == ["R"] and "主动推送" in rows[0]["content"]
        assert body["sources"][0]["sentences"]["U1-2"] == "验收：取消后释放时段，刷新显示当时最新状态。"
        assert "主动推送" not in str(body)


def test_second_reader_sees_other_requirements_defining_the_module_behavior():
    data, _ = _domain_projection()
    module = {"id": "M", "title": "输入模块", "description": "保留空格，校验原始输入。", "evidence": [1]}
    data["objects"].append(module)
    item = claim(object_id="M", draft_field="description", quote=DOMAIN)
    rows, size = gaps.verification_input({"C1": bind_claim(item, data)}, data)
    assert size <= 12500
    payload = json.loads(rows[1]["content"])
    assert payload["objects"] == data["objects"]
    assert "保留空格" in rows[0]["content"] and "不去空格" in rows[0]["content"]
    assert payload["focus"][0]["candidate"] == module["description"]
    # A related rule is context, not sufficient proof of any particular module claim.
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)
    module["description"] = "主动去除首尾空格再判断格式。"
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)


def test_edit_and_persisted_examples_require_the_same_order_and_error():
    failed = "模拟写入被拒绝场景，系统显示“保存失败”提示，文本框保留用户输入的乙内容，页面不自动刷新。"
    later = "在写入被拒绝且保留编辑乙的状态下，用户手动刷新页面，系统读取原存储值甲，文本框显示甲。"
    criterion = EXAMPLE.replace("验收：", "验收场景：")
    item = claim(quote=RULE, draft_field="acceptance_criteria/0")
    same = dict(EQUAL, reason="失败时保留编辑，刷新后显示保存值。")

    def trace(now=failed, refresh=later, witness=criterion, source=RULE + EXAMPLE):
        data = projection(immediate=now, reload=refresh, source=source)
        data["candidate_rules"] = {"acceptance_criteria": [witness]}
        return data

    assert decide(trace(), same, item).agrees
    assert decide(trace(), same, claim(quote=RULE)).agrees
    remap = str.maketrans({"甲": "old", "乙": "new"})
    assert decide(trace(*(s.translate(remap) for s in (failed, later, criterion, RULE + EXAMPLE))), same, item).agrees
    with pytest.raises(UnverifiedConflict):
        decide(trace(), dict(same, relation="uncertain"), item)
    for data in (trace(now=failed.replace("乙", "甲")), trace(now=failed.replace("保存失败", "写入失败")),
                 trace(now=failed.replace("不自动", "自动")), trace(refresh=later.replace("甲", "乙")),
                 trace(refresh=later.replace("编辑乙", "编辑甲")), trace(witness=criterion.replace("乙", "甲")),
                 trace(source=RULE), trace(source=RULE + EXAMPLE + EXAMPLE)):
        with pytest.raises(UnverifiedConflict):
            decide(data, same, item)


def test_validation_examples_keep_literal_spaces_even_when_a_finding_says_calculation(monkeypatch):
    from backend.discussions.semantic_evidence import input_checks
    title = "点击提交按钮时校验输入：仅接受 -25 到 120 的十进制整数，格式为可选半角负号和 1 至 4 位半角数字，允许前导零，不去空格。"
    data, _ = _domain_projection(title)
    obj = data["objects"][0]
    line = "输入 ' 5 '（含前后空格）不通过校验（不去空格）。"
    obj["acceptance_criteria"] = [line, "输入 '007' 通过校验。", "输入空字符串不通过校验。"]
    inspection, = input_checks(data["sources"], [obj])
    assert [row["computed"] for row in inspection["examples"]] == [{" 5 ": False}, {"007": True}, {"": False}]
    item = claim(quote=DOMAIN, draft_field="acceptance_criteria/0", basis="calculation")
    assert decide(data, EQUAL, item).agrees
    with pytest.raises(UnverifiedConflict):
        decide(data, dict(EQUAL, relation="uncertain"), item)
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, claim(quote=DOMAIN, draft_field="title", basis="calculation"))
    for edited in (line.replace("不通过", "通过"), line.replace(" 5 ", "5"),
                   line.replace("不去", "先去"), line + "忽略首尾空格。", "输入 '121' 通过校验。"):
        obj["acceptance_criteria"][0] = edited
        with pytest.raises(UnverifiedConflict):
            decide(data, EQUAL, item)
    obj["acceptance_criteria"] = [line, "输入 ' 4 ' 通过校验。"]
    with pytest.raises(UnverifiedConflict):
        decide(data, EQUAL, item)
    _, usage = run_semantic(monkeypatch, [], data=data)
    assert usage["semantic_status"] == "failed"


def test_critic_must_recheck_a_leading_zero_choice_only_with_a_complete_user_rule():
    from backend.discussions.semantic_evidence import settled_integer_choice

    question = "输入'007'时，系统应将其解析为整数7并显示结果，还是因包含前导零而判定为无效输入？"
    assert settled_integer_choice({1: DOMAIN}, question)
    assert settled_integer_choice({1: DOMAIN}, question.replace("007", "0007"))
    assert not settled_integer_choice({1: DOMAIN}, question.replace("007'", "007"))
    assert not settled_integer_choice({1: DOMAIN}, question.replace("007", "00007"))
    assert not settled_integer_choice({1: DOMAIN}, question.replace("007", "0130"))
    assert not settled_integer_choice({1: DOMAIN}, question.replace("解析为整数7", "解析为整数9"))
    assert not settled_integer_choice({1: DOMAIN}, "允许前导零时，是否记录原始输入？")
    assert not settled_integer_choice({1: DOMAIN, 2: "改为不使用前导零。"}, question)
    assert not settled_integer_choice({1: DOMAIN.replace("允许前导零", "禁止前导零")}, question)
    assert not settled_integer_choice({1: DOMAIN}, question + "有何权限要求？")


def test_critic_leading_zero_diagnostic_does_not_answer_unsettled_questions():
    from backend.roles.contracts import RoleRequest, RoleRuleError, validate_output
    task = RoleRequest.model_validate(dict(
        role="critic", kind="challenge", logical_task_id="challenge", session_id="s", input_version=1,
        user_input=DOMAIN, allowed_roles=["product"], topic_id="test", scribe_contract=1,
        messages=[dict(seq=1, role="user", text=DOMAIN, session_id="s", input_version=1)]))
    issue = dict(description="前导零是否有效？", verification="检查输入结果", severity="major", owner_role="product",
                 source_seqs=[1], divergence="value", user_decision_scope="mandatory_constraint",
                 user_question="输入‘003’时，应解析为整数3，还是因前导零判定为无效输入？")
    raw = json.dumps(dict(text="核对格式", source_seqs=[1], no_new_issues=False, objections=[issue]))
    with pytest.raises(RoleRuleError, match="前导零是数字"):
        validate_output(task, raw)
    assert validate_output(task.model_copy(update={"scribe_contract": 0}), raw).objections
    assert validate_output(task, raw.replace("003", "00003")).objections


def test_split_steps_keep_the_complete_global_example_visible_to_both_readers():
    from backend.discussions.semantic_evidence import verification_input
    now, refresh = EXAMPLE.rstrip("。").rsplit("，", 1)
    data = projection(immediate=now.replace("验收：", "验收场景：") + "。", reload="输入未保存内容后刷新仍显示已保存的内容。")
    data["objects"].append({"id": "B", "evidence": [1], "title": "刷新", "description": "",
                            "acceptance_criteria": [refresh + "。"]})
    data["candidate_rules"] = {"acceptance_criteria": [EXAMPLE.replace("验收：", "验收流程：")]}
    data["event_comparisons"] = event_pairs(data["objects"], data["sources"])
    issue = claim(quote=RULE, draft_field="acceptance_criteria/0")
    bound = bind_claim(issue, data)
    rows, size = verification_input({"C1": bound}, data)
    body = json.loads(rows[1]["content"])
    assert size <= 12500 and "原值未变" in rows[0]["content"]
    assert body["objects"][1]["acceptance_criteria"] == [refresh + "。"]
    assert body["candidate_rules"] == data["candidate_rules"]
    assert body["focus"][0]["related_scenario"] == EXAMPLE.rstrip("。")
    with pytest.raises(UnverifiedConflict):
        decide(data, dict(EQUAL, relation="uncertain"), issue)
    data["candidate_rules"]["acceptance_criteria"] = [EXAMPLE.replace("刷新显示甲", "刷新显示乙")]
    rows, _ = verification_input({"C1": bind_claim(issue, data)}, data)
    assert "related_scenario" not in json.loads(rows[1]["content"])["focus"][0]


def test_source_computation_preserves_original_spaces_and_never_endorses_candidate():
    from backend.discussions.semantic_evidence import input_comparisons

    obj = dict(id="a", evidence=[1], title="输入", description="",
               acceptance_criteria=["输入 ' 05'（含首尾空格）、空字符串被判定为无效。",
                                    "输入 '05 '（含空格）时视为有效。"])
    a, b = input_comparisons([{"seq": 1, "text": DOMAIN}], [obj])
    assert a["accepted_by_source"] == {" 05": False}
    assert b["accepted_by_source"] == {"05 ": False}
    assert "verdict" not in a and "verdict" not in b
    changed = [{"seq": 1, "text": DOMAIN}, {"seq": 2, "text": "另一个控件独立校验。"}]
    assert all("accepted_by_source" not in e for e in input_comparisons(changed, [obj]))
