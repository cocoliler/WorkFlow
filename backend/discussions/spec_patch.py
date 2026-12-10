"""Stable-ID specification deltas. Preview and application share one pure merge."""

import json
import re
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import AwareDatetime, Field, model_validator

from backend.initial_drafts.contracts import DraftModel, Identifier, Positive, Sources, Text

from .changes import ChangeBaseline
from .design_objects import text_object_key

OperationType = Literal["ADD_OBJECT", "UPDATE_FIELD", "REMOVE_OBJECT", "REPLACE_OBJECT",
                        "LINK_OBJECT", "UNLINK_OBJECT", "REFINE_REQUIREMENT",
                        "SPLIT_REQUIREMENT", "MERGE_REQUIREMENTS"]
WORKING = {
    "positioning": ("positioning", {"text"}),
    "goal": ("goals", {"text"}), "actor": ("actors", {"text"}),
    "scenario": ("scenarios", {"text", "actor_ids", "trigger", "outcome"}),
    "module": ("modules", {"name", "text", "parent_id", "depends_on", "interacts_with", "objective",
                           "non_responsibilities", "interfaces", "local_constraints", "acceptance_criteria",
                           "scenario_ids", "boundary_ids", "external_dependency_ids", "risk_ids"}),
    "flow": ("business_flows", {"text"}),
    "flow_step": ("steps", {"text", "outcome", "module_id", "actor_id"}),
    "scope_in": ("scope_in", {"text"}), "scope_out": ("scope_out", {"text"}),
    "scope": ("scope_in", {"text"}),
    "boundary": ("boundaries", {"text"}), "assumption": ("assumptions", {"text"}),
    "risk": ("risks", {"text"}), "constraint": ("constraints", {"text"}),
}
CANDIDATE = {
    "requirement": ("requirements", {"text", "priority", "acceptance_criteria", "module_ids", "constraint_ids", "scope"}),
    "nonfunctional_requirement": ("requirements", {"text", "priority", "acceptance_criteria", "module_ids", "constraint_ids", "scope"}),
    "risk": ("risks", {"text", "must_handle"}),
}
CANDIDATE_SECTIONS = {"background", "goals", "target_users", "technical_constraints", "development_constraints",
                      "delivery_requirements", "acceptance_criteria", "confirmed_assumptions", "supplemental_text"}
SECTION_KINDS = {
    "background": "positioning", "goals": "goal", "target_users": "actor",
    "technical_constraints": "constraint", "development_constraints": "constraint",
    "acceptance_criteria": "acceptance", "confirmed_assumptions": "assumption",
}
RELATION_FIELDS = {"depends_on", "parent_id", "actor_ids", "module_id", "actor_id"}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class PatchOperation(DraftModel):
    operation_id: Identifier
    operation_type: OperationType
    object_type: Text
    target_id: Text | None = None
    parent_id: Identifier | None = None
    field_path: Identifier | None = None
    expected_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_value: Any = None
    value: Any = None
    reason: Text
    source_seqs: Sources = ()
    depends_on_operations: tuple[Identifier, ...] = Field(default=(), max_length=40)

    @model_validator(mode="after")
    def precondition(self):
        if self.operation_type != "ADD_OBJECT" and not (
            self.expected_hash or "expected_value" in self.model_fields_set
        ):
            raise ValueError("operation requires expected_hash or expected_value")
        content_hash(self.value)
        content_hash(self.expected_value)
        return self


class PatchProposal(DraftModel):
    expected_state_version: Positive
    operations: tuple[PatchOperation, ...] = Field(min_length=1, max_length=40)


class PatchCommand(DraftModel):
    action: Literal["apply", "cancel"]
    expected_state_version: Positive
    patch_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    preview_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class PatchGeneration(DraftModel):
    expected_state_version: Positive


class PatchProblem(DraftModel):
    code: str
    message: str
    operation_id: str | None = None
    resolution: Literal["automatic", "agent", "user"] = "agent"
    issue_id: str | None = None


class FieldDiff(DraftModel):
    target_id: str
    field_path: str
    before: Any
    after: Any
    category: Literal["added", "modified", "removed"]
    source_seqs: Sources = ()


class PatchPreview(DraftModel):
    can_merge: bool
    base_content_hash: str
    content_hash: str | None
    patch_hash: str
    authorization_hash: str
    preview_hash: str
    changes: tuple[FieldDiff, ...]
    protected_objects: tuple[str, ...]
    conflicts: tuple[PatchProblem, ...]
    lineage: dict[str, dict[str, str]]
    validation_errors: tuple[str, ...] = ()
    confirmation_items: tuple[str, ...] = ()


class SpecPatch(ChangeBaseline):
    patch_id: str
    change_id: str
    report_id: str
    session_id: str
    base_kind: Literal["working_draft", "candidate"]
    base_content_hash: str
    author: str
    operations: tuple[PatchOperation, ...]
    source_seqs: Sources
    status: Literal["previewed", "applied", "canceled"]
    created_at: AwareDatetime
    preview: PatchPreview
    result_draft_id: str | None = None
    generation_usage: dict[str, Any] = Field(default_factory=dict)
    challenger_issues: tuple[PatchProblem, ...] = ()


def content_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def base_content(draft):
    return draft.content["content"] if draft.working_schema_version == 2 else draft.content


def new_object_id(change_id, operation):
    identity = (content_hash([operation.object_type, operation.parent_id, operation.value])
                if operation.operation_type == "ADD_OBJECT" else operation.operation_id)
    return f"patch-{uuid5(NAMESPACE_URL, f'{change_id}/{identity}')}"


def explicit_replacement(description):
    match = re.search(r"(?:替换为|修改为|调整为|改为|改成)\s*([^\n；;]+)[。！!]?$", description)
    return match[1].strip().rstrip("。！!") if match else None


def explicitly_revokes(description, target_id):
    return bool(target_id and re.fullmatch(r"(?:请)?(?:撤销|取消|删除)\s*(?:硬性约束\s*)?`?"
                                          + re.escape(target_id) + r"`?[。！!]?", description))


def bind_operations(change, operations):
    return tuple(op.model_copy(update={"target_id": new_object_id(change.change_id, op)})
                 if op.operation_type == "ADD_OBJECT" and not op.target_id else op for op in operations)


def _order(operations):
    remaining = {op.operation_id: op for op in operations}
    if len(remaining) != len(operations):
        raise ValueError("操作 ID 重复")
    completed = set()
    while remaining:
        ready = [op for op in remaining.values() if set(op.depends_on_operations) <= completed]
        if not ready:
            raise ValueError("操作依赖缺失或存在循环")
        for op in ready:
            remaining.pop(op.operation_id)
            completed.add(op.operation_id)
            yield op


def _target(content, kind, op):
    key = op.target_id
    if op.object_type == "product_name" and key in {"@product_name", "product_name"}:
        return content, "product_name", None, {"value"}
    if kind == "candidate" and key in CANDIDATE_SECTIONS and op.object_type == SECTION_KINDS.get(key, key):
        return content, key, None, {"value"}
    policies = WORKING if kind == "working_draft" else CANDIDATE
    section, fields = policies[op.object_type]
    if section == "positioning":
        return content, section, content.get(section), fields
    if section == "steps":
        flows = [flow for flow in content.get("business_flows", ())
                 if (op.parent_id and flow.get("id") == op.parent_id)
                 or (not op.parent_id and any(step.get("id") == key for step in flow.get("steps", ())))]
        if len(flows) != 1:
            raise ValueError("流程步骤需要唯一的父流程")
        container = flows[0]
    else:
        container = content
        if kind == "working_draft" and op.object_type == "scope" and any(
            item.get("id") == key for item in content.get("scope_out", ())
        ):
            section = "scope_out"
    entry = next((item for item in container.get(section, ()) if item.get("id") == key), None)
    if kind == "candidate" and section == "requirements" and entry is not None:
        if (entry.get("kind") == "nonfunctional") != (op.object_type == "nonfunctional_requirement"):
            raise ValueError("需求类型与基线对象不一致")
    return container, section, entry, fields


def _all_ids(content, kind):
    if kind == "candidate":
        return {item["id"] for section in ("requirements", "risks", "pain_points")
                for item in content.get(section, ()) if isinstance(item, dict) and "id" in item}
    ids = {item.get("id", item.get("question_id")) for section in content.values()
           if isinstance(section, (tuple, list)) for item in section if isinstance(item, dict)}
    ids.update(step["id"] for flow in content.get("business_flows", ()) for step in flow.get("steps", ()))
    if content.get("positioning"):
        ids.add(content["positioning"]["id"])
    return ids


def _new_value(op, kind, fields, identifier, prior=None):
    if not isinstance(op.value, dict):
        raise ValueError("对象操作需要结构化对象")
    values = dict(op.value)
    allowed = fields | ({"steps"} if op.object_type == "flow" else set())
    if set(values) - allowed:
        raise ValueError("对象包含不可编辑字段，标识和证据由服务端绑定")
    if "steps" in values:
        if not isinstance(values["steps"], list):
            raise ValueError("steps 必须是数组")
        steps = []
        for number, step in enumerate(values["steps"], 1):
            if not isinstance(step, dict) or set(step) - WORKING["flow_step"][1]:
                raise ValueError("新增步骤包含不可编辑字段")
            steps.append({**step, "id": f"{identifier[:112]}-step-{number}", "status": "proposed",
                          "source_seqs": list(op.source_seqs)})
        values["steps"] = steps
    if prior is not None:
        values = {**prior, **values}
    values["id"] = identifier
    values["source_seqs"] = sorted(set((prior or {}).get("source_seqs", ())) | set(op.source_seqs))
    if kind == "working_draft" and op.object_type != "constraint":
        values.setdefault("status", "proposed")
    if kind == "candidate" and op.object_type in {"requirement", "nonfunctional_requirement"}:
        values["kind"] = "functional" if op.object_type == "requirement" else "nonfunctional"
    return values


def _same(left, right):
    return content_hash(left) == content_hash(right)


def _intent_allowed(report, op):
    intents = [intent.type for intent in report.detected_intents if intent.origin == "explicit"
               and op.target_id in intent.target_ids]
    if op.operation_type == "REMOVE_OBJECT":
        return "REMOVE" in intents
    if op.operation_type == "REPLACE_OBJECT":
        return "REPLACE" in intents or (op.object_type == "constraint" and "CONSTRAINT_CHANGE" in intents)
    if intents and set(intents) <= {"REMOVE", "REPLACE"}:
        return False
    return True


def _acceptance_replacement_allowed(report, requirement_id, before, after):
    if not isinstance(after, list) or len(before) != len(after):
        return False
    addressed = {key for intent in report.detected_intents
                 if intent.origin == "explicit" and intent.type in {"UPDATE", "REFINE", "REPLACE"}
                 for key in intent.target_ids}
    allowed = {item.object_id for item in report.directly_affected
               if item.kind == "acceptance" and item.permission == "proposed_change"} & addressed
    occurrences = Counter()
    for original, replacement in zip(before, after, strict=True):
        key = text_object_key(requirement_id, "acceptance", original)
        occurrences[key] += 1
        if original != replacement and f"@{key}:{occurrences[key]}" not in allowed:
            return False
    return True


def merge_patch(base, kind, report, operations, *, replacement_evidence=(), validate=None, semantic_checks=None):
    """Return a preview and an independent result. A rejected result is never returned for application."""
    draft = json.loads(json.dumps(base, ensure_ascii=False))
    authorized = {item.object_id for item in report.directly_affected if item.permission == "proposed_change"}
    protected = {item.object_id for item in report.protected_objects}
    approved_constraints = set(report.approved_constraint_ids)
    additions = [item for item in report.directly_affected if item.object_id is None and
                 item.permission == "proposed_change"]
    problems, changes, lineage = [], [], {}
    changed_fields = {}
    errors = ()
    try:
        ordered = tuple(_order(operations))
    except ValueError as exc:
        ordered = ()
        problems.append(PatchProblem(code="operation_dependency", message=str(exc)))
    ids = _all_ids(draft, kind)
    original_ids = set(ids)
    for op in ordered:
        verb, key = op.operation_type, op.target_id
        try:
            if verb in {"SPLIT_REQUIREMENT", "MERGE_REQUIREMENTS"}:
                raise ValueError("拆分与合并契约已预留，当前版本不执行")
            field = op.field_path or ("text" if verb == "REFINE_REQUIREMENT" else None)
            write_key = key, field
            signature = content_hash([verb, op.object_type, op.parent_id, op.value, op.expected_hash, op.expected_value])
            if changed_fields.get(write_key) == signature:
                continue
            if write_key in changed_fields or any(other == key and (path is None or field is None)
                                                   for other, path in changed_fields):
                problems.append(PatchProblem(code="competing_write", message=f"对象 {key} 存在竞争性修改",
                                             operation_id=op.operation_id))
                continue
            container, section, entry, fields = _target(draft, kind, op)
            is_scalar = fields == {"value"}
            protected_object = key in protected or op.object_type == "constraint"
            if protected_object:
                if (kind != "working_draft" or key not in approved_constraints
                        or verb not in {"REMOVE_OBJECT", "REPLACE_OBJECT"} or
                        not any((key, seq) in replacement_evidence for seq in op.source_seqs)
                        or (entry is not None and entry.get("origin") != "user")):
                    problems.append(PatchProblem(code="protected_object", message=f"受保护对象 {key} 需要用户授权和证据",
                                                 operation_id=op.operation_id, resolution="user"))
                    continue
            elif verb == "ADD_OBJECT":
                parent = op.parent_id
                if not additions and parent not in authorized:
                    raise PermissionError("影响报告没有授权新增对象")
                if parent and parent not in authorized and parent in original_ids:
                    raise PermissionError("新增步骤的父流程未获授权")
                kinds = {item.kind for item in additions}
                if kind == "working_draft" and kinds == {"module"} and op.object_type != "module":
                    raise PermissionError("新增对象类型超出影响报告")
                if not parent and sum(d.category == "added" for d in changes) >= len(additions):
                    raise PermissionError("新增对象数量超出影响报告")
            elif key not in authorized:
                raise PermissionError(f"对象 {key} 未获得直接修改授权")
            if not _intent_allowed(report, op) and not protected_object:
                raise PermissionError("删除或替换需要获批的对应意图")

            if verb == "ADD_OBJECT":
                if is_scalar or not key or not _ID.fullmatch(key) or key in ids or entry is not None:
                    raise ValueError(f"新增对象标识无效或已存在：{key}")
                new = _new_value(op, kind, fields, key)
                if section == "positioning":
                    container[section] = new
                else:
                    container.setdefault(section, []).append(new)
                ids.add(key)
                before, after, category = None, new, "added"
            else:
                existing = container.get(section) if is_scalar else entry
                if not is_scalar and (existing is None or existing.get("id") != key):
                    raise ValueError(f"目标对象不存在：{key}")
                if field is not None and field not in fields:
                    raise PermissionError(f"字段 {field} 不在可修改白名单")
                expected = existing if field is None or is_scalar else existing.get(field)
                if op.expected_hash:
                    matches = content_hash(expected) == op.expected_hash
                else:
                    matches = _same(expected, op.expected_value)
                if not matches:
                    raise ValueError(f"对象 {key} 的前置条件已变化")
                before, category = deepcopy(expected), "modified"
                if verb == "REMOVE_OBJECT":
                    if field is not None or is_scalar:
                        raise ValueError("移除对象需要对象级操作")
                    if section == "business_flows" and existing.get("steps"):
                        raise ValueError("删除流程前须逐项处理其现存步骤")
                    if section == "positioning":
                        container[section] = None
                    else:
                        container[section].remove(existing)
                    ids.remove(key)
                    after, category = None, "removed"
                    lineage[key] = {"removed_reason": op.reason}
                elif verb == "REPLACE_OBJECT":
                    if field is not None:
                        raise ValueError("替换需要对象级操作")
                    if is_scalar:
                        container[section] = deepcopy(op.value)
                        after = op.value
                    else:
                        if section == "business_flows" and isinstance(op.value, dict) and "steps" in op.value:
                            raise PermissionError("已有流程的步骤须以步骤 ID 单独修改")
                        replacement = key if protected_object else new_object_id(report.change_id, op)
                        if replacement != key and replacement in ids:
                            raise ValueError("替代对象标识已存在")
                        after = _new_value(op, kind, fields, replacement, existing)
                        existing.clear()
                        existing.update(after)
                        ids.discard(key)
                        ids.add(replacement)
                        if replacement != key:
                            lineage[key] = {"replaced_by": replacement, "removed_reason": op.reason}
                            lineage[replacement] = {"supersedes": key}
                else:
                    if field is None:
                        raise ValueError("操作需要明确字段")
                    if verb in {"LINK_OBJECT", "UNLINK_OBJECT"}:
                        if field not in RELATION_FIELDS or not isinstance(op.value, str):
                            raise ValueError("关联操作需要合法字段和对象 ID")
                        if verb == "LINK_OBJECT" and op.value not in ids:
                            raise ValueError(f"依赖指向缺失对象：{op.value}")
                        if isinstance(expected, list):
                            after = list(dict.fromkeys([*expected, op.value])) if verb == "LINK_OBJECT" else [
                                value for value in expected if value != op.value]
                        else:
                            after = op.value if verb == "LINK_OBJECT" else None if expected == op.value else expected
                    else:
                        after = deepcopy(op.value)
                    if is_scalar and isinstance(before, list) and (
                        not isinstance(after, list) or any(item not in after for item in before)
                    ):
                        raise PermissionError("删除既有章节条目需要显式替换授权")
                    if field == "acceptance_criteria" and set(expected or ()) - set(after or ()):
                        if kind != "candidate" or not _acceptance_replacement_allowed(report, key, expected, after):
                            raise PermissionError("移除既有验收条件需要单独的替代提案")
                    if kind == "candidate" and section == "requirements" and not _same(before, after):
                        existing["source_seqs"] = sorted(set(existing.get("source_seqs", ())) | set(op.source_seqs))
                    if is_scalar:
                        container[section] = after
                    else:
                        existing[field] = after
            changed_fields[write_key] = signature
            if not _same(before, after):
                changes.append(FieldDiff(target_id=key, field_path=field or section, before=before, after=deepcopy(after),
                                         category=category, source_seqs=op.source_seqs))
        except PermissionError as exc:
            problems.append(PatchProblem(code="outside_authority", message=str(exc), operation_id=op.operation_id,
                                         resolution="user"))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            problems.append(PatchProblem(code="invalid_operation", message=str(exc), operation_id=op.operation_id))

    if kind == "candidate" and lineage:
        draft["removed_requirement_ids"] = sorted(
            key for key in lineage if "removed_reason" in lineage[key] and
            any(req["id"] == key for req in base.get("requirements", ()))
        )
    if not problems and validate:
        errors = tuple(validate(draft, lineage))
    if not problems and not errors and semantic_checks:
        problems.extend(semantic_checks(changes))
    if not changes and not problems:
        problems.append(PatchProblem(code="no_changes", message="补丁没有产生规格变化", resolution="automatic"))
    base_hash = content_hash(base)
    patch_hash = content_hash([op.model_dump(mode="json") for op in operations])
    auth_hash = content_hash(report.model_dump(mode="json"))
    result_hash = content_hash(draft) if not problems and not errors else None
    preview_hash = content_hash([base_hash, patch_hash, auth_hash, result_hash])
    return PatchPreview(can_merge=result_hash is not None, base_content_hash=base_hash, content_hash=result_hash,
                        patch_hash=patch_hash, authorization_hash=auth_hash, preview_hash=preview_hash,
                        changes=tuple(changes), protected_objects=tuple(sorted(protected - {None})),
                        conflicts=tuple(problems), lineage=lineage, validation_errors=errors,
                        confirmation_items=tuple(problem.message for problem in problems if problem.resolution == "user")), draft
