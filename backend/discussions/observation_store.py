"""Append-only delivery index over committed Design Room facts."""

import json
import os

from backend.roles.model_observation import observe_provider


def _json(**fields):
    return "json_object(" + ",".join(f"'{key}',{value}" for key, value in fields.items()) + ")"


def _path(field, path):
    return f"json_extract({field}, '{path}')"


NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"

# These expressions are static SQL. Only listed fields enter the delivery index.
_SOURCES = (
    ("discussion_sessions", "created", "id", "'discussion.created'", "id", "created_at",
     _json(input_version="1"), None),
    ("discussion_messages", "posted", "session_id", """CASE kind
        WHEN 'user_input' THEN CASE WHEN EXISTS (
          SELECT 1 FROM discussion_messages AS prompt WHERE prompt.session_id=observed.session_id
            AND prompt.seq=observed.reply_to_seq AND prompt.kind='clarification'
        ) THEN 'user.clarification_answered' ELSE 'user.input_recorded' END
        WHEN 'agenda' THEN 'design.agenda_recorded'
        WHEN 'clarification' THEN CASE role WHEN 'user' THEN 'user.clarification_answered' ELSE 'design.clarification_requested' END
        WHEN 'challenge' THEN 'design.challenge_recorded' WHEN 'response' THEN 'design.response_recorded'
        WHEN 'statement' THEN 'design.analysis_recorded'
        WHEN 'integration' THEN CASE WHEN json_array_length(analysis,'$.agreements') > 0
          THEN 'design.consensus_recorded' ELSE 'design.integration_recorded' END
        WHEN 'stance' THEN 'design.stance_recorded' WHEN 'decision' THEN 'design.decision_recorded'
        ELSE 'discussion.message_recorded' END""",
     "seq", "created_at", _json(message_seq="seq", input_version="input_version", round_no="round_no",
                                role="role", logical_task_id="task_id", topic_id="topic_id", reply_to_seq="reply_to_seq",
                                source_seqs="json(source_seqs)", issue_ids="json(issue_ids)"), None),
    ("discussion_events", "action", "session_id", """CASE
        WHEN action='engineering_bundle_frozen' THEN 'handoff.bundle_frozen'
        WHEN action='engineering_submission_created' THEN 'handoff.submission_created'
        WHEN action='engineering_submission_finished' THEN 'handoff.submission_result'
        WHEN action='apply_spec_patch' AND decision_code='ok' THEN 'spec.patch_applied'
        ELSE 'discussion.command_recorded' END""",
     "id", "created_at", _json(action="action", status="decision_code", draft_id=_path("payload", "$.draft_id"),
                              review_id=_path("payload", "$.review_id"), bundle_id=_path("payload", "$.bundle_id"),
                              submission_id=_path("payload", "$.submission_id"), patch_id=_path("payload", "$.patch_id"),
                              change_id="COALESCE(" + _path("payload", "$.patch_change_id") + "," + _path("payload", "$.change_id") + ")",
                              report_id=_path("payload", "$.report_id"),
                              spec_revision_id=_path("payload", "$.spec_revision_id"),
                              error_code=_path("payload", "$.error_code"), content_hash=_path("payload", "$.content_hash")), None),
    ("discussion_milestones", "milestone", "session_id", """CASE stage
        WHEN 'outline_committed' THEN 'spec.outline_published' WHEN 'outline_revised' THEN 'spec.outline_revised'
        ELSE 'discussion.milestone_recorded' END""",
     "stage || ':' || subject", "created_at", _json(stage="stage", subject="subject", input_version="input_version",
                                                    round_no="round_no"), None),
    ("draft_revisions", "frozen", "session_id", "'spec.candidate_frozen'", "id", "created_at",
     _json(draft_id="id", parent_draft_id="parent_id", draft_version="version", input_version="input_version"), None),
    ("review_results", "completed", "session_id", "'spec.review_completed'", "id", "created_at",
     _json(review_id="id", draft_id="draft_id", input_version="input_version", status="verdict",
           blocking_count="(SELECT count(*) FROM json_each(findings) WHERE json_extract(value,'$.severity')='blocking')"), None),
    ("spec_handoff_versions", "signed", "session_id", "'spec.signed'", "draft_id", "confirmed_at",
     _json(draft_id="draft_id", review_id="review_id", input_version="input_version", content_hash="content_hash"), None),
    ("change_requests", "created", "session_id", "'spec.change_proposed'", "change_id", _path("record", "$.history[0].at"),
     _json(change_id="change_id", draft_id=_path("record", "$.base_draft_id"),
           input_version=_path("record", "$.input_version"), status="status"), None),
    ("impact_reports", "assessed", "session_id", "'spec.impact_assessed'", "report_id", _path("record", "$.created_at"),
     _json(report_id="report_id", change_id="change_id", draft_id=_path("record", "$.base_draft_id"),
           input_version=_path("record", "$.input_version"), status=_path("record", "$.analysis_status"),
           error_code=_path("record", "$.error_code")), None),
    ("spec_patches", "previewed", "session_id", "'spec.patch_previewed'", "patch_id", _path("record", "$.created_at"),
     _json(patch_id="patch_id", change_id="change_id", draft_id=_path("record", "$.base_draft_id"),
           input_version=_path("record", "$.input_version")), None),
    ("spec_gap_reports", "checked", "session_id", "'spec.gaps_checked'", "report_id", _path("record", "$.report.created_at"),
     _json(report_id="report_id", draft_id=_path("record", "$.report.draft_id"),
           input_version=_path("record", "$.report.input_version"), content_hash=_path("record", "$.report.content_hash"),
           status=_path("record", "$.report.progress"), model_calls=_path("record", "$.report.model_calls")), None),
)

_ATTEMPT = dict(attempt_id="id", logical_task_id="logical_task_id", attempt_no="attempt_no",
                input_version="input_version", role="role", task_kind="task_kind")
_START = _json(**_ATTEMPT, status="'RUNNING'")
_FINISH = _json(**_ATTEMPT, status="status", started_at="started_at", elapsed_seconds="elapsed_seconds",
                execution_mode=_path("call_metrics", "$.mode"), error_code=_path("error", "$.code"),
                model=_path("call_metrics", "$.model"))


def _insert(table, phase, discussion, kind, key, time, data, historical, *, columns=()):
    # For triggers the source row is NEW. History uses the actual persisted rows.
    source = table if historical else "(SELECT " + ", ".join(f'NEW."{column}" AS "{column}"' for column in columns) + ")"
    return (f"INSERT OR IGNORE INTO observation_events(discussion_id,fact_id,event_type,occurred_at,recorded_at,data,historical)"
            f" SELECT {discussion},'{table}/{phase}/' || ({key}),{kind},{time},{NOW},{data},{int(historical)} FROM {source} AS observed")


def _trigger(conn, table, phase, operation, statement, when=None):
    predicate = f" WHEN {when}" if when else ""
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS observe_{table}_{phase} AFTER {operation} ON {table}"
                 f"{predicate} BEGIN {statement}; END")


def install_observation(conn):
    observed = {item[0] for item in _SOURCES} | {"role_attempts"}
    columns = {table: tuple(row["name"] for row in conn.execute(f"PRAGMA table_info({table})")) for table in observed}
    first_install = not conn.execute("SELECT 1 FROM schema_migrations WHERE version=3").fetchone()
    for table, phase, discussion, kind, key, time, data, _ in _SOURCES:
        args = table, phase, discussion, kind, key, time, data
        if first_install:
            conn.execute(_insert(*args, True))
        _trigger(conn, table, phase, "INSERT", _insert(*args, False, columns=columns[table]))

    for phase, kind, time, data in (
        ("started", "agent.attempt_started", "started_at", _START),
        ("finished", "agent.attempt_result", "finished_at", _FINISH),
    ):
        event = ("CASE WHEN attempt_no>1 THEN 'agent.attempt_retry_started' ELSE 'agent.attempt_started' END"
                 if phase == "started" else f"'{kind}'")
        args = "role_attempts", phase, "session_id", event, "id", time, data
        if first_install:
            historical_args = args if phase == "finished" else (
                "role_attempts", phase, "session_id", "'agent.attempt_recorded'", "id", time,
                _json(**_ATTEMPT, status="status"))
            conn.execute(_insert(*historical_args, True) + f" WHERE {time} IS NOT NULL")
        if phase == "started":
            _trigger(conn, "role_attempts", phase, "INSERT", _insert(*args, False, columns=columns["role_attempts"]),
                     "NEW.status='RUNNING' AND NEW.started_at IS NOT NULL")
            _trigger(conn, "role_attempts", "promoted", "UPDATE", _insert(*args, False, columns=columns["role_attempts"]),
                     "OLD.status='QUEUED' AND NEW.status='RUNNING'")
        else:
            _trigger(conn, "role_attempts", phase, "UPDATE", _insert(*args, False, columns=columns["role_attempts"]),
                     "NEW.finished_at IS NOT NULL AND OLD.finished_at IS NULL")
    _trigger(conn, "role_attempts", "correction", "UPDATE",
             _insert("role_attempts", "correction", "session_id", "'agent.attempt_status_corrected'",
                     "id || ':' || status || ':' || COALESCE(" + _path("error", "$.code") + ",'')",
                     NOW, _FINISH, False, columns=columns["role_attempts"]),
             "OLD.finished_at IS NOT NULL AND (OLD.status IS NOT NEW.status"
             " OR json_extract(OLD.error,'$.code') IS NOT json_extract(NEW.error,'$.code'))")

    transitions = (
        ("discussion_sessions", "status", "id", "state_version", "updated_at", "status",
         "CASE WHEN status='discussing' AND OLD.status='clarifying' AND OLD.round_no=0 THEN 'discussion.started'"
         " WHEN OLD.status='paused' AND status NOT IN ('canceled','completed') THEN 'discussion.resumed'"
         " WHEN status IN ('paused','canceled','completed') THEN 'discussion.' || status ELSE 'discussion.state_changed' END",
         _json(status="status", input_version="input_version", round_no="round_no", draft_id="active_draft_id")),
        ("impact_reports", "resolved", "session_id", "report_id", _path("record", "$.resolved_at"),
         _path("record", "$.analysis_status"), "'spec.impact_resolved'",
         _json(report_id="report_id", change_id="change_id", status=_path("record", "$.analysis_status"))),
        ("change_requests", "state", "session_id", "change_id || ':' || status", _path("record", "$.history[#-1].at"),
         "status", "'spec.change_state'", _json(change_id="change_id", status="status")),
        ("change_executions", "state", "session_id", "change_id || ':' || COALESCE("
         + _path("record", "$.ledger[#-1].at") + "," + NOW + ") || ':' || status",
         _path("record", "$.ledger[#-1].at"), "status", "'spec.change_execution_state'",
         _json(change_id="change_id", execution_id=_path("record", "$.plan_id"), status="status")),
    )
    for table, phase, discussion, key, time, field, kind, data in transitions:
        fields = tuple(row["name"] for row in conn.execute(f"PRAGMA table_info({table})"))
        condition = ("OLD.status IS NOT NEW.status" if field == "status" else
                     "json_extract(OLD.record,'$.analysis_status') IS NOT json_extract(NEW.record,'$.analysis_status')")
        _trigger(conn, table, phase, "UPDATE", _insert(table, phase, discussion, kind, key,
                 f"COALESCE({time},{NOW})", data, False, columns=fields), condition)
    _install_engine_deltas(conn)
    _install_feedback(conn)
    conn.execute(f"INSERT OR IGNORE INTO schema_migrations VALUES (3,{NOW})")


def _install_feedback(conn):
    fields = tuple(row["name"] for row in conn.execute("PRAGMA table_info(execution_feedback)"))
    data = _json(feedback_id="feedback_id", draft_id="base_draft_id", change_id="change_id", status="status",
                 workflow_run_id=_path("payload", "$.workflow_run_id"),
                 spec_revision_id="COALESCE(" + _path("verification", "$.source_spec_revision_id") + ","
                 + _path("payload", "$.source_spec_revision_id") + ")",
                 validation_run_id=_path("verification", "$.workflow_run_id"))
    at = _path("history", "$[#-1].at")
    for phase, op, kind, key, condition in (
        ("intake", "INSERT", "'feedback.' || status", "feedback_id", "NEW.status<>'pending'"),
        ("received", "INSERT", "'feedback.received'", "feedback_id", None),
        ("decision", "UPDATE", "CASE status WHEN 'linked' THEN 'feedback.change_created' ELSE 'feedback.' || status END",
         "feedback_id || ':' || revision", "NEW.revision<>OLD.revision"),
        ("accepted", "UPDATE", "'feedback.accepted'", "feedback_id", "NEW.status='linked' AND OLD.status<>'linked'"),
    ):
        _trigger(conn, "execution_feedback", phase, op,
                 _insert("execution_feedback", phase, "session_id", kind, key, at, data, False, columns=fields), condition)
    for event, table, op, key, match, condition, occurred_at, details in (
        ("impact_analyzed", "impact_reports", "INSERT", "NEW.report_id", "f.change_id=NEW.change_id",
         "json_extract(NEW.record,'$.analysis_status') IN ('ready','needs_clarification')",
         _path("NEW.record", "$.created_at"), dict(report_id="NEW.report_id")),
        ("resolution_proposed", "spec_patches", "INSERT", "NEW.patch_id", "f.change_id=NEW.change_id",
         "NEW.patch_id IS NOT NULL",
         _path("NEW.record", "$.created_at"), dict(patch_id="NEW.patch_id")),
        ("spec_revised", "spec_patches", "UPDATE", "NEW.patch_id", "f.change_id=NEW.change_id",
         "json_extract(OLD.record,'$.status')='previewed' AND json_extract(NEW.record,'$.status')='applied'",
         NOW, dict(patch_id="NEW.patch_id", result_draft_id=_path("NEW.record", "$.result_draft_id"))),
        ("spec_signed", "spec_handoff_versions", "INSERT", "NEW.draft_id", "EXISTS (SELECT 1 FROM spec_patches p"
         " WHERE p.session_id=NEW.session_id AND p.change_id=f.change_id"
         " AND json_extract(p.record,'$.result_draft_id')=NEW.draft_id AND json_extract(p.record,'$.status')='applied')",
         "NEW.content_hash IS NOT NULL", "NEW.confirmed_at", dict(result_draft_id="NEW.draft_id",
                                                                  content_hash="NEW.content_hash", review_id="NEW.review_id")),
        ("handoff_completed", "engineering_handoff_submissions", "UPDATE", "NEW.submission_id",
         "EXISTS (SELECT 1 FROM spec_patches p WHERE p.session_id=NEW.session_id AND p.change_id=f.change_id"
         " AND json_extract(p.record,'$.result_draft_id')=NEW.draft_id AND json_extract(p.record,'$.status')='applied')",
         "json_extract(NEW.record,'$.status')='SUCCEEDED' AND json_extract(OLD.record,'$.status')<>'SUCCEEDED'",
         _path("NEW.record", "$.completed_at"), dict(result_draft_id="NEW.draft_id", submission_id="NEW.submission_id",
                                                     spec_revision_id=_path("NEW.record", "$.spec_revision_id"))),
    ):
        metadata = _json(feedback_id="f.feedback_id", change_id="f.change_id", draft_id="f.base_draft_id",
                         workflow_run_id=_path("f.payload", "$.workflow_run_id"), **details)
        statement = f"""INSERT OR IGNORE INTO observation_events
          (discussion_id,fact_id,event_type,occurred_at,recorded_at,data,historical)
          SELECT NEW.session_id,'feedback/{event}/' || ({key}),'feedback.{event}',{occurred_at},{NOW},{metadata},0
          FROM execution_feedback f WHERE f.session_id=NEW.session_id AND ({match})"""
        _trigger(conn, table, f"feedback_{event}", op, statement, condition)


def _install_engine_deltas(conn):
    # Compare the existing engine snapshots in the same state CAS transaction.
    for field, kind, gate, suffix, data in (
        ("tasks", "agent.task_dispatched", "prior.key IS NULL", "''",
         _json(logical_task_id=_path("current.value", "$.task_id"), role=_path("current.value", "$.role"),
               task_kind=_path("current.value", "$.kind"), input_version="NEW.input_version")),
        ("issues", "design.issue_changed", "prior.key IS NULL OR json_extract(prior.value,'$.status') IS NOT json_extract(current.value,'$.status')",
         "':' || NEW.state_version", _json(issue_id="current.key", status=_path("current.value", "$.status"),
                                           severity=_path("current.value", "$.severity"), input_version="NEW.input_version",
                                           message_seq=_path("current.value", "$.closed_by_seq"))),
        ("scorecards", "design.options_scored", "prior.key IS NULL", "''",
         _json(scorecard_id=_path("current.value", "$.scorecard_id"), input_version="NEW.input_version")),
    ):
        statement = f"""INSERT OR IGNORE INTO observation_events
          (discussion_id,fact_id,event_type,occurred_at,recorded_at,data,historical)
          SELECT NEW.id, 'engine/{field}/' || current.key || ({suffix}), '{kind}', NEW.updated_at, {NOW}, {data},0
          FROM json_each(NEW.session_state,'$.data.{field}') AS current
          LEFT JOIN json_each(OLD.session_state,'$.data.{field}') AS prior ON prior.key=current.key
          WHERE {gate}"""
        _trigger(conn, "discussion_sessions", field, "UPDATE OF session_state", statement)
    _trigger(conn, "discussion_sessions", "task_release", "UPDATE OF session_state", f"""
        INSERT OR IGNORE INTO observation_events
        (discussion_id,fact_id,event_type,occurred_at,recorded_at,data,historical)
        SELECT NEW.id,'engine/task_release/' || prior.key,'agent.task_released',NEW.updated_at,{NOW},
          json_object('logical_task_id',prior.key,'input_version',OLD.input_version,'status',
            CASE WHEN NEW.status='canceled' THEN 'canceled' WHEN NEW.input_version<>OLD.input_version
                 THEN 'superseded' ELSE 'released' END),0
        FROM json_each(OLD.session_state,'$.data.tasks') AS prior
        LEFT JOIN json_each(NEW.session_state,'$.data.tasks') AS current ON current.key=prior.key
        WHERE current.key IS NULL
    """)


def append_exchange(repo, discussion_id, call_id, phase, occurred_at, data):
    if os.getenv("DISCUSSION_OBSERVABILITY", "on") == "off":
        return
    with repo._write() as conn:
        conn.execute(
            f"INSERT OR IGNORE INTO observation_events"
            f"(discussion_id,fact_id,event_type,occurred_at,recorded_at,data,historical) VALUES (?,?,?,?,{NOW},?,0)",
            (discussion_id, f"exchange/{phase}/{call_id}", f"model.call_{phase}", occurred_at, json.dumps(data)),
        )


def provider_context(repo, discussion_id, *, price_book=None, **references):
    def write(call_id, phase, at, data):
        if phase == "result" and price_book:
            data["price_version"] = price_book.version
            data["estimated_cost_usd"] = price_book.estimate(data["model"], data)
        append_exchange(repo, discussion_id, call_id, phase, at, data)

    return observe_provider(write, **references)
