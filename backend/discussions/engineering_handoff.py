"""Version-bound engineering clearance, archive and explicit SE-lib delivery."""

import json
import os
import re
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import Field

from backend.initial_drafts.contracts import DraftModel, Positive
from backend.initial_drafts.delivery import DELIVERY_LABELS
from spec_handoff.draft import DraftSpec
from spec_handoff.export import content_hash as signed_hash
from spec_handoff.handoff import Attempt, SpecRevisionHandoff, SubmissionRecord, SubmissionStatus, urllib_transport
from spec_handoff.signoff import SpecHandoff, export_handoff_bundle

from .changes import change_identity
from .errors import ApiError
from .execution_feedback import lineage
from .gap_service import is_current
from .project_design import frozen as frozen_design
from .repository import utcnow
from .spec_gaps import ENGINEERING_RULESET, GapReport, linked_working_draft
from .spec_patch import content_hash


class EngineeringAction(DraftModel):
    action: Literal["prepare", "submit"]
    expected_state_version: Positive
    report_id: UUID | None = None
    project_id: UUID | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=0)


def _destination():
    endpoint = os.getenv("SE_LIB_BASE_URL", "").strip().rstrip("/")
    if not endpoint:
        return None
    url = urlsplit(endpoint)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ApiError("VALIDATION_FAILED", "SE_LIB_BASE_URL 必须为服务端配置的 HTTP(S) 地址", status=503)
    return endpoint


def _snapshot(service, sid, draft_id):
    session, meta = service._load(sid)
    draft = service._find_draft(session, draft_id)
    signed = service.repo.get_signed_draft(sid, draft_id)
    record, bundle, submissions = service.repo.engineering_state(sid, draft_id)
    report = GapReport.model_validate(record["report"]) if record else None
    review = session.review_of(draft_id)
    return session, meta, draft, signed, report, bundle, submissions, review


def _valid_report(session, draft, report, signed):
    if (not report or not report.engineering_checked or report.engineering_ruleset != ENGINEERING_RULESET
            or report.draft_id != draft.draft_id):
        return False
    if (report.base_revision != draft.version or report.input_version != draft.input_version
            or report.content_hash != content_hash(draft.content)):
        return False
    return bool(signed) or is_current(session, report)


def _review_status(draft, review, signed):
    if (not review or review.review_id != draft.review_id or review.input_version != draft.input_version
            or signed and signed["review_id"] != review.review_id
            or (draft.patch_metadata or review.reviewed_content_hash)
            and review.reviewed_content_hash != content_hash(draft.content)):
        return None, False
    verdict = review.verdict.value
    return verdict, verdict in {"pass", "revise"} and all(item.severity.value != "blocking" for item in review.findings)


def _blocking(report):
    return [gap for gap in report.gaps if gap.severity == "blocking" and gap.status in {"open", "reopened", "deferred"}
            and (gap.rule_id.startswith("engineering.") or gap.rule_id in {"handoff.contract", "handoff.issues", "relations.invalid"})]


def engineering_view(service, sid, draft_id):
    session, meta, draft, signed, report, bundle, submissions, review = _snapshot(service, sid, draft_id)
    verdict, accepted = _review_status(draft, review, signed)
    valid = _valid_report(session, draft, report, signed)
    blockers = _blocking(report) if valid else []
    preview = bool(service._draft_view(session, draft)["delivery_status"] != "invalid")
    lookup = getattr(service.engineering, "signed_revision", None)
    registered = lookup(session.project_id, sid, draft_id) if signed and lookup is not None else None
    return {
        "draft_id": draft_id, "draft_version": draft.version, "input_version": draft.input_version,
        "state_version": meta["state_version"],
        "current": bool(session.current_draft and session.current_draft.draft_id == draft_id
                        and session.input_version == draft.input_version and session.status.value != "canceled"),
        "discussion_open": session.status.value not in {"completed", "canceled"}, "planning_preview": preview,
        "review_verdict": verdict, "review_accepted": accepted, "signed": bool(signed),
        "signed_content_hash": signed["content_hash"] if signed else None,
        "report_id": report.report_id if valid else None, "checked_content_hash": report.content_hash if valid else None,
        "blockers": [gap.model_dump(mode="json") for gap in blockers],
        "advisories": [gap.model_dump(mode="json") for gap in report.gaps if gap.severity != "blocking"
                       and gap.status in {"open", "deferred", "reopened"}] if valid else [],
        "handoff_ready": bool(bundle or signed and signed["content_json"] and accepted and valid and not blockers),
        "bundle_ready": bool(bundle), "destination_configured": bool(service.engineering or os.getenv("SE_LIB_BASE_URL", "").strip()),
        "local_project_id": session.project_id if service.engineering else None,
        "spec_revision": registered["revision"] if registered else None,
        "submissions": submissions,
    }


def _build_bundle(service, session, draft, signed, report, review):
    raw = json.loads(signed["content_json"])
    digest = signed_hash(raw)
    if digest != signed["content_hash"] or signed["input_version"] != draft.input_version:
        raise ApiError("REVISION_CONFLICT", "签收正文与版本记录不一致", status=409)
    handoff = SpecHandoff(
        session.session_id, session.project_id, draft.draft_id, draft.version, review.review_id,
        draft.input_version, raw, digest, signed["confirmed_at"], review_verdict=review.verdict.value,
    )
    linked = linked_working_draft(session, draft)
    working = linked.content["content"] if linked else {}
    constraints = {item["id"]: item for item in working.get("constraints", ())}
    targets = []
    for field in ("delivery_requirements", "technical_constraints"):
        for index, line in enumerate(raw.get(field, ())):
            for kind, label in DELIVERY_LABELS.items():
                if not line.startswith(f"{label}："):
                    continue
                item = constraints.get(f"delivery-{kind}")
                patch = draft.patch_metadata or {}
                approval = patch.get("user_approval_seq") if field in patch.get("review_focus", ()) else None
                sources = item["source_seqs"] if item and line == f"{label}：{item['text']}" else (
                    [approval] if approval and field == "delivery_requirements" else [])
                targets.append({"kind": kind, "spec_pointer": f"/{field}/{index}", "source_seqs": sources})
    context = {
        "schema_version": "1.0",
        "delivery_targets": targets,
        "constraint_refs": [f"/{field}/{index}" for field in ("technical_constraints", "development_constraints")
                            for index in range(len(raw.get(field, ())))],
        "modules": [{"id": item["id"], "name": item["name"], "description": item["text"],
                     "parent_id": item.get("parent_id"), "depends_on": item.get("depends_on", []),
                     "source_seqs": item.get("source_seqs", [])} for item in working.get("modules", ())],
        "interface_refs": [{"spec_pointer": f"/{field}", "source_seqs": list(draft.source_seqs)}
                           for field in ("technical_constraints", "supplemental_text")
                           if re.search(r"接口|\bAPI\b|接口协议", str(raw.get(field, "")), re.I)],
        "decisions": {"agreements": list(draft.agreements), "scorecard_id": draft.scorecard_id,
                      "chosen_option_id": draft.chosen_option_id, "source_seqs": list(draft.source_seqs)},
        "assumptions": [{"text": item["text"], "source_seqs": item.get("source_seqs", [])}
                        for item in working.get("assumptions", ())],
        "advisories": [{"gap_id": gap.gap_id, "status": gap.status, "action": gap.recommended_action}
                       for gap in report.gaps if gap.severity != "blocking" and gap.status in {"open", "deferred", "reopened"}],
    }
    manifest = {
        "schema_version": "1.0", "bundle_id": change_identity(session.session_id, "engineering-bundle", draft.draft_id),
        "project_id": session.project_id, "discussion_id": session.session_id, "draft_id": draft.draft_id,
        "draft_version": draft.version, "input_version": draft.input_version, "review_id": review.review_id,
        "signed_at": signed["confirmed_at"], "created_at": utcnow(), "spec_schema_version": raw["schema_version"],
        "content_hash": digest, "engineering_context_hash": signed_hash(context), "check_report_id": report.report_id,
        "checked_content_hash": report.content_hash,
        "requirement_sources": {item.requirement_id: list(item.source_seqs) for item in DraftSpec.parse(draft.content).requirements},
    }
    if package := frozen_design(service, session.session_id, draft.draft_id):
        context["design_package"] = {key: value for key, value in package.items() if key != "spec"}
        manifest["design_package_hash"] = signed_hash(package)
        manifest["engineering_context_hash"] = signed_hash(context)
    if feedback := lineage(service, session.session_id, draft):
        manifest["revision_feedback"] = feedback
    return export_handoff_bundle(handoff, engineering_context=context, manifest=manifest)


def read_bundle(service, sid, draft_id):
    session, _, _, signed, _, bundle, _, _ = _snapshot(service, sid, draft_id)
    if not bundle:
        raise ApiError("NOT_FOUND", "此签收版本尚未生成工程交接包", status=404)
    _verified_bundle(bundle, session, draft_id, signed)
    return bundle


def _verified_bundle(bundle, session, draft_id, signed):
    try:
        data = json.loads(bundle)
        manifest, context = data["manifest"], data["engineering_context"]
        spec = data["spec_content"]
        valid = (signed and manifest["content_hash"] == signed["content_hash"] == signed_hash(spec)
                 and signed_hash(context) == manifest["engineering_context_hash"]
                 and (manifest["discussion_id"], manifest["project_id"], manifest["draft_id"], manifest["review_id"])
                 == (session.session_id, session.project_id, draft_id, signed["review_id"]))
        if "design_package" in context or "design_package_hash" in manifest:
            valid = valid and signed_hash({**context["design_package"], "spec": spec}) == manifest["design_package_hash"]
        if valid:
            return data
    except (ValueError, TypeError, KeyError):
        pass
    raise ApiError("REVISION_CONFLICT", "工程交接包的完整性校验失败", status=409)


def act_on_engineering_handoff(service, sid, draft_id, body, request_id):
    session, meta, draft, signed, report, bundle, _, review = _snapshot(service, sid, draft_id)
    if meta["state_version"] != body.expected_state_version:
        raise ApiError("REVISION_CONFLICT", "会话已更新，请重新确认交接版本", status=409)
    if body.action == "submit" and service.engineering:
        if body.project_id and str(body.project_id) != session.project_id:
            raise ApiError("VALIDATION_FAILED", "集成模式使用同一个项目 ID", status=422)
        body = body.model_copy(update={"project_id": UUID(session.project_id)})
    if not bundle:
        _, accepted = _review_status(draft, review, signed)
        if not (signed and signed["content_json"] and accepted and _valid_report(session, draft, report, signed)
                and str(body.report_id) == report.report_id and not _blocking(report)):
            raise ApiError("ENGINEERING_NOT_READY", "需要签收、同版独立评审及无阻断的同版工程检查", status=409)
        bundle = service.repo.freeze_engineering_bundle(
            sid, draft_id, body.expected_state_version, report.report_id,
            _build_bundle(service, session, draft, signed, report, review), request_id)
    frozen = _verified_bundle(bundle, session, draft_id, signed)
    if body.action == "prepare":
        return {"manifest": frozen["manifest"]}
    if body.project_id is None or body.expected_revision is None:
        raise ApiError("VALIDATION_FAILED", "请确认下游项目 ID 和期望规格版本", status=422)
    endpoint = f"local:{service.engineering.destination_id}" if service.engineering else _destination()
    if not endpoint:
        raise ApiError("STORAGE_BUSY", "交接包已保存。配置 SE_LIB_BASE_URL 后可提交至 SE-lib", status=503)
    return _submit(service, sid, draft_id, body, request_id, endpoint, frozen)


def _submit(service, sid, draft_id, body, request_id, endpoint, bundle):
    manifest = bundle["manifest"]
    project = str(body.project_id)
    destination = content_hash(endpoint)
    submission_id = change_identity(sid, "engineering-submit",
                                    content_hash([manifest["bundle_id"], destination, project, body.expected_revision]))
    record = {
        "submission_id": submission_id, "draft_id": draft_id, "bundle_id": manifest["bundle_id"],
        "report_id": manifest["check_report_id"], "project_id": project, "expected_revision": body.expected_revision,
        "content_hash": manifest["content_hash"], "status": "PENDING", "created_at": utcnow(), "completed_at": None,
        "attempts": [], "error_code": None, "spec_revision_id": None, "spec_revision": None,
    }
    owner = str(uuid4())
    record, claimed = service.repo.claim_engineering_submission(
        sid, draft_id, body.expected_state_version, destination, record, owner, request_id)
    if not claimed:
        return {"submission": record}
    handoff = SpecHandoff(
        sid, project, draft_id, manifest["draft_version"], manifest["review_id"], manifest["input_version"],
        bundle["spec_content"], manifest["content_hash"], manifest["signed_at"],
    )
    submission = SubmissionRecord(handoff, body.expected_revision, idempotency_key=submission_id)
    if service.engineering:
        try:
            sent = service.engineering.submit_spec(submission)
        except ApiError as error:
            record["attempts"].append({"attempt": len(record["attempts"]) + 1, "status": error.status, "code": error.code})
            record.update(status="FAILED", error_code=error.code, completed_at=utcnow())
            service.repo.finish_engineering_submission(sid, submission_id, owner, record, request_id)
            raise
        except (TimeoutError, OSError):
            sent = submission
            sent.attempts.append(Attempt(1, None, "STORAGE_BUSY"))
    else:
        transport = getattr(service, "engineering_transport", urllib_transport)
        adapter = SpecRevisionHandoff(endpoint, **({"transport": transport} if transport is not urllib_transport else {}))
        sent = adapter.submit(submission)
    status = sent.status.value
    last = sent.attempts[-1] if sent.attempts else None
    error = last.code if last and sent.status != SubmissionStatus.SUCCEEDED else None
    if last and last.status is not None and (last.status >= 500 or last.status == 429):
        status = "PENDING"
    if status == "SUCCEEDED" and (not sent.spec_revision_id or sent.spec_revision != body.expected_revision + 1
                                  or sent.spec_hash != manifest["content_hash"]):
        status, error = "VERIFY_FAILED", "RECEIPT_MISMATCH"
    record["attempts"].extend({"attempt": len(record["attempts"]) + 1, "status": item.status, "code": item.code}
                              for item in sent.attempts)
    record.update(status=status, error_code=error, completed_at=utcnow(),
                  spec_revision_id=sent.spec_revision_id, spec_revision=sent.spec_revision, spec_hash=sent.spec_hash)
    if status == "SUCCEEDED":
        record["planning"] = {"spec_revision_id": sent.spec_revision_id}
        if service.engineering:
            record["planning"]["input_path"] = f"/api/v1/projects/{project}/spec-revisions/{sent.spec_revision_id}/planning-input"
        else:
            record["planning"]["api_path"] = "/api/v1/planning-runs"
            planning_url = os.getenv("SE_LIB_PLANNING_URL", "").strip()
            if urlsplit(planning_url).scheme in {"http", "https"}:
                record["planning"]["url"] = planning_url
    return {"submission": service.repo.finish_engineering_submission(sid, submission_id, owner, record, request_id)}
