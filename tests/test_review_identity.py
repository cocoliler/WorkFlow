import asyncio
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.discussions.agent_execution import AgentExecution
from discussion_orchestration.enums import IssueStatus, Role, Severity, Verdict
from discussion_orchestration.models import (
    DiscussionSession, DraftRevision, Issue, IssueResponse, ReviewFinding, ReviewResult,
)
from discussion_orchestration.review_validation import review_problem


def row(key, text, *criteria):
    return dict(id=key, text=text, acceptance_criteria=list(criteria), source_seqs=[1, 2])


def scenario(before, after, checks, changes=()):
    session = DiscussionSession("session", "project")
    session.messages = [SimpleNamespace(seq=i, text="答复", replaces_answer_seq=None) for i in (1, 2)]
    session.drafts = [DraftRevision("old", 1, 1, dict(schema_version=1, requirements=before), current=False),
                      DraftRevision("new", 2, 1, dict(schema_version=1, requirements=after,
                                                     requirement_changes=changes), parent_id="old")]
    findings = []
    for i, (target, check) in enumerate(checks):
        key = f"issue-{i}"
        findings.append(ReviewFinding(key, Severity.BLOCKING, target, check, check, Role.PRODUCT, source_seqs=(1,)))
        session.issues[key] = Issue(key, "topic", Role.REVIEWER, check, Severity.BLOCKING, source_seqs=(1,),
                                    assignee=Role.PRODUCT, status=IssueStatus.ANSWERED, closure_condition=check,
                                    response=IssueResponse(key, check, check, (1,)), response_seq=2)
    session.reviews.append(ReviewResult("prior", "session", "old", 1, Verdict.REVISE, tuple(findings)))
    return session, [replace(f, source_seqs=(2,)) for f in findings]


def problem(session, closed, remaining=()):
    return review_problem(session, session.current_draft, ReviewResult(
        "now", "session", "new", 1, Verdict.REVISE if remaining else Verdict.PASS,
        findings=tuple(remaining), verified_findings=tuple(closed)))


def jobs(session):
    return AgentExecution._pending_review_issues(AgentExecution.__new__(AgentExecution), session, session.current_draft.parent_id, session.messages)


def change(old, *new):
    return dict(previous_id=old, replacement_ids=list(new), reason="合并同一操作的验收")


def test_merge_uses_same_target_for_job_and_manual_and_checks_each_fix():
    session, findings = scenario([row("a", "保存"), row("b", "保存")],
                                 [row("c", "保存", "成功展示"), row("d", "刷新", "失败回滚")],
                                 [("a", "成功展示"), ("b", "失败回滚")], [change("a", "c"), change("b", "c")])
    assert [(f.target_item, f.closure_source_seqs) for f in jobs(session)] == [("c", [2]), ("c", [])]
    fixed, missing = [replace(f, target_item="c") for f in findings]
    assert problem(session, [fixed], [missing]) is None
    assert problem(session, [fixed, missing])
    assert problem(session, [fixed, replace(missing, target_item="d")])


def test_response_reference_without_any_edit_does_not_close_the_other_issue():
    session, (a, b) = scenario([row("a", "上传"), row("b", "下载", "正常返回")],
                               [row("a", "上传", "失败重试"), row("b", "下载", "正常返回")],
                               [("a", "失败重试"), ("b", "超时取消")])
    assert problem(session, [a], [b]) is None
    assert problem(session, [a, b])


def test_submission_rejects_old_or_combined_quote_but_accepts_current_goal_evidence():
    old = "导入前预览记录数。"
    current = "导入前预览书籍数。"
    condition = "附件另列，不并入书籍数"
    session, (history,) = scenario([row("FR-08", old)], [row("FR-08", current, condition)],
                                   [("FR-08", condition)])
    session.current_draft.content["goals"] = [old]
    for quote in (old, current + condition):
        stale = replace(history, summary=f"仍含糊。 当前稿原文「{quote}」")
        assert "当前稿原文不属于本版目标" in problem(session, [], [stale])[1]
    goal = replace(history, finding_id="goal", issue_id="goal", target_item="goals",
                   summary=f"项目目标还含糊。 当前稿原文「{old}」")
    assert problem(session, [history], [goal]) is None
    session.current_draft.content["goals"] = [current]
    assert "当前稿原文不属于本版目标" in problem(session, [history], [goal])[1]
    assert problem(session, [history]) is None


def test_identical_current_counterexamples_merge_without_merging_distinct_results():
    from backend.roles.design_stages import combine_reviews

    def finding(key, intro, result, quote="原句"):
        return dict(issue_id=key, target_item="FR-08", severity="blocking", status="open",
                    description=f"{intro}。反例：空书库导入后显示{result}。",
                    closure_condition="空库必须显示 0 本书", current_quote=quote, source_seqs=[1])

    def report(findings):
        return dict(findings=findings, verdict="REVISE", questions=[], source_seqs=[1])

    global_report = report([finding("global", "全局说明", "1 本书")])
    local_report = report([finding("same", "模块说明", "1 本书"),
                           finding("different", "模块说明", "2 本书"),
                           finding("other-quote", "模块说明", "1 本书", "另一原句")])
    merged = combine_reviews(global_report, [("backup", local_report)], [])
    assert len(merged["findings"]) == 3
    assert "global" in merged["module_reviews"]["backup"]["finding_ids"]


@pytest.mark.parametrize("changes", [[], [change("a")], [change("a", "b"), change("b", "a")],
                                     [change("a", "b"), change("a", "b")]])
def test_unresolved_lineage_can_remain_open_but_cannot_close(changes):
    session, findings = scenario([row("a", "保存")], [row("b", "保存", "已提交")], [("a", "已提交")], changes)
    assert problem(session, [], findings) is None
    assert problem(session, findings)


def test_list_uniqueness_checks_every_pair():
    before = [row("a", "保存", "已提交"), row("b", "保存", "已提交"), row("c", "刷新", "已显示")]
    after = [before[0], before[2]]
    session, findings = scenario(before, after, [("requirements", "清单不得重复")], [change("b", "a")])
    assert problem(session, findings) is None
    after.append(row("d", "刷新", "已显示"))
    assert problem(session, findings)


def test_module_identity_is_independent_of_local_id_and_preserves_other_failures():
    from backend.roles.design_stages import combine_reviews
    def report(key, description="超时失败"):
        finding = dict(issue_id=key, description=description, severity="blocking", status="open",
                       target_item="a", closure_condition="失败重试", source_seqs=[1], owner_role="product")
        return dict(verdict="REVISE", findings=[finding], questions=[], source_seqs=[1])
    local = [("m1", report("x")), ("m2", report("y")), ("m3", report("x", "权限不足"))]
    merged = combine_reviews(report("global"), local, [])
    assert len(merged["findings"]) == 2
    assert merged["module_reviews"]["m1"]["finding_ids"] == merged["module_reviews"]["m2"]["finding_ids"]
    assert merged == combine_reviews(report("global"), list(reversed(local)), [])



def test_global_review_cannot_occupy_a_local_key_with_a_different_finding():
    from backend.roles.design_stages import _module_key, combine_reviews

    issue = dict(issue_id="1", description="缺少开始时刻的反例", severity="blocking", status="open",
                 target_item="A", closure_condition="验证开始边界", source_seqs=[1], owner_role="product")
    key = _module_key(issue, set())
    local = dict(verdict="REVISE", findings=[issue], questions=[], source_seqs=[1])
    other = dict(issue, issue_id=key, description="缺少开始前一秒的正例", severity="advisory", source_seqs=[2])
    overall = dict(local, verdict="PASS", findings=[other])
    result = combine_reviews(overall, [("clock", local)], [])
    assert result["verdict"] == "REVISE"
    assert result["module_reviews"]["clock"]["finding_ids"] == [key]
    assert {item["issue_id"]: item["source_seqs"] for item in result["findings"]} == {
        key: [1], _module_key(other, set()): [2]}
    other["description"] = issue["description"]
    merged = combine_reviews(overall, [("clock", local)], [])
    assert len(merged["findings"]) == 1
    assert merged["findings"][0]["source_seqs"] == [1, 2]
    assert merged["findings"][0]["severity"] == "blocking"


def test_split_requires_each_successor_and_retains_original_identity():
    after = [row("a", "保存", "失败重试"), row("b", "提交", "正常成功")]
    session, (issue,) = scenario([row("old", "保存提交")], after,
                                 [("old", "失败重试")], [change("old", "b", "a")])
    job, = jobs(session)
    assert (job.original_target, job.successor_ids, job.target_item) == ("old", ["a", "b"], "a")
    resolved = replace(issue, target_item="a")
    assert problem(session, [resolved])
    after[1]["acceptance_criteria"].append("失败重试")
    assert problem(session, [resolved]) is None


def test_module_review_uses_history_and_global_cannot_lose_new_failure():
    from backend.roles.contracts import RoleRequest, build_messages
    from backend.roles.design_stages import DesignStages

    spec = json.loads((Path(__file__).resolve().parents[1] /
                       "backend/fixtures/meeting-discussion-spec.json").read_text(encoding="utf-8"))
    req_id = spec["requirements"][0]["id"]
    modules = [dict(id=mid, name=mid, source_seqs=[1]) for mid in ("m1", "m2", "other")]
    finding = dict(issue_id="old", target_item=req_id, severity="blocking", description="失败无提示",
                   closure_condition="失败显示提示", owner_role="product", source_seqs=[1])
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="t", user_input="复核", issues=[finding],
        messages=[dict(session_id="room", input_version=1, seq=1, role="user", text="需要失败提示")],
        draft=dict(id="d", session_id="room", input_version=1, revision=1, content=spec,
                   source_map={r["id"]: [1] for r in spec["requirements"]},
                   design_context=dict(module_index=modules, module_details=modules,
                                       requirement_scopes={req_id: {"module_ids": ["m1", "m2"]}})))

    async def run_unit(name, send, parse):
        return parse(await send(None))

    async def parallel(tasks):
        return await asyncio.gather(*tasks)

    async def send_role(scoped, prompt):
        module = scoped.logical_task_id.split(":")[-1]
        assert [i.issue_id for i in scoped.issues] == ([] if module == "other" else ["old"])
        found = [dict(finding, status="closed")] if scoped.issues else []
        local = module in {"m1", "m2"}
        if local:
            found.append(dict(finding, issue_id=module, description="重复提交", closure_condition="只提交一次",
                              status="open"))
        return json.dumps(dict(draft_id="d", text="已核查", source_seqs=[1], questions=[],
                               verdict="REVISE" if local else "PASS", findings=found))

    result = asyncio.run(DesignStages._review(None, request, build_messages(request), modules,
                                              run_unit, parallel, send_role))
    assert result["verdict"] == "REVISE"
    old, new = result["findings"]
    assert old["issue_id"] == "old" and old["status"] == "closed"
    for mid in ("m1", "m2"):
        assert result["module_reviews"][mid]["finding_ids"] == ["old", new["issue_id"]]


def test_later_blocking_finding_upgrades_all_module_verdicts():
    from backend.roles.design_stages import combine_reviews
    clean = dict(verdict="PASS", findings=[], questions=[], source_seqs=[1])
    issue = dict(issue_id="x", description="超时失败", severity="advisory", status="open",
                 target_item="a", closure_condition="失败重试", source_seqs=[1], owner_role="product")
    merged = combine_reviews(clean, [
        ("a", dict(clean, findings=[issue])),
        ("b", dict(clean, verdict="REVISE", findings=[dict(issue, severity="blocking", issue_id="y")])),
    ], [])
    assert merged["verdict"] == "REVISE"
    assert [m["verdict"] for m in merged["module_reviews"].values()] == ["REVISE", "REVISE"]


def test_unchanged_acceptance_requires_original_citation_and_specific_counterexample():
    original = dict(row("a", "保存", "超时后自动回滚"), source_seqs=[1])
    session, (finding,) = scenario([original], [original], [("a", "超时后自动回滚")])
    checked = replace(finding, source_seqs=(1,), summary="误报。验收原文「超时后自动回滚」。反例：断网超时仍写入，违反原文。")
    assert jobs(session)[0].closure_source_seqs == [1]
    assert jobs(session)[0].unchanged_criteria == ["超时后自动回滚"]
    assert problem(session, [checked]) is None
    assert problem(session, [replace(checked, summary="已复核超时后自动回滚")])
    assert problem(session, [replace(checked, summary="反例：断网时仍写入")])
    assert problem(session, [replace(checked, source_seqs=(2,))])
    assert problem(session, [replace(checked, summary="反例：超时后自动回滚")])
    session.current_draft.content["requirements"] = [dict(original, source_seqs=[1, 2])]
    assert problem(session, [finding])


def test_review_output_rejects_unquoted_false_alarm_before_submission():
    from backend.roles.contracts import PriorIssue, RoleRequest, RoleRuleError, SourceMessage, validate_output

    spec = json.loads((Path(__file__).resolve().parents[1] /
                       "backend/fixtures/meeting-discussion-spec.json").read_text(encoding="utf-8"))
    target = spec["requirements"][0]["id"]
    criterion = spec["requirements"][0]["acceptance_criteria"][0]
    issue = PriorIssue(issue_id="old", target_item=target, severity="blocking", description="超时仍写入",
                       closure_condition="超时自动回滚", owner_role="product", source_seqs=[1],
                       unchanged_criteria=[criterion])
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="复核", issues=[issue],
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="需要自动回滚")],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1, "content": spec,
               "source_map": {item["id"]: [1] for item in spec["requirements"]}, "design_context": {}})

    def output(description):
        return json.dumps({"draft_id": "d", "verdict": "PASS", "text": "复核完成", "source_seqs": [1], "questions": [],
                           "findings": [{"issue_id": "old", "target_item": target, "severity": "blocking",
                                         "owner_role": "product", "status": "closed", "description": description,
                                         "closure_condition": "超时自动回滚", "source_seqs": [1]}]})

    with pytest.raises(RoleRuleError, match="未修改条目的误报复核") as rejected:
        validate_output(request, output("已同时明确相关要求。"))
    assert "问题 old" in str(rejected.value)
    with pytest.raises(RoleRuleError, match="未修改条目的误报复核"):
        validate_output(request, output("反例：断网时仍写入。"))
    with pytest.raises(RoleRuleError, match="未修改条目的误报复核"):
        validate_output(request, output(f"验收原文「{criterion}」反例：失败。"))
    checked = validate_output(request, output(f"原验收条文「{criterion}」。反例：断网超时仍写入并提示成功。"))
    assert checked.findings[0].status == "closed"


def test_legacy_review_validation_failure_retries_with_output_diagnostic():
    from backend.discussions.agent_execution import AgentExecution, Job
    from backend.roles.contracts import RoleRequest, SourceMessage

    spec = json.loads((Path(__file__).resolve().parents[1] /
                       "backend/fixtures/meeting-discussion-spec.json").read_text(encoding="utf-8"))
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="task", session_id="room",
                          input_version=1, topic_id="T1", user_input="复核", issues=[],
                          messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user",
                                                  text="需要自动回滚")],
                          draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1,
                                 "content": spec, "source_map": {item["id"]: [1] for item in spec["requirements"]},
                                 "design_context": {}})
    job = Job(request=request, role="reviewer", kind="review", snapshot_ref="snap")
    recorded = []

    class Repo:
        def latest_attempt(self, session_id, task_id):
            return {"attempt_no": 2, "input_version": 1, "snapshot_ref": "snap",
                    "error": {"code": "VALIDATION_FAILED"}}

        def record_attempt(self, **fields):
            recorded.append(fields)

    service = SimpleNamespace(repo=Repo())
    number, diagnostic = AgentExecution._start(AgentExecution.__new__(AgentExecution), service, job, "owner")
    assert number == 3
    assert "未修改条目的误报复核" in diagnostic
    assert recorded[0]["status"] == "RUNNING"


def test_collection_requires_each_named_assertion_and_ignores_other_edits():
    before = [row("A1", "上传"), row("A2", "下载"), row("A3", "编辑")]
    after = [row("A1", "上传", "超时重试"), row("A2", "下载", "正常完成"), row("A3", "编辑", "超时重试")]
    session, findings = scenario(before, after, [("requirements", "超时重试")])
    issue = session.issues["issue-0"]
    assert problem(session, findings)
    issue.draft_refs = ("A1", "A2")
    assert problem(session, findings)
    after[1]["acceptance_criteria"].append("超时重试")
    assert problem(session, findings) is None
    assert jobs(session)[0].closure_source_seqs == [2]
    issue.draft_refs = ()
    issue.summary = "A1 和 A2 缺少超时重试"
    assert problem(session, findings) is None
    after[1]["source_seqs"] = [1]
    assert problem(session, findings)


def test_duplicate_submission_is_a_behavior_not_list_uniqueness():
    session, findings = scenario([row("A1", "提交")], [row("A1", "提交申请", "成功显示")],
                                 [("requirements", "重复提交只写一条")])
    session.issues["issue-0"].draft_refs = ("A1",)
    assert problem(session, findings)
    session.current_draft.content["requirements"][0]["acceptance_criteria"] = ["重复提交只写一条"]
    assert problem(session, findings) is None


def next_version(session, pending, rows, changes=()):
    parent = session.current_draft
    session.reviews.append(ReviewResult("r-" + parent.draft_id, "session", parent.draft_id, 1, Verdict.REVISE,
                                        findings=(pending,)))
    parent.current = False
    content = dict(schema_version=1, requirements=rows, requirement_changes=changes)
    session.drafts.append(DraftRevision("d-" + parent.draft_id, parent.version + 1, 1, content,
                                        parent_id=parent.draft_id))


def test_split_keeps_all_successors_and_requires_later_repair_after_rename():
    from backend.discussions.agent_execution import _revision_focus
    branch_a = row("a", "保存", "失败重试")
    branch_b = row("b", "提交", "显示成功")
    session, (finding,) = scenario([row("old", "保存提交")], [branch_a, branch_b],
                                   [("old", "失败重试")], [change("old", "a", "b")])
    pending = replace(finding, target_item="a")
    next_version(session, pending, [row("a", "保存", "失败重试", "显示时间"), branch_b])
    previous = AgentExecution.__new__(AgentExecution)._review_issues(session, "new", session.messages)
    assert previous[0].successor_ids == ["a", "b"]
    assert _revision_focus([pending], {"a": [1], "b": [1]}, previous) == ["a", "b"]
    assert jobs(session)[0].successor_ids == ["a", "b"]
    assert problem(session, [pending])
    next_version(session, pending, [branch_a, row("c", "提交", "显示成功")], [change("b", "c")])
    job, = jobs(session)
    assert job.original_target == "old" and job.successor_ids == ["a", "c"]
    assert problem(session, [pending])
    session.current_draft.content["requirements"][1]["acceptance_criteria"].append("失败重试")
    assert problem(session, [pending]) is None


def test_missing_successor_stays_open_in_later_round():
    session, (finding,) = scenario([row("old", "保存")], [row("other", "刷新", "正常")],
                                   [("old", "失败重试")], [change("old")])
    next_version(session, finding, [row("other", "刷新", "失败重试")])
    assert jobs(session)[0].successor_ids == []
    assert problem(session, [], [finding]) is None
    assert problem(session, [finding])


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("old_criteria", [(), ("失败重试",)])
def test_unrelated_changes_do_not_prove_fix_even_with_an_old_matching_assertion(batch, old_criteria):
    checks = [("a", "失败重试")]
    if batch:
        checks.append(("a", "显示时间"))
    session, findings = scenario([row("a", "保存", *old_criteria)],
                                 [row("a", "保存", *old_criteria, "显示时间")], checks)
    assert jobs(session)[0].closure_source_seqs == []
    assert problem(session, findings)
    if batch:
        assert problem(session, findings[1:], findings[:1]) is None


def test_retained_id_in_legacy_change_log_keeps_history_but_needs_actual_repair():
    before = [row("a", "保存", "显示结果")]
    after = [row("a", "保存", "显示结果", "写入失败时保留输入")]
    session, findings = scenario(before, after, [("a", "写入失败时保留输入")], [change("a", "a")])
    assert jobs(session)[0].successor_ids == ["a"]
    assert problem(session, findings) is None
    after[0]["acceptance_criteria"].pop()
    assert problem(session, findings)


def test_shared_response_cannot_close_a_second_unimplemented_result():
    from backend.discussions.readiness import repair_state
    session, (fixed, missing) = scenario([row("a", "上传")], [row("a", "上传", "超时返回错误")],
                                         [("a", "上传"), ("a", "上传")])
    for i, expected in enumerate(("超时返回错误", "拒绝重复提交")):
        issue = session.issues[f"issue-{i}"]
        issue.response = IssueResponse(issue.issue_id, "上传", "验收条文：" + expected, (1,))
    assert [item.closure_source_seqs for item in jobs(session)] == [[2], []]
    assert problem(session, [fixed], [missing]) is None
    assert problem(session, [fixed, missing])
    assert repair_state(session, session.current_draft, missing, session.issues["issue-1"])["stage"] == "missing_proof"


def test_historical_blocker_cannot_be_downgraded_as_optimization():
    from backend.roles.contracts import ReviewOutput, apply_delivery_impact, coalesce_findings
    base = dict(target_item="a", status="open", owner_role="product", severity="blocking",
                closure_condition="写入失败不显示成功", source_seqs=[1])
    old = SimpleNamespace(issue_id="old", description="失败仍提示成功")
    review = ReviewOutput.model_validate(dict(
        draft_id="d", verdict="REVISE", text="复核", source_seqs=[1], questions=[],
        findings=[dict(base, issue_id="old", delivery_impact="optimization", description="已整改一部分"),
                  dict(base, issue_id="repeat", description="失败仍提示成功。", source_seqs=[2]),
                  dict(base, issue_id="different", description="断电后仍提示成功"),
                  dict(base, issue_id="style", delivery_impact="optimization", description="可改善配色")]))
    apply_delivery_impact(review, [old])
    coalesce_findings(review, [old])
    assert [(i.issue_id, i.severity) for i in review.findings] == [
        ("old", "blocking"), ("different", "blocking"), ("style", "advisory")]
    assert review.findings[0].source_seqs == [1, 2]
    assert review.verdict == "REVISE"


def test_module_fix_cannot_borrow_evidence_from_a_linked_requirement(monkeypatch):
    from discussion_orchestration import review_validation
    updated = dict(row("a", "保存", "失败时保留输入"), module_ids=["ui"])
    session, _ = scenario([row("a", "保存")], [updated], [("ui", "提交失败")])
    issue = session.issues["issue-0"]
    issue.response = IssueResponse(issue.issue_id, "保留输入", "验收条文：失败时保留输入", (1,))
    monkeypatch.setattr(review_validation, "bound_design", lambda *_: {"modules": [{"id": "ui"}]})
    assert jobs(session)[0].closure_source_seqs == []
    update = dict(depends_on=[], interacts_with=[], acceptance_criteria=["成功时显示记录"], source_seqs=[2])
    session.current_draft.content["module_updates"] = {"ui": update}
    assert jobs(session)[0].closure_source_seqs == []
    update["acceptance_criteria"].append("失败时保留输入")
    assert jobs(session)[0].closure_source_seqs == [2]


def test_editorial_cross_check_stays_out_of_acceptance_without_dropping_product_steps():
    from discussion_orchestration.review_validation import requested_criterion

    clause = "打开 index.html，点击一次显示 1。再点击两次显示 3，刷新后显示 0。"
    assert requested_criterion("验收条文：" + clause + "另逐处核对修订成稿的模块与需求。") == clause
    assert requested_criterion("验收条文：" + clause + "另核对账户余额。") == clause + "另核对账户余额。"
    assert requested_criterion(clause) is None


def test_global_review_requires_all_parts_of_exact_repair_in_order():
    from discussion_orchestration.review_validation import implemented_blocker_targets

    first, second = "点击一次显示 1；", "再点击两次显示 3。"
    reply = IssueResponse("id", "逐次计数", "验收条文：" + first + second, (1,))
    issue = SimpleNamespace(response=reply, response_seq=2, source_seqs=(1,), closure_condition="逐次计数")
    def proofs(lines):
        draft = SimpleNamespace(content={"acceptance_criteria": lines})
        return implemented_blocker_targets(draft, issue).get("acceptance_criteria")
    assert proofs([first, second]) == proofs([first + second]) == {2}
    for lines in ([first], [second, first], [first, "其他。", second], [first, "再点击两次显示 2。"]):
        assert not proofs(lines)


@pytest.mark.parametrize("reverse", [False, True])
def test_provisional_targets_require_their_own_exact_condition_and_citation(reverse):
    from discussion_orchestration.review_validation import review_binding
    rows = [row("a", "界面", "初始内容为空。"), row("b", "校验", "不合规输入被拒绝。")]
    session, _ = scenario([], rows[::-1] if reverse else rows, [])
    session.reviews.clear()
    issue = SimpleNamespace(raised_by=Role.ARCHITECT, issue_id="new", draft_refs=[], source_seqs=(1,),
                            closure_condition="拒绝无效输入", response_seq=2,
                            response=SimpleNamespace(source_seqs=(1,), treatment="拒绝无效输入",
                                                     verification="验收条文：不合规输入被拒绝。"))

    def resolve(target="background"):
        return review_binding(session, session.current_draft, target, issue, issue.closure_condition)

    assert resolve().target == "b" and resolve().proofs == {2}
    assert not resolve("a").proofs
    issue.draft_refs = ["a"]
    assert resolve().target == "a" and not resolve().proofs
    issue.draft_refs = []
    rows[1]["source_seqs"] = [1]
    assert not resolve().proofs
    rows[1]["source_seqs"] = [1, 2]
    rows[0]["acceptance_criteria"] = rows[1]["acceptance_criteria"]
    assert not resolve().proofs
