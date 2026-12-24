"""Candidate object identities shared by review validation and the design index."""

from collections import Counter
from collections.abc import Mapping
from hashlib import sha256


def text_object_key(parent, kind, value):
    digest = sha256(value.strip().encode()).hexdigest()[:24]
    return f"{parent}:{kind}:{digest}"


def candidate_objects(content, modules=(), constraints=(), decisions=None):
    """Yield (id, kind, title, evidence, parent) from explicit candidate data."""
    sections = {"goals": "goal", "target_users": "actor", "technical_constraints": "constraint",
                "development_constraints": "constraint", "confirmed_assumptions": "assumption",
                "acceptance_criteria": "acceptance", "background": "positioning",
                "requirements": "requirements", "product_name": "product_name"}
    occurrences = Counter()

    def text_items(parent, kind, values, evidence):
        for value in values:
            if isinstance(value, str):
                key = text_object_key(parent, kind, value)
                occurrences[key] += 1
                yield f"@{key}:{occurrences[key]}", kind, value, evidence, parent

    for section, value in content.items():
        key = "@product_name" if section == "product_name" else section
        kind = sections.get(section, "section")
        title = str(value) if isinstance(value, str) or section == "delivery_requirements" else section
        yield key, kind, title, None, None
        if section in sections and isinstance(value, (list, tuple)) and section != "requirements":
            yield from text_items(key, kind, value, None)
    for row in content.get("requirements", ()):
        if not isinstance(row, Mapping) or not row.get("id"):
            continue
        kind = "nonfunctional_requirement" if row.get("kind") == "nonfunctional" else "requirement"
        yield row["id"], kind, row.get("text", ""), row.get("source_seqs", ()), None
        yield from text_items(row["id"], "acceptance", row.get("acceptance_criteria", ()), row.get("source_seqs", ()))
    for rows, kind, title in ((content.get("pain_points", ()), "pain_point", "text"),
                              (content.get("risks", ()), "risk", "text"), (modules, "module", "name"),
                              (constraints, "constraint", "text"),
                              (content.get("design_decisions", ()) if decisions is None else decisions, "decision", "topic")):
        for row in rows:
            if isinstance(row, Mapping) and row.get("id"):
                yield row["id"], kind, row.get(title, row["id"]), row.get("source_seqs", ()), None


def candidate_review_targets(content, modules=(), constraints=(), decisions=None):
    counts = Counter(key for key, *_ in candidate_objects(content, modules, constraints, decisions))
    # product_name is the public alias for the indexed @product_name section.
    if "product_name" in counts and "@product_name" in counts:
        counts["product_name"] += 1
        counts["@product_name"] += 1
    targets = {key for key, count in counts.items() if count == 1}
    if "@product_name" in targets:
        targets.add("product_name")
    return targets, {key for key, count in counts.items() if count > 1}


def bound_design(session, draft):
    """Read the candidate's original working revision with approved delivery updates."""
    from .delivery_constraints import effective_constraints

    linked = session.working_base_of(draft)
    if not linked and draft.based_on_working_draft_id:
        raise ValueError("候选版本绑定的工作稿不可用")
    working = linked.content["content"] if linked else {}
    updates = draft.content.get("module_updates", {})
    if updates:
        modules = []
        for module in working.get("modules", ()):
            if update := updates.get(module["id"]):
                sources = dict.fromkeys([*module.get("source_seqs", ()), *update["source_seqs"]])
                module = {**module, **update, "source_seqs": list(sources)}
            modules.append(module)
        working = {**working, "modules": modules}
    if draft.patch_metadata:
        return {**working, "constraints": effective_constraints(session, draft, working.get("constraints", ()))}
    return working
