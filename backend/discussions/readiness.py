"""Read-only projection of the active candidate and its independent review."""

from discussion_orchestration.review_validation import finding_key
from discussion_orchestration.validation import blocking_issue_ids, review_hash_valid
from spec_handoff.signoff import check_signoff


def readiness(session, draft, version, signed, report, participants):
    review = session.review_of(draft.draft_id)
    status = session.status.value
    check = check_signoff(session, draft_id=draft.draft_id, input_version=session.input_version, report=report)
    blockers = {}
    advisory = 0
    if review:
        for f in review.findings:
            if f.severity.value != "blocking":
                advisory += 1
                continue
            key = finding_key(f)
            blockers[key] = dict(code="blocking_finding", issue_id=f.issue_id, finding_id=f.finding_id,
                                 target_item=f.target_item, summary=f.summary, close_condition=f.close_condition,
                                 responsible_role=f.responsible_role.value if f.responsible_role else None,
                                 source_seqs=list(f.source_seqs))
    for key in blocking_issue_ids(session, signing=True):
        issue = session.issues[key]
        item = blockers.setdefault(key, dict(code="unverified_issue" if issue.response_seq else "missing_response",
                                             summary=issue.summary, close_condition=issue.closure_condition,
                                             responsible_role=issue.assignee.value if issue.assignee else None,
                                             source_seqs=[]))
        item["issue_id"] = key
        refs = [*item["source_seqs"], *issue.source_seqs]
        if issue.response_seq:
            refs.append(issue.response_seq)
        item["source_seqs"] = list(dict.fromkeys(refs))
    for problem in check.findings:
        if problem.path.startswith(("/issues/", "/review/findings/")) or problem.path == "/status":
            continue
        blockers[problem.code.value, problem.path] = dict(code=problem.code.value, path=problem.path,
                                                         summary=problem.message, source_seqs=[])
    reason = None
    if status == "completed" and signed:
        action = "signed"
    elif status == "paused":
        action = "resume"
    elif status == "canceled" or session.tasks:
        action = "wait"
    elif draft.input_version != session.input_version or draft.working_schema_version is not None or not report.ok:
        action, reason = "inspect", "invalid_candidate"
    elif status == "clarifying" and review and review.verdict.value == "needs_input" and review.questions:
        action = "answer"
    elif status == "reviewing" and any(p["role"] == "reviewer" and p["status"] == "failed" for p in participants):
        action, reason = "retry_review", "review_failed"
    elif status == "reviewing":
        action = "wait"
    elif status != "awaiting_confirmation":
        action = "inspect"
    elif not review or not review_hash_valid(draft, review) or any(
            f.path in ("/review_id", "/draft", "/review") for f in check.findings):
        action, reason = "inspect", "invalid_review"
    elif check.ok:
        action = "sign"
    else:
        action, reason = "revise", review.stop_reason or "unresolved"
    return dict(draft_id=draft.draft_id, review_id=review.review_id if review else None,
                input_version=session.input_version, state_version=version, can_sign=action == "sign",
                next_action=action, stop_reason=reason, blockers=list(blockers.values()), advisory_count=advisory)
