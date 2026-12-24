"""Map a review response to a specific edit. Only the reviewer can close it."""

from collections.abc import Iterator
import hashlib
import json
from typing import TYPE_CHECKING

from discussion_orchestration.review_validation import contains_criterion, requested_criterion

if TYPE_CHECKING:
    from .contracts import PriorIssue, RoleRequest, ScribeOutput


def check_untouched_clauses(request, row):
    """An omitted clause must itself be the evidenced target, never a sibling."""
    from .contracts import RoleRuleError

    rid = row["id"]
    before = next((r for r in request.draft.content["requirements"] if r["id"] == rid), None)
    if not before:
        raise RoleRuleError("requirements/id 不在基准稿中")
    removed = set(before["acceptance_criteria"]) - set(row["acceptance_criteria"])
    evidence = [i.description for i in request.issues if i.severity == "blocking"
                and rid in (i.successor_ids if i.successor_ids is not None else [i.target_item])]
    for old in removed:
        if not any(text.endswith(f"当前稿原文「{old}」") for text in evidence):
            raise RoleRuleError(f"{rid}/acceptance_criteria 不得删除未被当前阻断明确指出的原验收条文")
    if row.get("text", before["text"]) != before["text"] and not any(
            text.endswith(f"当前稿原文「{before['text']}」") for text in evidence):
        raise RoleRuleError(f"{rid}/text 仅允许修改被当前阻断指出的正文")


def quote_entries(draft, target):
    """A model must explicitly select a field from this exact target and revision."""
    def entries():
        value = draft.content.get(target)
        if isinstance(value, str):
            yield "text", value
        elif isinstance(value, list):
            for i, text in enumerate(value):
                if isinstance(text, str):
                    yield str(i), text
        for row in draft.content.get("requirements", ()):
            if row["id"] == target:
                yield "text", row["text"]
                for i, line in enumerate(row.get("acceptance_criteria", ())):
                    yield f"acceptance_criteria/{i}", line

    for path, line in entries():
        data = json.dumps([draft.id, draft.input_version, target, path, line], ensure_ascii=False)
        yield path, "Q-" + hashlib.sha256(data.encode()).hexdigest()[:12], line


def quote_catalog(draft, targets):
    catalog = {}
    for key in targets:
        refs = {path: code for path, code, _ in quote_entries(draft, key)}
        if refs:
            catalog[key] = refs
    return catalog


def has_current_quote(draft, finding):
    """Match the frozen target, never historical messages or a different requirement."""
    quote, key = finding.current_quote, finding.target_item
    if not quote:
        return False
    content, design = draft.content, draft.design_context or {}
    def texts(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, (list, tuple)):
            for entry in value:
                yield from texts(entry)
        elif isinstance(value, dict):
            for name in ("name", "text", "acceptance_criteria", "conclusion", "topic", "description"):
                yield from texts(value.get(name))

    nodes = [content.get("product_name" if key == "@product_name" else key)]
    for rows in (content.get("requirements", []), design.get("module_details", []),
                 design.get("module_index", []), design.get("design_decisions", [])):
        nodes.extend(item for item in rows if isinstance(item, dict) and item.get("id") == key)
    if key.startswith("@"):
        from discussion_orchestration.candidate_references import candidate_objects
        nodes.extend(title for oid, _, title, _, _ in candidate_objects(content) if oid == key)
    # Full lines avoid accepting a truncated JSON example as a prefix of its correction.
    return any(quote == text.strip() for text in texts(nodes))


def assigned_repairs(request: "RoleRequest") -> Iterator[tuple["PriorIssue", list[str]]]:
    if request.kind != "draft" or not request.draft or request.draft.input_version != request.input_version:
        return
    editable = set(request.draft.source_map)
    if request.working_review:
        editable.update(entry.target_id for entry in request.working_review.entries if entry.section == "modules")
    for issue in request.issues:
        if issue.severity != "blocking" or not issue.treatment or not issue.closure_source_seqs:
            continue
        if issue.successor_ids is not None:
            yield issue, issue.successor_ids
        elif issue.target_item == "background" and issue.draft_refs:
            # Discussion items use a placeholder until an independent review binds the target.
            refs = editable.intersection(issue.draft_refs)
            if len(refs) == 1:
                yield issue, list(refs)
        else:
            yield issue, [issue.target_item]


def repair_plan(request: "RoleRequest") -> dict[str, dict[str, dict]]:
    """Show the scribe the exact acceptance text checked by missing_repairs."""
    from .contracts import _split_long_sentences

    plan = {}
    for issue, targets in assigned_repairs(request):
        clause = requested_criterion(issue.verification)
        for target in targets:
            edit = {"source_seqs": issue.closure_source_seqs}
            if clause and target == "acceptance_criteria":
                edit[target] = _split_long_sentences({target: [clause]}, target)[target]
            elif clause:
                edit["acceptance_criterion"] = clause
            plan.setdefault(target, {})[issue.issue_id] = edit
    return plan


def missing_repairs(request: "RoleRequest", output: "ScribeOutput", visible: set[int]) -> list[tuple[str, str]]:
    """Check explicit, independently attributable acceptance clauses before freezing.

    Only restore a dropped citation on an exact new clause. Do not inject role
    suggestions into the specification or infer completion from a message ID.
    """
    if not request.draft:
        return []
    before = {row["id"]: row for row in request.draft.content["requirements"]}
    after = {row["id"]: row for row in output.content["requirements"]}
    replacements = {change.previous_id: change.replacement_ids for change in output.requirement_changes}
    modules = {entry.target_id for entry in request.working_review.entries
               if entry.section == "modules"} if request.working_review else set()
    missing = []
    for issue, targets in assigned_repairs(request):
        clause = requested_criterion(issue.verification)
        prefixes = (issue.issue_id + "：", issue.issue_id + ":")
        if any(note.startswith(prefixes) and note[len(issue.issue_id) + 1:].strip() for note in output.disagreements):
            continue  # Explicit unresolved exception, never a closure.
        if not clause:
            continue  # Legacy free-form verification still goes to independent review.
        for target in targets:
            if target == "acceptance_criteria":
                if not contains_criterion(output.content.get(target, ()), clause):
                    missing.append((issue.issue_id, target))
                continue
            if target not in before:
                if target in modules:
                    update = output.module_updates.get(target)
                    if (not update or not contains_criterion(update.acceptance_criteria, clause)
                            or not set(update.source_seqs).intersection(issue.closure_source_seqs)):
                        missing.append((issue.issue_id, target))
                continue
            if (target in after and contains_criterion(before[target].get("acceptance_criteria", ()), clause)
                    and contains_criterion(after[target].get("acceptance_criteria", ()), clause)):
                continue  # Possible false alarm. Reviewer must quote and refute it.
            for rid in replacements.get(target, [target]):
                row = after.get(rid)
                if not row or not contains_criterion(row.get("acceptance_criteria", ()), clause):
                    missing.append((issue.issue_id, rid))
                    continue
                refs = [seq for seq in issue.closure_source_seqs if seq in visible]
                if not refs or (clause not in row["acceptance_criteria"]
                                and not set(refs).intersection(output.source_map[rid])):
                    missing.append((issue.issue_id, rid))
                    continue
                output.source_map[rid] = list(dict.fromkeys([*output.source_map[rid], *refs]))
                output.source_seqs = list(dict.fromkeys([*output.source_seqs, *refs]))
    return missing
