"""Task input, model output and the server-owned working-draft envelope."""

from datetime import datetime, timezone
import re
from typing import Any, Literal, get_args

from pydantic import Field, model_validator

from .contracts import Assumption, ClarificationQuestion, DraftItem, DraftModel, HardConstraint, Identifier, OutlineStrategy, Sources, Text, WorkingDraft, WorkingDraftContent, working_draft_id
from .delivery import (
    delivery_values, explicit_constraint, explicit_prohibitions, needs_context, quoted_mandate,
    outside_alternatives, scoped_sentences, standalone_artifact, withdrawn_artifacts,
)
from .policy import DraftPolicy
from .template import DraftTemplate
from .validation import EvidenceContext, InitialDraftQualityGate, content_evidence_nodes


ChangeSection = Literal["positioning", "goals", "actors", "scenarios", "modules", "business_flows", "scope_in",
                        "scope_out", "boundaries", "external_dependencies", "suggestions", "assumptions", "risks"]
MAX_SECTION_CHANGES = 24


class InitialDraftTask(DraftModel):
    snapshot_ref: Text
    template: DraftTemplate
    policy: DraftPolicy
    evidence: EvidenceContext
    asked_ids: tuple[Identifier, ...] = ()
    previous_questions: tuple[ClarificationQuestion, ...] = ()
    clarification_seq: int = 0
    strategy: OutlineStrategy = "single"
    base_draft: WorkingDraft | None = None
    new_source_seqs: Sources = ()

    @model_validator(mode="after")
    def check_base(self):
        if self.base_draft is None:
            if self.strategy == "incremental" or self.new_source_seqs:
                raise ValueError("incremental draft generation requires a base draft")
            return self
        base = self.base_draft
        if (self.strategy != "incremental" or base.session_id != self.evidence.session_id
                or base.input_version >= self.evidence.input_version
                or not set(base.source_seqs) <= set(self.evidence.visible_source_seqs)
                or set(base.source_seqs) & set(self.new_source_seqs)
                or not self.new_source_seqs or not set(self.new_source_seqs) <= set(self.evidence.confirmed_source_seqs)):
            raise ValueError("incremental base or user evidence does not match the task")
        return self


class ClarificationResolution(DraftModel):
    question_id: Identifier
    reason: Text
    source_seqs: Sources


class InitialDraftChange(DraftModel):
    operation: Literal["add", "update", "delete"]
    section: ChangeSection
    item_id: Identifier
    source_seqs: Sources = Field(min_length=1)
    item: dict[str, Any] | None = None


class InitialDraftOutput(DraftModel):
    action: Literal["ASK_USER", "CREATE_OUTLINE", "UPDATE_OUTLINE"]
    text: Text
    plain_summary: Text | None = None
    source_seqs: Sources
    questions: tuple[ClarificationQuestion, ...] = ()
    content: WorkingDraftContent | None = None
    base_draft_id: Identifier | None = None
    # 分段生成最多为每个可编辑章节运行一次独立单元，合并时保留全部已校验变更。
    changes: tuple[InitialDraftChange, ...] = Field(default=(), max_length=MAX_SECTION_CHANGES * len(get_args(ChangeSection)))
    target_roles: tuple[Identifier, ...] = ()
    discussion_focus: Text | None = None
    discussion_targets: tuple[Identifier, ...] = Field(default=(), max_length=12)
    resolved_questions: tuple[ClarificationResolution, ...] = ()


class InitialDraftModelOutput(InitialDraftOutput):
    """单次模型响应的变更上限，适用于整稿与单元生成。"""

    changes: tuple[InitialDraftChange, ...] = Field(default=(), max_length=MAX_SECTION_CHANGES)


def restore_trusted_constraints(content: dict[str, Any], task: InitialDraftTask) -> None:
    """按已登记 ID 恢复快照中的约束，其他条目仍须通过常规校验。"""
    raw = content.get("constraints")
    if not isinstance(raw, list):
        return
    trusted = {item.id: item.model_dump(mode="json") for item in task.evidence.required_constraints}
    content["constraints"] = [
        trusted.get(entry["id"], entry) if isinstance(entry, dict) and isinstance(entry.get("id"), str) else entry
        for entry in raw
    ]


def explicit_user_constraints(messages) -> tuple[HardConstraint, ...]:
    messages = tuple(messages)
    return tuple(
        HardConstraint(id=f"USER-{message.seq}-{index}", text=match[1].strip(),
                       origin="user", source_seqs=(message.seq,))
        for message in messages
        for active in (outside_alternatives(message.text),)
        for index, match in enumerate(re.finditer(
            r"(?:^|[。；;\n])\s*(?:硬性约束|约束|constraints?)\s*[:：]\s*([^。；;\n]+)",
            message.text, re.IGNORECASE,
        ), 1)
        if explicit_constraint(match[1].strip())
        and active[match.start(1):match.end(1)] == match[1]
    ) + tuple(
        HardConstraint(id=f"USER-BAN-{message.seq}-{index}", text=text, origin="user", source_seqs=(message.seq,))
        for message in messages
        for index, text in enumerate(explicit_prohibitions(message.text), 1)
    )


_REQUIREMENT_ITEM = re.compile(
    r"(?im)^\s*(?:(?:FR|NFR)-[a-z0-9][a-z0-9_.-]*[\s:：]+|(?:需求|验收条件|技术方案)[：:]\s*)([^\n]+)"
)


def initial_strategy(user_texts, base_draft=None, *, prefer_single=False) -> OutlineStrategy:
    if base_draft is not None:
        return "incremental"
    explicit_items = {match[0].strip() for text in user_texts for match in _REQUIREMENT_ITEM.finditer(text)}
    if len(explicit_items) >= 16:
        return "staged"
    if prefer_single:
        return "single"
    specifications = {
        label: {match[1].strip() for text in user_texts for match in re.finditer(pattern, text)}
        for label, pattern in {
            "module": r"(?im)^\s*(?:模块|module)\s*[:：]\s*([^\n]+)",
            "flow": r"(?im)^\s*(?:业务流程|跨模块关系|flow|interaction)\s*[:：]\s*([^\n]+)",
            "boundary": r"(?im)^\s*(?:外部依赖|技术风险|硬性约束|dependency|risk|constraint)\s*[:：]\s*([^\n]+)",
        }.items()
    }
    complex_design = len(specifications["module"]) >= 4 and bool(specifications["flow"]) and bool(specifications["boundary"])
    return "staged" if complex_design else "single"


class InitialChangeSourceError(ValueError):
    def __init__(self, index: int, *, outside_snapshot: bool, missing_fresh: bool):
        super().__init__("UPDATE_OUTLINE changes require visible sources including new user evidence")
        self.index = index
        self.outside_snapshot = outside_snapshot
        self.missing_fresh = missing_fresh


def validate_initial_change_sources(task: InitialDraftTask, changes: tuple[InitialDraftChange, ...]) -> None:
    fresh_sources = set(task.new_source_seqs)
    visible_sources = set(task.evidence.visible_source_seqs)
    for index, change in enumerate(changes):
        refs = set(change.source_seqs)
        outside_snapshot = not refs <= visible_sources
        missing_fresh = refs.isdisjoint(fresh_sources)
        if outside_snapshot or missing_fresh:
            raise InitialChangeSourceError(index, outside_snapshot=outside_snapshot, missing_fresh=missing_fresh)


def merge_initial_changes(task: InitialDraftTask, output: InitialDraftOutput) -> WorkingDraftContent:
    if output.action != "UPDATE_OUTLINE":
        return output.content
    base = task.base_draft
    if not base or output.base_draft_id != base.draft_id or output.content is not None:
        raise ValueError("UPDATE_OUTLINE must reference the assigned base_draft_id and omit content")
    validate_initial_change_sources(task, output.changes)
    content = base.content.model_dump(mode="json")
    touched = set()
    for change in output.changes:
        if change.item_id in touched:
            raise ValueError("UPDATE_OUTLINE item IDs must be unique")
        touched.add(change.item_id)
        scalar = change.section == "positioning"
        section = content[change.section]
        items = ([section] if section else []) if scalar else section
        index = next((i for i, item in enumerate(items) if item["id"] == change.item_id), None)
        if (change.operation == "add" and (index is not None or (scalar and items))
                or change.operation != "add" and index is None):
            raise ValueError("UPDATE_OUTLINE operation does not match the referenced item and section")
        if change.operation == "delete":
            if change.item is not None:
                raise ValueError("UPDATE_OUTLINE delete must omit item")
            items.pop(index)
        else:
            item = change.item
            if not item or item.get("id") != change.item_id:
                raise ValueError("UPDATE_OUTLINE item.id must match item_id")
            old_refs = items[index].get("source_seqs", ()) if index is not None else ()
            item = {**item, "source_seqs": list(dict.fromkeys((*old_refs, *change.source_seqs)))}
            if index is None:
                items.append(item)
            else:
                items[index] = item
        content[change.section] = next(iter(items), None) if scalar else items
    return reconcile_confirmations(WorkingDraftContent.model_validate(content), task.evidence)


def reconcile_confirmations(merged: WorkingDraftContent, evidence: EvidenceContext) -> WorkingDraftContent:
    # A changed item inherits old citations, including agent proposals. A new
    # user citation alone cannot confirm the entire merged item or its steps.
    confirmed = set(evidence.confirmed_source_seqs)
    content = None
    for path, node in content_evidence_nodes(merged):
        if (isinstance(node, DraftItem) and node.status == "confirmed"
                and (not node.source_seqs or not confirmed.issuperset(node.source_seqs))):
            if content is None:
                content = merged.model_dump(mode="json")
            entry = content
            for part in path[1:]:
                entry = entry[part]
            entry["status"] = "proposed"
    return WorkingDraftContent.model_validate(content) if content is not None else merged


def prepare_working_draft(request, output: InitialDraftOutput):
    task = request.initial_task
    context = task.evidence
    content = merge_initial_changes(task, output)
    # A model may also extract an unlabelled user constraint. Only a verbatim
    # quotation from the stated user evidence can enter the trusted input set.
    trusted = {item.id: item for item in context.required_constraints}
    user_texts = {message.seq: message.text for message in request.messages if message.role == "user"}
    retired = {}
    for seq, text in sorted(user_texts.items()):
        for artifact in withdrawn_artifacts(text):
            retired[artifact] = seq
    for constraint in content.constraints:
        if (constraint.id not in trusted and not constraint.id.startswith("delivery-") and constraint.origin == "user"
                and constraint.source_seqs
                and max(constraint.source_seqs) > retired.get(standalone_artifact(constraint.text), 0)
                and all(quoted_mandate(constraint.text, user_texts.get(seq, "")) for seq in constraint.source_seqs)
                and not any(item.text == constraint.text for item in trusted.values())):
            trusted[constraint.id] = constraint
    assumptions = list(content.assumptions)
    used_ids = {item.id for _, item in content_evidence_nodes(content) if hasattr(item, "id")}
    next_id = 1
    relevant = (set(task.new_source_seqs) if task.base_draft and output.action == "UPDATE_OUTLINE"
                else set(context.confirmed_source_seqs))
    for seq, text in user_texts.items():
        if seq not in relevant:
            continue
        conflicts = set()
        delivery_values(text, conflicts=conflicts)
        if conflicts and f"pending-delivery-{seq}" not in used_ids:
            assumptions.append(Assumption(id=f"pending-delivery-{seq}", text="同一交付字段存在不同取值，待确认当前版本目标。",
                                          source_seqs=(seq,)))
        for number, (sentence, alternative) in enumerate(scoped_sentences(text), 1):
            sentence = sentence.strip()
            field = _REQUIREMENT_ITEM.match(sentence)
            if not sentence or not (alternative or needs_context(sentence) or (field and not explicit_constraint(field[1].strip()))):
                continue
            identifier = f"pending-context-{seq}-{number}"
            if identifier not in used_ids and not any(sentence in item.text and seq in item.source_seqs for item in assumptions):
                assumptions.append(Assumption(id=identifier, text=f"待确认适用范围：{sentence}", source_seqs=(seq,)))
                used_ids.add(identifier)
    for item in content.constraints:
        if item.id in trusted or any(item.text == other.text for other in trusted.values()):
            continue
        if any(item.text in note.text and note.source_seqs == item.source_seqs for note in assumptions):
            continue
        while f"unverified-constraint-{next_id}" in used_ids:
            next_id += 1
        identifier = f"unverified-constraint-{next_id}"
        next_id += 1
        assumptions.append(Assumption(id=identifier, text=f"待核实约束：{item.text}", source_seqs=item.source_seqs))
    content = content.model_copy(update={"constraints": tuple(trusted.values()), "assumptions": tuple(assumptions)})
    if task.template.ref.version >= 2:
        scope = {item.id: item for item in content.scope_in}
        for seq, text in user_texts.items():
            if seq not in relevant:
                continue
            active = outside_alternatives(text)
            for index, match in enumerate(_REQUIREMENT_ITEM.finditer(text), 1):
                clause = match[0].strip()
                if not explicit_constraint(match[1].strip()) or active[match.start(1):match.end(1)] != match[1]:
                    continue
                if any(hasattr(item, "text") and clause in item.text and seq in item.source_seqs
                       for _, item in content_evidence_nodes(content)):
                    continue
                key = f"USER-REQ-{seq}-{index}"
                if key not in scope and key in used_ids:
                    suffix = 2
                    while f"{key}-{suffix}" in used_ids:
                        suffix += 1
                    key = f"{key}-{suffix}"
                used_ids.add(key)
                scope[key] = DraftItem(id=key, text=clause, status="confirmed", source_seqs=(seq,))
        content = content.model_copy(update={"scope_in": tuple(scope.values())})
    context = EvidenceContext.model_validate({**context.model_dump(), "required_constraints": tuple(trusted.values())})
    # Index visible item citations without granting trust to any new evidence.
    sources = dict.fromkeys(output.source_seqs)
    visible = set(context.visible_source_seqs)
    if output.action == "UPDATE_OUTLINE":
        sources.update(dict.fromkeys(task.base_draft.source_seqs))
        sources.update(dict.fromkeys(seq for change in output.changes for seq in change.source_seqs))
    sources.update(dict.fromkeys(seq for _, item in content_evidence_nodes(content)
                                 for seq in item.source_seqs if seq in visible))
    draft = WorkingDraft(
        session_id=request.session_id, draft_id=working_draft_id(request.session_id, request.input_version, 1),
        input_version=request.input_version, revision=1, created_at=datetime.now(timezone.utc),
        snapshot_ref=task.snapshot_ref, template_ref=task.template.ref, policy_ref=task.policy.ref,
        source_seqs=tuple(sources), content=content,
        generation_strategy=(task.strategy if output.action == "UPDATE_OUTLINE" or task.strategy != "incremental" else "single"),
    )
    result = InitialDraftQualityGate().evaluate(draft, context, template=task.template, policy=task.policy,
                                                asked_ids=task.asked_ids)
    return draft, result


def outline_preview(content: WorkingDraftContent) -> dict:
    """Project structured data into the existing card and specialist context."""
    names = {module.id: module.name for module in content.modules}
    return {
        "product_name": content.product_name,
        "positioning": content.positioning.text,
        "target_users": [item.text for item in content.actors],
        "core_modules": [f"{item.name} · {item.text}" for item in content.modules],
        "business_flow": [f"{step.text} → {step.outcome}" for flow in content.business_flows for step in flow.steps],
        "system_boundary": [item.text for item in content.boundaries],
        "assumptions": [item.text for item in content.assumptions],
        "open_questions": [item.question for item in content.open_questions],
        "goals": [item.text for item in content.goals],
        "scenarios": [f"{item.trigger} → {item.outcome}" for item in content.scenarios],
        "scope_in": [item.text for item in content.scope_in],
        "scope_out": [item.text for item in content.scope_out],
        "module_relations": [
            f"{item.name} 依赖 {names[dependency]}"
            for item in content.modules for dependency in item.depends_on
        ],
        "external_dependencies": [item.text for item in content.external_dependencies],
        "constraints": [item.text for item in content.constraints],
        "risks": [item.text for item in content.risks],
    }
