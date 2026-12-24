from copy import deepcopy
from types import SimpleNamespace as Obj

import pytest

from backend.discussions.consolidation import automatic, consolidate, selected, suggestions
from backend.discussions.errors import ApiError
from backend.roles.contracts import check_draft_changes, RoleRuleError
from discussion_orchestration.engine import DiscussionEngine
from discussion_orchestration.enums import Severity, Verdict


def row(rid, text, seq, module):
    return dict(id=rid, kind="functional", priority="must", text=text, source_seqs=[seq],
                module_ids=[module], scope="modules", acceptance_criteria=[f"验收{seq}"])


def test_cross_module_approval_keeps_sources_scope_links_and_lineage():
    rows = [row("A", "断网时添加待办，恢复网络后自动同步", 1, "storage"),
            row("B", "离线时新增待办，网络恢复后自动上传", 2, "sync"),
            row("C", "【待验证】保留历史版本", 3, "sync")]
    content = dict(requirements=rows, design_decisions=[dict(id="D", requirement_ids=["A", "B", "C"])])
    before = deepcopy(content)
    assert automatic(rows, set()) == {"C": None}
    assert suggestions(rows) == [{"id": "B", "target": "A"}, {"id": "C", "target": None}]
    result = selected(content, ["B", "C"])
    assert content == before
    kept, = result["requirements"]
    assert kept["module_ids"] == ["storage", "sync"]
    assert kept["source_seqs"] == [1, 2]
    assert kept["acceptance_criteria"] == ["验收1", "验收2"]
    assert result["removed_requirement_ids"] == ["B", "C"]
    assert result["requirement_changes"][0]["replacement_ids"] == ["A"]
    assert result["design_decisions"][0]["requirement_ids"] == ["A"]
    policy = result["design_decisions"][1]
    assert policy["status"] == "deferred" and policy["source_seqs"] == [3]
    assert policy["id"] in result["requirement_changes"][1]["reason"]
    for invalid in ([], ["A"], ["B", "B"], ["old"], [None]):
        with pytest.raises(ApiError):
            selected(content, invalid)


def test_exact_duplicates_prefer_original_id_without_merging_priority_conflicts():
    original = row("old", "保存离线待办", 1, "local")
    copy = {**original, "id": "new", "source_seqs": [2]}
    different = {**copy, "id": "optional", "priority": "could"}
    rows = [copy, original, different]
    choices = automatic(rows, {"old"})
    assert choices == {"new": "old"}
    result = consolidate({"requirements": rows}, {"old"}, choices)
    assert result["removed_requirement_ids"] == []
    assert result["requirements"][0]["source_seqs"] == [1, 2]


def test_revision_requires_new_evidence_for_independent_additions():
    request = Obj(draft=Obj(source_map={"A": [1]}), issues=[],
                  messages=[Obj(role="user", seq=1), Obj(role="user", seq=3)])
    output = Obj(source_map={"A": [1], "B": [1]}, requirement_changes=[])
    with pytest.raises(RoleRuleError, match="source_map/B"):
        check_draft_changes(request, output)
    output.source_map["B"] = [3]
    check_draft_changes(request, output)


def test_no_progress_only_counts_consecutive_revisions_of_same_input():
    drafts = [Obj(draft_id=i, parent_id=i-1, input_version=1) for i in range(1, 4)]
    issue = Obj(severity=Severity.BLOCKING)
    reviews = [Obj(draft_id=i, verdict=Verdict.REVISE, input_version=1, findings=[issue]*i) for i in range(1, 4)]
    session = Obj(drafts=drafts, reviews=reviews)
    assert DiscussionEngine._two_stalled_revisions(session, drafts[-1])
    reviews[-1].findings = [issue]
    assert not DiscussionEngine._two_stalled_revisions(session, drafts[-1])
    reviews[-1].findings = [issue]*3
    drafts[0].input_version = 0
    assert not DiscussionEngine._two_stalled_revisions(session, drafts[-1])


def test_historical_review_follows_declared_replacement_without_closing_the_issue():
    from discussion_orchestration.review_validation import _successors

    previous = {"old": {"source_seqs": [1]}}
    current = {"A": {"source_seqs": [1]}, "B": {"source_seqs": [1]}}
    change = {"previous_id": "old", "replacement_ids": ["A"], "reason": "merge"}
    assert _successors("old", previous, current, [change]) == ("A",)
    assert not _successors("unknown", previous, current, [change])
    change["replacement_ids"] = ["A", "B"]
    assert _successors("old", previous, current, [change]) == ("A", "B")
    current["B"]["source_seqs"] = [2]
    assert not _successors("old", previous, current, [change])
    change["replacement_ids"] = []
    assert not _successors("old", previous, current, [change])


def test_review_dedup_keeps_separate_history_and_merges_only_new_identical_conditions():
    from backend.roles.contracts import coalesce_findings, ReviewOutput

    def finding(key, seq, condition="只保留一套同步规则", status="open"):
        return dict(issue_id=key, severity="blocking", target_item="requirements", owner_role="architect",
                    description="same failure" if key == "new" or key == "original" else key, closure_condition=condition, source_seqs=[seq], status=status)

    review = ReviewOutput.model_validate(dict(
        draft_id="d", verdict="REVISE", text="复核", source_seqs=[1], questions=[],
        findings=[finding("new", 4), finding("original", 1), finding("another", 2),
                  finding("different", 3, "离线写入必须成功"), finding("verified", 5, status="closed")],
        module_reviews={"M": dict(verdict="REVISE", finding_ids=["new"], source_seqs=[4])}))
    coalesce_findings(review, [Obj(issue_id=k) for k in ("original", "another", "verified")])
    assert [item.issue_id for item in review.findings] == ["original", "another", "different", "verified"]
    assert review.findings[0].source_seqs == [1, 4]
    assert review.module_reviews["M"].finding_ids == ["original"]
    assert review.findings[-1].status == "closed"


def test_global_requirement_finding_requires_cited_response_and_acceptance():
    from discussion_orchestration.review_validation import implemented_blocker_targets

    issue = Obj(response=Obj(source_seqs=[1], treatment="写入", verification="刷新"), source_seqs=[1],
                response_seq=8, closure_condition="刷新后保存")
    item = row("FR", "本地保存", 1, "store")
    draft = Obj(content=dict(requirements=[item]))
    assert "requirements" not in implemented_blocker_targets(draft, issue)
    item["source_seqs"].append(8)
    assert implemented_blocker_targets(draft, issue)["requirements"] == {8}
    item["acceptance_criteria"] = []
    assert "requirements" not in implemented_blocker_targets(draft, issue)


def test_reducing_advisories_does_not_mask_stalled_delivery():
    drafts = [Obj(draft_id=i, parent_id=i-1, input_version=1) for i in range(1, 4)]
    reviews = [Obj(draft_id=i, verdict=Verdict.REVISE, input_version=1,
                   findings=[Obj(severity=Severity.BLOCKING)] + [Obj(severity=Severity.MAJOR)] * (3-i))
               for i in range(1, 4)]
    assert DiscussionEngine._two_stalled_revisions(Obj(drafts=drafts, reviews=reviews), drafts[-1])
