"""Design Room producer contract for replay, tracing and immutable artifact references."""

import hashlib
import json
import os
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from backend.initial_drafts.contracts import DraftModel
from backend.roles.telemetry import USAGE_FIELDS, summarize_usage
from spec_handoff.draft import DraftSpec

from .changes import change_identity
from .errors import ApiError
from .repository import utcnow


CONTRACT = "design-room.observation/v1"
SOURCE = "urn:design-room:discussion"
_REF = re.compile(r"[A-Za-z0-9@][A-Za-z0-9_.:@/-]{0,159}\Z")
_SENSITIVE = re.compile(r"(?:^|[/@.:])(?:sk[-_]|gh[pousr]_|github_pat_|Bearer|AKIA|AIza)|https?[:/]", re.I)
_ERRORS = set("""auth insufficient_balance permission denied rate_limit timeout network stream_interrupted
    context_exhausted context_truncated invalid_response invalid_output output_truncated response_limit
    internal_error http_error interrupted cancelled provider_config agent_execution_failed agent_no_progress
    no_output process_interrupted lease_expired lease_lost call_limit token_budget_exhausted budget_exhausted
    discussion_budget_exhausted discussion_call_budget_exhausted directed_inactive revision_conflict not_found validation_failed
    idempotency_conflict storage_busy network_error receipt_mismatch unsupported_model structured_output
    canceled failed service_unavailable queue_full unexpected empty_response insufficient_context
    response_too_large provider_unavailable invalid_json max_tokens""".split())
_REF_FIELDS = set("""logical_task_id issue_id topic_id draft_id parent_draft_id review_id scorecard_id bundle_id
    submission_id patch_id change_id report_id spec_revision_id subject call_id execution_id
    feedback_id workflow_run_id validation_run_id result_draft_id""".split())
_COUNTERS = set(USAGE_FIELDS) | set(
    "attempt_id attempt_no message_seq reply_to_seq input_version round_no draft_version blocking_count output_budget model_calls".split())
_ENUMS = {
    "status": set("""running queued pending failed succeeded ignored cancelled canceled unknown interrupted
        ok pass revise needs_input ready stale blocked budget paused waiting_user target_reached budget_exhausted
        open closed deferred accepted rejected proposed submitted withdrawn dismissed answered resolved
        clarifying discussing reviewing awaiting_confirmation completed needs_clarification confirmed
        conflict verify_failed superseded rejected_output released linked manual_review
        routed_to_planning routed_to_execution""".split()),
    "execution_mode": {"real", "simulation", "off"},
    "role": set("host user product architect designer challenger critic reviewer recorder scribe research market business".split()),
    "task_kind": set("""agenda initial_outline statement challenge response integration scoring stance draft review host_decision
        ask_agent focused_analysis team_delegation compare_options request_second_opinion design_analysis
        impact_analysis semantic_gap patch_generation""".split()),
    "severity": {"blocking", "major", "minor", "advisory", "important", "optional"},
    "stage": set("input_received outline_committed outline_visible outline_revised candidate_frozen review_delivered".split()),
    "action": set("""post_message submit_agenda submit_output submit_review confirm pause resume cancel propose retry
        run_agents abandon_task require_changes request_analysis cancel_directed retry_directed
        submit_directed_to_host apply_spec_patch engineering_bundle_frozen engineering_submission_created
        engineering_submission_finished user_interaction submit_interaction record_failure""".split()),
}


def reference(value):
    if isinstance(value, str) and _REF.fullmatch(value) and not _SENSITIVE.search(value):
        return value
    return None


def _references(items):
    return [item for item in items[:50] if reference(item)] if isinstance(items, list) else []


def _data(raw):
    safe = {key: value for key, value in raw.items() if (
        (key in _REF_FIELDS and reference(value) is not None)
        or (key in _COUNTERS and type(value) is int and 0 <= value <= 2**63 - 1)
        or (key in {"source_seqs", "issue_ids"} and isinstance(value, list))
        or (key == "content_hash" and isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value))
        or (key == "model" and isinstance(value, str) and re.fullmatch(r"deepseek-[a-z0-9.-]{1,48}|simulation", value))
        or (key in _ENUMS and isinstance(value, str) and value.casefold() in _ENUMS[key])
        or (key == "elapsed_seconds" and type(value) in (int, float) and 0 <= value < 10**7)
        or (key == "started_at" and isinstance(value, str) and re.fullmatch(r"[0-9TZ:.+\-]{20,35}", value))
        or (key == "price_version" and reference(value) is not None)
        or (key == "estimated_cost_usd" and isinstance(value, str) and re.fullmatch(r"\d{1,12}(?:\.\d{1,24})?(?:E-[0-9]{1,2})?", value))
    )}
    if raw.get("error_code"):
        error = str(raw["error_code"]).casefold()
        safe["error_code"] = error if error in _ERRORS else "other"
    if "source_seqs" in safe:
        safe["source_seqs"] = [seq for seq in safe["source_seqs"][:100] if type(seq) is int and seq > 0]
    if "issue_ids" in safe:
        safe["issue_ids"] = _references(safe["issue_ids"])
    return safe


def _span(sid, kind, value):
    return hashlib.sha256(f"{sid}/{kind}/{value}".encode()).hexdigest()[:16]


def _event(sid, row):
    data = _data(json.loads(row["data"]))
    task = data.get("logical_task_id")
    attempt = data.get("attempt_no")
    call = data.get("call_id")
    task_span = _span(sid, "task", task) if task else None
    attempt_span = _span(sid, "attempt", f"{task}/{attempt}") if task and attempt else None
    if call:
        span, parent = _span(sid, "model", call), attempt_span
    elif attempt_span:
        span, parent = attempt_span, task_span
    elif row["event_type"] in {"agent.task_dispatched", "agent.task_released"}:
        span, parent = task_span, None
    else:
        span, parent = None, None
    return {"id": change_identity(sid, "observation", row["fact_id"]), "sequence": row["sequence"],
            "type": row["event_type"], "source": f"{SOURCE}:{sid}", "schema_version": CONTRACT,
            "occurred_at": row["occurred_at"], "recorded_at": row["recorded_at"],
            "origin": "historical" if row["historical"] else "live",
            "trace_id": hashlib.sha256(sid.encode()).hexdigest()[:32], "span_id": span,
            "parent_span_id": parent, "data": data}


class RunLinkAction(DraftModel):
    action: Literal["link", "close"] = "link"
    workflow_run_id: UUID
    global_project_id: UUID
    relation: Literal["execution", "artifact_reference"]
    artifact_id: str | None = None


def run_links(service, sid):
    service.repo.load_meta(sid)
    with service.repo.connect() as conn:
        items = [dict(row) for row in conn.execute(
            "SELECT workflow_run_id,global_project_id,relation,artifact_id,start_after,end_at,created_at,closed_at"
            " FROM observation_run_links WHERE discussion_id=? ORDER BY created_at,workflow_run_id", (sid,)
        )]
    endpoint = os.getenv("WORKFLOW_OBSERVATORY_URL", "").strip()
    url = urlsplit(endpoint)
    if url.scheme in {"https", "http"} and url.hostname and not url.username and not url.query and not url.fragment:
        for item in items:
            item["view_url"] = endpoint + "?" + urlencode({"workflow_run_id": item["workflow_run_id"]})
    return items


def link_run(service, sid, body):
    session, meta = service._load(sid)
    artifact = body.artifact_id or ""
    if body.relation == "artifact_reference":
        if body.action != "link" or not artifact or not service.repo.get_signed_draft(sid, artifact):
            raise ApiError("VALIDATION_FAILED", "只能引用指定的签收规格版本", status=422)
    elif artifact:
        raise ApiError("VALIDATION_FAILED", "新执行关联无需指定产物", status=422)
    identity = sid, str(body.workflow_run_id), body.relation, artifact
    with service.repo._write() as conn:
        service.repo._check_change_version(conn, sid, meta["state_version"])
        at = conn.execute("SELECT COALESCE(MAX(sequence),0) FROM observation_events WHERE discussion_id=?", (sid,)).fetchone()[0]
        existing = conn.execute("SELECT * FROM observation_run_links WHERE discussion_id=? AND workflow_run_id=?"
                                " AND relation=? AND artifact_id=?", identity).fetchone()
        if conn.execute("SELECT 1 FROM observation_run_links WHERE discussion_id=? AND workflow_run_id=?"
                        " AND global_project_id<>?", (sid, str(body.workflow_run_id), str(body.global_project_id))).fetchone():
            raise ApiError("REVISION_CONFLICT", "同一运行绑定的全局项目已变化", status=409)
        if body.action == "close":
            if not existing:
                raise ApiError("NOT_FOUND", "没有可关闭的执行关联", status=404)
            conn.execute("UPDATE observation_run_links SET end_at=?,closed_at=? WHERE discussion_id=? AND workflow_run_id=?"
                         " AND relation=? AND artifact_id=? AND end_at IS NULL", (at, utcnow(), *identity))
        elif not existing:
            if body.relation == "execution" and (session.status.value in {"completed", "canceled"}
                    or conn.execute("SELECT 1 FROM observation_run_links WHERE discussion_id=? AND relation='execution' AND end_at IS NULL", (sid,)).fetchone()):
                raise ApiError("REVISION_CONFLICT", "请先关闭活动执行，已结束的讨论可通过签收产物关联", status=409)
            start = at if body.relation == "execution" else None
            conn.execute("INSERT INTO observation_run_links VALUES (?,?,?,?,?,?,NULL,?,NULL)",
                         (sid, str(body.workflow_run_id), str(body.global_project_id), body.relation, artifact, start, utcnow()))
    return next(row for row in run_links(service, sid) if (row["workflow_run_id"], row["relation"], row["artifact_id"]) == identity[1:])


def event_page(service, sid, cursor, limit, *, trace=False, workflow_run_id=None):
    service.repo.load_meta(sid)
    scope = f"{sid}:{'trace' if trace else 'events'}:{workflow_run_id or 'local'}:"
    start = 0
    if cursor:
        if not cursor.startswith(scope) or not re.fullmatch(r"[0-9]{1,19}", cursor[len(scope):]):
            raise ApiError("VALIDATION_FAILED", "游标与讨论或视图不匹配", status=422)
        start = int(cursor[len(scope):])
        if start > 2**63 - 1:
            raise ApiError("VALIDATION_FAILED", "游标值超出范围", status=422)
    clauses = ["discussion_id=?", "sequence>?"]
    parameters = [sid, start]
    if trace:
        clauses.append("(event_type LIKE 'agent.%' OR event_type LIKE 'model.%')")
    if workflow_run_id:
        link = next((row for row in run_links(service, sid) if row["workflow_run_id"] == str(workflow_run_id)
                     and row["relation"] == "execution"), None)
        if not link:
            raise ApiError("NOT_FOUND", "没有此运行的执行区间。历史产物使用关联和产物接口", status=404)
        clauses.append("sequence>? AND historical=0")
        parameters.append(link["start_after"])
        # A late result keeps the execution ownership of its recorded start.
        clauses.append("""(event_type NOT IN ('model.call_result','agent.attempt_result') OR EXISTS (
            SELECT 1 FROM observation_events AS started WHERE started.discussion_id=observation_events.discussion_id
            AND started.fact_id=CASE observation_events.event_type
              WHEN 'model.call_result' THEN replace(observation_events.fact_id,'exchange/result/','exchange/started/')
              ELSE replace(observation_events.fact_id,'role_attempts/finished/','role_attempts/started/') END
            AND started.sequence>? AND started.historical=0))""")
        parameters.append(link["start_after"])
        if link["end_at"] is not None:
            clauses.append("sequence<=?")
            parameters.append(link["end_at"])
    with service.repo.connect() as conn:
        project = conn.execute("SELECT project_id FROM discussion_sessions WHERE id=?", (sid,)).fetchone()[0]
        rows = conn.execute("SELECT * FROM observation_events WHERE " + " AND ".join(clauses)
                            + " ORDER BY sequence LIMIT ?", (*parameters, limit + 1)).fetchall()
    items = [_event(sid, row) for row in rows[:limit]]
    return {"schema_version": CONTRACT, "discussion_id": sid, "project_id": project,
            "workflow_run_id": str(workflow_run_id) if workflow_run_id else None,
            "items": items, "has_more": len(rows) > limit,
            "next_cursor": scope + str(items[-1]["sequence"] if items else start)}


def snapshot(service, sid):
    session, meta = service._load(sid)
    with service.repo.connect() as conn:
        times = conn.execute("SELECT created_at,updated_at FROM discussion_sessions WHERE id=?", (sid,)).fetchone()
    return {"schema_version": CONTRACT, "discussion_id": sid, "project_id": session.project_id,
            "trace_id": hashlib.sha256(sid.encode()).hexdigest()[:32], "status": session.status.value,
            "input_version": session.input_version, "state_version": meta["state_version"],
            "round_no": session.round_no, "created_at": times["created_at"], "updated_at": times["updated_at"],
            "draft_id": session.current_draft.draft_id if session.current_draft else None,
            "links": run_links(service, sid)}


def artifacts(service, sid, draft_id=None):
    session, _ = service._load(sid)
    if not draft_id:
        signed_ids = service.repo.signed_draft_ids(sid)
        return {"items": [{"artifact_id": draft.draft_id, "draft_version": draft.version,
                            "input_version": draft.input_version, "review_id": reference(draft.review_id),
                            "signed": draft.draft_id in signed_ids} for draft in session.drafts]}
    draft = service._find_draft(session, draft_id)
    signed = service.repo.get_signed_draft(sid, draft_id)
    _, bundle, downstream = service.repo.engineering_state(sid, draft_id)
    requirements = [{"requirement_id": reference(item.requirement_id), "source_seqs": list(item.source_seqs)[:100]}
                    for item in DraftSpec.parse(draft.content).requirements]
    sources = set(draft.source_seqs) | {seq for item in requirements for seq in item["source_seqs"]}
    lineage_messages = []
    cutoff = draft.publication_seq
    messages = {message.seq: message for message in session.messages if cutoff is None or message.seq <= cutoff}
    # Traverse only edges that were actually recorded, with a bounded response.
    while sources and len(lineage_messages) < 180:
        seq = max(sources)
        sources.remove(seq)
        if seq not in messages:
            continue
        message = messages.pop(seq)
        lineage_messages.append({"message_seq": seq, "role": message.role.value, "kind": message.kind.value,
                                 "logical_task_id": reference(message.task_id), "source_seqs": list(message.source_seqs)[:100],
                                 "reply_to_seq": message.reply_to_seq})
        sources.update(set(message.source_seqs) & messages.keys())
        if message.reply_to_seq in messages:
            sources.add(message.reply_to_seq)
    patch = draft.patch_metadata or {}
    manifest = json.loads(bundle)["manifest"] if bundle else {}
    return {"artifact_id": draft.draft_id, "draft_version": draft.version, "input_version": draft.input_version,
            "parent_draft_id": draft.parent_id, "working_draft_id": draft.based_on_working_draft_id,
            "review_id": reference(draft.review_id), "signed_at": signed["confirmed_at"] if signed else None,
            "content_hash": signed["content_hash"] if signed else None,
            "bundle_id": manifest.get("bundle_id"),
            "feedback": _feedback_artifact(manifest.get("revision_feedback")),
            "requirements": requirements, "evidence": lineage_messages, "evidence_truncated": bool(sources),
            "decision": {"scorecard_id": reference(draft.scorecard_id), "chosen_option_id": reference(draft.chosen_option_id),
                         "status": "signed" if signed else "candidate", "agreement_count": len(draft.agreements),
                         "alternative_count": len(draft.alternatives), "disagreement_count": len(draft.disagreements),
                         "assumption_count": len(draft.assumptions)},
            "change": {key: reference(patch.get(key)) for key in ("change_id", "report_id", "patch_id")},
            "downstream": [{key: row[key] for key in ("project_id", "spec_revision_id", "spec_revision", "spec_hash")}
                           for row in downstream if row["status"] == "SUCCEEDED"],
            "links": [item for item in run_links(service, sid) if item["artifact_id"] == draft_id],
            "content_path": f"/api/v1/discussions/{sid}/export?draft_id={draft_id}" if signed else None}


def _feedback_artifact(feedback):
    if not feedback:
        return None
    fields = ("feedback_id", "change_id", "impact_report_id", "patch_id", "previous_draft_id",
              "previous_spec_revision_id", "source_workflow_run_id", "source_project_id")
    changes = [{"target_id": reference(item["target_id"]), "field_path": reference(item["field_path"]),
                "category": item["category"]} for item in feedback["diff"][:100]
               if reference(item["target_id"]) and item["category"] in {"added", "modified", "removed"}]
    return {**{key: reference(feedback[key]) for key in fields},
            "previous_content_hash": _data({"content_hash": feedback["previous_content_hash"]}).get("content_hash"),
            "affected_object_ids": _references(feedback["affected_object_ids"]), "diff": changes}


def _time(value):
    return datetime.fromisoformat(value) if value else None


def _seconds(start, end):
    return round((_time(end) - _time(start)).total_seconds(), 6) if start and end else None


def _wall(intervals):
    total = 0.0
    end = None
    for start, stop in sorted(intervals):
        if end is None or start >= end:
            total += (stop - start).total_seconds()
        elif stop > end:
            total += (stop - end).total_seconds()
        end = stop if end is None else max(end, stop)
    return round(total, 6) if intervals else None


def metrics(service, sid):
    session, _ = service._load(sid)
    recorded = service.repo.draft_metrics(sid)
    with service.repo.connect() as conn:
        facts = conn.execute("SELECT * FROM observation_events WHERE discussion_id=? AND event_type LIKE 'model.call_%'"
                             " ORDER BY sequence", (sid,)).fetchall()
    starts, results = {}, {}
    for fact in facts:
        item = _data(json.loads(fact["data"]))
        item["occurred_at"] = fact["occurred_at"]
        if call_id := item.get("call_id"):
            (starts if fact["event_type"] == "model.call_started" else results)[call_id] = item
    calls = starts.keys() | results.keys()
    counts = {key: [row[key] for row in results.values() if key in row] for key in USAGE_FIELDS}
    intervals = []
    for call_id, result in results.items():
        start = _time(starts.get(call_id, {}).get("occurred_at"))
        stop = _time(result["occurred_at"])
        if start and stop and start <= stop:
            intervals.append((start, stop))
    elapsed = [row["elapsed_seconds"] for row in results.values() if "elapsed_seconds" in row]
    known_costs = [Decimal(item["estimated_cost_usd"]) for item in results.values() if item.get("estimated_cost_usd")]
    observed_attempts = {(row.get("logical_task_id"), row.get("attempt_no")) for row in (*starts.values(), *results.values())
                         if row.get("logical_task_id")}
    legacy = [row for row in recorded["attempts"] if (row["logical_task_id"], row["attempt_no"]) not in observed_attempts]
    # Only include older runner aggregates, never stack them onto physical exchange subtotals.
    legacy = [row for row in legacy if row.get("mode") in {"real", "simulation"}]
    phases = {entry["stage"]: entry["created_at"] for entry in reversed(recorded["milestones"])}
    with service.repo.connect() as conn:
        messages = conn.execute("SELECT seq,role,kind,reply_to_seq,created_at FROM discussion_messages WHERE session_id=? ORDER BY seq",
                                (sid,)).fetchall()
        transfers = [json.loads(row["record"]) for row in conn.execute(
            "SELECT record FROM engineering_handoff_submissions WHERE session_id=?", (sid,))]
    questions = {row["seq"]: _time(row["created_at"]) for row in messages if row["kind"] == "clarification" and row["role"] != "user"}
    waits = {}
    for row in messages:
        if row["role"] == "user" and row["reply_to_seq"] in questions:
            waits.setdefault(row["reply_to_seq"], (_time(row["created_at"]) - questions[row["reply_to_seq"]]).total_seconds())
    issue_counts = Counter(issue.status.value for issue in session.issues.values() if issue.severity.value == "blocking")
    last_signed = (service.repo.get_handoff(sid) or {}).get("confirmed_at")
    return {
        "schema_version": CONTRACT, "discussion_id": sid,
        "model": {"observed_real_calls": len(calls), "results": len(results),
                  "failed": sum(item.get("status") == "failed" for item in results.values()),
                  "unknown": len(calls - results.keys()) + sum(item.get("status") == "unknown" for item in results.values()),
                  "retry_attempt_calls": sum((starts.get(key) or results[key]).get("attempt_no", 1) > 1 for key in calls),
                  "known_token_subtotals": {key: sum(values) if values else None for key, values in counts.items()},
                  "token_observed_calls": {key: len(values) for key, values in counts.items()},
                  "cumulative_seconds": round(sum(elapsed), 6) if elapsed else None,
                  "active_wall_seconds": _wall(intervals), "timed_intervals": len(intervals),
                  "estimated_cost_usd": str(sum(known_costs)) if known_costs else None, "priced_calls": len(known_costs),
                  "price_versions": sorted({row["price_version"] for row in results.values() if row.get("price_version")}),
                  "separate_runner_aggregates": summarize_usage(legacy)["total"]},
        "discussion": {"rounds": session.round_no,
                       "logical_agent_tasks_with_attempt": len({row["logical_task_id"] for row in recorded["attempts"]}),
                       "attempt_outcomes": dict(Counter(row["status"] for row in recorded["attempts"])),
                       "topics": len(session.agenda.items) if session.agenda else 0, "issues": len(session.issues),
                       "blocking_by_status": dict(issue_counts), "reviews": len(session.reviews),
                       "candidate_versions": len(session.drafts), "candidate_revisions": max(0, len(session.drafts) - 1),
                       "clarification_requests": len(questions), "observed_user_waits": len(waits),
                       "known_user_wait_seconds": round(sum(waits.values()), 6) if waits else None},
        "budget": {"checkpoint_charged_or_reserved_tokens": service.repo.adaptive_session_reservations(sid)},
        "delivery": {"first_input_at": phases.get("input_received"), "first_outline_at": phases.get("outline_committed"),
                     "first_candidate_frozen_at": phases.get("candidate_frozen"),
                     "last_signed_at": last_signed,
                     "input_to_outline_seconds": _seconds(phases.get("input_received"), phases.get("outline_committed")),
                     "input_to_candidate_seconds": _seconds(phases.get("input_received"), phases.get("candidate_frozen")),
                     "submission_outcomes": dict(Counter(row["status"] for row in transfers)),
                     "known_submission_seconds": {row["submission_id"]: round((_time(row["completed_at"]) -
                         _time(row["created_at"])).total_seconds(), 6) for row in transfers if row.get("completed_at")}},
    }
