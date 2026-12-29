"""Scoped review inputs and deterministic updates of WorkingDraft revisions."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import re
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field

from .contracts import DraftItem, DraftModel, Identifier, Sources, Text, WorkingDraft, working_draft_id
from .validation import EvidenceContext, InitialDraftQualityGate


ROLE_SECTIONS = {
    "product": ("goals", "actors", "scope_in", "scope_out", "modules"),
    "architect": ("modules", "boundaries", "external_dependencies", "business_flows"),
    "designer": ("actors", "scenarios", "business_flows", "modules"),
    "research": ("assumptions", "open_questions", "risks"),
    "market": ("scope_in", "scope_out", "external_dependencies", "assumptions"),
    "critic": ("risks", "boundaries", "open_questions", "business_flows"),
}
ANCHOR_SECTIONS = ("modules", "business_flows", "boundaries", "assumptions", "risks", "open_questions", "constraints")

_LOOPBACK = re.compile(r"\b(?:localhost|127\.0\.0\.1)\b", re.IGNORECASE)
_STATIC_PAGE = re.compile(r"静态(?:页面|页|网页)|\bstatic (?:page|site)\b", re.IGNORECASE)
_BROWSER = re.compile(r"浏览器|\bbrowser\b", re.IGNORECASE)
_BROWSER_NATIVE = re.compile(
    r"\b(?:localstorage|sessionstorage|indexeddb)\b|(?:重新加载|刷新)(?:页面|网页)|\breload (?:the )?page\b",
    re.IGNORECASE,
)
_NO_EXTERNAL_NETWORK = re.compile(
    r"(?:无|无需|禁止|排除|不(?:访问|依赖|连接))[^。；;]{0,16}(?:外网|外部网络)|"
    r"不联网|\b(?:no|without) (?:public internet|internet|external network(?: access)?)\b",
    re.IGNORECASE,
)
_OUTSIDE_RUNTIME = re.compile(
    r"外网|外部|第三方|远程|云端|服务|联网|同步|认证|账号|登录|上传|代理|接口|数据库|网关|另需|还需|https?://|"
    r"\b(?:cloud|remote|external|third[- ]party|api|server|service|oauth|sync|authentication|network|database|"
    r"redis|mongodb|postgres(?:ql)?|mysql|proxy|gateway)\b",
    re.IGNORECASE,
)
_DEPENDENCY_CLAUSES = re.compile(r"[。；;，,]|但(?:是)?|\b(?:but|however)\b", re.IGNORECASE)
_EXCLUDED_DEPENDENCY = re.compile(r"^(?:不依赖|不使用|不调用|无需|无须|without\b|no\b)", re.IGNORECASE)


class DraftSuggestion(DraftModel):
    target_id: Identifier
    operation: Literal["add", "update", "delete", "retain"]
    proposed_change: Text
    rationale: Text
    severity: Literal["advisory", "major", "blocking"] = "advisory"
    source_seqs: Sources = Field(min_length=1)
    requires_user_confirmation: bool = False


class SubmittedSuggestion(DraftSuggestion):
    suggestion_id: Identifier
    agent_role: Text
    draft_id: Identifier
    base_revision: int


class DraftDecision(DraftModel):
    suggestion_id: Identifier
    decision: Literal["accept", "reject", "defer"]
    reason: Text
    merged_text: Text | None = None
    merge_originals: bool = False


def draft_entry_source_seqs(content) -> set[int]:
    """业务流程步骤的引用与对象自身引用具有相同的证据要求。"""
    return set(content.get("source_seqs", ())) | {
        seq for step in content.get("steps", ()) for seq in step.get("source_seqs", ())
    }


class DraftEntry(DraftModel):
    target_id: Identifier
    section: str
    content: dict[str, Any]

    @property
    def source_seqs(self) -> set[int]:
        return draft_entry_source_seqs(self.content)


class WorkingDraftReview(DraftModel):
    draft_id: Identifier
    revision: int
    product_name: str | None
    from_staged_outline: bool = False
    goals: tuple[DraftEntry, ...]
    topic_refs: tuple[Identifier, ...]
    entries: tuple[DraftEntry, ...]
    constraints: tuple[DraftEntry, ...]
    assumptions: tuple[DraftEntry, ...]
    suggestions: tuple[SubmittedSuggestion, ...] = ()
    suggestion_message_seqs: dict[Identifier, int] = Field(default_factory=dict)

    @property
    def target_ids(self) -> set[str]:
        return {item.target_id for item in (*self.entries, *self.goals, *self.constraints, *self.assumptions)}


def target_index(content, *, strict=True):
    index = {}
    paths = {}
    ambiguous = set()
    for section in ("positioning", "goals", "actors", "scenarios", *ANCHOR_SECTIONS,
                    "scope_in", "scope_out", "external_dependencies", "suggestions"):
        values = getattr(content, section)
        if section == "positioning":
            values = (values,) if values else ()
        for position, item in enumerate(values):
            key = item.question_id if section == "open_questions" else item.id
            path = f"/content/{section}/{position}/" + ("question_id" if section == "open_questions" else "id")
            if key in index:
                if strict:
                    raise ValueError(f"ambiguous working draft target: {key} at {path} also at {paths[key]}")
                ambiguous.add(key)
                del index[key]
            elif key not in ambiguous:
                index[key] = (section, item)
                paths[key] = path
    return index


def agenda_refs(content, requested):
    index = target_index(content)
    if requested:
        if len(set(requested)) != len(requested) or set(requested) - index.keys():
            raise ValueError("discussion_targets must be unique IDs in the working draft")
        return tuple(requested)
    return tuple(next(key for key, (section, _) in index.items() if section == name)
                 for name in ANCHOR_SECTIONS if any(section == name for section, _ in index.values()))


def pending_suggestions(draft, messages, topic_id, round_no=None):
    return tuple(
        (SubmittedSuggestion.model_validate(raw), message.seq)
        for message in messages if message.topic_id == topic_id and message.input_version == draft.input_version
        and (round_no is None or message.round_no == round_no)
        for raw in message.draft_suggestions
        if raw["draft_id"] == draft.draft_id and raw["base_revision"] == draft.revision
    )


def build_review(draft, role, refs, pending=(), *, for_candidate=False, explicit=False):
    index = target_index(draft.content, strict=False)
    refs = tuple(ref for ref in refs if ref in index)
    sections = ROLE_SECTIONS.get(role, ())
    requested = {suggestion.target_id for suggestion, _ in pending}
    if for_candidate:
        requested.update(index)
    for ref in refs:
        section, item = index[ref]
        if explicit or section in sections or role in {"host", "critic", "scribe"}:
            requested.add(ref)
            if section == "modules":
                requested.update((*item.depends_on, *item.interacts_with, item.parent_id, *item.scenario_ids,
                                  *item.boundary_ids, *item.external_dependency_ids, *item.risk_ids))
                flows = (flow for flow in draft.content.business_flows if any(step.module_id == ref for step in flow.steps))
                requested.update(flow.id for flow in list(flows)[:3])
            elif section == "business_flows":
                requested.update(step.module_id for step in item.steps)
            elif section == "open_questions":
                requested.update(item.affected_modules)

    def entry(key):
        section, item = index[key]
        return DraftEntry(target_id=key, section=section, content=item.model_dump(mode="json", exclude_defaults=True))

    secondary = () if explicit else tuple(
        key for key, (section, _) in index.items() if section in sections and key not in requested)
    entries = tuple(entry(key) for key in index if key in requested)
    return WorkingDraftReview(
        draft_id=draft.draft_id, revision=draft.revision, product_name=draft.content.product_name, topic_refs=refs,
        from_staged_outline=draft.generation_strategy == "staged",
        goals=tuple(entry(item.id) for item in draft.content.goals if item.id in index),
        constraints=tuple(DraftEntry(target_id=item.id, section="constraints", content=item.model_dump(mode="json"))
                          for item in draft.content.constraints),
        assumptions=tuple(entry(item.id) for item in draft.content.assumptions
                          if item.id in index and (item.id in refs or role == "research")),
        entries=(*entries, *(entry(key) for key in secondary[:6])),
        suggestions=tuple(item for item, _ in pending),
        suggestion_message_seqs={item.suggestion_id: seq for item, seq in pending},
    )


def _only_legacy_browser_dependencies(content, modules):
    """用户原文约定本地部署时，兼容把浏览器自带能力记为外部依赖的旧稿。"""
    trusted_texts = tuple(item.text for item in content.constraints if item.origin == "user")
    if not any(_LOOPBACK.search(text) and _STATIC_PAGE.search(text) and _BROWSER.search(text)
               for text in trusted_texts) or not any(_NO_EXTERNAL_NETWORK.search(text) for text in trusted_texts):
        return False

    # 老稿会把宿主能力列为外部依赖。只有明确的浏览器原生能力可以留在同一个议题。
    dependency_ids = {item.id for item in content.external_dependencies}
    if any(set(module.external_dependency_ids) - dependency_ids for module in modules.values()):
        return False
    for item in content.external_dependencies:
        clauses = (clause.strip() for clause in _DEPENDENCY_CLAUSES.split(item.text))
        active = " ".join(clause for clause in clauses if not _EXCLUDED_DEPENDENCY.match(clause))
        if _OUTSIDE_RUNTIME.search(active) or not (_BROWSER_NATIVE.search(active) or _LOOPBACK.search(active)):
            return False
    return True


def _has_confirmed_single_workflow(content, modules, priority):
    """核对带有确认依据的单一角色、范围与流程，以及模块能否联合验收。"""
    if (len(content.actors) != 1 or not content.business_flows
            or not any(item.status == "confirmed" and item.source_seqs for item in content.scope_in)):
        return False

    actor_id = content.actors[0].id
    steps = tuple(step for flow in content.business_flows for step in flow.steps)
    covered = {step.module_id for step in steps}
    if not covered <= modules.keys() or {step.actor_id for step in steps} != {actor_id}:
        return False
    # An operation may share a view's flow step. Require its own observable
    # acceptance and a direct interaction with a step, not a common dependency.
    for key in modules.keys() - covered:
        module = modules[key]
        if (key in priority or not module.acceptance_criteria or module.external_dependency_ids
                or not covered.intersection(module.interacts_with)):
            return False
    # 流程段落可以是模型整理的草稿，具体步骤仍需逐项具备确认依据。
    if any(flow.status not in {"proposed", "confirmed"} for flow in content.business_flows):
        return False
    confirmed = (*content.actors, *content.modules, *content.scenarios, *steps)
    if any(item.status != "confirmed" or not item.source_seqs for item in confirmed):
        return False
    confirmed_boundaries = tuple(item for item in content.boundaries
                                 if item.status == "confirmed" and item.source_seqs)
    scope = tuple(item for item in (*content.scope_in, *content.scope_out)
                  if item.status == "confirmed" and item.source_seqs)
    has_dependencies = content.external_dependencies or any(module.external_dependency_ids for module in modules.values())
    if has_dependencies and not _only_legacy_browser_dependencies(content, modules):
        return False
    scenarios = {item.id for item in content.scenarios}
    boundaries = {item.id for item in confirmed_boundaries}
    if any(
        not module.acceptance_criteria or not module.scenario_ids or set(module.scenario_ids) - scenarios
        or set(module.boundary_ids) - boundaries
        for module in (modules[key] for key in priority)
    ):
        return False
    evidence = {seq for item in (*confirmed, *scope, *confirmed_boundaries) for seq in item.source_seqs}
    if any(not risk.source_seqs or set(risk.source_seqs) - evidence for risk in content.risks):
        return False

    # 只有直接交互或共同的流程步骤能证明联合验收。共用前置不意味着流程相同。
    neighbors = {key: set() for key in modules}
    for module in modules.values():
        for other in module.interacts_with:
            neighbors[module.id].add(other)
            neighbors[other].add(module.id)
    for flow in content.business_flows:
        lead = flow.steps[0].module_id
        for step in flow.steps[1:]:
            neighbors[lead].add(step.module_id)
            neighbors[step.module_id].add(lead)

    visited = set()
    pending = [next(iter(neighbors))]
    while pending:
        key = pending.pop()
        if key not in visited:
            visited.add(key)
            pending.extend(neighbors[key] - visited)
    return visited == neighbors.keys()


def plan_working_topics(content, opening, *, enabled, allowed_roles=None):
    """优先覆盖当前工作稿的明确风险和目标，按可证明的关系安排前置议题。"""
    modules = {item.id: item for item in content.modules}
    if not enabled or not modules:
        return [opening]

    questions = {key: [] for key in modules}
    flows = {key: [] for key in modules}
    for flow in content.business_flows:
        for key in dict.fromkeys(step.module_id for step in flow.steps):
            if key in flows:
                flows[key].append(flow.id)
    blocking_questions = tuple(question for question in content.open_questions if question.category == "blocking")
    for question in blocking_questions:
        for key in question.affected_modules:
            if key in questions:
                questions[key].append(question.question_id)
    shared = {key: set((*flows[key], *questions[key])) for key in modules}
    priority = {
        item.id for item in modules.values()
        if item.risk_ids or questions[item.id] or (item.boundary_ids and (item.interfaces or item.depends_on))
    }
    links = {item.id: {*item.depends_on, *item.interacts_with, *([item.parent_id] if item.parent_id else [])}
             for item in modules.values()}
    refs = {
        item.id: (item.id, *item.scenario_ids, *item.boundary_ids, *item.external_dependency_ids,
                  *item.risk_ids, *questions[item.id], *flows[item.id])
        for item in modules.values()
    }
    global_refs = dict.fromkeys((
        *opening["draft_refs"], *(item.id for item in (*content.goals, *content.constraints, *content.risks)),
        *(question.question_id for question in blocking_questions),
    ))
    all_refs = list(dict.fromkeys((*global_refs, *(ref for group in refs.values() for ref in group))))
    if any(references - modules.keys() for references in links.values()):
        return [{**opening, "question": f"{opening['question']}。请先确认缺失的模块依赖。", "draft_refs": all_refs}]

    # 先走风险模块及其明确前置；交互关系仅限制议题切换，不解释为模块执行顺序。
    focus = set(priority)
    remaining = list(priority)
    while remaining:
        key = remaining.pop()
        parents = set(modules[key].depends_on) - focus
        focus.update(parents)
        remaining.extend(parents)
    pending = dict(modules)
    ordered = []
    while pending:
        available = [item for item in pending.values() if not set(item.depends_on).intersection(pending)]
        if not available:
            return [{**opening, "question": f"{opening['question']}。请先澄清循环的模块依赖。", "draft_refs": all_refs}]
        lead = min(available, key=lambda item: item.id not in focus)
        ordered.append(pending.pop(lead.id))

    if (not blocking_questions and (not (priority or content.external_dependencies) or "architect" in opening["required_roles"])
            and _has_confirmed_single_workflow(content, modules, priority)):
        # 沿用开题问题和角色范围，正常流程、异常、风险及仍待核对的问题一起交给后续评审。
        return [{**opening, "draft_refs": list(dict.fromkeys((*opening["draft_refs"], *target_index(content))))}]
    if len(modules) < 4 and not priority:
        return [{**opening, "draft_refs": all_refs}] if content.risks or blocking_questions else [opening]

    confirmed_scenarios = {scenario.id for scenario in content.scenarios if scenario.status == "confirmed"}
    profiles = {frozenset(item.scenario_ids) for item in modules.values()}
    if (not priority and not content.risks and not blocking_questions and not any(links.values()) and len(profiles) == 1
            and all(profile and profile <= confirmed_scenarios for profile in profiles)
            and not any(item.interfaces or item.boundary_ids or item.external_dependency_ids or item.local_constraints
                        for item in modules.values())):
        return [{**opening, "draft_refs": all_refs}]

    chunk = (len(ordered) + 2) // 3
    groups = ([ordered[:len(focus)], ordered[len(focus):]] if len(ordered) < 4
              else [ordered[start:start + chunk] for start in range(0, len(ordered), chunk)])
    topic_only = {ref for group in refs.values() for ref in group}
    goals_and_constraints = {item.id for item in (*content.goals, *content.constraints)}
    topics = [{**opening, "question": "明确首版目标、验收方向及适用的全局硬约束。",
               "draft_refs": [ref for ref in global_refs if ref not in topic_only or ref in goals_and_constraints],
               "depends_on": []}]
    roles = opening["required_roles"]
    declared_scope = opening.get("role_scope")
    scope = list(allowed_roles) if allowed_roles is not None else list(declared_scope or roles)
    if declared_scope is not None:
        scope = [role for role in scope if role in declared_scope]
    candidates = dict.fromkeys((*roles, *scope))
    previous = {}
    for group in groups:
        if not group:
            continue
        group_ids = {item.id for item in group}
        topic_id = f"{opening['topic_id']}-M{len(topics)}"
        related = {key for item in group for key in links[item.id]}
        shared_targets = {target for key in group_ids for target in shared[key]}
        related.update(key for key in previous if group_ids.intersection(links[key])
                       or shared_targets.intersection(shared[key]))
        dependencies = {previous[key] for key in related if key in previous}
        necessary_roles = set()
        if any(links[item.id] or item.interfaces or item.boundary_ids or item.external_dependency_ids
               or item.risk_ids or item.local_constraints for item in group):
            necessary_roles.add("architect")
        if any(item.scenario_ids for item in group):
            necessary_roles.add("designer")
        if any(questions[item.id] for item in group):
            necessary_roles.add("product")
        # 业务流程包含角色与结果。用途不明确时保留开题专家共同核对。
        if any(flows[item.id] for item in group):
            necessary_roles.update(roles)
        tailored = [role for role in candidates if role in necessary_roles and role in scope]
        topics.append({
            "topic_id": topic_id,
            "title": "、".join(item.name for item in group)[:80],
            "question": ("先核对关联风险、边界和可观察的验收条件。" if priority.intersection(group_ids)
                         else "核对这些模块的业务场景、依赖、异常路径和可观察的验收条件。"),
            "required_roles": tailored or roles,
            "draft_refs": list(dict.fromkeys(ref for item in group for ref in refs[item.id])),
            "depends_on": [opening["topic_id"], *sorted(dependencies)],
            **({"role_scope": scope} if allowed_roles is not None or declared_scope is not None else {}),
        })
        previous.update((item.id, topic_id) for item in group)
    # A low-risk single-user brief can settle scope and the first module group
    # together. Keep later groups, their dependencies and all independent reviews.
    if (len(topics) >= 3 and not priority and not content.risks and not content.open_questions
            and not content.external_dependencies and len(content.actors) == 1
            and all(item.status == "confirmed" and item.source_seqs for item in (*content.actors, *ordered))
            and any(item.status == "confirmed" and item.source_seqs for item in content.scope_in)
            and all(flows.values()) and set(topics[1]["required_roles"]) == set(roles)):
        first = topics.pop(1)
        topics[0].update(
            question=f"明确首版目标、验收方向及适用的全局硬约束。同时核对{first['title']}的业务场景、依赖和异常验收。",
            draft_refs=list(dict.fromkeys((*topics[0]["draft_refs"], *first["draft_refs"]))),
        )
        # Each group already depends on the opening.
        for topic in topics[1:]:
            topic["depends_on"] = [key for key in topic["depends_on"] if key != first["topic_id"]]
    return topics


def bind_suggestion(suggestion, task_id, role, review, ordinal):
    return SubmittedSuggestion(
        **suggestion, suggestion_id=f"suggestion-{uuid5(NAMESPACE_URL, f'{task_id}:{ordinal}')}",
        agent_role=role, draft_id=review.draft_id, base_revision=review.revision,
    )


def conflicting_targets(suggestions):
    changes = {}
    for suggestion in suggestions:
        if suggestion.operation in {"update", "delete"}:
            changes.setdefault(suggestion.target_id, set()).add((suggestion.operation, suggestion.proposed_change))
    return {key for key, options in changes.items() if len(options) > 1}


def _writes(suggestions):
    groups = {}
    for item in suggestions:
        if item.operation in {"update", "delete", "retain"}:
            groups.setdefault(item.target_id, []).append(item)
    return groups


def requires_choice(items):
    """Never infer compatibility for destructive writes or business boundaries."""
    operations = {item.operation for item in items}
    if "delete" in operations and len(operations) > 1:
        return True
    texts = {item.proposed_change.strip() for item in items if item.operation == "update"}
    if len(texts) < 2:
        return False
    if any(s.requires_user_confirmation or s.severity != "advisory" for s in items):
        return True
    # Only flag risks here. The integration role must still attest to the complete joint edit.
    bounds = {tuple(re.findall(r"[-+]?\d+(?:\.\d+)?", text)) for text in texts}
    if len(bounds) > 1:
        return True
    return any(re.search(r"禁止|不得|不允许|不保留|不支持|不能|仅限|权限|授权|才可|只允许|仅允许|不显示|不保存|不删除|"
                         r"管理员|所有人|仅本人|无需|必须|不可|拒绝访问|\b(?:never|only|not|deny)\b",
                         text, re.I) for text in texts)


def business_conflicts(suggestions):
    return {target for target, items in _writes(suggestions).items() if requires_choice(items)}


def joint_writes(suggestions, decisions):
    """Coalesce identical writes or an explicitly accepted, lossless union, once per target."""
    resolved = {}
    for target, items in _writes(suggestions).items():
        if len(items) < 2 or requires_choice(items):
            continue
        if any(s.operation != "update" or s.requires_user_confirmation or s.severity != "advisory"
               or s.suggestion_id not in decisions or decisions[s.suggestion_id].decision != "accept"
               for s in items):
            continue
        proposals = list(dict.fromkeys(s.proposed_change for s in items))
        merged = {decisions[s.suggestion_id].merged_text for s in items} - {None}
        merge_originals = any(decisions[s.suggestion_id].merge_originals for s in items)
        if merge_originals:
            if merged:
                continue
            text = "；".join(dict.fromkeys(part for proposal in proposals for part in proposal.split("；")))
        elif len(proposals) > 1 or merged:
            if len(merged) != 1:
                continue
            text, = merged
            # Compare full clauses, preserving qualifiers, negation and numeric values.
            if sorted(text.split("；")) != sorted(part for proposal in proposals for part in proposal.split("；")):
                continue
        else:
            text, = proposals
        resolved[target] = (text, list(dict.fromkeys(seq for s in items for seq in s.source_seqs)))
    return resolved


def revise_working_draft(session, output, task, seq):
    """Resolve only validated advisory changes. Preserve the original on any invalid merge."""
    previous = session.initial_draft
    draft = WorkingDraft.model_validate(previous.content)
    cutoff = max(task.message_seqs, default=0)
    superseded = {message.replaces_answer_seq for message in session.messages if message.replaces_answer_seq is not None}
    visible = [message for message in session.messages if message.seq <= cutoff and message.seq not in superseded]
    pending = pending_suggestions(draft, visible, output.topic_id)
    if not pending or not output.draft_decisions:
        return
    decisions = {entry.suggestion_id: entry for entry in map(DraftDecision.model_validate, output.draft_decisions)}
    index = target_index(draft.content, strict=False)
    suggestions = [s for s, _ in pending]
    joints = joint_writes(suggestions, decisions)
    conflicts = (conflicting_targets(suggestions) | business_conflicts(suggestions)) - joints.keys()
    content = draft.content.model_dump(mode="json")
    evidence = set(draft.source_seqs)
    visible_seqs = {message.seq for message in visible}
    linked_issues = [issue for issue in session.issues.values() if issue.input_version == draft.input_version]
    edits = []
    applied = set()
    for suggestion, message_seq in pending:
        decision = decisions.get(suggestion.suggestion_id)
        status, reason = (decision.decision, decision.reason) if decision else ("defer", "尚未采纳，留待后续处理。")
        original = suggestion
        joint = joints.get(suggestion.target_id) if suggestion.operation == "update" else None
        if joint:
            suggestion = suggestion.model_copy(update={"proposed_change": joint[0], "source_seqs": joint[1]})
        section, item = index.get(suggestion.target_id, (None, None))
        if section is None:
            status, reason = "reject", "该条目没有唯一的工作草稿标识。"
        if status == "accept" and (suggestion.requires_user_confirmation or suggestion.severity != "advisory"
                                   or suggestion.target_id in conflicts
                                   or any(issue.status.value == "open" and suggestion.target_id in issue.draft_refs
                                          for issue in linked_issues)):
            status, reason = "defer", "需先通过原有议题处理机制解决。"
        if status == "accept" and suggestion.operation != "retain":
            if section in {"constraints", "open_questions"} or (isinstance(item, DraftItem) and item.status == "confirmed"):
                status, reason = "reject", "保留硬约束、用户确认内容与待确认问题。"
            elif not set(suggestion.source_seqs) <= visible_seqs:
                status, reason = "reject", "修改依据已不在任务快照内。"
            elif suggestion.target_id in applied:
                if not joint:
                    status, reason = "reject", "此条目已有采纳的修改。"
            else:
                if suggestion.operation == "add":
                    content["suggestions"].append({
                        "id": suggestion.suggestion_id, "status": "proposed",
                        "text": f"{suggestion.target_id} · {suggestion.proposed_change}",
                        "source_seqs": list(suggestion.source_seqs),
                    })
                elif section == "positioning":
                    if suggestion.operation == "delete":
                        content[section] = None
                    else:
                        content[section]["text"] = suggestion.proposed_change
                        content[section]["source_seqs"] = list(dict.fromkeys((*item.source_seqs, *suggestion.source_seqs)))
                else:
                    slot = next(entry for entry in content[section] if entry["id"] == suggestion.target_id)
                    if suggestion.operation == "delete":
                        content[section].remove(slot)
                    else:
                        slot["text"] = suggestion.proposed_change
                        slot["source_seqs"] = list(dict.fromkeys((*item.source_seqs, *suggestion.source_seqs)))
                applied.add(suggestion.target_id)
                evidence.update(suggestion.source_seqs)
        evidence.add(message_seq)
        edits.append({"suggestion": original.model_dump(mode="json"), "message_seq": message_seq,
                      "decision": status, "reason": reason,
                      **({"merged_text": joint[0]} if joint and status == "accept" else {})})

    revision = draft.revision + 1
    raw = draft.model_dump(mode="json")
    raw.update(draft_id=working_draft_id(draft.session_id, draft.input_version, revision), revision=revision, content=content,
               snapshot_ref=task.snapshot_ref, source_seqs=sorted(evidence), created_at=datetime.now(timezone.utc))
    context = EvidenceContext(session_id=draft.session_id, input_version=draft.input_version,
                              visible_source_seqs=sorted(visible_seqs),
                              confirmed_source_seqs=tuple(m.seq for m in visible if m.role.value == "user"),
                              required_constraints=draft.content.constraints, pending_questions=draft.content.open_questions)
    report = InitialDraftQualityGate().evaluate(raw, context)
    if not report.can_publish:
        # Preserve the version and report which decisions could not be committed.
        return {"base_draft_id": draft.draft_id, "base_revision": draft.revision, "edits": edits,
                "quality_gate_result": report.model_dump(mode="json")}
    revised = WorkingDraft.model_validate(raw)
    session.previous_outlines.append(previous)
    session.initial_draft = replace(
        revised.as_working_revision(), parent_id=draft.draft_id, publication_seq=seq,
        quality_gate_result=report.model_dump(mode="json"),
        working_changes={"base_draft_id": draft.draft_id, "base_revision": draft.revision,
                         "draft_id": revised.draft_id, "revision": revised.revision,
                         "edits": edits, "touched_target_ids": sorted(applied),
                         "open_issue_ids": [issue.issue_id for issue in linked_issues if issue.status.value != "closed"]},
    )
