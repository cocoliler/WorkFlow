"""Map a review response to a specific edit. Only the reviewer can close it."""

from collections.abc import Iterator
import hashlib
import json
from typing import TYPE_CHECKING

from discussion_orchestration.review_validation import contains_criterion, matched_criteria, requested_criterion

if TYPE_CHECKING:
    from .contracts import PriorIssue, RoleRequest, ScribeOutput


def _issue_evidence(request, rid):
    """Blocking issue descriptions that govern this target (redirected targets included)."""
    for issue in request.issues:
        if issue.severity != "blocking":
            continue
        targets = issue.successor_ids if issue.successor_ids is not None else [issue.target_item]
        if rid in targets:
            yield issue.description


def quoted_clauses(request, rid, clauses):
    """Old clauses a blocking issue explicitly names as 当前稿原文; only these may be replaced."""
    evidence = list(_issue_evidence(request, rid))
    return {old for old in clauses
            if any(text.endswith(f"当前稿原文「{old}」") for text in evidence)}


def retained_criteria(request):
    """Existing acceptance clauses that the writer must keep verbatim for repaired targets."""
    if request.kind != "draft" or not request.draft or not request.issues:
        return {}
    rows = {row["id"]: row for row in request.draft.content.get("requirements", ())}
    targets = set(request.revision_focus)
    for issue in request.issues:
        if issue.severity == "blocking":
            targets.update(issue.successor_ids if issue.successor_ids is not None else [issue.target_item])
    keep = {}
    for rid in sorted(targets & rows.keys()):
        clauses = list(rows[rid].get("acceptance_criteria", ()))
        retained = [old for old in clauses if old not in quoted_clauses(request, rid, clauses)]
        if retained:
            keep[rid] = retained
    return keep


def check_untouched_clauses(request, row):
    """An omitted clause must itself be the evidenced target, never a sibling."""
    from .contracts import RoleRuleError

    rid = row["id"]
    before = next((r for r in request.draft.content["requirements"] if r["id"] == rid), None)
    if not before:
        raise RoleRuleError("requirements/id 不在基准稿中")
    removed = set(before["acceptance_criteria"]) - set(row["acceptance_criteria"])
    quoted = quoted_clauses(request, rid, before["acceptance_criteria"])
    for old in sorted(removed - quoted):
        raise RoleRuleError(
            f"{rid}/acceptance_criteria 不得删除未被当前阻断点名的原验收条文「{old}」；"
            "请逐字保留原条文并追加新条文，只有当前阻断以‘当前稿原文「…」’点名的条文才可替换")
    if row.get("text", before["text"]) != before["text"] and not any(
            text.endswith(f"当前稿原文「{before['text']}」") for text in _issue_evidence(request, rid)):
        raise RoleRuleError(f"{rid}/text 仅允许修改被当前阻断指出的正文")


def _quote_lines(draft, target):
    """Use one projection for the advertised codes and the server-side lookup."""
    design = draft.design_context or {}
    if target in design.get("ambiguous_ids", ()):
        return
    value = draft.content.get("product_name" if target == "@product_name" else target)
    if isinstance(value, str):
        yield "text", value
    elif isinstance(value, (tuple, list)):
        for i, text in enumerate(value):
            if isinstance(text, str):
                yield str(i), text
    if target.startswith("@") and target != "@product_name":
        from discussion_orchestration.candidate_references import candidate_objects
        for oid, _, title, _, _ in candidate_objects(draft.content):
            if oid == target:
                yield "text", title

    # A module's index entry repeats its name. Prefer the original detail row.
    for rows in (draft.content.get("requirements", ()), design.get("module_details", ()),
                 design.get("module_index", ()), design.get("design_decisions", ()),
                 design.get("constraint_details", ())):
        matches = [row for row in rows if isinstance(row, dict) and row.get("id") == target]
        if not matches:
            continue
        if len(matches) != 1:
            return
        for key in ("text", "acceptance_criteria", "name", "objective", "conclusion", "topic",
                    "description", "non_responsibilities", "local_constraints", "interfaces"):
            item = matches[0].get(key)
            if isinstance(item, str):
                yield key, item
            elif isinstance(item, (tuple, list)):
                for i, text in enumerate(item):
                    if isinstance(text, str):
                        yield f"{key}/{i}", text
        return


def quote_entries(draft, target):
    for path, line in _quote_lines(draft, target):
        if not line.strip():
            continue
        data = json.dumps([draft.id, draft.revision, draft.input_version, target, path, line], ensure_ascii=False)
        yield path, "Q-" + hashlib.sha256(data.encode()).hexdigest()[:12], line.strip()


def quote_catalog(draft, targets):
    catalog = {}
    for key in targets:
        refs = {path: code for path, code, _ in quote_entries(draft, key)}
        if refs:
            catalog[key] = refs
    return catalog


def resolve_quote(entries, quote):
    """Accept a bound reference or a unique complete line, never a paraphrase or substring."""
    if not quote:
        return None
    if quote.startswith("Q-"):
        matches = [line for _, code, line in entries if code == quote]
    else:
        matches = [line for _, _, line in entries if line == quote]
        if not matches:
            if (quote[0], quote[-1]) in {("「", "」"), ("“", "”")}:
                quote = quote[1:-1]
            # Only presentation around a full line may change. Keep JSON, signs and all whitespace.
            matches = [line for _, _, line in entries if line == quote or line == quote + "。"]
    return matches[0] if len(matches) == 1 else None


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
    rows = {row["id"]: row for row in request.draft.content["requirements"]} if request.draft else {}
    for issue, targets in assigned_repairs(request):
        clause = requested_criterion(issue.verification)
        for target in targets:
            edit = {"source_seqs": issue.closure_source_seqs}
            if clause and target == "acceptance_criteria":
                edit[target] = _split_long_sentences({target: [clause]}, target)[target]
            elif clause:
                edit["acceptance_criterion"] = clause
            if target in rows:
                cited = [old for old in rows[target].get("acceptance_criteria", ())
                         if issue.description.endswith(f"当前稿原文「{old}」")]
                if cited:
                    edit["reviewed_criteria"] = cited
            plan.setdefault(target, {})[issue.issue_id] = edit
    return plan


def apply_selected_repair_criteria(request, output, visible):
    """Expand explicitly selected response clauses on the existing requirement."""
    from .contracts import RoleRuleError

    if not output.repair_criterion_ids:
        return
    plan = repair_plan(request)
    rows = {row["id"]: row for row in output.content["requirements"]}
    existing = set(request.draft.source_map) if request.draft else set()
    assigned = {key for rid, edits in plan.items() if rid in existing for key in edits}
    for target, ids in output.repair_criterion_ids.items():
        if target not in existing or target not in rows or (request.revision_focus and target not in request.revision_focus):
            raise RoleRuleError("repair_criterion_ids 只能选择本轮可修订的既有需求")
        criteria = rows[target]["acceptance_criteria"]
        applied = False
        for key in dict.fromkeys(ids):
            edit = plan.get(target, {}).get(key, {})
            if not edit:
                if key in assigned:
                    raise RoleRuleError(f"repair_criterion_ids/{target} 的 {key} 没有本目标可引用的整改条文")
                # Historical/unassigned IDs cannot carry text or another target's
                # evidence. Required repairs are checked on the final draft.
                continue
            clause = edit.get("acceptance_criterion")
            refs = [seq for seq in edit.get("source_seqs", ()) if seq in visible]
            if not clause or not refs:
                raise RoleRuleError(f"repair_criterion_ids/{target} 的 {key} 没有本目标可引用的整改条文")
            if not contains_criterion(criteria, clause):
                criteria.append(clause)
            applied = True
            output.source_map[target] = list(dict.fromkeys([*output.source_map[target], *refs]))
            output.source_seqs = list(dict.fromkeys([*output.source_seqs, *refs]))
        if applied:
            check_untouched_clauses(request, rows[target])


def missing_repairs(request: "RoleRequest", output: "ScribeOutput", visible: set[int]) -> list[tuple[str, str]]:
    """Check explicit, independently attributable acceptance clauses before freezing.

    Only restore a dropped citation on an exact new clause. Do not inject role
    suggestions into the specification or infer completion from a message ID.
    """
    if not request.draft:
        if not request.scribe_contract or request.directed or request.previous_requirement_ids:
            return []
        missing = []
        for issue in request.issues:
            if (issue.target_item != "background" or issue.draft_refs or issue.severity != "blocking"
                    or not issue.closure_source_seqs or not issue.treatment):
                continue
            clause = requested_criterion(issue.verification)
            prefixes = (issue.issue_id + "：", issue.issue_id + ":")
            if not clause or any(s.startswith(prefixes) and s[len(issue.issue_id) + 1:].strip()
                                 for s in output.disagreements):
                continue
            # Do not choose a target, add a clause or silently attribute a
            # discussion response. The author must supply one unambiguous pair.
            witnesses = [row for row in output.content["requirements"]
                         if matched_criteria(row.get("acceptance_criteria", ()), clause)
                         and set(issue.closure_source_seqs).intersection(visible, output.source_map.get(row["id"], ()))]
            if len(witnesses) != 1:
                missing.append((issue.issue_id, "首稿验收"))
        return missing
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
