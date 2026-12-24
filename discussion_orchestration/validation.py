"""编排合法性校验。

这里只判断“这一步能不能走”，不判断角色正文写得好不好（角色输出契约负责），
也不判断规格是否可交付（交付校验负责）。
"""

from __future__ import annotations

import re
import json
from hashlib import sha256
from typing import Iterable, Mapping

from .enums import (
    NAMABLE_ROLES,
    PROFESSIONAL_ROLES,
    DivergenceKind,
    IssueStatus,
    ReasonCode,
    Role,
    Severity, SessionStatus, Verdict,
)
from .models import Agenda, DiscussionSession, Issue, Message


def normalize_issue_text(value: str | None) -> str:
    return re.sub(r"[\s。！？；.!?;，,：:*]+", "", value or "").casefold()


def empty_remedy(treatment: str, verification: str, problem: str) -> bool:
    """Reject a bare question, restatement or deferral; substance is independently reviewed."""
    placeholder = r"(?:建议)?(?:后续|以后|稍后|后面|下次|有待|待|再|进一步)*(?:讨论|确认|沟通|核查|处理|验证|检查)(?:一下|是否解决|即可)?|尚不明确|待定|同上|暂无|待补充|正常即可|TBD"
    return (normalize_issue_text(treatment) == normalize_issue_text(problem)
            or any(not value.strip() or value.strip().endswith(("?", "？"))
                   or re.fullmatch(placeholder, normalize_issue_text(value), re.I)
                   for value in (treatment, verification)))


def issue_fingerprint(issue: Issue) -> tuple:
    return (issue.topic_id, issue.kind, normalize_issue_text(issue.summary),
            normalize_issue_text(issue.closure_condition), tuple(sorted(set(issue.draft_refs))))


def competing_write_targets(writes: Iterable[tuple[str, str, str]]) -> set[str]:
    """识别跨角色的保留更新与删除冲突。不同的更新正文留给语义判断。"""
    by_target: dict[str, dict[str, set[str]]] = {}
    for target, operation, author in writes:
        by_target.setdefault(target, {}).setdefault(operation, set()).add(author)
    return {
        target for target, operations in by_target.items()
        if "update" in operations and "delete" in operations
        and len(operations["update"] | operations["delete"]) > 1
    }


def has_new_user_evidence(messages: Mapping[int, Message], sources: Iterable[int], after: int) -> bool:
    replaced = {message.replaces_answer_seq for message in messages.values() if message.replaces_answer_seq is not None}

    def is_new_user_input(seq: int) -> bool:
        message = messages.get(seq)
        return bool(message and seq > after and seq not in replaced and message.substantive and message.role == Role.USER)

    for seq in sources:
        message = messages.get(seq)
        if message is None or seq in replaced or not message.substantive or seq <= after:
            continue
        if is_new_user_input(seq) or (message.basis == "evidence" and any(map(is_new_user_input, message.source_seqs))):
            return True
    return False

# --------------------------------------------------------------------- 引用


def known_seqs(session: DiscussionSession) -> set[int]:
    return {message.seq for message in session.messages}


def replaced_answer_seqs(session: DiscussionSession) -> set[int]:
    return {message.replaces_answer_seq for message in session.messages if message.replaces_answer_seq is not None}


def candidate_uses_replaced_answer(
    content: Mapping[str, object], replaced: set[int], source_seqs: Iterable[int] = (),
) -> bool:
    """核对候选稿及其需求和设计决策的证据引用。"""
    return bool(replaced) and (
        not replaced.isdisjoint(source_seqs) or not replaced.isdisjoint(_candidate_entry_sources(content))
    )


def _candidate_entry_sources(content: Mapping[str, object]) -> Iterable[int]:
    for section in ("requirements", "design_decisions"):
        entries = content.get(section)
        if not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            refs = entry.get("source_seqs") if isinstance(entry, Mapping) else None
            if isinstance(refs, (list, tuple)):
                yield from (seq for seq in refs if type(seq) is int)


def citation_problem(
    session: DiscussionSession,
    source_seqs: tuple[int, ...],
    reply_to_seq: int | None,
) -> tuple[ReasonCode, str] | None:
    """来源与回复必须指向本会话已提交消息，跨会话引用直接拒绝。"""

    known = known_seqs(session)
    for seq in source_seqs:
        if seq not in known:
            return (
                ReasonCode.CROSS_SESSION_REFERENCE,
                f"来源消息 {seq} 不属于当前会话或尚未提交",
            )
    if reply_to_seq is not None:
        if reply_to_seq not in known:
            return (
                ReasonCode.CROSS_SESSION_REFERENCE,
                f"回复目标 {reply_to_seq} 不属于当前会话或尚未提交",
            )
        if reply_to_seq > session.last_seq:
            return (
                ReasonCode.ILLEGAL_REPLY_TARGET,
                f"回复目标 {reply_to_seq} 晚于当前序号 {session.last_seq}",
            )
    return None


# --------------------------------------------------------------------- 议题


def validate_agenda(agenda: Agenda) -> tuple[str, ...]:
    problems: list[str] = []
    if not agenda.summary.strip():
        problems.append("议题摘要不能为空")
    if not agenda.items:
        problems.append("至少需要一个议题")
    if outline := agenda.initial_outline:
        if not outline.product_name.strip() or not outline.positioning.strip():
            problems.append("初始框架需要项目名称和定位")
        sections = (outline.target_users, outline.core_modules, outline.business_flow, outline.system_boundary)
        if any(not section or any(not entry.strip() for entry in section) for section in sections):
            problems.append("初始框架需要目标用户、核心模块、业务流程和系统边界")
    seen: set[str] = set()
    for item in agenda.items:
        prefix = item.topic_id or "<空议题 ID>"
        if not item.topic_id.strip():
            problems.append("议题 ID 不能为空")
        elif item.topic_id in seen:
            problems.append(f"{prefix}：议题 ID 重复")
        if item.depends_on is not None and not set(item.depends_on) <= seen:
            problems.append(f"{prefix}：依赖必须是先前出现的议题")
        seen.add(item.topic_id)
        if not item.title.strip():
            problems.append(f"{prefix}：缺少议题标题")
        if not item.question.strip():
            problems.append(f"{prefix}：缺少待讨论问题")
        if not item.required_roles:
            problems.append(f"{prefix}：必须指定必需发言者")
        if not set(item.required_roles) <= set(item.role_scope):
            problems.append(f"{prefix}：必需发言者必须落在点名范围内")
        if not set(item.role_scope) <= set(PROFESSIONAL_ROLES):
            problems.append(f"{prefix}：点名范围只能是专业角色")
        for assumption in item.assumptions:
            if not all(
                part.strip()
                for part in (
                    assumption.text,
                    assumption.source,
                    assumption.impact,
                    assumption.verification,
                )
            ):
                problems.append(f"{prefix}：假设需同时给出来源、影响和验证方式")
    return tuple(problems)


# ------------------------------------------------------------------- 点名


def validate_assignments(
    session: DiscussionSession,
    assignments: Mapping[Role, tuple[str, ...]],
) -> tuple[ReasonCode, str] | None:
    """点名只能落在议题范围内，且问题必须仍处于开放状态。"""

    item = session.current_item()
    if item is None:
        return (ReasonCode.INVALID_TOPIC, "当前没有活动议题")
    if not assignments:
        return (ReasonCode.INVALID_ASSIGNMENT, "点名回应至少需要一个目标角色")
    for role, issue_ids in assignments.items():
        if role not in NAMABLE_ROLES:
            return (
                ReasonCode.INVALID_TARGET_ROLE,
                f"{role.value} 不在可点名角色范围",
            )
        if role not in item.role_scope:
            return (
                ReasonCode.INVALID_TARGET_ROLE,
                f"{role.value} 不在议题 {item.topic_id} 的点名范围",
            )
        if not issue_ids:
            return (
                ReasonCode.INVALID_ASSIGNMENT,
                f"{role.value} 没有指定待处理问题",
            )
        for issue_id in issue_ids:
            issue = session.issues.get(issue_id)
            if issue is None:
                return (ReasonCode.UNKNOWN_ISSUE, f"问题 {issue_id} 不存在")
            if issue.needs_user:
                return (
                    ReasonCode.ISSUE_NEEDS_USER,
                    f"问题 {issue_id} 需要用户补充事实，不能点名角色回应",
                )
            if issue.kind == DivergenceKind.VALUE:
                return (
                    ReasonCode.ISSUE_NEEDS_USER,
                    f"问题 {issue_id} 属于价值分歧，只能由用户裁决",
                )
            if issue.kind == DivergenceKind.TRADEOFF:
                return (
                    ReasonCode.SCORING_REQUIRED,
                    f"问题 {issue_id} 属于权衡分歧，需先按维度打分再决定",
                )
            if issue.status != IssueStatus.OPEN:
                return (
                    ReasonCode.ISSUE_ALREADY_CLOSED,
                    f"问题 {issue_id} 已处理，不能重复点名",
                )
            if issue.input_version != session.input_version:
                return (
                    ReasonCode.STALE_INPUT_VERSION,
                    f"问题 {issue_id} 属于旧输入版本，请在当前版本重新提出",
                )
            if issue.assignee in item.role_scope and issue.assignee != role:
                return (
                    ReasonCode.ISSUE_ALREADY_ASSIGNED,
                    f"问题 {issue_id} 已指派给 {issue.assignee.value}",
                )
            if issue.topic_id != item.topic_id:
                return (
                    ReasonCode.INVALID_ISSUE,
                    f"问题 {issue_id} 属于议题 {issue.topic_id}，与当前议题不一致",
                )
    return None


# ------------------------------------------------------------------- 成稿


def missing_statements(session: DiscussionSession) -> dict[str, tuple[Role, ...]]:
    """按议题返回尚未发言的必需角色。"""

    missing: dict[str, tuple[Role, ...]] = {}
    if session.agenda is None:
        return missing
    for item in session.agenda.items:
        covered = session.covered_statements.get(item.topic_id, set())
        gap = tuple(role for role in item.required_roles if role not in covered)
        if gap:
            missing[item.topic_id] = gap
    return missing


def unchallenged_topics(session: DiscussionSession) -> tuple[str, ...]:
    if session.agenda is None:
        return ()
    return tuple(
        item.topic_id
        for item in session.agenda.items
        if item.topic_id not in session.challenged_topics
    )


def draft_blockers(session: DiscussionSession, *, signing: bool = False) -> tuple[ReasonCode, ...]:
    """候选稿成稿门禁：必需发言、质疑、阻断问题、价值分歧四者齐备。"""

    blockers: list[ReasonCode] = []
    if missing_statements(session):
        blockers.append(ReasonCode.MISSING_REQUIRED_SPEAKERS)
    if unchallenged_topics(session):
        blockers.append(ReasonCode.CHALLENGE_MISSING)
    if blocking_issue_ids(session, signing=signing):
        blockers.append(ReasonCode.OPEN_BLOCKING_ISSUES)
    if any(
        issue.status in {IssueStatus.OPEN, IssueStatus.ANSWERED}
        and issue.kind == DivergenceKind.VALUE
        and issue.input_version == session.input_version
        for issue in session.issues.values()
    ):
        blockers.append(ReasonCode.VALUE_DIVERGENCE_UNRESOLVED)
    return tuple(blockers)


def blocking_issue_ids(session: DiscussionSession, *, signing: bool = False) -> tuple[str, ...]:
    # 备有处理方案和验收方法的问题可以冻结送审，直到独立复核关闭才可签收。
    return tuple(
        issue.issue_id
        for issue in session.issues.values()
        if issue.severity == Severity.BLOCKING
        and issue.input_version == session.input_version
        and (issue.status == IssueStatus.OPEN
             or issue.status == IssueStatus.ANSWERED and (
                 signing or not issue.response or not issue.response.treatment.strip()
                 or not issue.response.verification.strip() or issue.response_seq is None))
    )


def describe_issue(issue: Issue) -> str:
    owner = issue.assignee.value if issue.assignee else "未指派"
    return f"{issue.issue_id}（{issue.severity.value}/{owner}）：{issue.summary}"


def candidate_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def review_hash_valid(draft, review):
    expected = review.reviewed_content_hash if review else None
    patch = (draft.patch_metadata or {}).get("content_hash")
    if draft.patch_metadata is not None and (not patch or patch != expected):
        return False
    return expected is None or expected == candidate_hash(draft.content)


def draft_delivery_problem(session, draft):
    """Check the frozen candidate against its linked working version before sign-off."""
    from .delivery_constraints import effective_constraints

    if not draft.based_on_working_draft_id:
        return None
    working = session.working_base_of(draft)
    if not working:
        return "候选版本绑定的工作稿不可用"
    try:
        effective_constraints(session, draft, working.content["content"].get("constraints", ()))
    except ValueError as exc:
        return str(exc)
    return None


def signing_problems(session, draft_id, input_version):
    """Shared domain gate. Each problem identifies a reason, field and public explanation."""
    if session.status != SessionStatus.AWAITING_CONFIRMATION:
        yield ReasonCode.INVALID_STATUS, "/status", "当前阶段不能签收"
        return
    if session.tasks:
        yield ReasonCode.PENDING_TASKS, "/tasks", "请等待指定的专业分析完成"
    draft = session.current_draft
    if draft and draft.working_schema_version is not None:
        yield ReasonCode.STALE_DRAFT, "/working_draft", "工作草稿须经独立冻结和评审后才能签收"
        return
    if draft is None or draft.draft_id != draft_id:
        yield ReasonCode.STALE_DRAFT, "/draft_id", "请使用当前冻结候选稿"
        return
    if input_version != session.input_version or draft.input_version != input_version:
        yield ReasonCode.STALE_INPUT_VERSION, "/input_version", "签收的输入版本不是当前版本"
        return
    replaced = replaced_answer_seqs(session)
    if problem := draft_delivery_problem(session, draft):
        yield ReasonCode.CONTRACT_MISMATCH, "/delivery_requirements", problem
    if candidate_uses_replaced_answer(draft.content, replaced, draft.source_seqs):
        yield ReasonCode.CROSS_SESSION_REFERENCE, "/draft", "当前冻结稿仍引用已替换的回答"
    review = session.review_of(draft_id)
    if (not review or review.session_id != session.session_id or review.input_version != input_version
            or review.review_id != draft.review_id or review.verdict not in (Verdict.PASS, Verdict.REVISE)
            or not review_hash_valid(draft, review)):
        yield ReasonCode.REVIEW_NOT_PASSED, "/review_id", "当前草稿没有同版本、同正文的签收评审"
    else:
        if replaced.intersection(review.source_seqs) or any(
                replaced.intersection(f.source_seqs) for f in (*review.findings, *review.verified_findings)):
            yield ReasonCode.CROSS_SESSION_REFERENCE, "/review", "评审仍引用已替换的回答"
        for index, finding in enumerate(review.findings):
            if finding.severity == Severity.BLOCKING:
                yield ReasonCode.REVIEW_NOT_PASSED, f"/review/findings/{index}", f"{finding.finding_id}：{finding.summary}"
    for code in draft_blockers(session, signing=True):
        if code == ReasonCode.OPEN_BLOCKING_ISSUES:
            for key in blocking_issue_ids(session, signing=True):
                yield ReasonCode.REVIEW_NOT_PASSED, f"/issues/{key}", f"阻断问题 {key} 仍未关闭"
        else:
            yield ReasonCode.REVIEW_NOT_PASSED, "/draft/" + code.value, "成稿条件未满足：" + code.value
