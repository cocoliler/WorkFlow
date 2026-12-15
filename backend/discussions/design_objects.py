"""Read-only index of a single design baseline and its explicit relationships."""

from collections import defaultdict
from typing import Literal

from backend.initial_drafts.collaboration import target_index
from backend.initial_drafts.contracts import DraftModel, Sources, WorkingDraftContent
from discussion_orchestration.candidate_references import bound_design, candidate_objects, text_object_key


class DesignObject(DraftModel):
    object_id: str
    kind: str
    title: str
    description: str = ""
    draft_id: str
    revision: int
    module_id: str | None = None
    source_seqs: Sources = ()
    status: str = "proposed"
    protected: bool = False


class DesignLink(DraftModel):
    source_id: str
    target_id: str
    relation: Literal["depends_on", "interacts_with", "contains", "actor", "permission", "scenario_flow",
                      "flow_module", "acceptance", "constraint", "review", "covers"]
    source_seqs: Sources = ()


def unique_seqs(*groups):
    return tuple(sorted({seq for group in groups for seq in group}))


class DesignObjectIndex:
    def __init__(self, draft, revision: int):
        self.draft = draft
        self.revision = revision
        self.objects: dict[str, DesignObject] = {}
        self.links: list[DesignLink] = []
        self.unknown: set[str] = set()
        self.read_only = set()
        self._pending = []
        self._duplicates = set()
        self.adjacency = defaultdict(list)

    @property
    def invalid_relations(self):
        return sorted(error for error in self.unknown if not error.startswith("基线未记录"))

    def add(self, object_id, kind, title, description="", *, module_id=None, seqs=(), status="proposed", protected=False):
        if object_id in self.objects or object_id in self._duplicates:
            self._duplicates.add(object_id)
            self.objects.pop(object_id, None)
            self.unknown.add(f"对象 ID 重复：{object_id}")
        else:
            self.objects[object_id] = DesignObject(
                object_id=object_id, kind=kind, title=title, description=description, draft_id=self.draft.draft_id,
                revision=self.revision, module_id=module_id, source_seqs=unique_seqs(seqs), status=status,
                protected=protected,
            )
        return object_id

    def edge(self, source, target, kind, seqs=()):
        source = "@product_name" if source == "product_name" else source
        target = "@product_name" if target == "product_name" else target
        if source == target:
            self.unknown.add(f"{source} → {target}（{kind}）")
        else:
            self._pending.append((source, target, kind, seqs))

    def finish(self):
        seen = set()
        for source, target, kind, evidence in self._pending:
            if source not in self.objects or target not in self.objects:
                self.unknown.add(f"{source} → {target}（{kind}）")
                continue
            if (source, target, kind) in seen:
                continue
            seen.add((source, target, kind))
            link = DesignLink(source_id=source, target_id=target, relation=kind,
                              source_seqs=unique_seqs(evidence, self.objects[source].source_seqs,
                                                      self.objects[target].source_seqs))
            self.links.append(link)
            self.adjacency[source].append((target, link))
            self.adjacency[target].append((source, link))


def build_index(session, draft, revision):
    index = DesignObjectIndex(draft, revision)
    if draft.working_schema_version == 2:
        _working_objects(index, WorkingDraftContent.model_validate(draft.content["content"]))
    else:
        try:
            working = bound_design(session, draft)
        except ValueError as exc:
            index.unknown.add(str(exc))
            working = {}
        _candidate_objects(index, draft.content, working)
    _issue_objects(index, session, draft)
    # These edges can be supplied by a versioned artifact when the source
    # explicitly records them. Legacy contracts often have no such map.
    captured = {kind for _, _, kind, _ in index._pending}
    kinds = {"permission", "scenario_flow", "constraint"}
    for raw in draft.content.get("design_links", ()):
        try:
            link = DesignLink.model_validate(raw)
        except ValueError:
            index.unknown.add("基线包含无效的结构化关系")
            continue
        captured.add(link.relation)
        index.edge(link.source_id, link.target_id, link.relation, link.source_seqs)
    labels = {"permission": "角色与权限", "scenario_flow": "场景与流程", "constraint": "约束与对象"}
    index.unknown.update(f"基线未记录{labels[kind]}的显式关联" for kind in kinds - captured)
    index.finish()
    return index


def _working_objects(index, content):
    if content.product_name:
        index.add("@product_name", "product_name", content.product_name, seqs=index.draft.source_seqs)
    if content.positioning:
        item = content.positioning
        index.add(item.id, "positioning", item.text, seqs=item.source_seqs, status=item.status)
    sections = {
        "goals": "goal", "actors": "actor", "scenarios": "scenario", "modules": "module",
        "business_flows": "flow", "scope_in": "scope", "scope_out": "scope",
        "boundaries": "boundary", "external_dependencies": "external_dependency",
        "assumptions": "assumption", "risks": "risk", "suggestions": "suggestion",
    }
    for section, kind in sections.items():
        for item in getattr(content, section):
            module_id = item.id if kind == "module" else None
            index.add(item.id, kind, getattr(item, "name", item.text), item.text, module_id=module_id,
                      seqs=item.source_seqs, status=item.status)
    for scenario in content.scenarios:
        for actor in scenario.actor_ids:
            index.edge(scenario.id, actor, "actor")
    for module in content.modules:
        if module.parent_id:
            index.edge(module.parent_id, module.id, "contains")
        for dependency in module.depends_on:
            index.edge(module.id, dependency, "depends_on")
        for neighbor in module.interacts_with:
            index.edge(module.id, neighbor, "interacts_with")
        for target in (*module.scenario_ids, *module.boundary_ids, *module.external_dependency_ids, *module.risk_ids):
            index.edge(module.id, target, "covers")
    for flow in content.business_flows:
        for step in flow.steps:
            index.add(step.id, "flow_step", step.text, step.outcome, module_id=step.module_id,
                      seqs=step.source_seqs, status=step.status)
            index.edge(flow.id, step.id, "contains")
            index.edge(flow.id, step.module_id, "flow_module", step.source_seqs)
            index.edge(step.id, step.module_id, "flow_module")
            index.edge(step.id, step.actor_id, "actor")
    for item in content.constraints:
        index.add(item.id, "constraint", item.text, seqs=item.source_seqs, status="confirmed", protected=True)
    for item in content.open_questions:
        index.add(item.question_id, "open_question", item.question, item.reason, seqs=item.source_seqs, status="open")
        for module in item.affected_modules:
            index.edge(item.question_id, module, "covers")


def _candidate_objects(index, content, working):
    modules = working.get("modules", ())
    constraints = working.get("constraints", ())
    bound = {item["id"]: item for item in (*modules, *constraints, *content.get("design_decisions", ()))}
    for key, kind, title, evidence, parent in candidate_objects(content, modules, constraints):
        protected = kind == "constraint"
        row = bound.get(key, {})
        index.add(key, kind, title, row.get("conclusion", row.get("text", "")),
                  seqs=index.draft.source_seqs if evidence is None else evidence, protected=protected,
                  module_id=key if kind == "module" else None,
                  status="confirmed" if protected else row.get("status", "proposed"))
        if key in bound or (kind == "section" and key not in {"supplemental_text", "delivery_requirements"}):
            index.read_only.add(key)
        if parent:
            index.edge(parent, key, "acceptance" if kind == "acceptance" else "contains")
    if "product_name" in index.objects:
        index.unknown.add("对象 ID 重复：product_name")
        index.objects.pop("product_name")
        index.objects.pop("@product_name", None)

    def related(source, ids, relation, kinds):
        if len(ids) != len(set(ids)):
            index.unknown.add(f"{source} 含重复引用（{relation}）")
        for target in ids:
            obj = index.objects.get(target)
            if (not obj or obj.kind not in kinds or source == target
                    or relation == "constraint" and target not in bound):
                index.unknown.add(f"{source} → {target}（{relation}）")
            else:
                index.edge(source, target, relation)

    for row in content.get("requirements", ()):
        if not isinstance(row, dict) or not row.get("id"):
            index.unknown.add("需求缺少有效 ID")
            continue
        related(row["id"], row.get("module_ids", ()), "covers", {"module"})
        related(row["id"], row.get("constraint_ids", ()), "constraint", {"constraint"})
        for target in row.get("covers", ()):
            index.edge(row["id"], target, "covers")
    for row in content.get("design_decisions", ()):
        related(row["id"], row.get("module_ids", ()), "covers", {"module"})
        related(row["id"], row.get("requirement_ids", ()), "covers", {"requirement", "nonfunctional_requirement"})
    module_ids = {row["id"] for row in modules}
    for row in modules:
        if row.get("parent_id"):
            if row["parent_id"] in module_ids:
                index.edge(row["parent_id"], row["id"], "contains")
            else:
                index.unknown.add(f"{row['id']} → {row['parent_id']}（parent_id）")
        for relation in ("depends_on", "interacts_with"):
            related(row["id"], row.get(relation, ()), relation, {"module"})


def _issue_objects(index, session, draft):
    design_targets = set(index.objects)
    # Objections can cite working-only objects that are not exported as candidate nodes.
    base = session.working_base_of(draft) if draft.based_on_working_draft_id else None
    working_only = set()
    if base:
        content = WorkingDraftContent.model_validate(base.content["content"])
        working_only = {key for key, (section, _) in target_index(content, strict=False).items()
                        if section not in {"modules", "constraints"}}
    for issue in session.issues.values():
        if issue.input_version != draft.input_version or issue.status.value == "closed":
            continue
        key = index.add(f"@issue:{issue.issue_id}", "open_question", issue.summary,
                        seqs=issue.source_seqs, status=issue.status.value)
        for target in issue.draft_refs:
            if target not in design_targets and target in working_only:
                continue
            index.edge(key, target, "review")
    review = session.review_of(draft.draft_id)
    if review:
        if review.session_id != session.session_id or review.input_version != draft.input_version:
            index.unknown.add("评审与候选版本不匹配")
            return
        for finding in review.findings:
            key = index.add(f"@review:{finding.finding_id}", "review_finding", finding.summary,
                            finding.close_condition, seqs=finding.source_seqs, status="open")
            target = "@product_name" if finding.target_item == "product_name" else finding.target_item
            if target not in design_targets:
                index.unknown.add(f"{key} → {target}（review）")
            else:
                index.edge(key, target, "review")
