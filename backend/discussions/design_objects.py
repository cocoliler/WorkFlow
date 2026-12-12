"""Read-only index of a single design baseline and its explicit relationships."""

from collections import Counter, defaultdict
from hashlib import sha256
from typing import Literal

from backend.initial_drafts.contracts import DraftModel, Sources, WorkingDraftContent
from spec_handoff import DraftSpec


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


def text_object_key(parent, kind, value):
    digest = sha256(value.strip().encode()).hexdigest()[:24]
    return f"{parent}:{kind}:{digest}"


class DesignObjectIndex:
    def __init__(self, draft, revision: int):
        self.draft = draft
        self.revision = revision
        self.objects: dict[str, DesignObject] = {}
        self.links: list[DesignLink] = []
        self.unknown: set[str] = set()
        self._pending = []
        self._duplicates = set()
        self._occurrence = Counter()
        self.adjacency = defaultdict(list)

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

    def text_object(self, parent, kind, value, **fields):
        key = text_object_key(parent, kind, value)
        self._occurrence[key] += 1
        return self.add(f"@{key}:{self._occurrence[key]}", kind, value, **fields)

    def edge(self, source, target, kind, seqs=()):
        source = "@product_name" if source == "product_name" else source
        target = "@product_name" if target == "product_name" else target
        if source != target:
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
        _candidate_objects(index, draft.content)
    _issue_objects(index, session, draft)
    # These edges can be supplied by a versioned artifact when the source
    # explicitly records them. Legacy contracts often have no such map.
    captured = set()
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


def _candidate_objects(index, content):
    spec = DraftSpec.parse(content)
    if spec.product_name:
        index.add("@product_name", "product_name", spec.product_name, seqs=index.draft.source_seqs)
    for section, kind, protected in (
        ("goals", "goal", False), ("target_users", "actor", False),
        ("technical_constraints", "constraint", True), ("development_constraints", "constraint", True),
        ("confirmed_assumptions", "assumption", False), ("acceptance_criteria", "acceptance", False),
    ):
        values = getattr(spec, section)
        if values:
            index.add(section, kind, section, seqs=index.draft.source_seqs, protected=protected)
        for value in values:
            key = index.text_object(section, kind, value, seqs=index.draft.source_seqs, protected=protected,
                                    status="confirmed" if protected else "proposed")
            index.edge(section, key, "contains")
    for item in (*spec.pain_points, *spec.risks):
        kind = "risk" if hasattr(item, "must_handle") else "pain_point"
        index.add(item.item_id, kind, item.text, seqs=index.draft.source_seqs)
    if spec.requirements:
        index.add("requirements", "requirements", "需求", seqs=index.draft.source_seqs)
    for item in spec.requirements:
        kind = "nonfunctional_requirement" if item.kind == "nonfunctional" else "requirement"
        index.add(item.requirement_id, kind, item.text, seqs=item.source_seqs)
        for value in item.acceptance_criteria:
            key = index.text_object(item.requirement_id, "acceptance", value, seqs=item.source_seqs)
            index.edge(item.requirement_id, key, "acceptance")
        for target in item.covers:
            index.edge(item.requirement_id, target, "covers")
    for key in ("background", "supplemental_text", "delivery_requirements"):
        if key in content and key not in index.objects:
            index.add(key, "positioning" if key == "background" else "section", str(content[key]), seqs=index.draft.source_seqs)


def _issue_objects(index, session, draft):
    for issue in session.issues.values():
        if issue.input_version != draft.input_version or issue.status.value == "closed":
            continue
        key = index.add(f"@issue:{issue.issue_id}", "open_question", issue.summary,
                        seqs=issue.source_seqs, status=issue.status.value)
        for target in issue.draft_refs:
            index.edge(key, target, "review")
    review = session.review_of(draft.draft_id)
    if review:
        for finding in review.findings:
            key = index.add(f"@review:{finding.finding_id}", "review_finding", finding.summary,
                            finding.close_condition, seqs=finding.source_seqs, status="open")
            index.edge(key, finding.target_item, "review")
