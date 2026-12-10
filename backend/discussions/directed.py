"""Admission and read projection for user-directed work on the existing worker."""

from dataclasses import replace
from types import SimpleNamespace

from backend.initial_drafts.collaboration import build_review, target_index
from backend.initial_drafts.contracts import WorkingDraft
from discussion_orchestration.enums import MessageKind, NAMABLE_ROLES, Phase, ReasonCode, Role, RoundKind, SessionStatus, TaskKind
from discussion_orchestration.models import DirectedTask, SpeakerTask
from spec_handoff import DraftSpec

from .errors import ApiError
from .changes import draft_revision
from .project_design import parse_scope, working_base, working_content
from .repository import utcnow
from .routing import directed_role


DIRECTED_TYPES = frozenset({"ask_agent", "focused_analysis", "compare_options", "request_second_opinion", "team_delegation"})
MAX_ACTIVE_DIRECTED = 4

ROLE_DETAILS = {
    Role.PRODUCT: ("产品经理", "产品目标、需求范围与优先级"),
    Role.ARCHITECT: ("技术架构师", "架构、接口、数据与安全约束"),
    Role.DESIGNER: ("用户体验设计师", "交互流程、体验与可访问性"),
    Role.RESEARCH: ("用户研究员", "用户证据、假设与验证"),
    Role.BUSINESS: ("商业分析", "市场、竞品与商业假设"),
}


def role_choices(session, participants, tasks, enabled):
    if not enabled or session.status in {SessionStatus.COMPLETED, SessionStatus.CANCELED}:
        return []
    states = {person["role"]: person["status"] for person in participants}
    for task in tasks:
        if task["execution_status"] in {"RUNNING", "CANCELING"}:
            states[task["target_role"]] = "running"
    return [{"role": role.value, "name": name, "description": description,
             "status": "paused" if session.status == SessionStatus.PAUSED else states.get(role.value, "idle")}
            for role, (name, description) in ROLE_DETAILS.items()]


def bound_draft(session, draft_id):
    return next((draft for draft in (session.initial_draft, session.current_draft)
                 if draft and draft.input_version == session.input_version and draft.draft_id == draft_id), None)


def current(session, entry):
    task = entry.task
    if task.input_version != session.input_version or task.snapshot_ref != session.snapshot_ref:
        return False
    if entry.draft_id is None:
        return True
    draft = bound_draft(session, entry.draft_id)
    return draft is not None and entry.base_revision in {draft.version, draft_revision(draft)}


def state(session, entry, attempt=None):
    running = attempt and attempt["status"] == "RUNNING"
    if entry.canceled or session.status == SessionStatus.CANCELED and entry.result_message_seq is None:
        return "CANCELING" if running else "CANCELED"
    if not current(session, entry):
        return "STALE"
    if entry.result_message_seq is not None:
        return "COMPLETED"
    if session.status == SessionStatus.COMPLETED:
        return "STALE"
    if not attempt or attempt["attempt_no"] <= entry.retry_floor:
        return "QUEUED"
    if running:
        return "RUNNING"
    return "FAILED"


def views(session, attempts):
    latest = {row["logical_task_id"]: row for row in attempts}
    return [{
        "interaction_id": entry.interaction_id, "task_id": entry.task.task_id,
        "interaction_type": entry.interaction_type, "target_role": entry.task.role.value,
        "topic_id": entry.task.topic_id, "focus_seq": entry.task.focus_seq,
        "input_version": entry.task.input_version, "draft_id": entry.draft_id,
        "base_revision": entry.base_revision, "draft_item_id": entry.draft_item_id,
        "issue_id": entry.issue_id, "result_message_seq": entry.result_message_seq,
        "submitted_message_seq": entry.submitted_message_seq, "queued_at": entry.queued_at,
        "execution_status": state(session, entry, attempt := latest.get(entry.task.task_id)),
        "started_at": attempt["started_at"] if attempt else None,
        "finished_at": attempt["finished_at"] if attempt else None,
        "error_code": (attempt["error"] or {}).get("code") if attempt else None,
        "can_retry": bool(attempt and attempt["attempt_no"] <= 2 and not entry.retry_floor),
    } for entry in sorted(getattr(session, "directed_tasks", {}).values(), key=lambda entry: entry.task.focus_seq)]


def working_projection(session, draft, role, topic_id, target):
    if not draft:
        return None
    linked = draft if draft.working_schema_version == 2 else working_base(session, draft)
    if not linked:
        return None
    item = session.agenda.item(topic_id) if session.agenda else None
    refs = (target,) if target else item.draft_refs if item else ()
    return build_review(WorkingDraft.model_validate(linked.content), role.value, refs, explicit=True)


def enqueue(engine, session, request, interaction_id, attempts):
    if session.status in {SessionStatus.COMPLETED, SessionStatus.CANCELED, SessionStatus.PAUSED}:
        raise ApiError("INVALID_STATUS", "此会话暂不接受专项任务。可查看已有发言和规格，暂停时请先恢复。", status=409)
    latest = {row["logical_task_id"]: row for row in attempts}
    waiting = sum(state(session, entry, latest.get(entry.task.task_id)) in {"QUEUED", "RUNNING", "CANCELING"}
                  for entry in session.directed_tasks.values())
    if waiting >= MAX_ACTIVE_DIRECTED:
        raise ApiError("VALIDATION_FAILED", "专项队列已满，请等待或取消已有任务", status=409)

    messages = {message.seq: message for message in session.messages}
    reference = messages.get(request.target_message_seq)
    if request.target_message_seq is not None and reference is None:
        raise ApiError("VALIDATION_FAILED", "引用消息必须属于当前会话", status=422)
    issue = session.issues.get(request.issue_id)
    if request.issue_id and issue is None:
        frozen = session.current_draft
        review = session.review_of(frozen.draft_id) if frozen else None
        finding = next((item for item in (*review.findings, *review.verified_findings)
                        if request.issue_id in (item.issue_id, item.finding_id)), None) if review else None
        if finding:
            issue = SimpleNamespace(topic_id=session.topic_id, summary=finding.summary, assignee=finding.responsible_role,
                                    input_version=review.input_version, source_seqs=finding.source_seqs)
    if request.issue_id and (issue is None or issue.input_version != session.input_version):
        raise ApiError("VALIDATION_FAILED", "问题必须属于当前输入版本", status=422)
    topic_id = request.target_topic_id or (issue.topic_id if issue else None)
    if topic_id and (not session.agenda or not any(item.topic_id == topic_id for item in session.agenda.items)):
        raise ApiError("VALIDATION_FAILED", "议题必须属于当前议程", status=422)
    if issue and topic_id != issue.topic_id:
        raise ApiError("VALIDATION_FAILED", "问题与所选议题不一致", status=422)
    topics = {item.topic_id for item in session.agenda.items} if session.agenda else set()
    topic_id = topic_id or (reference.topic_id if reference and reference.topic_id in topics else None) or session.topic_id or "T1"

    draft = (bound_draft(session, request.target_draft_id) if request.target_draft_id else
             session.current_draft or session.initial_draft)
    if ((request.target_draft_id and draft is None) or
            (request.base_revision is not None and (draft is None
             or request.base_revision not in {draft.version, draft_revision(draft)}))):
        raise ApiError("STALE_DRAFT", "请选择当前有效的草稿版本", status=409)
    sources = set(reference.source_seqs if reference else ()) | set(issue.source_seqs if issue else ())
    module_focus = False
    if reference:
        sources.add(reference.seq)
    if request.draft_item_id:
        if draft and draft.working_schema_version == 2:
            item = target_index(WorkingDraft.model_validate(draft.content).content, strict=False).get(request.draft_item_id)
            if item:
                sources.update(item[1].source_seqs)
                module_focus = item[0] == "modules"
        else:
            item = DraftSpec.parse(draft.content).requirement(request.draft_item_id) if draft else None
            if item:
                sources.update(item.source_seqs)
            elif draft:
                content = working_content(session, draft)
                item = next((module for module in content.modules if module.id == request.draft_item_id), None)
                if item:
                    module_focus = True
                    sources.update(item.source_seqs)
                    sources.update(seq for requirement in draft.content.get("requirements", ())
                                   if item.id in parse_scope(requirement).module_ids
                                   for seq in requirement.get("source_seqs", ()))
                    sources.update(seq for entry in (*content.goals, *content.constraints) for seq in entry.source_seqs)
        if item is None:
            raise ApiError("VALIDATION_FAILED", "当前草稿中不存在该条目", status=422)
    for message in reversed(session.messages):
        if message.topic_id == topic_id and message.input_version == session.input_version and message.substantive and (
            message.kind in {MessageKind.DECISION, MessageKind.INTEGRATION}
        ):
            sources.add(message.seq)
            sources.update(message.source_seqs)
            break
    replaced = {message.replaces_answer_seq for message in session.messages if message.replaces_answer_seq is not None}
    user_evidence = [message.seq for message in session.messages
                     if message.kind == MessageKind.USER_INPUT and message.substantive and message.seq not in replaced]
    if module_focus and user_evidence:
        sources.update((user_evidence[0], user_evidence[-1]))
    else:
        sources.update(user_evidence)
    sources = (sources & messages.keys()) - replaced
    if reference and reference.seq in replaced:
        raise ApiError("VALIDATION_FAILED", "引用的澄清回答已被替换", status=422)

    kind = request.interaction_type
    if kind == "request_second_opinion" and reference is None:
        raise ApiError("VALIDATION_FAILED", "第二意见需要关联原发言", status=422)
    eligible = NAMABLE_ROLES - ({reference.role} if kind == "request_second_opinion" and reference else set())
    if request.target_role is not None:
        if kind == "team_delegation" or request.target_role not in {role.value for role in eligible}:
            raise ApiError("VALIDATION_FAILED", "指定角色不在本次可调用范围内", status=422)
        role = Role(request.target_role)
    elif kind in {"team_delegation", "request_second_opinion"}:
        role = directed_role(eligible, request.content, issue, reference)
    else:
        raise ApiError("VALIDATION_FAILED", "请选择要联系的专业角色", status=422)

    review = working_projection(session, draft, role, topic_id, request.draft_item_id)
    if review:
        required = {seq for item in (*review.goals, *review.constraints, *review.entries, *review.assumptions)
                    for seq in item.source_seqs}
        if required - (messages.keys() - replaced):
            raise ApiError("VALIDATION_FAILED", "当前设计对象缺少有效来源，请基于更新后的草稿发起专项分析", status=422)
        sources.update(required)

    options = tuple(dict.fromkeys(option.strip() for option in request.options if option.strip()))
    if kind == "compare_options" and not options:
        card = next((card for card in reversed(session.scorecards)
                     if card.topic_id == topic_id and card.input_version == session.input_version), None)
        if card:
            options = tuple(f"{option.option_id} {option.title}" for option in card.options)
    if ((kind == "compare_options" and not 2 <= len(options) <= 8) or
            (kind != "compare_options" and options) or any(len(option) > 400 for option in options)):
        raise ApiError("VALIDATION_FAILED", "方案比较需要 2 至 8 个不同方案，每项至多 400 字", status=422)

    message = engine._append(session, Role.USER, MessageKind.USER_INPUT, request.content.strip(), topic_id=topic_id,
                             reply_to_seq=request.target_message_seq, substantive=False,
                             interaction_type=kind, interaction_id=interaction_id)
    task = SpeakerTask(f"{session.session_id}:directed:{interaction_id}", session.session_id, role,
                       TaskKind.STATEMENT, session.phase or Phase.STATEMENTS, session.round_kind or RoundKind.FIRST,
                       session.round_no, topic_id, session.snapshot_ref, session.input_version,
                       tuple(sorted(sources | {message.seq})), focus_seq=message.seq, cutoff_seq=message.seq)
    session.directed_tasks[interaction_id] = DirectedTask(
        task, interaction_id, kind, utcnow(), draft.draft_id if draft else None, draft_revision(draft) if draft else None,
        request.draft_item_id, request.issue_id, issue.summary if issue else None, options,
    )
    return engine._result(session, ReasonCode.OK, tasks=(task,), seq=message.seq)


def control(engine, session, entry, action, attempt, expected_input_version=None):
    status = state(session, entry, attempt)
    if action == "cancel_directed" and status in {"QUEUED", "RUNNING", "FAILED", "CANCELING"}:
        session.directed_tasks[entry.interaction_id] = replace(entry, canceled=True)
        return engine._result(session, ReasonCode.OK)
    if action == "retry_directed" and status == "FAILED" and not entry.retry_floor and attempt["attempt_no"] <= 2:
        if session.status == SessionStatus.PAUSED:
            raise ApiError("INVALID_STATUS", "请恢复讨论后重试", status=409)
        session.directed_tasks[entry.interaction_id] = replace(entry, retry_floor=attempt["attempt_no"])
        return engine._result(session, ReasonCode.OK)
    if action == "submit_directed_to_host" and status == "COMPLETED" and session.status not in {
        SessionStatus.COMPLETED, SessionStatus.CANCELED,
    }:
        if type(expected_input_version) is not int or expected_input_version != session.input_version:
            raise ApiError("REVISION_CONFLICT", "需求已更新，请刷新后提交", status=409)
        if entry.submitted_message_seq:
            return engine._result(session, ReasonCode.OK, seq=entry.submitted_message_seq)
        result = next((message for message in session.messages if message.seq == entry.result_message_seq), None)
        sources = set(result.source_seqs if result else ()) - {entry.task.focus_seq}
        replaced = {message.replaces_answer_seq for message in session.messages if message.replaces_answer_seq is not None}
        if not sources or sources & replaced or not sources <= set(entry.task.message_seqs):
            raise ApiError("VALIDATION_FAILED", "需有仍有效的引用依据，才能提交给主持人核对", status=422)
        note = engine._append(session, Role.USER, MessageKind.DECISION, "已将这项专项分析提交给主持人核对。",
                              topic_id=entry.task.topic_id, reply_to_seq=result.seq,
                              source_seqs=tuple(sorted(sources)), substantive=False,
                              interaction_type=entry.interaction_type, interaction_id=entry.interaction_id)
        session.directed_tasks[entry.interaction_id] = replace(entry, submitted_message_seq=note.seq)
        return engine._result(session, ReasonCode.OK, seq=note.seq)
    raise ApiError("INVALID_STATUS", "当前专项任务状态不支持此操作", status=409)


def complete(engine, session, entry, output):
    if entry.canceled or entry.result_message_seq is not None or not current(session, entry) or session.status in {
        SessionStatus.COMPLETED, SessionStatus.CANCELED,
    }:
        raise ApiError("REVISION_CONFLICT", "专项任务已取消或基准已变化", status=409)
    task = entry.task
    if not set(output["source_seqs"]) <= set(task.message_seqs):
        raise ApiError("VALIDATION_FAILED", "回答引用了任务范围以外的证据", status=422)
    message = engine._append(
        session, task.role, MessageKind.STATEMENT, output["text"], topic_id=task.topic_id, reply_to_seq=task.focus_seq,
        source_seqs=tuple(output["source_seqs"]), task_id=task.task_id, substantive=False,
        plain_summary=output.get("plain_summary"), interaction_type=entry.interaction_type,
        interaction_id=entry.interaction_id, issue_ids=(entry.issue_id,) if entry.issue_id else (),
        item_refs=(entry.draft_item_id,) if entry.draft_item_id else (),
    )
    session.directed_tasks[entry.interaction_id] = replace(entry, result_message_seq=message.seq)
    return engine._result(session, ReasonCode.OK, seq=message.seq)


def host_feedback(session, task, messages):
    if task.kind not in {TaskKind.INTEGRATION, TaskKind.DRAFT}:
        return (), set()
    visible = {message.seq: message for message in messages}
    available = {message.seq: message for message in session.messages}
    cutoff = task.evidence_cutoff
    feedback = []
    sources = set()
    for entry in reversed(sorted(session.directed_tasks.values(), key=lambda value: value.submitted_message_seq or 0)):
        if len(feedback) == 4 or entry.submitted_message_seq is None:
            break
        if (entry.submitted_message_seq > cutoff or not current(session, entry)
                or (task.kind == TaskKind.INTEGRATION and entry.task.topic_id != task.topic_id)):
            continue
        result = available.get(entry.result_message_seq)
        evidence = set(result.source_seqs if result else ()) & visible.keys()
        if evidence:
            sources.update(evidence)
            feedback.append(f"提交 #{entry.submitted_message_seq}，依据 {sorted(evidence)}\n{result.text}")
    return tuple(reversed(feedback)), sources
