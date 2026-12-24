"""应用服务：把引擎的决策接到仓储上（实施方案 §3、§9）。

职责边界：

* 读请求：只读仓储，**不触发任何模型调用**（刷新恢复路径）。
* 写请求：幂等键 → 读状态 → 校验 state_version → 调引擎 → 单事务落库。
* 自动角色执行在事务之外完成，结果通过相同的版本校验与编排动作写回。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Mapping

from discussion_orchestration.enums import MAX_DIRECTED_ROUNDS, MessageKind, Role, RoundKind, SessionStatus, WaitingFor
from discussion_orchestration.models import ClarificationAnswer
from discussion_orchestration.scoring import rank_options
from discussion_orchestration.validation import blocking_issue_ids, review_hash_valid
from .readiness import readiness
from spec_handoff import DraftSpec, content_hash as signed_content_hash
from spec_handoff.validation import build_report, parent_draft
from backend.initial_drafts.contracts import WorkingDraft
from backend.initial_drafts.collaboration import revise_working_draft
from backend.initial_drafts.generation import outline_preview
from backend.platform.config import ModelSettings
from backend.platform.contracts import new_id

from .codec import CodecError, decode, encode
from . import consolidation, directed
from .changes import (
    ChangeCommand, ChangeProposal, ChangeTarget, change_identity, draft_revision, new_change, validate_baseline,
)
from .errors import ApiError, decision_error_code, decision_status
from .engineering_port import EngineeringModule
from .project_design import assemble, retain_design_links, validate_design
from .repository import IdempotencyRecorded, DiscussionRepository, NotFound, PendingHandoff, ReviewIdentityConflict, VersionConflict, utcnow
from .schemas import UserInteraction
from .spec_patch import content_hash as patch_content_hash


def _configured_limit(name: str, default: int | None) -> int | None:
    """轮次硬上限可由环境变量覆盖，非法值回落到默认。"""

    try:
        value = int(os.getenv(name, ""))
    except (TypeError, ValueError):
        return default
    return value if 1 <= value <= 50 else default


class DiscussionService:
    def __init__(
        self,
        repository: DiscussionRepository,
        engine: Any | None = None,
        models: Any | None = None,
        *,
        export_enabled: bool = False,
        directed_authorizer=None,
        engineering: EngineeringModule | None = None,
        model_settings: ModelSettings | None = None,
    ) -> None:
        self.repo = repository
        self.agent_mode = "off"
        self.directed_authorizer = directed_authorizer
        self.engineering = engineering
        self.model_settings = model_settings
        #: 导出路由是否开启（决定 confirm 是否返回 export_url）
        self.export_enabled = export_enabled
        if engine is None or models is None:
            from discussion_orchestration import (  # 惰性导入：未装引擎时本模块仍可导入
                Agenda,
                DiscussionEngine,
                HostProposal,
                ReviewResult,
                SpeakerOutput,
            )

            engine = engine or DiscussionEngine()
            models = {
                "Agenda": Agenda,
                "HostProposal": HostProposal,
                "ReviewResult": ReviewResult,
                "SpeakerOutput": SpeakerOutput,
            }
        self.engine = engine
        self.models = models

    def _reject_model_credential(self, text: str) -> None:
        secret = (self.model_settings or ModelSettings.from_environment()).api_key
        if secret and secret in text:
            raise ApiError("VALIDATION_FAILED", "输入包含服务端模型凭据，请移除后重试", status=422)

    # ------------------------------------------------------------------ 读

    def create(
        self,
        project_id: str,
        idea: str,
        *,
        idempotency_key: str | None = None,
        request_hash: str = "",
        scope: str = "",
        request_id: str = "",
    ) -> tuple[int, dict[str, Any]]:
        self._reject_model_credential(idea)
        if idempotency_key:
            replayed = self._replay(scope, idempotency_key, request_hash)
            if replayed is not None:
                return replayed

        session = self.engine.create_session(
            session_id=new_id(),
            project_id=project_id,
            idea=idea,
        )
        session.max_directed_rounds = _configured_limit(
            "DISCUSSION_MAX_DIRECTED_ROUNDS", getattr(session, "max_directed_rounds", None) or MAX_DIRECTED_ROUNDS
        )
        session.max_revision_rounds = _configured_limit(
            "DISCUSSION_MAX_REVISION_ROUNDS", getattr(session, "max_revision_rounds", None)
        )
        if self.agent_mode == "real" and os.getenv("DISCUSSION_S1_CONTRACT", "1") == "1":
            session.scribe_contract = 1
        session.focused_collaboration = os.getenv("DISCUSSION_FOCUSED_COLLABORATION") == "1"
        session.adaptive_convergence = os.getenv("DISCUSSION_ADAPTIVE_CONVERGENCE") == "1"
        body = self._render(session, {"state_version": 1})
        try:
            self.repo.create_session(
                session,
                agent_mode=self.agent_mode,
                request_id=request_id,
                idempotency=(
                    (scope, idempotency_key, request_hash, 201, json.dumps(body, ensure_ascii=False))
                    if idempotency_key
                    else None
                ),
            )
        except IdempotencyRecorded:
            replayed = self._replay(scope, idempotency_key, request_hash)
            if replayed is not None:
                return replayed
            raise
        return 201, body

    def delete(self, session_id: str) -> None:
        try:
            self.repo.delete_discussion(session_id)
        except PendingHandoff as exc:
            raise ApiError("REVISION_CONFLICT", "此讨论包含待交接的签收版本，请完成工程交接后再删除", status=409) from exc
        except NotFound as exc:
            raise ApiError("NOT_FOUND", "找不到讨论会话", status=404) from exc

    def discussions(self, limit: int, before: tuple[str, str] | None, project_id: str | None = None) -> dict[str, Any]:
        rows = self.repo.list_discussions(limit + 1, before, project_id)
        page = rows[:limit]
        cursor = f"{page[-1]['updated_at']}|{page[-1]['id']}" if len(rows) > limit else None
        for row in page:
            row["title"] = " ".join(row["title"].split()) or "未命名讨论"
        return {"items": page, "next_cursor": cursor}

    def draft(self, session_id: str, draft_id: str) -> dict[str, Any]:
        session, _ = self._load(session_id)
        draft = self._find_draft(session, draft_id)
        return self._draft_view(session, draft)

    @staticmethod
    def _find_draft(session: Any, draft_id: str) -> Any:
        draft = next((item for item in getattr(session, "drafts", ()) if item.draft_id == draft_id), None)
        if draft is None:
            raise ApiError("NOT_FOUND", f"找不到草稿版本 {draft_id}", status=404)
        return draft

    def view(self, session_id: str) -> dict[str, Any]:
        session, meta = self._load(session_id)
        return self._render(session, meta)

    @staticmethod
    def _outline_view(draft: Any, session: Any) -> dict[str, Any]:
        candidate = next((item for item in reversed(session.drafts)
                          if item.based_on_working_draft_id == draft.draft_id), None)
        review = next((item for item in reversed(session.reviews)
                       if candidate and item.draft_id == candidate.draft_id), None)
        review_state = {
            "professional_reviewed": bool(draft.working_changes or draft.publication_seq and any(
                message.kind.value == "integration" and message.input_version == draft.input_version
                and message.seq >= draft.publication_seq for message in session.messages
            )),
            "formal_review": review.verdict.value if review else "pending" if candidate else None,
        }
        schema_version = draft.working_schema_version or 0
        if schema_version == 2:
            working = WorkingDraft.model_validate(draft.content)
            return {
                "draft_id": working.draft_id, "input_version": working.input_version,
                "revision": working.revision, "schema_version": working.schema_version,
                "template_ref": f"{working.template_ref.id}@{working.template_ref.version}",
                "policy_ref": f"{working.policy_ref.id}@{working.policy_ref.version}",
                "content": outline_preview(working.content), "source_seqs": list(working.source_seqs),
                "working_draft": working.model_dump(mode="json"),
                "generation_strategy": working.generation_strategy,
                "quality_gate_result": draft.quality_gate_result,
                "discussion_seq": draft.publication_seq,
                "working_changes": draft.working_changes,
                "patch_metadata": draft.patch_metadata,
                **review_state,
            }
        return {
            "draft_id": draft.draft_id,
            "input_version": draft.input_version,
            "revision": 1,
            "schema_version": schema_version,
            "template_ref": "initial-outline@1" if schema_version == 1 else None,
            "policy_ref": "outline-first@1" if schema_version == 1 else None,
            "content": dict(draft.content),
            "source_seqs": list(draft.source_seqs),
            **review_state,
        }

    def working_draft_history(self, session_id: str) -> dict[str, Any]:
        session, _ = self._load(session_id)
        revisions = [*session.previous_outlines]
        if session.initial_draft:
            revisions.append(session.initial_draft)
        items = []
        for draft in reversed(revisions):
            structured = draft.working_schema_version == 2
            content = draft.content["content"] if structured else draft.content
            items.append({
                "draft_id": draft.draft_id, "input_version": draft.input_version,
                "revision": draft.content["revision"] if structured else 1,
                "product_name": content["product_name"],
                "current": draft is session.initial_draft,
            })
        return {"items": items}

    def working_draft(self, session_id: str, draft_id: str) -> dict[str, Any]:
        session, _ = self._load(session_id)
        for draft in (session.initial_draft, *session.previous_outlines):
            if draft is not None and draft.draft_id == draft_id:
                return self._outline_view(draft, session)
        raise ApiError("NOT_FOUND", "找不到工作草稿", status=404)

    def draft_metrics(self, session_id: str) -> dict[str, Any]:
        try:
            return self.repo.draft_metrics(session_id)
        except NotFound as exc:
            raise ApiError("NOT_FOUND", "找不到讨论会话", status=404) from exc

    def record_outline_visible(self, session_id: str, draft_id: str) -> None:
        try:
            self.repo.record_outline_visible(session_id, draft_id)
        except NotFound as exc:
            raise ApiError("NOT_FOUND", "找不到可确认展示的工作草稿", status=404) from exc

    def activity_marker(self, session_id: str) -> tuple[Any, ...]:
        try:
            return self.repo.activity_marker(session_id)
        except NotFound as exc:
            raise ApiError("NOT_FOUND", "找不到讨论会话", status=404) from exc

    def activity(self, session_id: str, before: int | None, limit: int) -> dict[str, Any]:
        self._meta(session_id)
        rows = self.repo.list_public_attempts(session_id, before, limit + 1)
        items = rows[:limit]
        return {"items": items, "next_cursor": items[-1]["id"] if len(rows) > limit else None}

    def issue(self, session_id: str, issue_id: str) -> dict[str, Any]:
        session, _ = self._load(session_id)
        issue = session.issues.get(issue_id)
        if issue is None:
            raise ApiError("NOT_FOUND", "没有找到此问题的记录", status=404)
        return {
            "issue_id": issue.issue_id,
            "summary": issue.summary,
            "status": issue.status.value,
            "input_version": issue.input_version,
            "source_seqs": issue.source_seqs,
            "closure_condition": getattr(issue, "closure_condition", None),
            "response_seq": getattr(issue, "response_seq", None),
            "closed_by_seq": getattr(issue, "closed_by_seq", None),
            **({"draft_refs": issue.draft_refs} if issue.draft_refs else {}),
        }

    def messages(self, session_id: str, after_seq: int, limit: int) -> dict[str, Any]:
        meta = self._meta(session_id)
        items, has_more = self.repo.list_messages_after(session_id, after_seq, limit)
        tail = items[-1]["seq"] if items else after_seq
        return {
            "items": items,
            "has_more": has_more,
            "last_seq": meta["last_seq"],
            # 不透明游标：列表统一返回 next_cursor:null|string
            "next_cursor": str(tail) if has_more else None,
        }

    def history(self, session_id: str) -> dict[str, Any]:
        self._meta(session_id)
        return self.repo.history(session_id)

    def export_content(self, session_id: str, draft_id: str | None = None) -> dict[str, Any]:
        self._meta(session_id)
        if draft_id is not None:
            handoff = self.repo.get_signed_draft(session_id, draft_id)
            if not handoff or not handoff["content_json"]:
                return self._export_draft(session_id, draft_id)
        else:
            handoff = self.repo.get_handoff(session_id)
        if not handoff:
            raise ApiError("VALIDATION_FAILED", "尚未签收，无法导出", status=409)
        raw = handoff.get("content_json")
        if not raw:
            raise ApiError("VALIDATION_FAILED", "签收记录缺少规格正文，无法导出", status=409)
        try:
            content = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ApiError("VALIDATION_FAILED", "签收正文损坏，无法导出", status=409) from exc
        return {
            "content": content,
            "draft_id": handoff.get("draft_id"),
            "content_hash": handoff.get("content_hash"),
            "handoff": handoff,
        }

    def _export_draft(self, session_id: str, draft_id: str) -> dict[str, Any]:
        """把任意草稿版本转成 FlowStudio 正文，供前端未签收时先导出排查。

        草稿里的 `source_seqs`、`covers`、`pain_points`、`risks`、
        `removed_requirement_ids` 只用于追溯，`DraftSpec.to_content()` 会把它们剔除，
        得到与 FlowStudio 导入契约同形的正文；结构不合格由导出层返回 409。
        """

        session, _ = self._load(session_id)
        draft = self._find_draft(session, draft_id)
        return {
            "content": DraftSpec.parse(draft.content).to_content(),
            "draft_id": draft.draft_id,
            "draft_version": draft.version,
            "content_hash": None,
            "handoff": None,
        }

    # ------------------------------------------------------------------ 写

    def changes(self, session_id, change_id=None):
        self._meta(session_id)
        records = self.repo.read_changes(session_id, change_id)
        if change_id is None:
            return {"items": records}
        if not records:
            raise ApiError("NOT_FOUND", "找不到该会话的变更提案", status=404)
        return records[0]

    def prepare_change(self, session_id, proposal: ChangeProposal, *, replay, enrichment=None):
        self._reject_model_credential(proposal.model_dump_json())
        if recorded := self._replay(*replay):
            return recorded
        session, meta = self._load(session_id)
        if recorded := self._check_version(session_id, proposal.expected_state_version, meta, replay=replay):
            return recorded
        if proposal.target.kind == "input":
            raise ApiError("VALIDATION_FAILED", "提案必须指定工作草稿或候选稿", status=422)
        fields = proposal.model_dump(exclude={"expected_state_version", "review_id"}, round_trip=True)
        fields["target"] = proposal.target
        fields["source_ref"] = proposal.review_id
        self._validate_change(session, fields)
        change = new_change(change_id=change_identity(session_id, "proposal", replay[1]),
                            session_id=session_id, at=utcnow(), enrichment=enrichment, **fields)
        return self._save_change_record(change, meta, 201, replay)

    def change_command(self, session_id, change_id, command: ChangeCommand, *, replay, request_id):
        if recorded := self._replay(*replay):
            return recorded
        session, meta = self._load(session_id)
        if recorded := self._check_version(session_id, command.expected_state_version, meta, replay=replay):
            return recorded
        change = self.changes(session_id, change_id)
        if recorded := self._replay(*replay):
            return recorded
        if command.action == "submit" and (change.analysis_required or self.repo.has_impact(session_id, change_id)):
            raise ApiError("REVISION_CONFLICT", "此变更使用影响分析流程，请在报告中确认计划", status=409)
        status = "withdrawn" if command.action == "withdraw" else "submitted"
        # Check the transition before invoking any orchestration.
        updated = change.transition(status, utcnow())
        if command.action == "withdraw":
            return self._save_change_record(updated, meta, 200, replay)

        self._validate_change(session, {
            name: getattr(change, name) for name in (
                "base_draft_id", "base_revision", "input_version", "target", "scope", "source", "source_ref", "source_seqs",
            )
        })
        registered = None
        if change.source == "requirement_change":
            action = "post_message"
            payload = {"substantive": True}
            decision = self.engine.note_user_input(
                session, change.description, substantive=True, interaction_id=change.change_id, change_scope=change.scope,
            )
        else:
            action = "require_changes"
            payload = {"draft_id": change.base_draft_id}
            review = session.review_of(change.base_draft_id)
            registered = self._registered_review_change(session.session_id, review)
            reason = "" if registered and registered.change_id == change_id else change.description
            decision = self.engine.require_changes(session, reason, draft_id=change.base_draft_id)
        related_changes = ()
        if decision.ok:
            submission_seq = session.messages[meta["last_seq"]].seq
            updated = change.transition(status, utcnow(), (submission_seq,))
            if registered and registered.change_id != change_id and registered.status == "proposed":
                related_changes = (registered.transition("submitted", utcnow(), (submission_seq,)),)
        return self._commit(session, meta, decision, action=action, payload={**payload, "change_id": change_id},
                            request_id=request_id, idempotency=replay, changes=(updated, *related_changes),
                            include_change=True)

    @staticmethod
    def _validate_change(session, fields):
        validate_baseline(session, **{key: value for key, value in fields.items()
                                     if key in {"base_draft_id", "base_revision", "input_version", "target",
                                                "scope", "source", "source_ref", "analysis_required"}})
        visible = {message.seq for message in session.messages}
        superseded = {message.replaces_answer_seq for message in session.messages}
        seqs = fields["source_seqs"]
        if len(set(seqs)) != len(seqs) or not set(seqs) <= visible - superseded:
            raise ApiError("VALIDATION_FAILED", "变更依据必须是本会话中仍有效且不重复的消息", status=422)

    def _save_change_record(self, change, meta, status, replay):
        body = change.model_dump(mode="json")
        try:
            self.repo.save_change(change, meta["state_version"], (*replay, status, json.dumps(body, ensure_ascii=False)))
        except IdempotencyRecorded:
            return self._replay(*replay)
        return status, body

    def post_message(
        self,
        session_id: str,
        *,
        text: str,
        reply_to_seq: int | None,
        substantive: bool | None,
        expected_state_version: int,
        input_version: int | None = None,
        clarification_answers: tuple[dict[str, Any], ...] = (),
        replaces_answer_seq: int | None = None,
        interaction_id: str | None = None,
        change_scope: str | None = None,
        idempotency_key: str | None,
        request_hash: str,
        scope: str,
        request_id: str = "",
    ) -> tuple[int, dict[str, Any]]:
        self._reject_model_credential(text)
        if clarification_answers:
            self._reject_model_credential(json.dumps(clarification_answers, ensure_ascii=False))
        if idempotency_key:
            replayed = self._replay(scope, idempotency_key, request_hash)
            if replayed is not None:
                return replayed

        session, meta = self._load(session_id)
        replayed = self._check_version(
            session_id, expected_state_version, meta,
            replay=(scope, idempotency_key, request_hash) if idempotency_key else None,
        )
        if replayed is not None:
            return replayed
        # §6：接收上下文版本；旧版本补充不得推进当前会话
        if input_version is not None and input_version != session.input_version:
            raise ApiError(
                "REVISION_CONFLICT",
                "补充内容基于已过期的上下文版本，请刷新后重试",
                status=409,
                detail={"input_version": session.input_version, "expected_input_version": input_version},
            )
        if reply_to_seq is not None:
            self._assert_local_reference(session_id, [reply_to_seq], meta)

        if substantive is None:
            substantive = bool(
                clarification_answers or replaces_answer_seq is not None
                or (session.status == SessionStatus.CLARIFYING and session.waiting_for == WaitingFor.USER_INPUT and (
                    reply_to_seq is None or any(
                        message.seq == reply_to_seq and message.kind == MessageKind.CLARIFICATION
                        and message.input_version == session.input_version for message in session.messages
                    )
                ))
            )
        clarification = {}
        if clarification_answers:
            clarification["clarification_answers"] = tuple(
                ClarificationAnswer(answer["question"], answer["answer"], tuple(answer["options"]))
                for answer in clarification_answers)
        if replaces_answer_seq is not None:
            self._assert_local_reference(session_id, [replaces_answer_seq], meta)
            clarification["replaces_answer_seq"] = replaces_answer_seq
        if interaction_id is not None:
            clarification["interaction_id"] = interaction_id
            clarification["change_scope"] = change_scope
        input_before = session.input_version
        base = None
        working_base = False
        if interaction_id is not None:
            base = session.current_draft or session.initial_draft
            working_base = base is not None and base is session.initial_draft
        decision = self.engine.note_user_input(session, text, reply_to_seq=reply_to_seq, substantive=substantive, **clarification)
        audit = {"text_len": len(text), "reply_to_seq": reply_to_seq, "substantive": substantive}
        changes = ()
        if interaction_id is not None:
            audit.update(interaction_id=interaction_id, interaction_type="requirement_change", change_scope=change_scope)
            if decision.ok:
                seq = session.messages[meta["last_seq"]].seq
                changes = (self._submitted_change(
                    session, base, input_before, "requirement_change", text, seq,
                    source_seqs=(seq,) if reply_to_seq is None else (reply_to_seq, seq), scope=change_scope or "global",
                    target=ChangeTarget(kind="working_draft" if working_base else
                                        "candidate" if base is not None else "input"),
                ),)
        return self._commit(
            session,
            meta,
            decision,
            action="post_message",
            payload=audit,
            request_id=request_id,
            idempotency=(scope, idempotency_key, request_hash) if idempotency_key else None,
            changes=changes,
        )

    def interact(self, session_id: str, interaction: UserInteraction, *, key: str, request_hash: str,
                 scope: str, request_id: str) -> tuple[int, dict[str, Any]]:
        content = interaction.content.strip()
        self._reject_model_credential(interaction.model_dump_json())
        if not content:
            raise ApiError("VALIDATION_FAILED", "请输入内容", status=422)
        common = dict(expected_state_version=interaction.expected_state_version, idempotency_key=key,
                      request_hash=request_hash, scope=scope, request_id=request_id)
        if interaction.interaction_type in directed.DIRECTED_TYPES:
            return self.act(session_id, action="enqueue_directed", expected_input_version=interaction.expected_input_version,
                            payload={"interaction_id": key, "request": interaction}, **common)
        if any((interaction.issue_id, interaction.draft_item_id, interaction.base_revision, interaction.options)):
            raise ApiError("VALIDATION_FAILED", "请选择专项任务类型来关联设计对象或比较方案", status=422)
        if interaction.interaction_type == "requirement_change":
            if any((interaction.target_role, interaction.target_topic_id, interaction.target_draft_id)):
                raise ApiError("VALIDATION_FAILED", "需求变更应用于整个输入版本，只支持引用一条讨论消息", status=422)
            return self.post_message(session_id, text=content, reply_to_seq=interaction.target_message_seq,
                                     substantive=True, input_version=interaction.expected_input_version,
                                     interaction_id=key, change_scope=interaction.change_scope or "global", **common)
        question = interaction.interaction_type == "question"
        if interaction.change_scope or (question and interaction.target_role is not None):
            raise ApiError("VALIDATION_FAILED", "范围仅用于修改需求，指定角色请使用专业分析", status=422)
        if not question and not interaction.target_role:
            raise ApiError("VALIDATION_FAILED", "请选择专业角色", status=422)
        return self.act(
            session_id, action="request_analysis", expected_input_version=interaction.expected_input_version,
            payload={"role": interaction.target_role or "product", "focus": content,
                     "reply_to_seq": interaction.target_message_seq, "topic_id": interaction.target_topic_id,
                     "draft_id": interaction.target_draft_id, "interaction_id": key, "question": question},
            **common,
        )

    def act(
        self,
        session_id: str,
        *,
        action: str,
        payload: Mapping[str, Any],
        expected_state_version: int,
        idempotency_key: str | None,
        request_hash: str,
        scope: str,
        request_id: str = "",
        lease_owner: str | None = None,
        expected_input_version: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        self._authorize_directed_action(session_id, action)
        if idempotency_key:
            replayed = self._replay(scope, idempotency_key, request_hash)
            if replayed is not None:
                return replayed

        session, meta = self._load(session_id)
        replayed = self._check_version(
            session_id, expected_state_version, meta,
            replay=(scope, idempotency_key, request_hash) if idempotency_key else None,
        )
        if replayed is not None:
            return replayed
        if expected_input_version is not None and expected_input_version != session.input_version:
            raise ApiError("REVISION_CONFLICT", "当前需求已经更新，请刷新后再提交", status=409,
                           detail={"input_version": session.input_version, "expected_input_version": expected_input_version})
        if action == "submit_agenda" and lease_owner is None and any(payload.get(key) for key in (
                "working_draft", "initial_questions", "asked_initial_ids", "initial_pause_reason",
                "resolved_initial_questions", "defer_specialists")):
            raise ApiError("VALIDATION_FAILED", "新版初始草稿和澄清只能由当前 Host 任务提交", status=422)
        if action == "submit_output" and lease_owner is None and any(payload.get(key) for key in ("draft_suggestions", "draft_decisions")):
            raise ApiError("VALIDATION_FAILED", "草稿修改建议与处理结论必须来自当前 Agent 任务", status=422)
        if action == "complete_directed" and lease_owner is None:
            raise ApiError("VALIDATION_FAILED", "专项结果只能由执行器提交", status=422)
        if (action == "skip_peer_review" or action == "pause" and payload.get("budget_kind")) and lease_owner is None:
            raise ApiError("VALIDATION_FAILED", "该调度动作只能由执行器提交", status=422)
        if action in {"enqueue_directed", "retry_directed"} and self.agent_mode == "off":
            raise ApiError("INVALID_STATUS", "当前会话未启用自动 Agent", status=409)
        typed_interaction = action == "request_analysis" and expected_input_version is not None
        if typed_interaction:
            if self.agent_mode == "off":
                raise ApiError("VALIDATION_FAILED", "当前会话未启用自动 Agent，无法生成问答或分析", status=409)
            if payload.get("reply_to_seq") is not None:
                self._assert_local_reference(session_id, [payload["reply_to_seq"]], meta)
        decision = self._dispatch(session, action, dict(payload), typed_interaction=typed_interaction,
                                  agent_review=lease_owner is not None)
        changes = self._capture_changes(session, meta["last_seq"], action, payload) if decision.ok else ()
        return self._commit(
            session,
            meta,
            decision,
            action=action,
            lease_owner=lease_owner,
            payload={key: value for key, value in payload.items()
                     if key not in {"request", "output"} and (key != "focus" or not typed_interaction)},
            request_id=request_id,
            idempotency=(scope, idempotency_key, request_hash) if idempotency_key else None,
            changes=changes,
        )

    def confirm(
        self,
        session_id: str,
        *,
        draft_id: str,
        input_version: int,
        expected_state_version: int,
        spec_expected_revision: int = 0,
        idempotency_key: str | None,
        request_hash: str,
        scope: str,
        request_id: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if idempotency_key:
            replayed = self._replay(scope, idempotency_key, request_hash)
            if replayed is not None:
                return replayed

        session, meta = self._load(session_id)
        replayed = self._check_version(
            session_id, expected_state_version, meta,
            replay=(scope, idempotency_key, request_hash) if idempotency_key else None,
        )
        if replayed is not None:
            return replayed

        # 签收门禁以 spec_handoff.sign_off 为权威（纯读，不改状态）。
        # 先判门禁再调引擎：否则引擎已推进、交接却说不可签收，就成了半提交。
        current_draft = getattr(session, "current_draft", None)
        if current_draft is not None and current_draft.draft_id == draft_id:
            review = session.review_of(draft_id)
            if not review_hash_valid(current_draft, review) and review:
                raise ApiError("REVISION_CONFLICT", "签收正文与独立评审版本不一致", status=409)
        signoff = self._sign_off(session, draft_id=draft_id, input_version=input_version)
        if not signoff.ok:
            return 200, self._signoff_rejected(session, meta, signoff)

        decision = self.engine.confirm(session, draft_id=draft_id, input_version=input_version)

        if not decision.ok:
            return self._reject(decision)

        record = signoff.handoff
        if record is None:  # pragma: no cover - sign_off 成功必然带交接记录
            raise ApiError("VALIDATION_FAILED", "签收结果缺少交接记录", status=409)

        content_hash = getattr(record, "content_hash", None)
        content_json = json.dumps(dict(record.content), ensure_ascii=False)
        handoff = {
            "draft_id": draft_id,
            "review_id": record.review_id,
            "input_version": input_version,
            "confirmed_at": getattr(record, "confirmed_at", None) or utcnow(),
            "handoff_status": "confirmed",
            "spec_expected_revision": spec_expected_revision,
            "content_hash": content_hash,
            "content_json": content_json,
            "idempotency_key": idempotency_key,
        }
        if current_draft is not None and current_draft.version > 0:
            package = assemble(session, current_draft, dict(record.content), signed_at=handoff["confirmed_at"],
                               secret=(self.model_settings or ModelSettings.from_environment()).api_key)
            handoff["design_package"] = {"content": json.dumps(package, ensure_ascii=False),
                                         "content_hash": signed_content_hash(package)}
        body = {
            "decision": self._decision_view(decision),
            "handoff": {
                "status": "confirmed",
                "draft_id": draft_id,
                "review_id": record.review_id,
                "review_verdict": getattr(record, "review_verdict", "pass"),
                "input_version": input_version,
                "spec_expected_revision": spec_expected_revision,
                "content_hash": content_hash,
                "confirmed_at": handoff["confirmed_at"],
                "spec_revision_id": None,
                # 导出不在 §6 的 6 个操作内，默认不暴露。
                "export_url": (
                    f"/api/v1/discussions/{session_id}/export" if self.export_enabled else None
                ),
            },
            "session": self._render(session, {**meta, "state_version": meta["state_version"] + 1, "signed_draft_id": draft_id}),
        }
        # 状态推进、签收记录、幂等键三者同事务
        replayed = self._save_with_replay(
            session,
            expected_state_version,
            action="confirm",
            decision_code="ok",
            request_id=request_id,
            payload={"draft_id": draft_id, "input_version": input_version},
            idempotency=(
                (scope, idempotency_key, request_hash, 200, json.dumps(body, ensure_ascii=False))
                if idempotency_key
                else None
            ),
            handoff=handoff,
        )
        return replayed if replayed is not None else (200, body)

    # ------------------------------------------------------------------ 内部

    def _load(self, session_id: str) -> tuple[Any, dict[str, Any]]:
        try:
            return self.repo.load_state(session_id)
        except NotFound as exc:
            raise ApiError("NOT_FOUND", f"找不到讨论会话 {session_id}", status=404) from exc

    def _meta(self, session_id: str) -> dict[str, Any]:
        try:
            return self.repo.load_meta(session_id)
        except NotFound as exc:
            raise ApiError("NOT_FOUND", f"找不到讨论会话 {session_id}", status=404) from exc

    def _check_version(
        self, session_id: str, expected: int, meta: Mapping[str, Any],
        *, replay: tuple[str, str, str] | None = None,
    ) -> tuple[int, dict[str, Any]] | None:
        if meta["state_version"] != expected:
            if replay is not None and (recorded := self._replay(*replay)) is not None:
                return recorded
            raise ApiError(
                "REVISION_CONFLICT",
                "会话已被其他写入更新，请刷新后重试",
                status=409,
                detail={"state_version": meta["state_version"], "expected_state_version": expected},
            )
        return None

    def _assert_local_reference(self, session_id: str, seqs: list[int], meta: Mapping[str, Any]) -> None:
        """引用必须指向本会话已提交消息（跨会话引用在此处被拒）。"""
        if not seqs:
            return
        last = meta["last_seq"]
        invalid = [seq for seq in seqs if seq < 1 or seq > last]
        if invalid:
            raise ApiError(
                "VALIDATION_FAILED",
                f"引用的消息序号不属于本会话或尚未提交：{invalid}",
                status=422,
                issues=[{"path": "/reply_to_seq", "message": f"无效序号 {seq}"} for seq in invalid],
            )

    def _authorize_directed_action(self, session_id: str, action: str) -> None:
        if action in {"enqueue_directed", "cancel_directed", "retry_directed", "submit_directed_to_host"}:
            if self.directed_authorizer is not None and not self.directed_authorizer(session_id, action):
                raise ApiError("FORBIDDEN", "当前调用方无权操作该专项任务", status=403)

    @staticmethod
    def _submitted_change(session, base, input_version, source, description, seq, *, target,
                          source_seqs, scope="global", source_ref=None):
        return new_change(
            change_id=change_identity(session.session_id, source, f"message:{seq}"), session_id=session.session_id,
            base_draft_id=base.draft_id if base else None, base_revision=draft_revision(base) if base else None,
            input_version=input_version, source=source, source_ref=source_ref, change_type="revise",
            target=target, scope=scope, description=description, source_seqs=source_seqs, status="submitted", at=utcnow(),
        )

    def _capture_changes(self, session, after_seq, action, payload):
        if action not in {"require_changes", "submit_output", "submit_review"}:
            return ()
        records = []
        candidate = getattr(session, "current_draft", None)
        messages = [message for message in session.messages if message.seq > after_seq]
        if action == "require_changes" and candidate:
            message = messages[0]
            review = session.review_of(candidate.draft_id)
            remediation = review.verdict.value == "revise"
            review_id = review.review_id if remediation else None
            registered = self._registered_review_change(session.session_id, review)
            if registered and registered.status == "proposed":
                records.append(registered.transition("submitted", utcnow(), (message.seq,)))
                if not str(payload.get("reason") or "").strip():
                    return tuple(records)
            records.append(self._submitted_change(
                session, candidate, session.input_version, "review_remediation" if remediation else "candidate_revision",
                message.text, message.seq, target=ChangeTarget(kind="candidate"), source_ref=review_id,
                source_seqs=tuple(dict.fromkeys((*review.source_seqs, message.seq))),
            ))
        if action == "submit_review" and candidate:
            review = session.review_of(candidate.draft_id)
            if review and review.verdict.value == "revise":
                message = next(message for message in messages if message.kind.value == "review")
                records.append(new_change(
                    change_id=change_identity(session.session_id, "review_remediation", review.review_id),
                    session_id=session.session_id, base_draft_id=candidate.draft_id, base_revision=candidate.version,
                    input_version=session.input_version, source="review_remediation", source_ref=review.review_id,
                    change_type="revise", target=ChangeTarget(kind="candidate"), scope="global",
                    description="\n".join(f"{item.target_item} · {item.summary} · {item.close_condition}" for item in review.findings),
                    source_seqs=tuple(dict.fromkeys((*message.source_seqs, message.seq))), at=utcnow(),
                    status="submitted" if session.round_kind == RoundKind.REVISION and session.tasks else "proposed",
                ))
        if action == "submit_output":
            for message in messages:
                for suggestion in message.draft_suggestions:
                    records.append(new_change(
                        change_id=change_identity(session.session_id, "agent_suggestion", suggestion["suggestion_id"]),
                        session_id=session.session_id, base_draft_id=suggestion["draft_id"],
                        base_revision=suggestion["base_revision"], input_version=message.input_version,
                        source="agent_suggestion", source_ref=suggestion["suggestion_id"],
                        change_type=suggestion["operation"], target=ChangeTarget(kind="working_draft", item_id=suggestion["target_id"]),
                        scope="local", description=suggestion["proposed_change"],
                        source_seqs=tuple(dict.fromkeys((*suggestion["source_seqs"], message.seq))), at=utcnow(),
                    ))
            outline = session.initial_draft
            if outline and outline.working_changes and (outline.publication_seq or 0) > after_seq:
                for edit in outline.working_changes["edits"]:
                    if edit["decision"] not in {"accept", "reject"}:
                        continue
                    identity = change_identity(session.session_id, "agent_suggestion", edit["suggestion"]["suggestion_id"])
                    previous = self.repo.read_changes(session.session_id, identity)
                    if previous and previous[0].status == "proposed":
                        status = "accepted" if edit["decision"] == "accept" else "rejected"
                        records.append(previous[0].transition(status, utcnow(), (outline.publication_seq,)))
        return tuple(records)

    def _registered_review_change(self, session_id, review):
        if review is None or review.verdict.value != "revise":
            return None
        identity = change_identity(session_id, "review_remediation", review.review_id)
        return next(iter(self.repo.read_changes(session_id, identity)), None)

    def _dispatch(self, session: Any, action: str, payload: dict[str, Any], *, typed_interaction: bool = False,
                  agent_review: bool = False) -> Any:
        engine = self.engine
        defer_specialists = bool(payload.pop("defer_specialists", False)) if action == "submit_agenda" else False

        def decode_payload(model: str) -> Any:
            try:
                return decode(self.models[model], payload, "payload")
            except CodecError as exc:
                raise ApiError("VALIDATION_FAILED", str(exc), status=422) from exc

        def request_analysis():
            try:
                role = Role(payload.get("role"))
            except (ValueError, TypeError) as exc:
                raise ApiError("VALIDATION_FAILED", "未知的分析角色", status=422) from exc
            focus = payload.get("focus")
            reply = payload.get("reply_to_seq")
            if not isinstance(focus, str) or not 0 < len(focus.strip()) <= 8000:
                raise ApiError("VALIDATION_FAILED", "请填写要分析的问题", status=422)
            if reply is not None and (type(reply) is not int or reply < 1):
                raise ApiError("VALIDATION_FAILED", "引用消息序号无效", status=422)
            if typed_interaction:
                return engine.request_analysis(session, role, focus, reply, topic_id=payload["topic_id"],
                                               draft_id=payload["draft_id"], interaction_id=payload["interaction_id"],
                                               question=payload["question"])
            return engine.request_analysis(session, role, focus, reply)

        def submit_output():
            output = decode_payload("SpeakerOutput")
            task = session.tasks.get(output.task_id)
            if (task is not None and task.kind == output.kind and output.kind.value == "draft" and output.draft_content
                    and output.input_version == session.input_version and output.snapshot_ref == session.snapshot_ref):
                parent = DraftSpec.parse(session.drafts[-1].content) if session.drafts else None
                report = build_report(DraftSpec.parse(output.draft_content), session=session, parent=parent)
                if not report.ok:
                    raise ApiError("VALIDATION_FAILED", "候选稿未通过下游导入预检", status=422,
                                   issues=[item.as_dict() for item in report.errors])
                if session.drafts and session.drafts[-1].input_version == session.input_version:
                    decided_ids = {item.patch_metadata["decision_id"] for item in session.drafts
                                   if item.patch_metadata and "decision_id" in item.patch_metadata}
                    updated = retain_design_links(output.draft_content, session.drafts[-1].content, decided_ids)
                    output = replace(output, draft_content=updated)
                if agent_review:
                    content = output.draft_content
                    prior = {item["id"] for item in session.drafts[-1].content["requirements"]} if session.drafts else set()
                    choices = consolidation.automatic(content["requirements"], prior)
                    if choices:
                        compact = consolidation.consolidate(content, prior, choices)
                        check = build_report(DraftSpec.parse(compact), session=session, parent=parent)
                        if check.ok:
                            output = replace(output, draft_content=compact,
                                             item_refs=tuple(row["id"] for row in compact["requirements"]))
                initial = session.initial_draft
                working = (WorkingDraft.model_validate(initial.content).content
                           if initial and initial.working_schema_version == 2 and initial.input_version == session.input_version
                           else None)
                try:
                    if "module_updates" in output.draft_content:
                        from backend.roles.contracts import check_module_updates
                        updates = output.draft_content["module_updates"]
                        if not isinstance(updates, dict):
                            raise ValueError("invalid module updates")
                        check_module_updates(updates, [m.model_dump() for m in working.modules] if working else [],
                                             {m.seq for m in session.messages})
                    validate_design(output.draft_content, (item.id for item in working.modules) if working else (),
                                    (item.id for item in working.constraints) if working else (),
                                    {item.seq for item in session.messages},
                                    {item.seq for item in session.messages
                                     if item.kind.value == "decision" and item.role == Role.USER})
                except ValueError as exc:
                    raise ApiError("VALIDATION_FAILED", "候选稿包含无效设计引用", status=422) from exc
            result = engine.submit_output(session, output)
            if (result.ok and output.kind.value == "draft" and session.initial_draft
                    and session.initial_draft.patch_metadata and session.current_draft
                    and session.current_draft.based_on_working_draft_id == session.initial_draft.draft_id):
                candidate = session.current_draft
                candidate.patch_metadata = {**session.initial_draft.patch_metadata,
                                            "content_hash": patch_content_hash(candidate.content),
                                            "working_mapping": "unmapped"}
            if (result.ok and output.kind.value == "integration" and task.working_draft_id
                    and session.messages[-1].task_id == task.task_id and not session.messages[-1].issue_ids):
                rejected = revise_working_draft(session, output, task, session.last_seq)
                if rejected:
                    message = session.messages[-1]
                    note = "本轮修改未通过草稿结构检查，保留上一版本。"
                    session.messages[-1] = replace(
                        message, text=f"{message.text}\n\n{note}", risks=(*message.risks, note),
                        rejected_working_revision=rejected,
                    )
            return result

        def directed_action():
            interaction_id = payload.get("interaction_id")
            if action == "enqueue_directed":
                request = payload["request"]
                if request.change_scope:
                    raise ApiError("VALIDATION_FAILED", "专项任务不会修改需求范围", status=422)
                if request.target_message_seq is not None:
                    self._assert_local_reference(session.session_id, [request.target_message_seq],
                                                 {"last_seq": session.last_seq})
                return directed.enqueue(engine, session, request, interaction_id, self.repo.list_attempts(session.session_id))
            entry = session.directed_tasks.get(interaction_id) if isinstance(interaction_id, str) else None
            if entry is None:
                raise ApiError("NOT_FOUND", "未找到该专项任务", status=404)
            if action == "complete_directed":
                return directed.complete(engine, session, entry, payload["output"])
            attempt = self.repo.latest_attempt(session.session_id, entry.task.task_id)
            return directed.control(engine, session, entry, action, attempt, payload.get("expected_input_version"))

        if action in {"enqueue_directed", "cancel_directed", "retry_directed", "submit_directed_to_host", "complete_directed"}:
            return directed_action()

        def consolidate_requirements():
            from .project_design import working_content
            draft = session.current_draft
            eligible = session.status == SessionStatus.AWAITING_CONFIRMATION
            if draft and session.status == SessionStatus.REVIEWING:
                attempt = self.repo.latest_attempt(session.session_id, f"{draft.draft_id}:agent:review")
                eligible = bool(attempt and attempt["status"] == "FAILED")
            if (not eligible or not draft or session.tasks or draft.draft_id != payload.get("draft_id")
                    or draft.input_version != session.input_version):
                raise ApiError("REVISION_CONFLICT", "请在当前稿评审结束或失败后整理需求", status=409)
            content = consolidation.selected(draft.content, payload.get("ids"))
            report = build_report(DraftSpec.parse(content), session=session, parent=DraftSpec.parse(draft.content))
            if not report.ok:
                raise ApiError("VALIDATION_FAILED", "整理稿未通过交接预检", status=422,
                               issues=[item.as_dict() for item in report.errors])
            working = working_content(session, draft)
            try:
                validate_design(content, [m.id for m in working.modules], [m.id for m in working.constraints],
                                {m.seq for m in session.messages},
                                {m.seq for m in session.messages if m.kind == MessageKind.DECISION and m.role == Role.USER})
            except ValueError as exc:
                raise ApiError("VALIDATION_FAILED", "整理后设计引用无效", status=422) from exc
            version = max(d.version for d in session.drafts) + 1
            revised = replace(draft, draft_id=f"{session.session_id}-v{version}", version=version,
                              parent_id=draft.draft_id, review_id=None, content=content, current=True,
                              patch_metadata={"content_hash": patch_content_hash(content), "review_scope": "full",
                                              "consolidation": True})
            return engine.publish_validated_patch(session, revised, working=False,
                description=f"整理 V{draft.version} 的 {len(payload['ids'])} 条需求，保留 {len(content['requirements'])} 条正式需求并重新评审。")

        def submit_review():
            review = decode_payload("ReviewResult")
            draft = session.current_draft
            if draft and draft.draft_id == review.draft_id:
                digest = patch_content_hash(draft.content)
                if draft.patch_metadata and digest != draft.patch_metadata.get("content_hash"):
                    raise ApiError("REVISION_CONFLICT", "候选稿正文已变化", status=409)
                review = replace(review, reviewed_content_hash=digest)
            else:
                review = replace(review, reviewed_content_hash=None)
            return engine.submit_review(session, review, auto_revise=agent_review)

        handler = {
            "request_analysis": request_analysis,
            "pause": lambda: engine.pause(session, payload.get("reason", ""), **(
                {"budget_kind": payload["budget_kind"]} if payload.get("budget_kind") else {})),
            "resume": lambda: engine.resume(session, **{
                field: payload[field] for field in ("extra_calls", "extra_tokens") if field in payload}),
            "skip_peer_review": lambda: engine.skip_peer_review(session, payload.get("task_id", "")),
            "cancel": lambda: engine.cancel(session, payload.get("reason", "")),
            "require_changes": lambda: engine.require_changes(session, payload.get("reason", ""), draft_id=payload.get("draft_id")),
            "abandon_task": lambda: engine.abandon_task(
                session, payload.get("task_id", ""), payload.get("reason", "")
            ),
            "submit_output": submit_output,
            "consolidate_requirements": consolidate_requirements,
            "submit_review": submit_review,
            "submit_agenda": lambda: engine.submit_agenda(
                session, decode_payload("Agenda"), **({"defer_specialists": True} if defer_specialists else {})
            ),
            "propose": lambda: engine.propose(
                session, decode_payload("HostProposal")
            ),
        }
        if action == "run_agents" and getattr(session, "awaiting_draft_direction", False):
            return engine.start_draft_discussion(session)
        if action in {"retry", "run_agents"}:
            # 重试由成员 2 的 runner 执行；本层只把待重试任务原样返回，用于统一审计。
            task_ids = payload.get("task_ids") or []
            tasks = tuple(t for tid, t in getattr(session, "tasks", {}).items() if not task_ids or tid in task_ids)
            return _RetryPlan(tasks=tasks)
        if action not in handler:
            raise ApiError("VALIDATION_FAILED", f"不支持的动作 {action}", status=422)
        return handler[action]()

    def _commit(
        self,
        session: Any,
        meta: Mapping[str, Any],
        decision: Any,
        *,
        action: str,
        payload: Mapping[str, Any],
        request_id: str,
        idempotency: tuple[str, str, str] | None,
        lease_owner: str | None = None,
        changes=(),
        include_change: bool = False,
        patch_write=None,
    ) -> tuple[int, dict[str, Any]]:
        if not decision.ok:
            return self._reject(decision)

        body = {"decision": self._decision_view(decision)}
        if include_change:
            body["change"] = changes[0].model_dump(mode="json")
        if lease_owner is None:
            previous_last_seq = meta["last_seq"]
            new_messages = [m for m in getattr(session, "messages", ()) if m.seq > previous_last_seq]
            body.update(
                session=self._render(session, {**meta, "state_version": meta["state_version"] + 1}),
                new_messages=[self._message_view(message) for message in new_messages],
                tasks=[self._task_view(task) for task in getattr(decision, "tasks", ())],
            )
        key_tuple = None
        if idempotency is not None:
            scope, key, request_hash = idempotency
            key_tuple = (scope, key, request_hash, 200, json.dumps(body, ensure_ascii=False))
        schedule = lease_owner is None and (
            action in {"run_agents", "submit_agenda", "submit_output", "submit_review", "propose", "require_changes",
                       "resume", "request_analysis", "enqueue_directed", "retry_directed", "apply_spec_patch", "consolidate_requirements"}
            or (action == "abandon_task" and session.status.value == "discussing")
            or (action == "post_message" and payload["substantive"])
        )
        replayed = self._save_with_replay(
            session,
            meta["state_version"],
            action=action,
            decision_code=self._code(decision),
            request_id=request_id,
            payload=payload,
            idempotency=key_tuple,
            agent_mode=self.agent_mode if schedule else "off",
            lease_owner=lease_owner,
            changes=changes,
            patch_write=patch_write,
        )
        return replayed if replayed is not None else (200, body)

    def _save_with_replay(self, session, version: int, *, idempotency, **fields):
        try:
            self.repo.save_after_decision(session, version, idempotency=idempotency, **fields)
        except ReviewIdentityConflict as exc:
            raise ApiError("REVIEW_ID_CONFLICT", "此评审编号已用于另一会话或草稿", status=409) from exc
        except IdempotencyRecorded:
            if idempotency is not None:
                scope, key, request_hash, _, _ = idempotency
                replayed = self._replay(scope, key, request_hash)
                if replayed is not None:
                    return replayed
            raise
        return None

    def _reject(self, decision: Any) -> tuple[int, dict[str, Any]]:
        code = self._code(decision)
        status = decision_status(code)
        envelope = {"decision": self._decision_view(decision), "session": None}
        if status != 200:
            error_code = decision_error_code(code) or "VALIDATION_FAILED"
            raise ApiError(
                error_code,
                getattr(decision, "message", "") or code,
                status=status,
                detail={"decision": envelope["decision"]},
            )
        return 200, envelope

    def _semantic_conflicts(self, session, report=None):
        from .gap_service import GapReport, is_current
        from .spec_gaps import incomplete_semantic_check
        from spec_handoff.codes import Code, Finding

        if report is None:
            saved = self.repo.latest_gap_report(session.session_id, "candidate")
            if not saved:
                return ()
            report = GapReport.model_validate(saved["report"])
        if not is_current(session, report):
            return ()
        if incomplete_semantic_check(report):
            if report.semantic_error == "semantic_unverified_conflict":
                return (Finding(Code.INVALID_VALUE, "/requirements",
                                "本次复核未能核实冲突双方的原文、条件或结果，请重新运行 AI 风险复核后签收。"),)
            return (Finding(Code.INVALID_VALUE, "/requirements",
                            "本版语义检查尚未完成，请重新运行 AI 风险复核后签收。"),)
        return tuple(Finding(Code.INVALID_VALUE, "/requirements", gap.description)
                     for gap in report.gaps if gap.rule_id == "semantic.conflict"
                     and gap.severity == "blocking" and gap.status in {"open", "reopened", "deferred"})

    def _sign_off(self, session: Any, *, draft_id: str, input_version: int, candidate_report=None) -> Any:
        """调用成员 5 的签收门禁。纯读：只回答"能不能签"，不推进状态。"""
        try:
            from spec_handoff import sign_off
        except ImportError as exc:  # pragma: no cover - 仓库内总存在
            raise ApiError(
                "VALIDATION_FAILED",
                "缺少 spec_handoff 模块，无法校验签收条件",
                status=500,
            ) from exc
        result = sign_off(session, draft_id=draft_id, input_version=input_version)
        conflicts = self._semantic_conflicts(session, candidate_report) if result.ok else ()
        return replace(result, ok=False, findings=conflicts, handoff=None) if conflicts else result

    def _signoff_rejected(self, session: Any, meta: Mapping[str, Any], result: Any) -> dict[str, Any]:
        """签收门禁拒绝：200 + decision.ok=false，附可定位的 findings（不占用幂等键）。"""
        findings = [item.as_dict() for item in getattr(result, "findings", ())]
        first = findings[0] if findings else {}
        return {
            "decision": {
                "ok": False,
                "code": first.get("code") or "VALIDATION_FAILED",
                "message": first.get("message") or "签收校验未通过",
                "waiting_for": None,
                "seq": None,
            },
            "session": self._render(session, meta),
            "result": {"findings": findings},
        }

    def _replay(self, scope: str, key: str, request_hash: str) -> tuple[int, dict[str, Any]] | None:
        row = self.repo.get_idempotent(scope, key)
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise ApiError("IDEMPOTENCY_CONFLICT", "同一 Idempotency-Key 携带了不同请求体", status=409)
        try:
            body = json.loads(row["response_body"] or "{}")
        except json.JSONDecodeError:
            body = {}
        # Older idempotent responses may still contain the retired field.
        if isinstance(body, dict):
            body.pop("budget", None)
            if isinstance(body.get("session"), dict):
                body["session"].pop("budget", None)
        return int(row["status_code"] or 200), body

    @staticmethod
    def _code(decision: Any) -> str:
        code = getattr(decision, "code", "ok")
        return getattr(code, "value", str(code))

    @classmethod
    def _decision_view(cls, decision: Any) -> dict[str, Any]:
        waiting = getattr(decision, "waiting_for", None)
        return {
            "ok": bool(getattr(decision, "ok", False)),
            "code": cls._code(decision),
            "message": getattr(decision, "message", "") or "",
            "waiting_for": getattr(waiting, "value", waiting),
            "seq": getattr(decision, "seq", None),
        }

    @staticmethod
    def _message_view(message: Any) -> dict[str, Any]:
        public = encode(message)
        public.pop("draft_suggestions", None)
        public.pop("rejected_working_revision", None)
        return public

    @staticmethod
    def _task_view(task: Any) -> dict[str, Any]:
        return encode(task)

    @staticmethod
    def _clarification(session: Any) -> dict[str, Any] | None:
        if session.status.value != "clarifying" or session.waiting_for.value != "user_input":
            return None
        message = next((item for item in reversed(session.messages)
                        if item.kind.value == "clarification" and item.input_version == session.input_version), None)
        if message is None:
            return None
        questions = list(getattr(message, "clarification_questions", ()))
        options = {}
        details = {}
        if message.role.value == "reviewer":
            review = next((item for item in reversed(session.reviews) if item.input_version == session.input_version), None)
            if review is not None:
                options = getattr(review, "question_options", {})
                if not questions:
                    legacy = next((finding.summary for finding in review.findings
                                   if finding.finding_id == f"{review.review_id}:questions"), "")
                    questions = legacy.split("；")
        elif message.role.value == "host":
            agenda = getattr(session, "agenda", None)
            if not questions and not getattr(agenda, "initial_pause_reason", None):
                questions = message.text.removeprefix("需要用户补充关键事实：").split("；")
            options = getattr(agenda, "question_options", {})
            details = {item["question"]: {"reason": item["reason"], "affected_modules": item.get("affected_modules", [])}
                       for item in getattr(agenda, "initial_questions", ()) if item["question"] in questions}
        questions = list(dict.fromkeys(q.strip() for q in questions if q.strip()))
        picks = {}
        for question in questions:
            entries = list(dict.fromkeys(option.strip() for option in options.get(question, ()) if option.strip()))
            if entries:
                picks[question] = entries[:4]
        return {"message_seq": message.seq, "questions": questions, "options": picks, "details": details}

    @staticmethod
    def _usage(attempts: list[dict[str, Any]]) -> dict[str, Any]:
        by_task: dict[str, dict[str, Any]] = {}
        for attempt in attempts:
            usage = attempt["usage"] or {}
            elapsed = attempt.get("elapsed_seconds")
            code = (attempt["error"] or {}).get("code")
            if elapsed is None and not usage:
                continue  # Old or interrupted records can have an unknown provider outcome.
            summary = by_task.setdefault(attempt["task_kind"], {
                "calls": 0, "tokens": 0, "elapsed_seconds": 0.0, "retries": 0, "invalid_outputs": 0,
            })
            summary["calls"] += 1
            summary["tokens"] += usage.get("total_tokens") or 0
            summary["elapsed_seconds"] += elapsed or 0
            summary["retries"] += int(attempt["attempt_no"] > 1)
            summary["invalid_outputs"] += int(code == "invalid_output")
        total = {key: sum(bucket[key] for bucket in by_task.values()) for key in (
            "calls", "tokens", "elapsed_seconds", "retries", "invalid_outputs",
        )}
        return {**total, "by_task": by_task}

    def _render(self, session: Any, meta: Mapping[str, Any]) -> dict[str, Any]:
        attempts = self.repo.list_attempts(session.session_id)
        signed_drafts = self.repo.signed_draft_ids(session.session_id)
        if signed_draft := meta.get("signed_draft_id"):
            signed_drafts.add(signed_draft)
        draft = getattr(session, "current_draft", None)
        initial_draft = getattr(session, "initial_draft", None)
        previous_outlines = getattr(session, "previous_outlines", ())
        checkpoint = next((item for item in reversed(previous_outlines)
                           if item.working_schema_version == 2 and (item.quality_gate_result or {}).get("can_publish")),
                          None) if not initial_draft else None
        preview = checkpoint.content["content"] if checkpoint else None
        participants = self._participants(session, attempts)
        directed_tasks = directed.views(session, attempts)
        report = build_report(DraftSpec.parse(draft.content), session=session,
                              parent=parent_draft(session.drafts, draft)) if draft else None
        if report and report.ok and draft.draft_id not in signed_drafts:
            conflicts = self._semantic_conflicts(session)
            if conflicts:
                report = replace(report, findings=report.findings + conflicts)
        gate = readiness(session, draft, meta["state_version"], draft.draft_id in signed_drafts, report, participants) if draft else None
        return {
            "id": session.session_id,
            "project_id": session.project_id,
            "status": session.status.value,
            "input_version": session.input_version,
            "round_no": session.round_no,
            "round_kind": getattr(session.round_kind, "value", session.round_kind),
            "phase": getattr(session.phase, "value", session.phase),
            "topic_id": session.topic_id,
            "waiting_for": getattr(session.waiting_for, "value", session.waiting_for),
            "last_seq": session.last_seq,
            "state_version": meta["state_version"],
            "clarification": self._clarification(session),
            "clarification_answers": {str(message.seq): encode(message.clarification_answers)
                                      for message in session.messages if getattr(message, "clarification_answers", ())},
            "superseded_answer_seqs": [message.replaces_answer_seq for message in session.messages
                                       if getattr(message, "replaces_answer_seq", None) is not None],
            "participants": participants,
            "usage": self._usage(attempts),
            "pending_tasks": [self._task_view(task) for task in getattr(session, "tasks", {}).values()],
            "directed_tasks": directed_tasks,
            "directed_roles": directed.role_choices(session, participants, directed_tasks, self.agent_mode != "off"),
            "agent_mode": self.agent_mode,
            "active_draft": self._draft_view(session, draft, report=report) if draft else None,
            "signoff_readiness": gate,
            "initial_draft": self._outline_view(initial_draft, session) if initial_draft else None,
            "awaiting_draft_direction": getattr(session, "awaiting_draft_direction", False),
            "adaptive_draft": self.repo.adaptive_draft_progress(session.session_id, session.input_version),
            "design_progress": self.repo.design_stage_progress(session.session_id, session.input_version),
            "working_draft_checkpoint": {
                "input_version": checkpoint.input_version,
                "product_name": preview["product_name"],
                "modules": [item["name"] for item in preview["modules"]],
            } if checkpoint else None,
            "has_working_draft_history": bool(previous_outlines),
            "budget_pause": getattr(session, "budget_pause", None),
            "scorecard": self._scorecard_view(session),
            # §6 要求返回"草稿、评审"：历史以版本摘要呈现，正文在 active_draft
            "drafts": [
                {
                    "draft_id": item.draft_id,
                    "version": item.version,
                    "input_version": item.input_version,
                    "current": item.draft_id == getattr(draft, "draft_id", None),
                    "signed": item.draft_id in signed_drafts,
                    "open_issue_ids": list(item.open_issue_ids),
                }
                for item in getattr(session, "drafts", ()) or ()
            ],
            "reviews": [
                {
                    "review_id": item.review_id,
                    "draft_id": item.draft_id,
                    "input_version": item.input_version,
                    "verdict": getattr(item.verdict, "value", item.verdict),
                    "findings": [encode(finding) for finding in getattr(item, "findings", ()) or ()],
                    "verified_findings": [encode(finding) for finding in getattr(item, "verified_findings", ()) or ()],
                    "reviewed_content_hash": getattr(item, "reviewed_content_hash", None),
                }
                for item in getattr(session, "reviews", ()) or ()
            ],
            "open_issues": [encode(issue) for issue in session.open_issues()],
        }

    def _draft_view(self, session: Any, draft: Any, *, report=None) -> dict[str, Any]:
        review = next((item for item in reversed(getattr(session, "reviews", ()))
                       if item.draft_id == draft.draft_id), None)
        scorecard_id = getattr(draft, "scorecard_id", None)
        if report is None:
            report = build_report(DraftSpec.parse(draft.content), session=session, parent=parent_draft(session.drafts, draft))
        verdict = getattr(review.verdict, "value", review.verdict) if review else None
        delivery_status = "pending_review"
        if not report.ok:
            delivery_status = "invalid"
        elif review:
            blocked = verdict == "needs_input" or any(getattr(finding.severity, "value", finding.severity) == "blocking"
                                                     for finding in review.findings)
            if (draft.current and session.status != SessionStatus.COMPLETED
                    and draft.draft_id not in self.repo.signed_draft_ids(session.session_id)):
                blocked = blocked or bool(blocking_issue_ids(session, signing=True))
            if draft.patch_metadata:
                blocked = blocked or review.reviewed_content_hash != draft.patch_metadata.get("content_hash")
            delivery_status = "blocked_review" if blocked else "ready"
        return {
            "draft_id": draft.draft_id,
            "version": draft.version,
            "input_version": draft.input_version,
            "parent_id": getattr(draft, "parent_id", None),
            "based_on_working_draft_id": draft.based_on_working_draft_id,
            "consolidation": (consolidation.suggestions(draft.content.get("requirements", []))
                              if draft.current and session.status in {SessionStatus.REVIEWING, SessionStatus.AWAITING_CONFIRMATION} else []),
            "patch_metadata": draft.patch_metadata,
            "open_issue_ids": list(draft.open_issue_ids),
            "review_verdict": verdict,
            "delivery_status": delivery_status,
            "delivery_errors": [item.as_dict() for item in report.errors],
            "content": dict(draft.content),
            "agreements": list(getattr(draft, "agreements", ()) or ()),
            "alternatives": list(getattr(draft, "alternatives", ()) or ()),
            "disagreements": list(getattr(draft, "disagreements", ()) or ()),
            "assumptions": list(getattr(draft, "assumptions", ()) or ()),
            "risks": list(getattr(draft, "risks", ()) or ()),
            "scorecard_id": scorecard_id,
            "chosen_option_id": getattr(draft, "chosen_option_id", None),
            "scorecard": self._scorecard_view(session, scorecard_id) if scorecard_id else None,
        }

    def _scorecard_view(self, session: Any, scorecard_id: str | None = None) -> dict[str, Any] | None:
        card = next((
            card for card in reversed(getattr(session, "scorecards", ()) or ())
            if (card.scorecard_id == scorecard_id if scorecard_id else card.input_version == session.input_version)
        ), None)
        if card is None:
            return None
        eligible = tuple(option for option in card.options if not option.constraint_source_seqs)
        excluded = tuple(option for option in card.options if option.constraint_source_seqs)
        ranked = (*rank_options(eligible, card.weights), *rank_options(excluded, card.weights))
        conflicts = {option.option_id: option.constraint_source_seqs for option in excluded}
        return {
            "scorecard_id": card.scorecard_id,
            "topic_id": card.topic_id,
            "input_version": card.input_version,
            "chosen_option_id": card.chosen_option_id,
            "rationale": card.rationale,
            "stances": {role.value: [encode(stance) for stance in positions] for role, positions in card.stances.items()},
            "weights": {dimension.value: weight for dimension, weight in card.weights.items()},
            "options": [
                {
                    "option_id": option.option_id,
                    "title": option.title,
                    "scores": {dimension.value: value for dimension, value in option.scores.items()},
                    "total": option.total,
                    "rank": 0 if option.option_id in conflicts else option.rank,
                    "constraint_source_seqs": list(conflicts.get(option.option_id, ())),
                }
                for option in ranked
            ],
        }

    def _participants(self, session: Any, attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """参与者状态：调用尝试 > 本轮已发言 > 已派发待执行。"""
        latest: dict[str, dict[str, Any]] = {}
        pending_tasks = getattr(session, "tasks", {})
        current_ids = (set(pending_tasks) | set(getattr(session, "round_results", {}))
                       | {m.task_id for m in session.messages if m.round_no == session.round_no})
        if session.current_draft:
            current_ids.add(f"{session.current_draft.draft_id}:agent:review")
        for attempt in attempts:
            if attempt["input_version"] != session.input_version:
                continue
            if attempt["logical_task_id"] not in current_ids and attempt["task_kind"] not in {"agenda", "initial_outline"}:
                continue
            role = attempt["role"]
            previous = latest.get(role)
            priority = (attempt["logical_task_id"] in pending_tasks, attempt["started_at"], attempt["attempt_no"])
            if previous is None or priority >= previous["priority"]:
                latest[role] = {"priority": priority, "participant": {
                    "role": role, "status": str(attempt["status"]).lower(), "attempt_no": attempt["attempt_no"],
                    "error_code": (attempt["error"] or {}).get("code"),
                    "diagnostic": (attempt["error"] or {}).get("diagnostic"),
                }}

        done = {
            message.role.value
            for message in session.messages
            if message.round_no == session.round_no
        }
        queued = {
            getattr(task.role, "value", str(task.role))
            for task in pending_tasks.values()
        }
        roles = sorted(set(latest) | done | queued)
        return [
            (latest[role]["participant"] if role in latest else None)
            or {
                "role": role,
                "status": "done" if role in done else "queued",
                "attempt_no": None,
            }
            for role in roles
        ]


class _RetryCode(str, Enum):
    OK = "ok"


@dataclass
class _RetryPlan:
    """``retry`` 动作的最小决策对象，字段与引擎 ``Decision`` 对齐。"""

    tasks: tuple[Any, ...] = ()
    ok: bool = True
    code: _RetryCode = _RetryCode.OK
    message: str = ""
    seq: int | None = None
    waiting_for: Any = None
