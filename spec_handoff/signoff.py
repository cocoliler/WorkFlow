"""签收门禁与 `SpecHandoff` 记录。

签收要求当前草稿、同版本评审和可交接的规格正文。用户可签收建议修订的版本，保留原评审意见。

本模块只读讨论会话（`DiscussionSession`），不改状态：把「能不能签收」变成可测试的结论，
会话阶段迁移仍由 `DiscussionEngine.confirm` 负责。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from discussion_orchestration import DiscussionSession, Verdict
from discussion_orchestration.validation import signing_problems

from .codes import Code, Finding
from .draft import DraftSpec
from .export import content_hash
from .validation import DeliveryReport, build_report, parent_draft


@dataclass(frozen=True)
class SpecHandoff:
    """签收交接记录，对应设计文档第 5 节的 `SpecHandoff`。

    `content` 即签收的 `DesignSpecContent` 正文；`content_hash` 与 FlowStudio
    `SpecRevision.hash` 同一算法，可用于比对服务端实际保存的内容。
    """

    session_id: str
    project_id: str
    draft_id: str
    draft_version: int
    review_id: str
    input_version: int
    content: Mapping[str, Any]
    content_hash: str
    confirmed_at: str
    open_findings: tuple[Finding, ...] = ()
    review_verdict: str = Verdict.PASS.value

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "project_id": self.project_id,
            "draft_id": self.draft_id,
            "draft_version": self.draft_version,
            "review_id": self.review_id,
            "review_verdict": self.review_verdict,
            "input_version": self.input_version,
            "content_hash": self.content_hash,
            "confirmed_at": self.confirmed_at,
            "open_findings": [item.as_dict() for item in self.open_findings],
        }


@dataclass(frozen=True)
class SignOffResult:
    """签收结论。`ok=False` 时 `handoff` 为空，`findings` 给出可诊断原因。"""

    ok: bool
    findings: tuple[Finding, ...]
    report: DeliveryReport | None = None
    handoff: SpecHandoff | None = None

    @property
    def content(self) -> Mapping[str, Any] | None:
        return self.handoff.content if self.handoff else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "findings": [item.as_dict() for item in self.findings],
            "handoff": self.handoff.as_dict() if self.handoff else None,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_signoff(session: DiscussionSession, *, draft_id: str, input_version: int,
                  report: DeliveryReport | None = None) -> SignOffResult:
    findings = []
    for reason, path, message in signing_problems(session, draft_id, input_version):
        code = {"/status": Code.INVALID_STATUS, "/draft_id": Code.STALE_DRAFT,
                "/input_version": Code.STALE_INPUT_VERSION, "/review_id": Code.REVIEW_NOT_PASSED
                }.get(path, Code.NOT_SIGNED_OFF)
        if path.startswith("/review/findings/"):
            code = Code.BLOCKING_FINDING
        elif path.startswith("/issues/"):
            code = Code.OPEN_BLOCKING_ISSUE
        findings.append(Finding(code, path, message))
    draft = session.current_draft
    if draft and draft.draft_id == draft_id and draft.working_schema_version is None:
        if report is None:
            report = build_report(DraftSpec.parse(draft.content), session=session, parent=parent_draft(session.drafts, draft))
        findings.extend(report.errors)
    return SignOffResult(ok=not findings, findings=tuple(findings), report=report)


def sign_off(session: DiscussionSession, *, draft_id: str, input_version: int,
             now: str | None = None) -> SignOffResult:
    result = check_signoff(session, draft_id=draft_id, input_version=input_version)
    if not result.ok:
        return result
    draft = session.current_draft
    review = session.review_of(draft_id)
    report = result.report
    handoff = SpecHandoff(
        session_id=session.session_id,
        project_id=session.project_id,
        draft_id=draft.draft_id,
        draft_version=draft.version,
        review_id=review.review_id if review else "",
        input_version=session.input_version,
        content=report.content,
        content_hash=content_hash(report.content),
        confirmed_at=now or _now(),
        open_findings=report.warnings,
        review_verdict=review.verdict.value,
    )
    return SignOffResult(ok=True, findings=(), report=report, handoff=handoff)


def export_handoff(handoff: SpecHandoff) -> str:
    """把交接记录导出为 UTF-8 JSON 文本。

    默认只导出正文——FlowStudio 导入入口只接受 `DesignSpecContent`。
    需要连带版本与评审元数据时使用 `export_handoff_bundle`。
    """

    from .export import dump_text

    return dump_text(handoff.content)


def export_handoff_bundle(handoff: SpecHandoff, *, engineering_context=None, manifest=None) -> str:
    """导出「正文 + 交接元数据」包，供工作台归档或人工比对，不用于 FlowStudio 导入。"""

    import json

    payload = {
        "schema_version": "1.1" if manifest is not None else "1.0",
        "handoff": handoff.as_dict(),
        "spec_content": dict(handoff.content),
    }
    if manifest is not None:
        payload["engineering_context"] = engineering_context
        payload["manifest"] = manifest
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


__all__ = [
    "SignOffResult",
    "SpecHandoff",
    "export_handoff",
    "export_handoff_bundle",
    "sign_off",
]
