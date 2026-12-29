"""Review invariants shared by model results and manual submissions."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .candidate_references import bound_design, candidate_objects, candidate_review_targets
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


def finding_key(finding):
    return finding.issue_id or finding.finding_id


def split_current_quote(description):
    """Read a trailing quotation without treating the review rationale as evidence."""
    match = re.search(r"\s*当前稿原文「(.+)」\s*。?$", description, re.S)
    return (description[:match.start()].strip() or description, match[1]) if match else (description, None)


def frozen_requirement_quote(draft, target, quote):
    """Check explicit requirement and top-level quotations at submission."""
    for entry in draft.content.get("requirements", ()):
        if entry["id"] == target:
            return quote in (entry.get("text"), *entry.get("acceptance_criteria", ()))
    if target in draft.content:
        value = draft.content[target]
        if isinstance(value, str):
            return quote == value
        if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
            return quote in value
    if target.startswith("@"):
        return any(key == target and title == quote for key, _, title, _, _ in candidate_objects(draft.content))
    return None  # Module/decision quotations are resolved by the review role.


def answered_blockers(session):
    return {
        issue.issue_id: issue for issue in session.issues.values()
        if issue.input_version == session.input_version and issue.status == IssueStatus.ANSWERED
        and issue.response is not None and issue.severity == Severity.BLOCKING
    }


def matched_criteria(entries, clause):
    """Require full clauses within one target. Ignore only sentence-boundary punctuation."""
    if clause in entries:
        return (clause,)
    if not clause or any(not isinstance(entry, str) for entry in entries):
        return ()
    # Do not split quoted values or decimal punctuation inside a test.
    pieces, quoted, escaped, start = [], False, False, 0
    for i, ch in enumerate(clause):
        if ch == '"' and not escaped:
            quoted = not quoted
        if not quoted and ch in "。；！？":
            pieces.append(clause[start:i])
            start = i + 1
        escaped = not escaped and ch == "\\"
    pieces.append(clause[start:])
    parts = [p.strip() for p in pieces if p.strip()]
    if len(parts) > 1:
        # A later step can depend on its predecessor. Never sort steps, skip intervening
        # conditions, erase negation or use loose substring matches to prove a repair.
        normalized = [entry.strip().removesuffix("。").removesuffix("；") for entry in entries]
        for start in range(len(entries) - len(parts) + 1):
            if normalized[start:start + len(parts)] == parts:
                return tuple(entries[start:start + len(parts)])
    return ()


def contains_criterion(entries, clause):
    """Preserve the original contiguous split and allow fully witnessed separate clauses."""
    if matched_criteria(entries, clause):
        return True
    for start, first in enumerate(entries):
        if not isinstance(first, str) or not first or not clause.startswith(first):
            continue
        combined = first
        for part in entries[start + 1:]:
            if combined == clause or not combined.endswith(("。", "！", "？", "；")):
                break
            if not isinstance(part, str) or not part or not clause.startswith(part, len(combined)):
                break
            combined += part
        if combined == clause:
            return True
    return False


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
        if section == "acceptance_criteria" and (clause := requested_criterion(issue.response.verification)):
            if contains_criterion(entries, clause):
                targets[section] = treatment
            continue
        if any(condition in normalize_issue_text(entry)
               for entry in entries if isinstance(entry, str) for condition in conditions):
            targets[section] = treatment
    return targets


def provisional_blocker_target(issue, target):
    """旧的讨论问题在找不到具体规格条目时沿用背景占位，独立评审项始终保留原目标。"""
    return issue.raised_by != Role.REVIEWER and target == "background"


@dataclass(frozen=True)
class ReviewBinding:
    target: str
    successors: tuple[str, ...]
    # None means ordinary historical citations suffice. Empty means keep open.
    proofs: frozenset[int] | None
    original_criteria: tuple[str, ...] = ()


def _requirements(content):
    return {r["id"]: r for r in content.get("requirements", ()) if isinstance(r, Mapping) and r.get("id")}


def _successors(target, previous, current, changes):
    # Older candidates recorded ordinary edits as A -> A. The row still
    # exists on both sides, so this is continuity, never evidence of repair.
    def is_rewrite(entry):
        key = entry.get("previous_id")
        return (isinstance(key, str) and key in previous and key in current
                and entry.get("replacement_ids") in ([key], (key,)))

    rows = [r for r in changes if isinstance(r, Mapping) and r.get("previous_id") == target]
    if not rows:
        return (target,) if target in current else ()
    if len(rows) == 1 and is_rewrite(rows[0]):
        return (target,)
    if len(rows) != 1 or target not in previous or target in current or not rows[0].get("reason"):
        return ()
    ids = rows[0].get("replacement_ids")
    if (not isinstance(ids, (list, tuple)) or not all(isinstance(k, str) for k in ids)
            or len(set(ids)) != len(ids)):
        return ()
    old = previous[target]
    for key in ids:
        new = current.get(key)
        if not new or any(isinstance(r, Mapping) and r.get("previous_id") == key and not is_rewrite(r)
                          for r in changes):
            return ()
        # Explicit lineage alone cannot redirect an issue to an unrelated module or source.
        for field in ("module_ids", "source_seqs"):
            if old.get(field) and new.get(field) and set(old[field]).isdisjoint(new[field]):
                return ()
        if old.get("kind", "functional") != new.get("kind", "functional"):
            return ()
    return tuple(sorted(ids))


def _assertions(row):
    return tuple(normalize_issue_text(s) for s in (row.get("text", ""), *row.get("acceptance_criteria", ())))


def verification_clause(verification):
    """A role can supply one ready-to-use test, separately from its rationale."""
    if not verification:
        return ""
    return re.sub(r"^验收条文\s*[:：]\s*", "", verification.strip())


def requested_criterion(verification):
    """Free-form legacy notes never become binding acceptance text."""
    clause = verification_clause(verification)
    if not clause or clause == verification.strip():
        return None
    # Keep the full response for review. Editorial cross-checks are not product behaviour.
    return re.split(r"(?<=。)\s*另(?:逐处|逐项)?核对(?=(?:修订成稿|成稿|规格正文|草稿))",
                    clause, maxsplit=1)[0]


def _collection_proofs(issue, condition, previous, current, changes, implemented):
    """Limit a collection assertion to named items, never infer scope from a response number."""
    if not issue or not issue.response:
        return set()
    mentioned = f"{issue.summary} {condition}"
    keys = previous.keys() | current.keys()
    refs = {ref for ref in keys if re.search(r"(?<![A-Za-z0-9_-])" + re.escape(ref) + r"(?![A-Za-z0-9_-])",
                                              mentioned)}
    refs.update(ref for ref in issue.draft_refs if ref != "requirements")
    if not refs or not refs <= keys:
        return set()
    checks = {normalize_issue_text(s) for s in (condition, verification_clause(issue.response.verification))} - {""}
    common = None
    for ref in sorted(refs):
        successors = _successors(ref, previous, current, changes)
        if not successors:
            return set()
        for key in successors:
            criteria = _assertions(current[key])[1:]
            old = _assertions(previous[ref])[1:] if ref in previous else ()
            if not any(check in criterion for criterion in criteria if criterion not in old for check in checks):
                return set()
            sources = set(implemented.get(key, ()))
            common = sources if common is None else common & sources
    return common or set()


@dataclass(frozen=True)
class RequirementLineage:
    origin: str
    successors: tuple[str, ...]
    initial: tuple[str, ...]
    # Last transition can be a merge. Do not count inherited text as a fresh edit.
    inherited: dict[str, set[str]]


def _parent_draft(session, draft):
    if draft.parent_id:
        return next((d for d in session.drafts if d.draft_id == draft.parent_id), None)
    return next((d for d in session.drafts if d.version == draft.version - 1), None)


def requirement_lineage(session, draft, issue_id, target):
    """Replay only this issue's ancestor chain. A displayed ID is just one branch."""
    chain = [draft]
    seen = {draft.draft_id}
    while issue_id and (parent := _parent_draft(session, chain[-1])):
        if parent.draft_id in seen:
            return RequirementLineage(target, (), (), {})
        review = session.review_of(parent.draft_id)
        prior = next((f for f in review.findings if finding_key(f) == issue_id), None) if review else None
        if not prior:
            break
        target = prior.target_item
        chain.append(parent)
        seen.add(parent.draft_id)
    previous = _requirements(chain[-1].content)
    if target not in previous:
        return None
    initial = _assertions(previous[target])
    ids = (target,)
    inherited = {}
    for version in reversed(chain[:-1]):
        current = _requirements(version.content)
        changes = version.content.get("requirement_changes") or ()
        inherited = {}
        for ref in ids:
            mapped = _successors(ref, previous, current, changes)
            if not mapped:
                return RequirementLineage(target, (), initial, {})
            for key in mapped:
                inherited.setdefault(key, set()).update(_assertions(previous[ref]))
                if key in previous:
                    inherited[key].update(_assertions(previous[key]))
        ids = tuple(sorted(inherited))
        previous = current
    return RequirementLineage(target, ids, initial, inherited)


def _matches_check(assertion, checks):
    if any(check in assertion for check in checks):
        return True
    # A named action and a concrete outcome may instantiate an abstract acceptance check.
    for check in checks:
        if not re.search(r"状态|结果|数值", check) or re.search(r"\d|不得|禁止|不能", check):
            continue
        for action in re.findall(r"([一-鿿]{2})后", check):
            if re.search(re.escape(action) + r"后?(?:显示|返回|变为|为)[一-鿿]{0,4}[0-9]+", assertion):
                return True
    return False


def review_binding(session, draft, target, issue, condition, *, issue_id=None):
    """Resolve an original review target once for both prompt projection and submission."""
    unchanged = ReviewBinding(target, (target,), None)
    if not draft.content.get("schema_version"):
        return unchanged
    parent = _parent_draft(session, draft)
    previous = _requirements(parent.content) if parent else {}
    current = _requirements(draft.content)
    changes = draft.content.get("requirement_changes") or ()
    if not isinstance(changes, (list, tuple)):
        changes = ()
    implemented = implemented_blocker_targets(draft, issue) if issue else {}
    criterion = requested_criterion(issue.response.verification) if issue and issue.response else None
    if issue and provisional_blocker_target(issue, target):
        refs = [ref for ref in issue.draft_refs if ref in implemented]
        if criterion and not issue.draft_refs:
            # One response can cover several independent issues. A shared
            # source number is not an assignment to the first requirement.
            refs = [key for key, row in current.items() if key in implemented
                    and matched_criteria(row.get("acceptance_criteria", ()), criterion)]
            if len(refs) > 1:
                return ReviewBinding(target, (target,), frozenset())
        target = next(iter(refs or implemented), target)
    if criterion and target not in current and target != "requirements":
        updates = draft.content.get("module_updates", {})
        if target in updates or any(module["id"] == target for module in bound_design(session, draft).get("modules", ())):
            # A requirement citing the same batched response cannot prove a module change.
            update = updates.get(target, {})
            evidence = implemented.get(target, set()).intersection(update.get("source_seqs", ()))
            if not contains_criterion(update.get("acceptance_criteria", ()), criterion):
                evidence.clear()
            if evidence and parent:
                prior = next((m for m in bound_design(session, parent).get("modules", ()) if m["id"] == target), {})
                if all(prior.get(field) == update.get(field)
                       for field in ("acceptance_criteria", "depends_on", "interacts_with")):
                    return ReviewBinding(target, (target,), frozenset(prior.get("source_seqs", ())), (criterion,))
            return ReviewBinding(target, (target,), frozenset(evidence))
    if target == "requirements":
        proofs = set()
        # Duplicate submissions and unique business keys are not duplicate requirements.
        list_subject = re.search(r"清单|需求|条目|规格|requirement|list", condition, re.I)
        uniqueness = re.search(r"重复|去重|唯一|duplicate|unique", condition, re.I)
        if uniqueness and (list_subject or condition.strip() in {"去重", "无重复", "不得重复"}):
            texts = [_assertions(row)[0] for row in current.values()]
            covered = all(_successors(key, previous, current, changes) for key in previous)
            if (previous and current and covered and all(texts) and len(set(texts)) == len(texts)
                    and all(row.get("acceptance_criteria") for row in current.values())):
                for key, row in current.items():
                    if key not in previous or _assertions(row) != _assertions(previous[key]) or any(
                            key in _successors(old, previous, current, changes) for old in previous.keys() - current.keys()):
                        proofs.update(implemented.get(key, ()) if issue else row.get("source_seqs", ()))
        else:
            proofs = _collection_proofs(issue, condition, previous, current, changes, implemented)
        return ReviewBinding(target, (target,), frozenset(proofs))
    lineage = requirement_lineage(session, draft, issue_id or (issue.issue_id if issue else None), target)
    if lineage is not None and not lineage.successors:
        return ReviewBinding(target, (), frozenset())
    if not lineage and target not in previous and target not in current:
        decisions = {d.get("id"): d for d in draft.content.get("design_decisions", ()) if isinstance(d, Mapping)}
        if target in decisions and decisions[target].get("status") != "accepted":
            return ReviewBinding(target, (target,), frozenset())
        if issue:
            return ReviewBinding(target, (target,), frozenset(implemented.get(target, ())))
        return unchanged
    ids = lineage.successors if lineage else _successors(target, previous, current, changes)
    if not ids:
        return ReviewBinding(target, (), frozenset())
    if ids == (target,) and target in previous and _assertions(current[target]) == _assertions(previous[target]):
        # No edit: only the original source and an independent refutation can close a false alarm.
        sources = set(previous[target].get("source_seqs", ())) & set(current[target].get("source_seqs", ()))
        if issue:
            sources.discard(issue.response_seq)
        criteria = tuple(c for c in current[target].get("acceptance_criteria", ()) if c.strip())
        return ReviewBinding(target, ids, frozenset(sources if criteria else ()), criteria)
    if not issue and ids == (target,):
        return unchanged
    proofs = set()
    checks = [condition]
    if issue and issue.response:
        checks.extend((issue.response.treatment, verification_clause(issue.response.verification)))
    checks = {normalize_issue_text(check) for check in checks} - {""}
    for key in ids:
        row = current[key]
        assertions = set(_assertions(row))
        old = lineage.inherited.get(key, set()) if lineage else set()
        if criterion:
            # A batch of issues can share one response seq. Only this issue's
            # observable result is evidence for this item.
            matching = {normalize_issue_text(text) for text in matched_criteria(
                row.get("acceptance_criteria", ()), criterion)}
        else:
            matching = {text for text in assertions if _matches_check(text, checks)}
        if not row.get("acceptance_criteria") or not matching:
            return ReviewBinding(ids[0], ids, frozenset())
        if not matching - old:
            # A sibling repaired in an earlier split revision remains covered, but
            # never supplies proof for the current response or a different branch.
            if (len(ids) > 1 and lineage and matching - set(lineage.initial)
                    and row.get("source_seqs")):
                continue
            return ReviewBinding(ids[0], ids, frozenset())
        evidence = implemented.get(key, ()) if issue else row.get("source_seqs", ())
        if not evidence:
            return ReviewBinding(ids[0], ids, frozenset())
        proofs.update(evidence)
    return ReviewBinding(ids[0], ids, frozenset(proofs))


def false_alarm_problem(summary, criteria):
    """Unchanged-target false alarms need a verbatim original criterion and a concrete counterexample."""
    explanation = summary
    for criterion in criteria:
        explanation = explanation.replace(criterion.strip(), "")
    counterexample = re.search(r"(?:反例|反证|counterexample)\s*[:：]?\s*([^。；;\n]+)", explanation, re.I)
    if explanation == summary or not counterexample or len(normalize_issue_text(counterexample[1])) < 4:
        return "未修改条目的误报复核须引用原验收条文并说明具体反例"
    return None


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
    bindings = {}
    for item in findings:
        key = finding_key(item)
        if item in review.findings and item.severity == Severity.BLOCKING:
            _, quote = split_current_quote(item.summary)
            if quote is not None and frozen_requirement_quote(draft, item.target_item, quote) is False:
                return mismatch, f"当前稿原文不属于本版目标（问题 {key}，目标 {item.target_item}）"
        original = historical.get(key)
        issue = answered.get(key)
        if key not in tracked and key in session.issues:
            return mismatch, "新评审发现不能复用其他讨论问题的 ID"
        binding = None
        if key in tracked:
            binding = review_binding(session, draft, original.target_item if original else "background",
                                     issue, original.close_condition if original else issue.closure_condition or "", issue_id=key)
            bindings[key] = binding
            if draft.content.get("schema_version") and item.target_item != binding.target:
                return mismatch, "复核必须沿用上一版评审的目标或可追溯的后继目标"
        unresolved = binding and not binding.successors
        if draft.content.get("schema_version") and item not in review.verified_findings and (
            (item.target_item not in targets and not unresolved) or not item.source_seqs
        ):
            return mismatch, "新评审发现必须引用冻结稿中的条目与可追溯依据"
        if original:
            if (item.target_item, item.severity, item.close_condition) != (
                    binding.target, original.severity, original.close_condition):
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
        binding = bindings[key]
        if binding.proofs is not None:
            proofs = binding.proofs - superseded
            if not proofs.intersection(item.source_seqs):
                return mismatch, "阻断问题的关闭必须引用回应证据及有落实记录的冻结规格条目"
        if binding.original_criteria:
            if problem := false_alarm_problem(item.summary, binding.original_criteria):
                return mismatch, f"{problem}（问题 {key}）"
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
