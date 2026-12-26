"""Match a targeted revision against completed independent module reviews."""

from hashlib import sha256
import json

from .prompt_builder import PROMPT_VERSION, SCHEMA_VERSION, policy_version


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def review_inputs(request, provider, *, real):
    draft = request.draft
    design = draft.design_context
    required = {"module_details", "module_index", "requirement_scopes", "design_decisions", "ambiguous_ids", "flow_index"}
    if not design or not required <= design.keys():
        return None
    modules = {item["id"]: item for item in design["module_details"]}
    requirements = {item["id"]: item for item in draft.content["requirements"]}
    scopes = design["requirement_scopes"]
    decisions = design["design_decisions"]
    if (not modules or design["ambiguous_ids"] or len(modules) != len(design["module_index"])
            or set(modules) != {item["id"] for item in design["module_index"]}
            or set(requirements) != set(draft.source_map) or scopes.keys() - requirements.keys()):
        return None
    evidence = {m.seq: (m.role, m.text) for m in request.messages}
    local = {mid: [] for mid in modules}
    common = {key: value for key, value in draft.content.items() if key not in ("product_name", "requirements")}
    underlying = getattr(provider, "provider", provider)
    # Keep this projection aligned with module_review. Explicit citations are hashed separately.
    shared = [common, design["flow_index"], PROMPT_VERSION, SCHEMA_VERSION, request.scribe_contract, policy_version(request),
              real, [(m.seq, m.text) for m in request.messages
                     if m.role == "user" and m.seq not in draft.rename_approval_seqs],
              type(provider).__module__, type(provider).__qualname__, getattr(provider, "model", None),
              getattr(underlying, "max_tokens", None), request.allowed_roles]
    links = {}

    def attach(item, owners, seqs):
        if not seqs or set(seqs) - evidence.keys() or set(owners) - modules.keys():
            return False
        record = [item, [(seq, evidence[seq]) for seq in seqs]]
        if not owners:
            shared.append(record)
        for mid in owners:
            local[mid].append(record)
        return True

    for mid, module in modules.items():
        refs = [*module.get("depends_on", ()), *module.get("interacts_with", ())]
        if module.get("parent_id"):
            refs.append(module["parent_id"])
        if set(refs) - modules.keys() or not attach(module, [mid], module.get("source_seqs")):
            return None
        links[mid] = sorted(set(refs))
    for rid, req in requirements.items():
        scope = scopes.get(rid, {})
        if not attach([req, scope], scope.get("module_ids", ()), draft.source_map[rid]):
            return None
    for decision in decisions:
        if (set(decision.get("requirement_ids", ())) - requirements.keys()
                or not attach(decision, decision.get("module_ids", ()), decision.get("source_seqs"))):
            return None
    for change in design.get("requirement_changes", ()):
        if not isinstance(change, dict):
            return None
        for mid, rows in local.items():
            if any(mid in scopes.get(key, {}).get("module_ids", ()) for key in change.get("replacement_ids", ())):
                rows.append(change)
    for issue in request.issues:
        targets = {issue.target_item, *(issue.successor_ids or ())}
        if len(targets) > 1:
            # Joint reassessments read other modules' successor text and evidence.
            shared.append([issue.model_dump(mode="json"), sorted(targets),
                           [requirements.get(key) for key in sorted(targets)]])
            for mid in modules:
                if any(mid in scopes.get(key, {}).get("module_ids", ()) for key in targets):
                    links[mid] = sorted(set(links[mid]).union(*(
                        scopes.get(key, {}).get("module_ids", ()) for key in targets)) - {mid})
        for mid, rows in local.items():
            if (mid in targets or any(mid in scopes.get(key, {}).get("module_ids", ()) for key in targets)
                    or any(d["id"] in targets and mid in d.get("module_ids", ()) for d in decisions)):
                rows.append([issue.model_dump(mode="json"), [(seq, evidence.get(seq)) for seq in issue.source_seqs]])
    return {"shared": digest(shared), "links": links, "modules": {mid: digest(rows) for mid, rows in local.items()}}


def reusable_modules(current, prior):
    if not current or not prior or current["shared"] != prior.get("shared") or current["links"] != prior.get("links"):
        return set()
    modules = current["modules"]
    if modules.keys() != prior.get("modules", {}).keys():
        return set()
    changed = {mid for mid in modules if modules[mid] != prior["modules"][mid]}
    pending = list(changed)
    while pending:
        target = pending.pop()
        for mid, refs in current["links"].items():
            if mid not in changed and target in refs:
                changed.add(mid)
                pending.append(mid)
    return modules.keys() - changed


def seed_reviews(request, provider, repo, state, *, real):
    inputs = review_inputs(request, provider, real=real)
    state["review_inputs"] = inputs
    parent = request.draft.review_parent
    if not inputs or not parent:
        return
    previous = repo.completed_review(request.session_id, parent["task"])
    if not previous:
        return
    units = previous["units"]
    final = units.get("final", {})
    if (final.get("draft_id") != parent["draft"] or digest(final.get("module_reviews")) != digest(parent["reports"])
            or set(parent["reports"]) != inputs["modules"].keys()):
        return
    reusable = reusable_modules(inputs, previous.get("review_inputs"))
    for mid in inputs["modules"]:
        key = f"review:{mid}"
        report = units.get(key)
        if (not report or report.get("draft_id") != parent["draft"] or not report.get("source_seqs")
                or previous.get("review_hashes", {}).get(mid) != digest(report)):
            return
    for mid in reusable:
        key = f"review:{mid}"
        report = units[key]
        # run_unit validates the original result again against the new scoped request.
        state["units"].setdefault(key, {**report, "draft_id": request.draft.id})
