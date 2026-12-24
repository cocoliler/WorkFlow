"""Redacted role snapshots. Do not count the manually recovered run as automatic."""
import json
from pathlib import Path

import pytest

from discussion_orchestration.review_validation import contains_criterion, requested_criterion
from spec_handoff.draft import DraftSpec
from spec_handoff.numeric_examples import numeric_findings

CASE = json.loads(Path(__file__).with_name("fixtures").joinpath("s1_shipping.json").read_text("utf-8"))
VERSIONS = CASE["revisions"]


def test_shipping_reference_and_counterexamples():
    assert len(VERSIONS) == 6
    assert all(len(row["requirements"]) == 1 for row in VERSIONS.values())
    with pytest.raises(json.JSONDecodeError):
        json.loads(VERSIONS["1"]["acceptance_criteria"][1].split("返回 ")[-1])
    assert json.loads(VERSIONS["2"]["acceptance_criteria"][1].split("返回 ")[-1]) == {
        "state": {}, "result": {"fee": 12}
    }
    assert not list(numeric_findings(DraftSpec.parse(VERSIONS["6"])))
    clause = requested_criterion(CASE["verification"])
    assert contains_criterion([clause], clause)
    assert not contains_criterion(VERSIONS["3"]["acceptance_criteria"], clause)
    # Baseline a062d18 also rejects v4 even though all six clauses are present.
    split = VERSIONS["4"]["acceptance_criteria"]
    assert contains_criterion(split, clause)
    assert not contains_criterion([*split[1:], split[0]], clause)
    for i in range(len(split)):
        assert not contains_criterion(split[:i] + split[i+1:], clause)
    assert not contains_criterion([s.replace("66", "65") for s in split], clause)
    assert not contains_criterion([s.replace("仅含", "不含") for s in split], clause)


@pytest.mark.parametrize("left,right", [
    ("限 10 人", "限 20 人"), ("只允许本人查看", "所有人可以查看"), ("保留记录", "不保留记录"),
])
def test_unsafe_combinations_cannot_be_accepted_by_vote(left, right):
    from types import SimpleNamespace
    from backend.initial_drafts.collaboration import business_conflicts, joint_writes
    suggestions = [SimpleNamespace(target_id="m", operation="update", proposed_change=t,
                                   requires_user_confirmation=False, severity="advisory") for t in (left, right)]
    assert business_conflicts(suggestions) == {"m"}
    assert not joint_writes(suggestions, {})


def test_shipping_formula_and_missing_independent_conditions():
    from copy import deepcopy
    for section in ("top", "detail"):
        doc = deepcopy(VERSIONS["6"])
        entries = doc if section == "top" else doc["requirements"][0]
        entries["acceptance_criteria"] = [s.replace("66", "65") for s in entries["acceptance_criteria"]]
        findings = list(numeric_findings(DraftSpec.parse(doc)))
        assert len(findings) == 1
        assert "66" in findings[0].message
    for bad in ("A。B", "A；C。"):
        assert not contains_criterion(["A", "B。"], bad + "其它规则")


def test_open_blocker_requires_this_target_in_this_revision():
    from backend.roles.contracts import RoleRequest, RoleRuleError, validate_output
    from test_role_contracts import frozen, message
    base = frozen()
    base["content"] = {**base["content"], **VERSIONS["2"]}
    base["source_map"] = {"REQ_01": [7]}
    req = RoleRequest(session_id="s", logical_task_id="review", role="reviewer", topic_id="t", kind="review",
                      input_version=2, user_input=CASE["idea"], messages=[message(role="user", text=CASE["idea"])],
                      scribe_contract=1, draft=base)
    finding = dict(issue_id="R", description="需核对结构", target_item="acceptance_criteria", severity="blocking",
                   owner_role="product", source_seqs=[7], closure_condition="核对示例")
    review = dict(text="独立检查", draft_id="d2", source_seqs=[7], verdict="REVISE", questions=[],
                  new_findings=[finding], reassessments=[])
    for stale in (None, VERSIONS["1"]["acceptance_criteria"][1], VERSIONS["2"]["acceptance_criteria"][1][:-1]):
        finding["current_quote"] = stale
        with pytest.raises(RoleRuleError, match="current_quote"):
            validate_output(req, json.dumps(review))
    finding["current_quote"] = VERSIONS["2"]["acceptance_criteria"][1]
    from backend.roles.contracts import PriorIssue
    previous = PriorIssue.model_validate({k: v for k, v in finding.items() if k != "status"})
    assert "current_quote" not in previous.model_dump(mode="json")
    assert validate_output(req, json.dumps(review)).findings[0].issue_id == "R"
    from backend.roles.contracts import build_messages
    refs = json.loads(build_messages(req)[1]["content"])["_task_constraints"]["quote_refs"]
    finding["current_quote"] = refs["acceptance_criteria"]["1"]
    assert validate_output(req, json.dumps(review)).findings[0].current_quote == VERSIONS["2"]["acceptance_criteria"][1]
    followup = req.model_copy(update={"issues": [previous]})
    assert validate_output(followup, json.dumps(review)).findings[0].current_quote == VERSIONS["2"]["acceptance_criteria"][1]
    for wrong in (refs["REQ_01"]["text"], "Q-invalid"):
        finding["current_quote"] = wrong
        with pytest.raises(RoleRuleError, match="current_quote"):
            validate_output(req, json.dumps(review))
    finding["current_quote"] = refs["acceptance_criteria"]["1"]
    req.draft.id = review["draft_id"] = "new-revision"
    with pytest.raises(RoleRuleError, match="current_quote"):
        validate_output(req, json.dumps(review))


@pytest.mark.parametrize("contract,budget,success", [(1, 2, True), (1, 1, False), (0, 2, False)])
def test_truncated_review_stays_on_the_same_snapshot_and_has_one_retry(contract, budget, success):
    import asyncio
    from backend.roles.contracts import RoleRequest
    from backend.roles.provider import Completion, ProviderError
    from backend.roles.runner import RoleRunner
    from test_role_contracts import frozen, message
    from test_role_runner import Fake

    req = RoleRequest(session_id="s", logical_task_id="review", role="reviewer", topic_id="t", kind="review",
                      input_version=2, user_input=CASE["idea"], messages=[message(role="user", text=CASE["idea"])],
                      scribe_contract=contract, draft=frozen())
    fail = ProviderError("output_truncated", partial='{"leaked_partial":')
    complete = Completion(json.dumps(dict(draft_id="d2", source_seqs=[7], verdict="PASS",
                                         questions=[], checks=[], reassessments=[])))
    provider = Fake(fail, complete)
    runner = RoleRunner("s", provider, mode="real", call_limit=budget)
    result = asyncio.run(runner.run(req))
    if not success:
        assert provider.calls == 1 and not result.output and result.error == "output_truncated"
        return
    assert [attempt.error for attempt in result.attempts] == ["output_truncated", None]
    assert result.output["draft_id"] == "d2" and provider.calls == 2
    assert provider.prompts[1][:-1] == provider.prompts[0]
    feedback = json.loads(provider.prompts[1][-1]["content"])
    assert "leaked_partial" not in str(feedback) and "current_quote" in feedback["format_instruction"]
    twice = Fake(fail, fail, complete)
    rejected = asyncio.run(RoleRunner("s", twice, mode="real").run(req))
    assert twice.calls == 2 and not rejected.output and rejected.error == "output_truncated"


def test_s1_review_schema_advertises_the_runtime_rejection_rules():
    from jsonschema import Draft202012Validator
    from backend.roles.contracts import InitialReviewReport, _serialized_schema
    from backend.roles.prompt_builder import SCHEMA_VERSION, retry_messages

    schema = json.loads(_serialized_schema(InitialReviewReport, SCHEMA_VERSION, s1_review=True)[0])
    check = Draft202012Validator(schema)
    review = dict(text="核对完成", draft_id="d2", source_seqs=[7], verdict="REVISE", questions=[],
                  new_findings=[], reassessments=[])
    assert not check.is_valid(review)
    assert check.is_valid({**review, "verdict": "PASS"})
    finding = dict(issue_id="R", description="核对约束", target_item="M", severity="blocking",
                   owner_role="product", source_seqs=[7], closure_condition="核对条文")
    review["new_findings"].append(finding)
    assert not check.is_valid(review)
    assert check.is_valid({**review, "new_findings": [{**finding, "current_quote": "原句"}]})
    assert check.is_valid({**review, "verdict": "PASS", "new_findings": [{**finding, "severity": "advisory"}]})
    assert "if" not in json.loads(_serialized_schema(InitialReviewReport, SCHEMA_VERSION)[0])
    retry = retry_messages([], "REVISE requires an open finding", kind="review")
    assert "current_quote" in json.loads(retry[-1]["content"])["format_instruction"]


def test_review_can_cite_the_actual_module_and_delivery_fields_only():
    from backend.roles.contracts import RoleRequest, RoleRuleError, build_messages, validate_output
    from backend.roles.prompt_builder import ContextProblem, fit_role_prompt
    from test_role_contracts import frozen, message

    draft = frozen()
    draft["design_context"] = {
        "review_target_ids": ["M", "delivery-environment"],
        "module_details": [{"id": "M", "name": "存储", "acceptance_criteria": ["断网仍可运行。", "禁止外部请求。"]}],
        "constraint_details": [{"id": "delivery-environment", "text": "运行环境：离线。"}],
    }
    req = RoleRequest(session_id="s", logical_task_id="review", role="reviewer", topic_id="t", kind="review",
                      input_version=2, user_input=CASE["idea"], messages=[message(role="user", text=CASE["idea"])],
                      scribe_contract=1, draft=draft)
    finding = dict(issue_id="R", description="需核对运行环境", target_item="M", severity="blocking",
                   owner_role="product", source_seqs=[7], closure_condition="核对条文")
    review = dict(text="独立检查", draft_id="d2", source_seqs=[7], verdict="REVISE", questions=[],
                  new_findings=[finding], reassessments=[])
    messages = build_messages(req)
    fit_role_prompt(req, messages)
    data = json.loads(messages[1]["content"])
    refs = data["_task_constraints"]["quote_refs"]
    assert set(refs) == {"M", "delivery-environment"}
    code = refs["M"]["acceptance_criteria/0"]
    for quote in [code, "「断网仍可运行。」", "断网仍可运行"]:
        finding["current_quote"] = quote
        assert validate_output(req, json.dumps(review)).findings[0].current_quote == "断网仍可运行。"
    for bad in ("断网", "断网不可运行。", refs["delivery-environment"]["text"], "Q-bad"):
        finding["current_quote"] = bad
        with pytest.raises(RoleRuleError, match=code):
            validate_output(req, json.dumps(review))
    finding.update(target_item="delivery-environment", current_quote=refs["delivery-environment"]["text"])
    assert validate_output(req, json.dumps(review)).findings[0].current_quote == "运行环境：离线。"
    refs["delivery-environment"]["text"] = code
    messages[1]["content"] = json.dumps(data)
    with pytest.raises(ContextProblem):
        fit_role_prompt(req, messages)
    req.draft.design_context["ambiguous_ids"] = ["M"]
    with pytest.raises(RoleRuleError, match="ambiguous"):
        validate_output(req, json.dumps(review))


def test_user_rules_are_not_replaced_by_examples_or_an_unrelated_exception():
    from copy import deepcopy
    from discussion_orchestration.candidate_scope import missing_explicit_rule
    sources = {1: CASE["idea"]}
    for prompt in ("不要忽略其他字段。", "是否忽略额外字段？", "禁止忽略其他字段。"):
        assert not missing_explicit_rule([], {1: prompt})
    for ver in ("1", "2", "3"):
        assert not missing_explicit_rule(VERSIONS[ver]["requirements"], sources)
    assert len(list(numeric_findings(DraftSpec.parse(VERSIONS["1"])))) == 2
    assert not list(numeric_findings(DraftSpec.parse(VERSIONS["2"])))
    for ver in ("4", "5"):
        assert missing_explicit_rule(VERSIONS[ver]["requirements"], sources)
    assert not missing_explicit_rule(VERSIONS["6"]["requirements"], sources)
    for original, bad in [("忽略其他字段", "忽略空白"), ("首千克 8 元，每多 1 千克加 2 元", "见示例")]:
        rows = deepcopy(VERSIONS["6"]["requirements"])
        rows[0]["text"] = rows[0]["text"].replace(original, bad)
        assert missing_explicit_rule(rows, sources)


def test_example_driver_polls_without_retry_or_clarification_answers(monkeypatch):
    from scripts import run_s1_examples as run
    waiting = {"status": "discussing", "participants": [{"status": "running"}]}
    for outcome in ({"status": "clarifying", "waiting_for": "user_input", "participants": []},
                    {"status": "discussing", "participants": [{"status": "failed"}]},
                    {"status": "discussing", "waiting_for": "none", "participants": []},
                    {"status": "awaiting_confirmation", "participants": []}):
        events = iter([waiting, outcome])
        monkeypatch.setattr(run, "get", lambda *_: next(events))
        monkeypatch.setattr(run, "sleep", lambda _: None)
        assert run.wait_for_first_pass(None, "/room") == outcome


def test_no_trim_grammar_reaches_the_supplement_but_not_unrelated_or_negative_examples():
    from discussion_orchestration.candidate_scope import candidate_scope_problem
    source = {1: "格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"}
    doc = {"requirements": [{"id": "R", "text": "输入半角数字，不去空格", "source_seqs": [1]}]}
    for pattern in (r"校验使用 ^\s*-?0*\d{1,3}\s*$", r"整数按 ^[ ]*[0-9]{1,3}$ 校验"):
        detail = {**doc, "supplemental_text": pattern}
        assert "空格" in candidate_scope_problem(detail, users=source)
        assert not candidate_scope_problem({**doc, "supplemental_text": "禁止使用 " + pattern}, users=source)
        assert not candidate_scope_problem(detail, users={1: "文本框保留原文和空格。"})
    assert not candidate_scope_problem({**doc, "supplemental_text": r"校验使用 ^-?[0-9]{1,3}$"}, users=source)


def test_raw_numeric_input_does_not_authorize_whitespace_or_forbid_free_text():
    from discussion_orchestration.candidate_scope import missing_explicit_rule
    source = {1: "格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"}
    row = {"id": "R", "text": "输入十进制整数（允许前导零和空格）"}
    assert missing_explicit_rule([row], source)
    row["text"] = "输入十进制整数，允许前导零，不允许空格"
    assert not missing_explicit_rule([row], source)
    row["acceptance_criteria"] = ["允许首尾空格"]
    assert missing_explicit_rule([row], source)
    assert not missing_explicit_rule([row], {**source, 2: "改为允许首尾空格。"})
    assert not missing_explicit_rule([{"text": "便签允许空格与换行"}], source)


def test_candidates_reject_invented_inverse_but_allow_explicit_branches():
    from discussion_orchestration.candidate_scope import missing_explicit_rule

    source = {1: "写入被拒绝时，若原值未变，刷新恢复原文。"}
    for text in ("在写入失败但原值已变（如输入乙）的情况下刷新页面，界面保持显示乙。", "原值已变时保留编辑值。"):
        rows = [{"text": "保存", "acceptance_criteria": [text]}]
        assert "反推" in missing_explicit_rule(rows, source)
        assert not missing_explicit_rule(rows, {**source, 2: "原值已变时保留编辑值。"})
    assert not missing_explicit_rule([{"text": "若原值未变，刷新后显示原文。"}], source)


def test_no_trim_applies_to_declared_assumptions_as_well_as_business_text():
    from discussion_orchestration.candidate_scope import candidate_scope_problem, removes_spaces

    users = {1: "格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"}
    claim = "“不去空格”指输入框内允许存在首尾空格，但校验逻辑应自动忽略这些空格后再判断数值有效性。"
    row = {"id": "R", "text": "用户输入整数，点击按钮时自动去除首尾空格并校验格式", "source_seqs": [1]}
    assert "原文" in candidate_scope_problem({"requirements": [row]}, users=users)
    row["text"] = "点击后按原始格式校验输入整数，不去除首尾空格"
    assert not candidate_scope_problem({"requirements": [row]}, users=users)
    assert "assumptions" in candidate_scope_problem({"requirements": [row], "confirmed_assumptions": [claim]}, users=users)
    assert not removes_spaces("禁止先 trim 再校验。")
    assert not candidate_scope_problem({"requirements": [row], "confirmed_assumptions": [claim]}, users={1:"自定义文本处理器"})


@pytest.mark.parametrize("example,wrong", [
    ("输入 '007' 或 ' -5' 等含前导零或前导空格的字符串，解析后在范围内视为有效。", True),
    ("输入 '23 ' 校验通过。", True),
    ("输入 ' 10' (含前导空格) 通过校验（不去空格）。", True),
    ("输入 ' 10' 通过校验吗？", False),
    ("输入 ' 10' 不通过校验。", False),
    ("输入 ' 10' 未通过校验。", False),
    ("允许前导空格。", True),
    ("允许前导零和空格但不可含非数字字符。", True),
    ("前导零计入位数，含空格的输入无法通过校验。", False),
    ("含空格的输入未能通过校验。", False),
    ("含空格的输入不会通过校验。", False),
    ("含空格的输入不得通过校验。", False),
    ("含空格的输入没有通过校验。", False),
    ("含空格的输入不应当通过校验。", False),
    ("含空格的输入不能通过校验。", False),
    ("含空格的输入会通过校验。", True),
    ("不允许前导空格。", False),
    ("输入 ' 10' 通过校验失败。", False),
    ("输入包含前导零（如 '05'）或空格（如 ' 10'）时按原值处理且不报错（若符合格式）。", True),
    ("输入 '4 3' 不会报错。", True),
    ("输入 ' 5 ' 应显示 5，输入 'abc' 应提示无效。", True),
    ("输入 ' 5 ' 显示错误，输入 '6' 应显示 6。", False),
    ("不允许前导零和空格。", False),
    ("输入 ' 3 ' 不能不报错。", False),
    ("输入 '3' 时不报错。", False),
    ("输入 '23 ' 应视为无效。", False),
    ("输入 '23 ' 不能视为有效。", False),
    ("输入 '007' 视为有效。", False),
    ("测试边界 ' -5'。", False),
])
def test_padded_number_verdict_cannot_override_raw_input(example, wrong):
    from discussion_orchestration.candidate_scope import missing_explicit_rule
    rows = [{"id": "R", "text": "校验输入和范围", "acceptance_criteria": [example]}]
    assert bool(missing_explicit_rule(rows, {1: "只接受半角数字，不去空格。"})) is wrong
    assert not missing_explicit_rule(rows, {1: "原样保存用户输入。"})


def test_generated_technical_examples_must_not_contradict_the_explicit_platform_or_grammar():
    from discussion_orchestration.candidate_scope import candidate_scope_problem

    source = {1: "格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"}
    doc = {"requirements": [{"id": "R", "text": "输入整数", "source_seqs": [1]}]}
    for line in (r"使用 ^-?0+\d{1,3}$", r"格式 ^-?0*[0-9]{1,3}$"):
        problem = candidate_scope_problem({**doc, "technical_constraints": [line]}, users=source)
        assert "零前缀" in problem
    assert not candidate_scope_problem({**doc, "technical_constraints": [r"使用 ^-?[0-9]{1,3}$"]}, users=source)
    sql = "并发控制采用 SELECT ... FOR UPDATE"
    assert "SQLite" in candidate_scope_problem({**doc, "supplemental_text": sql}, users={1: "运行环境：SQLite。"})
    assert not candidate_scope_problem({**doc, "supplemental_text": sql}, users={1: "运行环境：PostgreSQL。"})
    assert not candidate_scope_problem({**doc, "supplemental_text": "SQLite 不支持 FOR UPDATE。"}, users={1: "SQLite。"})


def test_specialist_remedies_respect_the_storage_engine_and_trigger():
    from discussion_orchestration.candidate_scope import implementation_conflict

    def check(text, user):
        return implementation_conflict({"technical_constraints": [text]}, {1: user})

    sqlite = "单机 SQLite，两个请求只能有一个成功。"
    for bad in ("利用 SQLite 行锁机制避免重复占用。", "用行级锁保证并发", "基于 SQLite 事务行级锁（或独占锁）处理并发。",
                "推荐 SELECT ... FOR UPDATE", "选择按行加锁方案"):
        hint = check(bad, sqlite)
        assert "按空闲条件原子写入" in hint and "FOR UPDATE" not in hint
        assert not check(bad, "PostgreSQL 或 SQLite。")
    for ok in ("不依赖行锁", "SQLite 无行锁", "执行锁定操作。", "进行锁定操作。", "避免行锁", "SQLite 没有行级锁。", "在事务中按空闲条件原子写入。", "是否支持行级锁？",
               "不依赖行级锁", "并发占用不允许覆盖。", "不能使用 SELECT FOR UPDATE"):
        assert not check(ok, sqlite)
    user = "保存成功后刷新原样恢复。"
    assert check("点击保存后直接触发页面刷新。", user)
    assert not check("允许用户刷新页面后继续编辑。", user)
    assert not check("禁止触发页面刷新。", user)
    assert not check("自动刷新页面上的数据。", user)
    assert not check("保存成功后自动刷新页面。", user + "允许自动刷新页面。")


def test_optional_spaces_in_wrapped_digit_patterns_still_conflict_with_raw_validation():
    from discussion_orchestration.candidate_scope import implementation_conflict

    user = {1: "只接受半角数字，不去空格。"}
    for pattern in ("^( ?-?[0-9]{1,3}( )?$)", r"^\s*\d{1,3}$", "^-?[0-9]{1,3}( )?$"):
        assert implementation_conflict({"technical_constraints": [pattern]}, user)
    assert not implementation_conflict({"technical_constraints": ["^(-?[0-9]{1,3})$"]}, user)


def test_unchanged_original_is_not_equality_between_editor_and_storage():
    from discussion_orchestration.candidate_scope import implementation_conflict

    rule = "写入被完全拒绝时保留编辑，若原值未变，刷新恢复原文。"
    cases = ("若原值未变（即编辑内容与存储一致）且写入失败，刷新后恢复原文。",
             "模拟写入拒绝后刷新，若编辑内容与存储一致则恢复原文，否则保持原存储值。",
             "写入失败后，若当前编辑内容与已存储内容相同，刷新页面后输入框显示该存储内容。",
             "确认“原值未变”指编辑区当前值与存储旧值字符串完全匹配（含空格换行）。",
             "写入被拒绝且编辑值等于存储值时，刷新强制恢复原文。",
             "在写入被拒绝场景下，若编辑区当前值（乙）与存储中的原值（甲）不一致，刷新页面后仍显示乙。",
             "若编辑区当前值与存储旧值完全一致（含空格换行），刷新后恢复原文。")
    for text in cases:
        obj = {"requirements": [{"text": "写入失败", "acceptance_criteria": [text]}]}
        assert "同一存储值" in implementation_conflict(obj, {1: rule})
        assert not implementation_conflict(obj, {1: rule, 2: "原值未变指编辑内容与存储一致。"})
        assert not implementation_conflict(obj, {1: "校对编辑状态"})
    for text in ("若原值未变，加载已保存的内容。", "原值未变不代表编辑内容与存储一致。",
                 "原值未变并非要求编辑区当前值与存储旧值字符串完全匹配。",
                 "即使编辑区当前值（乙）与存储中的原值（甲）不同，若存储未变刷新仍恢复甲。",
                 "即使编辑内容与存储不同，若原值未变仍恢复原文。", "是否要求编辑内容与存储一致？"):
        assert not implementation_conflict({"technical_constraints": [text]}, {1: rule})


def test_no_trim_can_be_expressed_by_preserving_the_original_string():
    from discussion_orchestration.candidate_scope import missing_input_format
    prefix = "格式为可选半角负号和1至4位半角数字，允许前导零，"
    user = {1: prefix + "不去空格。"}
    for equivalent in ("保留空格不进行 trim 处理", "空格直接参与校验，不被自动去除"):
        assert not missing_input_format([{"text": prefix + equivalent}], user)
    assert missing_input_format([{"text": prefix + "保留空格后进行 trim 处理"}], user)


def _formula_draft(text, examples):
    from copy import deepcopy
    doc = deepcopy(VERSIONS["6"])
    doc["requirements"][0].update(text=text, acceptance_criteria=examples)
    doc["acceptance_criteria"] = ["页面展示输入框。"]
    return DraftSpec.parse(doc)


def test_quoted_integer_examples_are_checked_before_freeze():
    rule = "点击按 F=C×9/5+32 显示一位小数及 °F。"
    line = "输入 '007' (前导零) 解析为 7 并显示 44.3 °F"
    wrong = [line, "输入 '-40' 点击显示 40.0 °F。", "输入 0 点击显示 31.0 °F，100 显示 212.0 °F。"]
    errors = list(numeric_findings(_formula_draft(rule, wrong)))
    assert [error.path for error in errors] == [f"/requirements/0/acceptance_criteria/{i}" for i in range(3)]
    assert "44.6" in errors[0].message and "44.3" in errors[0].message
    assert "-40.0" in errors[1].message and "32.0" in errors[2].message
    ok = [line.replace("44.3", "44.6"), "输入 -40 显示 -40.0 °F", "输入 0 点击显示 32.0 °F，100 显示 212.0 °F。"]
    assert not list(numeric_findings(_formula_draft(rule, ok)))
    assert list(numeric_findings(_formula_draft(rule, [ok[0].replace("解析为 7", "解析为 8")])))


def test_explicit_examples_do_not_infer_arbitrary_math_or_rounding():
    marks = ["输入 ' 7 ' 显示 0。", "禁止输入 7 显示 0。", "输入 '7 显示 0。", "输入 1.7 显示 0。"]
    assert not list(numeric_findings(_formula_draft("按 y=x*9/5+32 显示。", marks)))
    for formula in ("按 y=x*1/3+1 显示。", "按 y=x*2+1+x 显示。", "按 y=x*2+1，z=x*3+1。"):
        assert not list(numeric_findings(_formula_draft(formula, ["输入 7 点击显示 3.3。"])))
    errors = list(numeric_findings(_formula_draft("按 y=x*2-1 显示。", ["输入 '006' (前导零) 解析为 6 并显示 10。"])))
    assert len(errors) == 1 and "11" in errors[0].message


def test_cross_requirement_examples_need_one_unambiguous_formula_and_unit():
    from copy import deepcopy
    doc = deepcopy(VERSIONS["6"])
    rule = doc["requirements"][0]
    rule.update(text="按 y=x×2+1 显示结果，单位为 °Z。", acceptance_criteria=["显示计算结果。"])
    other = dict(rule, id="FR-90", text="输入整数后展示结果。", acceptance_criteria=["输入 '003' 点击显示 8 °Z。"])
    doc["requirements"].append(other)
    doc["acceptance_criteria"] = ["输入 3 显示 8 °Z。", "输入 3 显示 9 °X。", "输入 3 显示 9。"]
    errors = list(numeric_findings(DraftSpec.parse(doc)))
    assert {e.path for e in errors} == {"/requirements/1/acceptance_criteria/0", "/acceptance_criteria/0"}
    other["text"] = "按 y=x*2+2 显示，单位为 °Z。"
    assert not list(numeric_findings(DraftSpec.parse(doc)))


def test_sqlite_discussion_does_not_ask_product_to_choose_a_lock():
    from types import SimpleNamespace
    from backend.roles.prompt_builder import input_rules, retry_messages
    from discussion_orchestration.candidate_scope import SQLITE_HINT

    source = SimpleNamespace(role="user", text="SQLite 单机。并发时只有一个人成功。", seq=1)
    req = SimpleNamespace(scribe_contract=1, kind="statement", role="product", messages=[source])
    for role in ("product", "designer"):
        req.role = role
        hint = "".join(input_rules(req))
        assert "用户可见" in hint and "不设计数据库" in hint and "原子写入" not in hint
    req.role = "architect"
    assert SQLITE_HINT in input_rules(req)
    reply = json.loads(retry_messages([], SQLITE_HINT, kind="statement")[-1]["content"])
    assert "用户可见" in reply["format_instruction"] and "单行" in reply["format_instruction"]
    source.text = "PostgreSQL 或 SQLite。"
    assert SQLITE_HINT not in input_rules(req)
    req.kind = "draft"
    assert "所有历史记录" not in "".join(input_rules(req))
    source.text += "服务重启后已生效的记录仍在。"
    assert "沿用原句" in "".join(input_rules(req))
    assert "所有历史记录" in "".join(input_rules(req))


def test_existing_data_does_not_authorize_polling_intervals_or_shutdown():
    from types import SimpleNamespace
    from backend.roles.prompt_builder import input_rules
    from discussion_orchestration.candidate_scope import implementation_conflict

    source = "基础数据由现有系统提供。刷新时显示最新状态。"
    def check(line, extra=""):
        return implementation_conflict({"technical_constraints": [line]}, {1: source + extra})

    for claim in ("采用启动时全量拉取与定时轮询。", "每 15 分钟执行一次轮询。",
                  "确认数据同步采用全量拉取 +5 分钟定时轮询，源端连续失败 3 次即暂停服务。",
                  "上游连续失败两次后停止接受新请求。"):
        assert "上游" in check(claim)
    for allowed in ("轮询方式待确认。", "暂不采用定时轮询。", "定时轮询是否必要？", "刷新时显示最新状态。"):
        assert not check(allowed)
    assert not check("每 15 分钟执行一次轮询。", "要求每 15 分钟轮询一次。")
    msg = SimpleNamespace(role="user", seq=1, text=source)
    for kind in ("initial_outline", "statement", "integration", "draft"):
        request = SimpleNamespace(scribe_contract=1, role="host", kind=kind, messages=[msg])
        assert "上游" in "".join(input_rules(request))


def test_quoted_results_and_unit_labels_use_the_same_exact_formula_check():
    rule = "根据公式 F=C×9/5+32 计算结果，显示单位 °F。"
    wrong = ["输入 '007'（含前导零）显示 '32.9 °F'。", "输入 '7' 显示 \"32.9 °F\"。",
             "输入 7 显示“32.9 °F”。", "输入 ‘7’ 显示 ‘32.9 °F’。"]
    errors = list(numeric_findings(_formula_draft(rule, wrong)))
    assert len(errors) == len(wrong) and all("44.6" in e.message for e in errors)
    valid = [entry.replace("32.9", "44.6") for entry in wrong]
    unknown = ["输入 '7' 显示 '32.9 °F。", "输入'7'显示“32.9 °F’。", "输入' 7'显示'32.9 °F'。"]
    assert not list(numeric_findings(_formula_draft(rule, valid + unknown)))


def test_writer_and_reviewer_receive_the_same_explicit_unsaved_reload_rule():
    from types import SimpleNamespace
    from backend.roles.prompt_builder import input_rules, retry_messages
    from discussion_orchestration.candidate_scope import UNSAVED_HINT

    source = SimpleNamespace(role="user", seq=1, text="输入未保存内容后刷新仍显示上次成功保存的内容。")
    for kind in ("draft", "review"):
        request = SimpleNamespace(kind=kind, scribe_contract=1, messages=[source])
        assert UNSAVED_HINT in input_rules(request)
        request.scribe_contract = 0
        assert not input_rules(request)
    source.text = "写入被拒绝时保留当前输入。"
    request.scribe_contract = 1
    assert UNSAVED_HINT not in input_rules(request)
    feedback = json.loads(retry_messages([], UNSAVED_HINT, kind="draft")[-1]["content"])
    assert "全局和明细" in feedback["format_instruction"]
