"""Project Design Package assembled from a single versioned candidate."""

from dataclasses import asdict, replace
from io import BytesIO
import json
from hashlib import sha256
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from typing import Literal

from pydantic import Field

from backend.initial_drafts.contracts import DesignDecision, DraftModel, Positive, RequirementScope, Text, WorkingDraftContent
from discussion_orchestration.delivery_constraints import effective_constraints as resolve_delivery_constraints
from backend.initial_drafts.validation import InitialDraftQualityGate
from discussion_orchestration.candidate_references import candidate_review_targets, bound_design
from spec_handoff import DraftSpec, content_hash

from .errors import ApiError
from .spec_patch import content_hash as candidate_hash


class DecisionApproval(DraftModel):
    action: Literal["accept", "reject", "defer"]
    reason: Text = Field(max_length=800)
    expected_state_version: Positive


def approve_decision(service, session_id, draft_id, decision_id, command, replay, request_id):
    if recorded := service._replay(*replay):
        return recorded
    service._reject_model_credential(command.reason)
    session, meta = service._load(session_id)
    if recorded := service._check_version(session_id, command.expected_state_version, meta, replay=replay):
        return recorded
    draft = session.current_draft
    if not draft or draft.draft_id != draft_id or draft.input_version != session.input_version:
        raise ApiError("REVISION_CONFLICT", "请选择当前版本中的设计决策", status=409)
    if session.status.value != "awaiting_confirmation":
        raise ApiError("REVISION_CONFLICT", "请在候选规格评审完成后处理设计决策", status=409)
    decisions = list(draft.content.get("design_decisions", ()))
    index = next((index for index, item in enumerate(decisions) if item["id"] == decision_id), None)
    if index is None:
        raise ApiError("NOT_FOUND", "该版本没有此设计决策", status=404)
    original = decisions[index]
    status = {"accept": "accepted", "reject": "rejected", "defer": "deferred"}[command.action]
    if status == original["status"] or original["status"] == "superseded" or (
        original["status"] != "proposed" and not original.get("reconsiderable", True)
    ):
        raise ApiError("REVISION_CONFLICT", "当前决策状态不支持此操作", status=409)
    approval_seq = session.last_seq + 1
    decisions[index] = {**original, "status": status, "source_seqs": [*original["source_seqs"], approval_seq]}
    next_content = {**draft.content, "design_decisions": decisions}
    next_version = draft.version + 1
    result = replace(draft, draft_id=f"{session_id}-v{next_version}", version=next_version,
                     parent_id=draft_id, review_id=None, current=True, content=next_content,
                     source_seqs=tuple(dict.fromkeys((*draft.source_seqs, approval_seq))),
                     patch_metadata={"content_hash": candidate_hash(next_content), "review_scope": "targeted",
                                     "review_focus": [decision_id], "decision_id": decision_id})
    label = {"accepted": "采纳", "rejected": "否决", "deferred": "延后"}[status]
    decision = service.engine.publish_validated_patch(
        session, result, working=False, description=f"{label}设计决策 {decision_id}。{command.reason}",
        decision_id=decision_id)
    return service._commit(session, meta, decision, action="apply_spec_patch", idempotency=replay, request_id=request_id,
                           payload={"draft_id": result.draft_id, "decision_id": decision_id, "decision_status": status})


def working_base(session, draft):
    return session.working_base_of(draft)


def working_content(session, draft):
    linked = working_base(session, draft)
    if not linked:
        return WorkingDraftContent()
    raw = linked.content["content"]
    if draft.content.get("module_updates"):
        raw = {**raw, "modules": bound_design(session, draft)["modules"]}
    return WorkingDraftContent.model_validate(raw)


def review_context(session, draft):
    working = working_content(session, draft)
    focus = set((draft.patch_metadata or {}).get("review_focus", ()))
    for item in draft.content.get("requirements", ()):
        if item["id"] in focus:
            focus.update(parse_scope(item).module_ids)
    modules = sorted(working.modules, key=lambda item: item.id not in focus)
    bound = bound_design(session, draft)
    targets, ambiguous = candidate_review_targets(draft.content, bound.get("modules", ()), bound.get("constraints", ()))
    return {
        "review_target_ids": sorted(targets),
        "closed_issue_ids": [key for key, issue in getattr(session, "issues", {}).items()
                             if key.startswith("module-") and issue.status.value == "closed"],
        "ambiguous_ids": sorted(ambiguous),
        "module_index": [{"id": item.id, "name": item.name, "parent_id": item.parent_id,
                          "interacts_with": list(item.interacts_with), "depends_on": list(item.depends_on)}
                         for item in modules],
        "module_details": [item.model_dump(mode="json", exclude_defaults=True) for item in modules],
        **({"constraint_details": [{"id": item["id"], "text": item["text"]}
                                   for item in bound.get("constraints", ())]}
           if getattr(session, "scribe_contract", 0) else {}),
        "requirement_scopes": {item["id"]: scope.model_dump(mode="json") for item in draft.content.get("requirements", ())
                               if (scope := parse_scope(item)).module_ids or scope.constraint_ids},
        "design_decisions": list(draft.content.get("design_decisions", ())),
        "flow_index": [{**flow.model_dump(mode="json", exclude_defaults=True),
                        "module_ids": list(dict.fromkeys(step.module_id for step in flow.steps))}
                       for flow in working.business_flows],
    }


def parse_scope(requirement):
    fields = {key: requirement[key] for key in ("module_ids", "constraint_ids", "scope") if key in requirement}
    if fields.get("module_ids") and fields.get("scope") in {None, "unspecified"}:
        fields["scope"] = "modules"
    return RequirementScope.model_validate(fields)


def check_references(label, refs, valid):
    if set(refs) - set(valid) or len(set(refs)) != len(refs):
        raise ValueError(f"{label} contains unknown or duplicate references")


def validate_design(content, module_ids, constraint_ids, source_seqs, decision_seqs=()):
    requirements = content.get("requirements", ())
    requirement_ids = {item["id"] for item in requirements}
    module_ids, constraint_ids = tuple(module_ids), tuple(constraint_ids)
    _, ambiguous = candidate_review_targets(content, [{"id": key} for key in module_ids],
                                            [{"id": key} for key in constraint_ids])
    if ambiguous:
        raise ValueError("对象 ID 重复：" + "、".join(sorted(ambiguous)))
    for item in requirements:
        scope = parse_scope(item)
        check_references(f"{item['id']}.module_ids", scope.module_ids, module_ids)
        check_references(f"{item['id']}.constraint_ids", scope.constraint_ids, constraint_ids)
    decisions = tuple(DesignDecision.model_validate(item) for item in content.get("design_decisions", ()))
    ids = [item.id for item in decisions]
    check_references("design_decisions", ids, ids)
    for item in decisions:
        check_references(f"{item.id}.module_ids", item.module_ids, module_ids)
        check_references(f"{item.id}.requirement_ids", item.requirement_ids, requirement_ids)
        check_references(f"{item.id}.source_seqs", item.source_seqs, source_seqs)
        if item.status == "accepted" and not set(item.source_seqs).intersection(decision_seqs):
            raise ValueError(f"{item.id} requires recorded decision evidence")
    return decisions


def retain_design_links(content, parent, decided_ids=()):
    """Carry explicit design metadata forward when a scribe omits an unchanged item."""
    prior = {item["id"]: item for item in parent.get("requirements", ())}
    scope_fields = {"scope", "module_ids", "constraint_ids"}
    requirements = [
        {**{key: previous[key] for key in scope_fields if key in previous}, **item}
        if not scope_fields.intersection(item) and (previous := prior.get(item["id"])) else item
        for item in content["requirements"]
    ]
    # Only inherited links may become stale when a revision removes requirements.
    # Newly generated references must still pass validate_design unchanged.
    current = {item["id"] for item in requirements}
    removed = prior.keys() - current
    successors = {change["previous_id"]: change["replacement_ids"]
                  for change in content.get("requirement_changes", ())}
    inherited = {}
    for item in parent.get("design_decisions", ()):
        refs = item.get("requirement_ids", ())
        if removed.intersection(refs):
            remapped = (key for rid in refs for key in (successors.get(rid, ()) if rid in removed else (rid,)))
            item = {**item, "requirement_ids": list(dict.fromkeys(remapped))}
        inherited[item["id"]] = item
    decisions = [inherited.get(item["id"], item) if item["id"] in decided_ids else item
                 for item in content.get("design_decisions", ())]
    current_ids = {item["id"] for item in decisions}
    decisions.extend(item for key, item in inherited.items() if key not in current_ids)
    updates = {**parent.get("module_updates", {}), **content.get("module_updates", {})}
    return {**content, "requirements": requirements, **({"design_decisions": decisions} if decisions else {}),
            **({"module_updates": updates} if updates else {})}


def review_summary(review):
    if not review:
        return None
    verdict = review.verdict.value
    blocking = any(item.severity.value == "blocking" for item in review.findings)
    status = ("NEEDS_INPUT" if verdict == "needs_input" else "PENDING" if verdict not in {"pass", "revise"} else
              "REVISE_REQUIRED" if blocking else "PASS_WITH_WARNINGS" if review.findings or verdict == "revise" else "PASS")
    return {
        "id": review.review_id, "status": status, "verdict": verdict,
        "source_seqs": list(review.source_seqs), "summary": review.plain_summary,
        "findings": [asdict(item) for item in review.findings],
        "verified_findings": [asdict(item) for item in review.verified_findings],
        "questions": list(review.questions),
        "module_reviews": review.module_reviews,
    }


def module_changes(session, draft, linked, modules):
    if not linked:
        return {}
    parent = next((item for item in session.drafts if item.draft_id == draft.parent_id), None)
    base = working_base(session, parent) if parent else None
    if base is None and linked.parent_id:
        base = next((item for item in session.previous_outlines if item.draft_id == linked.parent_id), None)
    if base is None or base.draft_id == linked.draft_id:
        return {}
    old = WorkingDraftContent.model_validate(base.content["content"])
    previous = {item.id: item.model_dump(mode="json") for item in old.modules}
    changes = {}
    for module in modules:
        prior = previous.get(module.id)
        if prior is None:
            changes[module.id] = {"status": "added", "fields": {}, "source_seqs": list(module.source_seqs)}
            continue
        current = module.model_dump(mode="json", exclude={"source_seqs"})
        changes_for_module = {key: {"before": prior[key], "after": value} for key, value in current.items()
                              if prior[key] != value}
        if changes_for_module:
            changes[module.id] = {"status": "modified", "fields": changes_for_module,
                                  "source_seqs": list(module.source_seqs)}
    return changes


def effective_constraints(session, draft, constraints):
    try:
        return resolve_delivery_constraints(session, draft, constraints)
    except ValueError as exc:
        raise ApiError("VALIDATION_FAILED", str(exc), status=422) from exc


def assemble(session, draft, spec=None, *, signed_at=None, secret=""):
    linked = working_base(session, draft)
    working = working_content(session, draft)
    reasons = []
    InitialDraftQualityGate._check_graph(working, lambda rule, path, message, *_: reasons.append(f"{path} {message}"))
    if reasons:
        raise ApiError("VALIDATION_FAILED", "设计关系校验失败", status=422, issues=[{"message": text} for text in reasons])
    working_json = working.model_dump(mode="json")
    working_json["constraints"] = effective_constraints(session, draft, working_json["constraints"])
    decision_seqs = {item.seq for item in session.messages if item.kind.value == "decision" and item.role.value == "user"}
    try:
        decisions = validate_design(draft.content, {item.id for item in working.modules},
                                    {item["id"] for item in working_json["constraints"]}, {item.seq for item in session.messages},
                                    decision_seqs)
    except (ValueError, TypeError, KeyError) as exc:
        message = "候选设计包含无效引用或决策来源"
        raise ApiError("VALIDATION_FAILED", message, status=422) from exc
    parsed = DraftSpec.parse(draft.content)
    spec = spec if spec is not None else parsed.to_content()
    scopes = {item["id"]: parse_scope(item).model_dump(mode="json") for item in draft.content.get("requirements", ())}
    modules = {item["id"]: item for item in working_json.pop("modules")}
    for module in modules.values():
        module.update(child_ids=[], requirement_ids=[], flow_ids=[], decision_ids=[])
    for module in modules.values():
        if parent := module["parent_id"]:
            modules[parent]["child_ids"].append(module["id"])
    for req, scope in scopes.items():
        for module_id in scope["module_ids"]:
            modules[module_id]["requirement_ids"].append(req)
    for flow in working.business_flows:
        for module_id in dict.fromkeys(step.module_id for step in flow.steps):
            modules[module_id]["flow_ids"].append(flow.id)
    for decision in decisions:
        for module_id in decision.module_ids:
            modules[module_id]["decision_ids"].append(decision.id)
    scorecard = next((card for card in session.scorecards if card.scorecard_id == draft.scorecard_id), None)
    option = next((item for item in scorecard.options if item.option_id == draft.chosen_option_id), None) if scorecard else None
    decision_views = [item.model_dump(mode="json") for item in decisions]
    if scorecard and option and scorecard.rationale and draft.source_seqs:
        topic = session.agenda.item(scorecard.topic_id).title if session.agenda and any(
            item.topic_id == scorecard.topic_id for item in session.agenda.items) else scorecard.topic_id
        decision_views.append({
            "id": f"@scorecard:{scorecard.scorecard_id}", "topic": topic, "conclusion": option.title,
            "rationale": scorecard.rationale, "alternatives": [item.title for item in scorecard.options if item != option],
            "tradeoffs": [], "module_ids": [], "requirement_ids": [], "source_seqs": list(draft.source_seqs),
            "status": "accepted", "reconsiderable": True,
        })
    review = review_summary(session.review_of(draft.draft_id))
    result = {
        "schema_version": "1.0",
        "source": {"project_id": session.project_id, "session_id": session.session_id, "draft_id": draft.draft_id,
                   "draft_version": draft.version, "input_version": draft.input_version, "parent_draft_id": draft.parent_id,
                   "working_draft_id": linked.draft_id if linked else None,
                   "working_revision": linked.content["revision"] if linked else None, "signed_at": signed_at},
        "spec": spec, "design": working_json, "modules": list(modules.values()),
        "decisions": decision_views,
        "review": review, "traceability": {
            "source_seqs": list(draft.source_seqs),
            "requirements": {item.requirement_id: {**scopes[item.requirement_id], "source_seqs": list(item.source_seqs),
                                                   "covers": list(item.covers)} for item in parsed.requirements},
            "requirement_changes": draft.content.get("requirement_changes", []),
            "removed_requirement_ids": list(parsed.removed_requirement_ids),
            "patch_lineage": draft.patch_metadata.get("lineage", {}) if draft.patch_metadata else {},
            "module_changes": module_changes(session, draft, linked, working.modules),
            "module_topics": draft.content.get("module_topics", {}),
            "consensus": list(draft.agreements), "alternatives": list(draft.alternatives),
            "disagreements": list(draft.disagreements), "candidate_assumptions": list(draft.assumptions),
            "candidate_risks": [{"id": item.item_id, "text": item.text, "must_handle": item.must_handle}
                                for item in parsed.risks],
            "scorecard_id": draft.scorecard_id, "chosen_option_id": draft.chosen_option_id,
            "open_issue_ids": list(draft.open_issue_ids),
        },
    }
    result = json.loads(json.dumps(result, ensure_ascii=False))
    if secret and secret in json.dumps(result, ensure_ascii=False):
        raise ApiError("VALIDATION_FAILED", "设计内容包含服务端模型凭据，请从设计内容移除后重试", status=422)
    return result


def frozen(service, session_id, draft_id):
    return read_frozen(service.repo, session_id, draft_id)


def read_frozen(repository, session_id, draft_id, *, conn=None):
    signed = repository.get_signed_draft(session_id, draft_id, conn=conn)
    saved = repository.read_design_package(session_id, draft_id, conn=conn)
    if saved is None:
        return None
    try:
        package = json.loads(saved["content"])
        source = package["source"]
        if (content_hash(package) == saved["content_hash"] and signed and
                content_hash(package["spec"]) == signed["content_hash"] and
                content_hash(json.loads(signed["content_json"])) == signed["content_hash"] and
                (source["session_id"], source["draft_id"], source["input_version"], source["signed_at"],
                 package["review"]["id"]) ==
                (session_id, draft_id, signed["input_version"], signed["confirmed_at"], signed["review_id"])):
            return package
    except (ValueError, TypeError, KeyError):
        pass
    raise ApiError("REVISION_CONFLICT", "项目设计包与签收版本的完整性校验失败", status=409)


def read(service, session_id, draft_id):
    session, _ = service._load(session_id)
    draft = service._find_draft(session, draft_id)
    package = frozen(service, session_id, draft_id)
    if package:
        if package["source"]["project_id"] != session.project_id:
            raise ApiError("REVISION_CONFLICT", "项目设计包与会话归属不一致", status=409)
        return package, "signed"
    if service.repo.get_signed_draft(session_id, draft_id):
        return None, "legacy"
    secret = service.model_settings.api_key if service.model_settings else ""
    return assemble(session, draft, secret=secret), "candidate"


def design_view(package):
    result = {key: package[key] for key in ("schema_version", "source", "design", "review", "decisions", "traceability")}
    result["spec"] = {key: value for key, value in package["spec"].items() if key != "requirements"}
    result["requirement_counts"] = {kind: sum(item["kind"] == kind for item in package["spec"]["requirements"])
                                    for kind in ("functional", "nonfunctional")}
    result["design"] = {key: value for key, value in result["design"].items() if key not in {"scenarios", "business_flows"}}
    result["flow_index"] = [{"id": flow["id"], "text": flow["text"],
                             "module_ids": list(dict.fromkeys(step["module_id"] for step in flow["steps"]))}
                            for flow in package["design"]["business_flows"]]
    result["modules"] = [{key: item[key] for key in ("id", "name", "parent_id", "child_ids", "depends_on",
                                                     "interacts_with", "status")}
                         for item in package["modules"]]
    return result


def module_view(package, module_id):
    module = next((item for item in package["modules"] if item["id"] == module_id), None)
    if module is None:
        raise ApiError("NOT_FOUND", "找不到该设计版本中的模块", status=404)
    design = package["design"]
    ids = set(module["requirement_ids"])
    trace = package["traceability"]["requirements"]
    review_targets = {module_id, *ids, *module["decision_ids"]}
    return {
        "source": package["source"], "module": module,
        "change": package["traceability"].get("module_changes", {}).get(module_id),
        "requirements": [{**item, **trace[item["id"]]} for item in package["spec"]["requirements"] if item["id"] in ids],
        "global_constraints": design["constraints"],
        "spec_constraints": {field: package["spec"][field] for field in ("technical_constraints", "development_constraints")},
        "scenarios": [item for item in design["scenarios"] if item["id"] in module["scenario_ids"]],
        "flows": [item for item in design["business_flows"] if item["id"] in module["flow_ids"]],
        "external_dependencies": [item for item in design["external_dependencies"] if item["id"] in module["external_dependency_ids"]],
        "boundaries": [item for item in design["boundaries"] if item["id"] in module["boundary_ids"]],
        "risks": [item for item in design["risks"] if item["id"] in module["risk_ids"]],
        "open_questions": [item for item in design["open_questions"] if module_id in item["affected_modules"]],
        "decisions": [item for item in package["decisions"] if item["id"] in module["decision_ids"]],
        "review_findings": [item for item in (package["review"] or {}).get("findings", ())
                            if item["target_item"] in review_targets],
        "module_review": (package["review"] or {}).get("module_reviews", {}).get(module_id),
        "module_topic": package["traceability"].get("module_topics", {}).get(module_id),
    }


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def markdown(package):
    spec = package["spec"]
    sections = [f"# {spec['product_name']}", spec["background"]]
    for label, field in (("目标", "goals"), ("用户", "target_users"), ("技术约束", "technical_constraints"),
                         ("开发约束", "development_constraints"), ("交付要求", "delivery_requirements"),
                         ("整体验收", "acceptance_criteria"), ("已确认假设", "confirmed_assumptions")):
        if spec[field]:
            sections.extend((f"## {label}", "\n".join(f"- {item}" for item in spec[field])))
    if spec["supplemental_text"]:
        sections.extend(("## 补充设计", spec["supplemental_text"]))
    for label, field in (("范围内", "scope_in"), ("范围外", "scope_out")):
        if package["design"][field]:
            sections.extend((f"## {label}", "\n".join(f"- {item['text']}" for item in package["design"][field])))
    design = package["design"]
    for label, field in (("使用场景", "scenarios"), ("业务流程", "business_flows"), ("架构边界", "boundaries"),
                         ("外部依赖", "external_dependencies"), ("硬性约束", "constraints"), ("风险", "risks"),
                         ("待验证假设", "assumptions")):
        if design[field]:
            sections.extend((f"## {label}", "\n".join(f"- {item['id']} · {item['text']}" for item in design[field])))
    if spec["requirements"]:
        sections.append("## 需求与验收")
        for item in spec["requirements"]:
            sections.extend((f"### {item['id']} · {item['kind']} · {item['priority']}", item["text"],
                             "\n".join(f"- {check}" for check in item["acceptance_criteria"])))
    if package["modules"]:
        sections.append("## 模块")
        for item in package["modules"]:
            sections.extend((f"### {item['name']} · {item['id']}", item["text"]))
            for label, field in (("子模块", "child_ids"), ("业务交互", "interacts_with"), ("依赖", "depends_on"),
                                 ("需求", "requirement_ids"), ("模块验收", "acceptance_criteria")):
                if item[field]:
                    sections.append(f"{label} · {'、'.join(item[field])}")
    if package["decisions"]:
        sections.append("## 设计决策")
        for item in package["decisions"]:
            sections.extend((f"### {item['topic']} · {item['id']} · {item['status']}", item["conclusion"], item["rationale"]))
    if package["review"]:
        sections.extend(("## 独立评审", f"{package['review']['id']} · {package['review']['status']}"))
    return "\n\n".join(sections) + "\n"


def archive(package):
    files = {
        "project-spec.json": _json_bytes(package["spec"]),
        "project-spec.md": markdown(package).encode("utf-8"),
        "design.json": _json_bytes(package["design"]),
        "decisions.json": _json_bytes(package["decisions"]),
        "traceability.json": _json_bytes(package["traceability"]),
        "review.json": _json_bytes(package["review"]),
    }
    module_paths = {}
    for ordinal, item in enumerate(package["modules"], 1):
        # An ordinal avoids case-folding and reserved names on Windows. The manifest maps IDs to paths.
        path = f"modules/{ordinal:04d}.json"
        module_paths[item["id"]] = path
        files[path] = _json_bytes(module_view(package, item["id"]))
    manifest = {"schema_version": package["schema_version"], "source": package["source"],
                "content_hash": content_hash(package["spec"]), "design_package_hash": content_hash(package),
                "module_paths": module_paths, "files": {path: sha256(data).hexdigest() for path, data in files.items()}}
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as exported:
        for path, data in {"manifest.json": _json_bytes(manifest), **files}.items():
            exported.writestr(ZipInfo(f"design-package/{path}"), data, compress_type=ZIP_DEFLATED)
    return output.getvalue()
