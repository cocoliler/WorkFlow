"""Review invariants shared by model results and manual submissions."""

from collections.abc import Mapping

from .candidate_references import bound_design, candidate_review_targets
from .enums import IssueStatus, ReasonCode, Role, Severity, Verdict
from .validation import (
    blocking_issue_ids, candidate_uses_replaced_answer, citation_problem, normalize_issue_text, replaced_answer_seqs,
)


def review_parent(session, draft):
    if draft.parent_id:
        return session.review_of(draft.parent_id)
    # Older snapshots predate explicit parent links.
    parent = next((item for item in session.drafts if item.version == draft.version - 1), None)
    return session.review_of(parent.draft_id) if parent else None


def revision_target(draft, original):
    """Follow an explicit merge, or review the whole requirement set after a split/deletion."""
    if original not in draft.content.get("removed_requirement_ids", ()):
        return original
    for change in draft.content.get("requirement_changes", ()):
        if change.get("previous_id") == original:
            refs = change.get("replacement_ids", ())
            if len(refs) == 1 and any(row["id"] == refs[0] for row in draft.content["requirements"]):
                return refs[0]
            return "requirements"
    return original


def finding_key(finding):
    return finding.issue_id or finding.finding_id


def answered_blockers(session):
    return {
        issue.issue_id: issue for issue in session.issues.values()
        if issue.input_version == session.input_version and issue.status == IssueStatus.ANSWERED
        and issue.response is not None and issue.severity == Severity.BLOCKING
    }


def implemented_blocker_targets(draft, issue):
    """为本次回应寻找冻结规格中既有落实内容又可追溯的复核目标。"""
    if not issue.response or issue.response_seq is None:
        return {}
    treatment = {issue.response_seq} | (set(issue.response.source_seqs) - set(issue.source_seqs))
    targets = {}
    for entry in draft.content.get("requirements", ()):
        if not isinstance(entry, Mapping) or not entry.get("id") or not entry.get("acceptance_criteria"):
            continue
        if proofs := treatment.intersection(entry.get("source_seqs", ())):
            targets.setdefault(entry["id"], set()).update(proofs)
            # A whole-list finding (e.g. duplicates) needs a real, cited implementation too.
            targets.setdefault("requirements", set()).update(proofs)
            for module in entry.get("module_ids", ()):
                targets.setdefault(module, set()).update(proofs)
    for mid, update in draft.content.get("module_updates", {}).items():
        if update.get("acceptance_criteria") and (proofs := treatment.intersection(update.get("source_seqs", ()))):
            targets.setdefault(mid, set()).update(proofs)
    for decision in draft.content.get("design_decisions", ()):
        if (isinstance(decision, Mapping) and decision.get("status") == "accepted"
                and (proofs := treatment.intersection(decision.get("source_seqs", ())))):
            targets.setdefault(decision["id"], set()).update(proofs)
    conditions = tuple(filter(None, map(normalize_issue_text,
                                        (issue.closure_condition, issue.response.treatment, issue.response.verification))))
    for section in ("background", "goals", "target_users", "technical_constraints", "development_constraints",
                    "delivery_requirements", "acceptance_criteria", "supplemental_text", "confirmed_assumptions"):
        entries = draft.content.get(section, ())
        entries = (entries,) if isinstance(entries, str) else entries
        if any(condition in normalize_issue_text(entry)
               for entry in entries if isinstance(entry, str) for condition in conditions):
            targets[section] = treatment
    return targets


def provisional_blocker_target(issue, target):
    """旧的讨论问题在找不到具体规格条目时沿用背景占位，独立评审项始终保留原目标。"""
    return issue.raised_by != Role.REVIEWER and target == "background"


def review_problem(session, draft, review):
    mismatch = ReasonCode.CONTRACT_MISMATCH
    if not review.review_id.strip() or any(item.review_id == review.review_id for item in session.reviews):
        return mismatch, "评审 ID 不能为空或重复"
    findings = (*review.findings, *review.verified_findings)
    keys = [finding_key(item) for item in findings]
    display_ids = {item.finding_id for item in findings}
    if len(display_ids) != len(findings) or len(set(keys)) != len(keys) or any(
        not all(value.strip() for value in (finding_key(item), item.finding_id, item.target_item,
                                            item.summary, item.close_condition))
        for item in findings
    ):
        return mismatch, "每条评审发现必须具备唯一标识、目标、说明和关闭条件"

    superseded = replaced_answer_seqs(session)
    if candidate_uses_replaced_answer(draft.content, superseded, draft.source_seqs):
        return ReasonCode.CROSS_SESSION_REFERENCE, "当前冻结稿仍引用已替换的回答"
    citations = (*review.source_seqs, *(seq for item in findings for seq in item.source_seqs))
    if problem := citation_problem(session, citations, None):
        return problem
    if superseded.intersection(citations):
        return ReasonCode.CROSS_SESSION_REFERENCE, "评审不能使用已被替换的回答作为依据"

    parent_review = review_parent(session, draft)
    historical = {finding_key(item): item for item in parent_review.findings} if parent_review else {}
    answered = answered_blockers(session)
    tracked = historical.keys() | answered.keys()
    if not tracked <= set(keys):
        return ReasonCode.REVIEW_PASS_WITH_BLOCKING, "评审必须逐条复核上一版的问题和本轮待验证的阻断问题"
    requirements = {
        entry["id"]: entry for entry in draft.content.get("requirements", ())
        if isinstance(entry, Mapping) and isinstance(entry.get("id"), str)
    }
    try:
        working = bound_design(session, draft)
    except ValueError as exc:
        return mismatch, str(exc)
    targets, ambiguous = candidate_review_targets(draft.content, working.get("modules", ()), working.get("constraints", ()))
    if ambiguous:
        return mismatch, "候选规格包含重复对象 ID：" + "、".join(sorted(ambiguous))
    modules = {row["id"] for row in working.get("modules", ())}
    for module_id, report in review.module_reviews.items():
        if (module_id not in modules or not isinstance(report, Mapping)
                or report.get("verdict") not in {"PASS", "REVISE", "NEEDS_INPUT"}
                or not isinstance(report.get("finding_ids"), (tuple, list))
                or any(not isinstance(key, str) or key not in keys for key in report["finding_ids"])
                or not isinstance(report.get("source_seqs"), (tuple, list))
                or any(type(seq) is not int or seq < 1 for seq in report["source_seqs"])):
            return mismatch, "模块评审必须关联当前冻结稿及其发现"
        if problem := citation_problem(session, report["source_seqs"], None):
            return problem
        if superseded.intersection(report["source_seqs"]):
            return ReasonCode.CROSS_SESSION_REFERENCE, "模块评审不能引用已替换的回答"
    for item in findings:
        key = finding_key(item)
        original = historical.get(key)
        issue = answered.get(key)
        if key not in tracked and key in session.issues:
            return mismatch, "新评审发现不能复用其他讨论问题的 ID"
        historical_closure = key in tracked and item in review.verified_findings
        if draft.content.get("schema_version") and not historical_closure and (
            item.target_item not in targets or not item.source_seqs
        ):
            return mismatch, "新评审发现必须引用冻结稿中的条目与可追溯依据"
        if original:
            matches_target = item.target_item in (original.target_item, revision_target(draft, original.target_item)) or (
                issue and provisional_blocker_target(issue, original.target_item)
                and item.target_item in implemented_blocker_targets(draft, issue)
            )
            if not matches_target or (item.severity, item.close_condition) != (original.severity, original.close_condition):
                return mismatch, "复核必须沿用上一版评审的目标、严重程度和关闭条件"
        if issue and item.severity != issue.severity:
            return mismatch, "复核不能改变待验证问题的严重程度"
        if issue and not original and issue.closure_condition and item.close_condition != issue.closure_condition:
            return mismatch, "复核不能改变待验证问题的关闭条件"

    for item in review.verified_findings:
        key = finding_key(item)
        if key not in tracked or not item.source_seqs:
            return mismatch, "通过的复核必须关联已跟踪的问题和证据"
        issue = answered.get(key)
        original = historical.get(key)
        if issue and draft.content.get("schema_version"):
            implemented = implemented_blocker_targets(draft, issue)
            proofs = implemented.get(item.target_item, set()) - superseded
            if not proofs.intersection(item.source_seqs):
                return mismatch, "阻断问题的关闭必须引用回应证据及有落实记录的冻结规格条目"
        relevant = set(original.source_seqs if original else ()) - superseded
        if issue:
            relevant.update((*issue.source_seqs, *issue.response.source_seqs))
            if issue.response_seq is not None:
                relevant.add(issue.response_seq)
        relevant.difference_update(superseded)
        requirement = requirements.get(item.target_item)
        if requirement:
            relevant.update(requirement.get("source_seqs", ()))
        if relevant and not relevant.intersection(item.source_seqs):
            return ReasonCode.CROSS_SESSION_REFERENCE, "复核必须引用与该问题或当前稿件条目相关的证据"

    has_blocker = any(item.severity == Severity.BLOCKING for item in review.findings)
    if review.verdict == Verdict.PASS and (has_blocker or blocking_issue_ids(session)):
        return ReasonCode.REVIEW_PASS_WITH_BLOCKING, "仍有关键问题未关闭，不能给出通过结论"
    if review.verdict == Verdict.NEEDS_INPUT and (not has_blocker or not review.questions):
        return mismatch, "等待用户补充需要至少一个阻断问题和明确提问"
    if review.verdict != Verdict.NEEDS_INPUT and review.questions:
        return mismatch, "只有等待用户补充的评审可以提交提问"
    if any(not question.strip() for question in review.questions) or set(review.question_options) - set(review.questions):
        return mismatch, "评审问题必须有内容，选项必须对应本次问题"
    if review.verdict == Verdict.REVISE and (
        not review.findings or any(item.responsible_role not in session.review_roles() for item in review.findings)
    ):
        return ReasonCode.REVISE_WITHOUT_RESPONSIBLE_ROLE, "退回修订必须为每个问题指定负责角色"
    return None
