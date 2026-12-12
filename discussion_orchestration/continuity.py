"""Proof of completed work across a narrow answer. No task or review is replayed."""

from .enums import IssueStatus, MessageKind, Role, SessionStatus, Severity, WaitingFor


def completed_evidence(session, answer):
    if (not session.adaptive_convergence or session.status != SessionStatus.CLARIFYING
            or session.waiting_for != WaitingFor.USER_INPUT or not session.agenda
            or not session.initial_draft or session.initial_draft.working_schema_version != 2
            or session.tasks or session.drafts or answer.interaction_id
            or not answer.reply_to_seq or any(m.replaces_answer_seq for m in session.messages)):
        return {}
    prompt = next((m for m in session.messages if m.seq == answer.reply_to_seq), None)
    if (not prompt or prompt.kind != MessageKind.CLARIFICATION or prompt.role != Role.HOST
            or prompt.input_version != session.input_version or not prompt.issue_ids
            or prompt.topic_id != session.topic_id or prompt.seq != answer.seq - 1):
        return {}
    item = session.current_item()
    for key in prompt.issue_ids:
        issue = session.issues.get(key)
        if (not issue or not item or issue.topic_id != item.topic_id or issue.input_version != session.input_version
                or issue.severity == Severity.BLOCKING or not issue.draft_refs
                or not set(issue.draft_refs) <= set(item.draft_refs)
                or issue.user_decision_scope in {"mandatory_constraint", "product_goal", "product_scope", "business_policy"}):
            return {}
    proof = {}
    for topic in session.agenda.items:
        tid = topic.topic_id
        if (tid == session.topic_id or tid not in session.closed_topics or tid not in session.challenged_topics
                or not topic.draft_refs or topic.depends_on is None
                or not set(topic.required_roles) <= session.covered_statements.get(tid, set())
                or any(i.topic_id == tid and i.input_version == session.input_version and (
                    i.status != IssueStatus.CLOSED or i.severity == Severity.BLOCKING) for i in session.issues.values())):
            continue
        carried = set(session.topic_evidence.get(tid, ()))
        records = [m for m in session.messages if m.topic_id == tid and m.substantive
                   and (m.input_version == session.input_version or m.seq in carried)
                   and m.kind in {MessageKind.STATEMENT, MessageKind.CHALLENGE, MessageKind.RESPONSE,
                                  MessageKind.DECISION, MessageKind.INTEGRATION}]
        if (set(topic.required_roles) <= {m.role for m in records if m.kind == MessageKind.STATEMENT}
                and any(m.kind == MessageKind.CHALLENGE and m.role == Role.CHALLENGER for m in records)
                and any(m.kind == MessageKind.INTEGRATION and m.role == Role.HOST for m in records)):
            proof[tid] = tuple(m.seq for m in records)
    return proof


def reusable_topics(session, agenda):
    """Fail closed on scope changes, unbound edits, topology changes and missing proof."""
    new = agenda.working_draft
    if not (session.topic_evidence and session.agenda and new and session.previous_outlines
            and new.content.get("generation_strategy") == "incremental"):
        return {}
    old = session.previous_outlines[-1]
    if old.draft_id != new.parent_id or old.input_version + 1 != session.input_version:
        return {}
    before, after = old.content.get("content", {}), new.content.get("content", {})
    local = {"modules", "business_flows", "scenarios", "suggestions"}
    if any(before.get(k) != after.get(k) for k in (before.keys() | after.keys()) - local):
        return {}
    answer = next((m for m in reversed(session.messages) if m.kind == MessageKind.USER_INPUT and m.substantive), None)
    if not answer or answer.input_version != old.input_version:
        return {}
    affected = set()
    relations = {}
    for section in local:
        left, right = before.get(section, ()), after.get(section, ())
        if [obj.get("id") for obj in left] != [obj.get("id") for obj in right]:
            return {}
        for prev, obj in zip(left, right):
            key = obj.get("id")
            if not key:
                return {}
            linked = {ref for k, refs in obj.items() if k.endswith("_ids") or k in ("depends_on", "interacts_with")
                      for ref in (refs or ())}
            linked.update(step.get("module_id") for step in obj.get("steps", ()))
            relations[key] = linked | {obj.get("parent_id"), obj.get("module_id"), obj.get("target_id")}
            if prev != obj:
                # Structural edits (public interfaces, actors, dependencies,
                # flow steps, etc.) cannot be narrowed on text evidence alone.
                editable = {"text", "source_seqs", "acceptance_criteria"}
                if any(prev.get(k) != obj.get(k) for k in (prev.keys() | obj.keys()) - editable):
                    return {}
                if answer.seq not in obj.get("source_seqs", ()) or not any(
                        prev.get(k) != obj.get(k) for k in ("text", "acceptance_criteria")):
                    return {}
                affected.add(key)
    active = session.current_item()
    if not affected or not active or not affected <= set(active.draft_refs):
        return {}
    while True:
        more = {key for key, refs in relations.items() if refs & affected} - affected
        if not more:
            break
        affected.update(more)
    reusable = {}
    for topic in agenda.items:
        tid = topic.topic_id
        if (tid in session.topic_evidence and session.agenda.item(tid) == topic
                and not affected.intersection(topic.draft_refs)
                and set(topic.depends_on or ()) <= reusable.keys()):
            reusable[tid] = session.topic_evidence[tid]
    return reusable
