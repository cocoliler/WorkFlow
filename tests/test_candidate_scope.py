"""Scope checks operate on the role contract, including focused edits."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

from backend.roles.contracts import RoleRequest, RoleRuleError, validate_output


def submit(extra=None, *, focus=False, user="内部会议室预约，员工预约时不允许双重占用", edit=None,
           sources=(1,), previous=False):
    base = json.loads(Path("backend/fixtures/meeting-discussion-spec.json").read_text(encoding="utf8"))
    body = deepcopy(base)
    if edit:
        edit(body["requirements"])
    if extra:
        body["requirements"].append(dict(base["requirements"][0], text=extra, id="FR-03"))
    source_map = {r["id"]: [1] for r in base["requirements"]}
    parent = dict(id="d", session_id="s", input_version=1, revision=1, content=base, source_map=source_map)
    messages = [dict(session_id="s", seq=1, input_version=1, role="user", text=user),
                dict(session_id="s", seq=2, input_version=1, role="architect", text="建议增加积分商城。")]
    request = RoleRequest.model_validate(dict(session_id="s", logical_task_id="t", role="scribe", kind="draft",
                                              topic_id="room", user_input=user, input_version=1, messages=messages,
                                              revision_focus=["FR-01"] if focus else [],
                                              draft=parent if focus or previous else None))
    output = dict(text="提交候选", source_seqs=[1, 2], content=body, agreements=[], alternatives=[],
                  disagreements=[], assumptions=[], risks=[], source_map={**source_map, **({"FR-03": list(sources)} if extra else {})})
    return validate_output(request, json.dumps(output, ensure_ascii=False))


@pytest.mark.parametrize("extra", [
    "员工可查看会议室的可预约时段并发起预约！", "用户可使用积分商城兑换奖品。", "待验证：是否要增加签到功能。",
])
def test_out_of_scope_or_duplicate_is_rejected(extra):
    with pytest.raises(RoleRuleError):
        submit(extra)


def test_same_visible_message_is_not_an_authorization():
    with pytest.raises(RoleRuleError):
        submit("支持积分商城。", sources=(2,), previous=True)
    with pytest.raises(RoleRuleError):
        submit("支持积分商城。", user="只做会议室预约，不支持积分商城。")
    assert submit("管理员可以导出预约记录。", user="允许预约会议室，管理员还可导出预约记录。")


def test_focused_edit_cannot_silently_discard_unauthorized_changes():
    with pytest.raises(RoleRuleError):
        submit("另加积分商城", focus=True)
    with pytest.raises(RoleRuleError):
        submit(focus=True, edit=lambda rows: rows[1].update(text="删除冲突校验"))
    result = submit(focus=True, edit=lambda rows: rows[0]["acceptance_criteria"].append("预约成功后展示预约号"))
    assert len(result.content["requirements"]) == 2


def test_unrelated_new_id_is_not_a_fix_even_when_source_is_reused():
    with pytest.raises(RoleRuleError):
        submit("重新填写时保留错误输入。", previous=True)

@pytest.mark.parametrize("treatment, verification", [
    ("建议后续讨论一下", "以后再确认"), ("如何处理并发？", "尚不明确"), ("缺少并发保障", "验证是否解决")
])
def test_blocking_response_cannot_be_another_question(treatment, verification):
    issue = dict(issue_id="i", severity="blocking", description="缺少并发保障", target_item="FR-01",
                 owner_role="architect", closure_condition="只保留一个成功预约")
    req = RoleRequest.model_validate(dict(session_id="s", logical_task_id="t", role="architect", kind="response",
        topic_id="room", user_input="预约会议室", input_version=1, issues=[issue], messages=[
            dict(seq=1, role="user", text="避免重复占用", input_version=1, session_id="s")]))
    output = dict(text=treatment, basis="evidence", source_seqs=[1],
                  responses=[dict(issue_id="i", treatment=treatment, verification=verification, source_seqs=[1])])
    with pytest.raises(RoleRuleError, match="整改"):
        validate_output(req, json.dumps(output, ensure_ascii=False))


def test_scope_cannot_be_bypassed_by_replacing_the_previous_id_with_an_unrelated_target():
    from discussion_orchestration.candidate_scope import candidate_scope_problem
    row = {"id": "A", "text": "预约房间", "kind": "functional", "source_seqs": [1]}
    previous = {"requirements": [row]}
    after = {"requirements": [dict(row, id="B", text="导出奖品", source_seqs=[2])],
             "requirement_changes": [{"previous_id": "A", "replacement_ids": ["B"], "reason": "合并"}]}
    assert candidate_scope_problem(after, previous, same_input=True)

def test_edits_do_not_authorize_new_business_actions_or_dangling_ownership():
    with pytest.raises(RoleRuleError):
        submit(previous=True, edit=lambda rows: rows[0].update(text="支持购买会员。"))
    with pytest.raises(RoleRuleError):
        submit(previous=True, edit=lambda rows: rows[0]["acceptance_criteria"].append("必须实现会员支付。"))
    with pytest.raises(RoleRuleError):
        submit("支持导出员工薪资。", user="员工预约会议室。")
    with pytest.raises(RoleRuleError):
        submit("支持管理员购买积分。", user="员工预约会议室。")
    with pytest.raises(RoleRuleError):
        submit("同一会议室的有效预约时段不得重叠。", previous=True)
    assert submit(previous=True, edit=lambda rows: rows[1]["acceptance_criteria"].append("冲突时显示重试提示。"))


def test_replacing_only_the_citation_loses_user_evidence():
    from discussion_orchestration.candidate_scope import candidate_scope_problem
    r = dict(id="r", text="用户管理预约", priority="must", kind="functional", source_seqs=[1])
    assert candidate_scope_problem({"requirements": [dict(r, source_seqs=[2])]}, {"requirements": [r]},
                                   users={1: "用户管理预约"}, roots={2: set()})


@pytest.mark.parametrize("claim", ["预约页面支持商城支付", "用户在商城下单", "预约成功后，用户可购买奖品"])
def test_subject_overlap_or_an_implicit_verb_cannot_authorize_a_new_capability(claim):
    with pytest.raises(RoleRuleError):
        submit(claim)


def test_deletion_requires_a_user_decision_and_structurally_valid_content():
    from discussion_orchestration.candidate_scope import candidate_scope_problem as problem
    r = dict(id="FR-1", text="预约", source_seqs=[1])
    s = dict(r, id="FR-10", text="取消预约")
    before = dict(requirements=[r, s])
    after = dict(requirements=[s], requirement_changes=[dict(previous_id="FR-1", replacement_ids=[], reason="用户要求删除")])
    for text in ("预约", "删除 FR-10", "不要删除 FR-1"):
        assert problem(after, before, users={1: text})
    assert not problem(after, before, users={1: "请删除 FR-1。"})
    assert problem(dict(requirements=[dict(s, acceptance_criteria=[{}])]))


def test_first_candidate_joins_recovery_with_a_unique_action_not_an_independent_flow():
    from discussion_orchestration.candidate_scope import candidate_scope_problem as problem

    action = dict(id="A", text="恢复网络时自动同步待办。", source_seqs=[1])
    recovery = dict(id="B", text="同步失败时保留本地记录并在下次联网时重试。", source_seqs=[1])
    split = dict(requirements=[recovery, action])
    error = problem(split)
    assert error and "A" in error and "B" in error
    assert not problem(dict(requirements=[dict(action, acceptance_criteria=[recovery["text"]])]))
    assert not problem(dict(requirements=[dict(recovery, text="同步失败时管理员可手动重试。"), action]))
    assert not problem(dict(requirements=[dict(recovery, text="付款失败时保留订单并自动重试。"), action]))
    assert not problem(dict(requirements=[recovery, action, dict(action, id="C", text="同步日程")]))
    assert not problem(split, split, same_input=True)


def test_repeated_conditional_criterion_does_not_become_a_new_requirement():
    from discussion_orchestration.candidate_scope import candidate_scope_problem as problem

    state = dict(id="S", text="刷新页面后回到初始值。", source_seqs=[1])
    owner = dict(id="A", text="点击后修改数值。", source_seqs=[1], acceptance_criteria=["刷新页面后回到初始值"])
    assert problem(dict(requirements=[owner, state]))
    assert not problem(dict(requirements=[owner, dict(state, text="刷新页面后回到上次保存的数值。")]))


def test_display_and_restart_around_one_action_are_not_three_features():
    from discussion_orchestration.candidate_scope import candidate_scope_problem as problem

    button = dict(id="B", text="点按按钮时切换到下一个色块。", source_seqs=[1])
    entry = dict(id="V", text="显示初始色块和切换按钮。", source_seqs=[1])
    reset = dict(id="C", text="刷新或重新打开时从首个色块开始。", source_seqs=[1])
    rows = [entry, button, reset, dict(id="N", text="不保存数据。", source_seqs=[1])]
    error = problem(dict(requirements=rows))
    assert error and "B" in error
    from backend.roles.prompt_builder import retry_messages
    retry = json.loads(retry_messages([], error, kind="draft")[-1]["content"])
    assert retry["previous_validation_error"] == error
    assert "requirements" in retry["format_instruction"]
    assert "acceptance_criteria" in retry["format_instruction"]
    assert not problem(dict(requirements=[dict(button, acceptance_criteria=[entry["text"], reset["text"]])]))
    assert not problem(dict(requirements=[*rows, dict(id="X", text="导出选中的色块。", source_seqs=[1])]))
    assert not problem(dict(requirements=[entry, button, dict(reset, text="刷新后用户可选择是否从首个色块开始。")]))
    assert not problem(dict(requirements=[entry, button, dict(reset, source_seqs=[2])]))


def test_unanchored_capability_reports_original_criterion_position():
    from discussion_orchestration.candidate_scope import candidate_scope_problem

    req = dict(id="A", text="保存便签", source_seqs=[1], acceptance_criteria=["保存成功", "提供支付订单"])
    problem = candidate_scope_problem({"requirements": [req]}, users={1: "保存便签"})
    assert "A/acceptance_criteria/1" in problem
    assert "支付订单" not in problem


def test_simulated_storage_outcome_does_not_grant_user_capabilities():
    from discussion_orchestration.candidate_scope import candidate_scope_problem

    user = "保存一条便签，写入被拒绝时保留原文。"
    condition = "若模拟允许旧值被部分改写"
    original = dict(id="N", text="保存便签", source_seqs=[1])
    before = {"requirements": [original]}

    def check(line):
        edited = dict(original, acceptance_criteria=[line])
        return candidate_scope_problem({"requirements": [edited]}, before, same_input=True, users={1: user})

    assert not check(condition + "，则仅要求显示保存失败且不再写入。")
    assert check(condition + "，允许管理员购买积分。")
    assert check("若模拟允许管理员购买积分，则显示成功。")
    assert check("允许旧值被部分改写。")
    assert not check("不新增其他入口。")
    assert check("不新增其他入口但允许购买积分。")


@pytest.mark.parametrize("claim", ["不保留取消历史", "禁止保留取消历史", "必须保留取消历史"])
def test_relaxed_requirement_is_not_a_ban_or_an_obligation(claim):
    from discussion_orchestration.candidate_scope import candidate_scope_problem

    rule = "只需释放时段，不要求保留取消历史。"
    req = dict(id="FR-02", text="本人取消后立即释放时段；" + claim + "。", source_seqs=[1])
    assert "强制或禁止" in candidate_scope_problem({"requirements": [req]}, users={1: rule})
    assert not candidate_scope_problem({"requirements": [req]}, users={1: rule + claim + "。"})
    req["text"] = "本人取消后释放时段，不要求保留取消历史。"
    assert not candidate_scope_problem({"requirements": [req]}, users={1: rule})


@pytest.mark.parametrize("statement,conflict", [
    ("写入成功则自动刷新页面并恢复内容", True),
    ("保存成功，系统自动刷新当前页面", True),
    ("用户刷新页面后恢复内容", False),
    ("成功后不要自动刷新页面", False),
    ("成功后自动刷新列表", False),
    ("成功后自动刷新页面上的数据", False),
])
def test_later_refresh_does_not_authorize_automatic_page_reload(statement, conflict):
    from discussion_orchestration.candidate_scope import missing_explicit_rule
    rows = [{"text": "保存草稿", "acceptance_criteria": [statement]}]
    assert bool(missing_explicit_rule(rows, {1: "保存成功后刷新恢复原文。"})) is conflict
    assert not missing_explicit_rule(rows, {1: "保存成功后刷新恢复原文。允许自动刷新页面。"})


def test_triggering_a_reload_is_distinct_from_observing_a_later_reload():
    from discussion_orchestration.candidate_scope import implementation_conflict

    user = {1: "保存成功后刷新原样恢复。"}
    for text in ("若写入成功则提示成功并刷新页面显示新内容。", "保存成功则刷新页面以重新加载。"):
        assert implementation_conflict({"technical_constraints": [text]}, user)
    for text in ("若写入成功，用户刷新页面后显示新内容。", "保存成功后刷新页面时显示上次结果。",
                 "保存成功后刷新页面显示新内容。"):
        assert not implementation_conflict({"technical_constraints": [text]}, user)


def test_negative_addition_neither_requests_nor_authorizes_a_feature():
    from discussion_orchestration.candidate_scope import candidate_scope_problem

    source = "查看指定会议室的固定时段，会议室和固定时段由现有系统提供。"

    def check(criterion, extra=""):
        row = dict(id="A", text="查看固定时段", source_seqs=[1], acceptance_criteria=[criterion])
        return candidate_scope_problem({"requirements": [row]}, users={1: source + extra})

    assert not check("数据来源为现有系统提供的固定时段信息，无新增修改。")
    assert not check("无新增记录。")
    assert check("无新增修改但允许购买积分。")
    assert check("无新增修改，允许购买积分。")
    assert check("新增修改入口。")
    assert check("新增积分兑换。", "无新增积分兑换。")
    assert not check("新增积分兑换。", "新增积分兑换。")


def test_a_later_reload_cannot_retain_an_edit_when_the_user_specifies_saved_content():
    from discussion_orchestration.candidate_scope import implementation_conflict, UNSAVED_HINT

    source = "输入未保存内容后刷新仍显示上次成功保存的内容。"
    changed = "输入新内容后刷新，页面仍显示新输入内容。"
    sample = "场景一：用户已保存“草稿”，输入“改动”后直接刷新页面，文本框仍显示“改动”。"
    for line in (changed, sample, "输入未保存内容后刷新，文本框保留当前编辑内容。"):
        for body in ({"acceptance_criteria": [line]}, {"goals": [line]},
                     {"requirements": [{"text": "编辑", "acceptance_criteria": [line]}]}):
            assert implementation_conflict(body, {1: source}) == UNSAVED_HINT
            assert not implementation_conflict(body, {1: "允许恢复未保存内容。"})
            assert not implementation_conflict(body, {1: source, 2: "改为自动保存。"})
    for line in (source, "写入被拒绝时保留当前编辑，随后刷新恢复上次成功保存的内容。",
                 "输入新内容后刷新，页面不再显示新输入内容。", "输入新内容并点保存后刷新，页面仍显示新输入内容。",
                 sample.replace("显示“改动”", "显示“草稿”"), sample.replace("改动", "草稿"), "反例：" + changed):
        assert not implementation_conflict({"acceptance_criteria": [line]}, {1: source}), line


def test_page_as_subject_does_not_turn_a_reload_into_a_save_side_effect():
    from discussion_orchestration.candidate_scope import implementation_conflict, RELOAD_HINT

    for line in ("页面自动刷新后，文本框显示刚保存的内容。", "点击保存按钮且写入成功后，页面执行刷新操作。",
                 "系统成功写入并刷新页面。"):
        assert implementation_conflict({"goals": [line]}, {1: "保存成功后刷新恢复原文。"}) == RELOAD_HINT
        assert not implementation_conflict({"goals": [line]}, {1: "保存成功后自动刷新页面。"})
    for line in ("保存成功后页面自动刷新列表。", "写入成功后，用户主动刷新页面。", "页面不自动刷新。"):
        assert not implementation_conflict({"goals": [line]}, {1: "保存成功后刷新恢复原文。"})


def test_passing_a_range_check_does_not_make_a_padded_literal_valid():
    from discussion_orchestration.candidate_scope import RAW_INPUT_HINT, implementation_conflict

    users = {1: "只接受半角数字，允许前导零，不去空格。"}
    wrong = "输入含空格（如' 0'）或前导零（如'007'）时，若数值在[-100, 100]且为整数则有效，否则无效。"
    assert implementation_conflict({"goals": [wrong]}, users) == RAW_INPUT_HINT
    for line in ("输入不含空格时，若数值在范围内则有效，否则无效。", "输入含空格时无效，否则有效。", "输入含空格时不匹配。输入前导零时，若数值在范围内则有效，否则无效。",
                 "输入含空格时无效，输入仅有前导零时则有效，否则无效。",
                 "输入含空格或前导零时，若原串完全匹配格式则有效，否则无效。"):
        assert not implementation_conflict({"goals": [line]}, users), line
    assert not implementation_conflict({"goals": [wrong]}, {1: "可自动去空格。"})
