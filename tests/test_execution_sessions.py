from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from backend.execution import journal
from backend.execution.runtime import ExecutionFailure
from backend.execution.service import ExecutionService
from backend.platform.storage import SQLiteStore


ROOT = Path(__file__).parents[1]
BUDGET = {"total_tokens": 4500, "model_calls": 3, "tool_calls": 6}


@pytest.fixture
def store(tmp_path):
    store = SQLiteStore(tmp_path / "execution.sqlite")
    with store.connect() as conn:
        conn.executescript((ROOT / "backend/platform/schema.sql").read_text(encoding="utf-8"))
        conn.executescript((ROOT / "backend/execution/schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO projects(id, name, created_at) VALUES ('p', 'P', 'now')")
        conn.execute("""INSERT INTO project_spec_revisions VALUES
                     ('s', 'p', 'session', 'draft', 'review', 1, 'now', 'hash', '{}')""")
        conn.execute("INSERT INTO plan_revision_refs VALUES ('plan', 'p', 's', 'hash')")
        conn.execute("INSERT INTO execution_bindings VALUES ('b', 'p', 'plan', 'hash', 'config', ?)",
                     ('{"ir":{"source":{"workflow_revision_id":null}}}',))
        for suffix in ("one", "two"):
            conn.execute("INSERT INTO run_refs VALUES (?, 'p', 'plan')", (suffix,))
            conn.execute("""INSERT INTO execution_runs
                            (id, project_id, binding_id, plan_revision_id, idempotency_key, correlation_id,
                            status, created_at, updated_at) VALUES
                            (?, 'p', 'b', 'plan', ?, 'request', 'RUNNING', 'now', 'now')""",
                         (suffix, suffix))
            conn.execute("""INSERT INTO execution_nodes (run_id,node_id,stage_id,title,status,error_code)
                            VALUES (?, 'node', 'stage', 'title', 'RUNNING', NULL)""",
                         (suffix,))
            conn.execute("INSERT INTO execution_attempts VALUES (?, ?, 'node', ?, 'RUNNING')",
                         ("attempt-" + suffix, suffix, "root-" + suffix))
    return store


def test_run_transition_rejects_stale_and_illegal_writes_atomically(store):
    with store._write() as conn:
        initial = journal.require_run(conn, 'p', 'one')
        with pytest.raises(ExecutionFailure, match='RUN_STATE_INVALID'):
            journal.update_run(conn, initial, 'PAUSED')
        journal.update_run(conn, initial, 'FAILED', 'TEST_ERROR')
        terminal = journal.require_run(conn, 'p', 'one')
        with pytest.raises(ExecutionFailure, match='RUN_STATE_INVALID'):
            journal.update_run(conn, initial, 'SUCCEEDED')
        with pytest.raises(ExecutionFailure, match='RUN_STATE_INVALID'):
            journal.update_run(conn, terminal, 'QUEUED')
        assert terminal['seq'] == terminal['control_revision'] == 1
        assert [row['type'] for row in journal.events(conn, 'one', 0)] == ['run.failed']
        journal.update_run(conn, terminal, 'QUEUED', event_type='run.retry_requested')


def test_only_the_current_node_attempt_can_publish(store):
    with store._write() as conn:
        run = journal.require_run(conn, 'p', 'one')
        node = {'node_id': 'node'}
        attempt = {'id': 'attempt-one'}
        journal.require_active_attempt(conn, run, node, attempt)
        with pytest.raises(ExecutionFailure, match='ATTEMPT_NOT_ACTIVE'):
            journal.require_active_attempt(conn, run, node, {'id': 'attempt-two'})
        journal.update_run(conn, run, 'PAUSING')
        journal.require_active_attempt(conn, run, node, attempt)
        journal.update_run(conn, journal.require_run(conn, 'p', 'one'), 'PAUSED')
        with pytest.raises(ExecutionFailure, match='ATTEMPT_NOT_ACTIVE'):
            journal.require_active_attempt(conn, run, node, attempt)


def test_worker_dispatch_rejects_a_second_claim_until_first_returns(store, monkeypatch):
    execution = ExecutionService(store, None, None, enabled=False)
    entered, release = Event(), Event()

    def dispatch():
        entered.set()
        assert release.wait(5)
        return True

    monkeypatch.setattr(execution, '_dispatch_next', dispatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(execution._process_next)
        try:
            assert entered.wait(5)
            assert execution._process_next() is False
        finally:
            release.set()
        assert first.result(timeout=5) is True


def test_repeated_activity_receipt_is_distinguished_from_conflicting_replay(store):
    with store._write() as conn:
        run = journal.require_run(conn, 'p', 'one')
        attempt = {'id': 'attempt-one', 'agent_id': 'root-one'}
        payload = {'status': 'FAILED', 'code': 'PROCESS_EXIT_UNCONFIRMED'}
        assert not journal.repeated_completion(conn, run, attempt, 'tool.completed', 'activity', payload, 'root-one')
        journal.append(conn, run, 'tool.completed', payload, attempt=attempt, activity_id='activity')
        assert journal.repeated_completion(conn, run, attempt, 'tool.completed', 'activity', payload, 'root-one')
        with pytest.raises(ExecutionFailure, match='ACTIVITY_EVENT_CONFLICT'):
            journal.repeated_completion(conn, run, attempt, 'tool.completed', 'activity', {'status': 'SUCCEEDED'}, 'root-one')


def event(conn, event_type, *, agent="root-one", parent=None, run="one", payload=None, activity_id=None):
    run_row = journal.require_run(conn, "p", run)
    node = {"node_id": "node", "stage_id": "stage"}
    attempt = {"id": "attempt-" + run, "agent_id": "root-" + run}
    journal.agent_event(conn, run_row, node, attempt, agent_id=agent, parent_agent_id=parent,
                        event_type=event_type, payload=payload or {}, activity_id=activity_id)


def agents(conn, run="one"):
    return {item["id"]: item for item in journal.snapshot(conn, journal.require_run(conn, "p", run))["agents"]}


def test_agent_sessions_record_parent_and_usage_independently(store):
    with store._write() as conn:
        event(conn, "agent.started", payload={"profile": "lead", "budget": {"total_tokens": 8000}})
        event(conn, "agent.spawned", agent="child", parent="root-one",
              payload={"profile": "implementation", "budget": BUDGET})
        assert agents(conn)["child"]["status"] == "QUEUED"
        event(conn, "agent.started", agent="child", parent="root-one")
        event(conn, "tool.started", agent="child", parent="root-one")
        event(conn, "model.started", agent="child", parent="root-one", activity_id="call-child")
        event(conn, "model.completed", agent="child", parent="root-one", activity_id="call-child",
              payload={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150, "status": "FAILED"})
        event(conn, "model.started", activity_id="call-root")
        event(conn, "model.completed", activity_id="call-root",
              payload={"input_tokens": 50, "output_tokens": 20, "total_tokens": 70})
        event(conn, "model.completed", agent="child", parent="root-one",
              payload={"input_tokens": 9, "output_tokens": 9, "total_tokens": 999})
        event(conn, "agent.completed", agent="child", parent="root-one")
        event(conn, "agent.joined", agent="child", parent="root-one")
        event(conn, "agent.completed")

    with store.connect() as reopened:
        sessions = agents(reopened)
        assert sessions["root-one"]["usage"]["total_tokens"] == 70
        child = sessions["child"]
        assert child["status"] == "SUCCEEDED" and child["budget"] == BUDGET
        assert child["parent_agent_id"] == "root-one"
        assert child["usage"] == {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150,
                                  "model_calls": 1, "tool_calls": 1, "unknown_model_calls": 1}
        recorded = journal.events(reopened, "one", 0)
        assert [row["seq"] for row in recorded] == list(range(1, len(recorded) + 1))
        child_reply = next(row for row in recorded if row["type"] == "model.completed"
                           and row["activity_id"] == "call-child")
        assert child_reply["agent_id"] == "child" and child_reply["parent_agent_id"] == "root-one"
        assert child_reply["attempt_id"] == "attempt-one"


def test_rejects_cross_run_and_wrong_parent_events_without_advancing_cursor(store):
    with store._write() as conn:
        event(conn, "agent.started", payload={"profile": "lead", "budget": BUDGET})
        event(conn, "agent.started", agent="root-two", run="two", payload={"profile": "lead", "budget": BUDGET})
        for run, parent in (("one", "root-two"), ("two", "root-one")):
            with pytest.raises(ExecutionFailure, match="AGENT_SESSION_SCOPE_INVALID"):
                event(conn, "agent.spawned", agent="intruder", parent=parent, run=run,
                      payload={"profile": "implementation", "budget": BUDGET})
        event(conn, "agent.spawned", agent="child", parent="root-one",
              payload={"profile": "implementation", "budget": BUDGET})
        with pytest.raises(ExecutionFailure, match="AGENT_SESSION_SCOPE_INVALID"):
            event(conn, "agent.started", agent="child", parent="root-two")
        assert agents(conn, run="two").keys() == {"root-two"}
        assert len(journal.events(conn, "one", 0)) == 2
        assert len(journal.events(conn, "two", 0)) == 1


def test_recovery_closes_running_and_queued_children_but_keeps_finished_child(store):
    with store._write() as conn:
        event(conn, "agent.started", payload={"profile": "lead", "budget": BUDGET})
        for child in ("first", "second", "third"):
            event(conn, "agent.spawned", agent=child, parent="root-one",
                  payload={"profile": "review", "budget": BUDGET})
        for child in ("first", "second"):
            event(conn, "agent.started", agent=child, parent="root-one")
        event(conn, "agent.completed", agent="first", parent="root-one")
        journal.mark_unfinished(conn, journal.require_run(conn, "p", "one"),
                                "INTERRUPTED", "PROCESS_RESTARTED")
        journal.mark_unfinished(conn, journal.require_run(conn, "p", "two"), "FAILED", "TEST_ERROR")

    with store.connect() as conn:
        sessions = agents(conn)
        assert sessions["first"]["status"] == "SUCCEEDED"
        for child in ("root-one", "second", "third"):
            assert sessions[child]["status"] == "INTERRUPTED"
            assert sessions[child]["error_code"] == "PROCESS_RESTARTED"
        assert [(row["agent_id"], row["parent_agent_id"]) for row in journal.events(conn, "one", 0)
                if row["type"] == "agent.interrupted"] == [
                    ("second", "root-one"), ("third", "root-one"), ("root-one", None),
                ]
        assert "agent.failed" in {row["type"] for row in journal.events(conn, "two", 0)}
        assert agents(conn, "two") == {}


def test_root_identity_must_match_the_stored_attempt_and_cancel_is_idempotent(store):
    with store._write() as conn:
        run = journal.require_run(conn, "p", "one")
        node = {"node_id": "node", "stage_id": "stage"}
        forged = {"id": "attempt-one", "agent_id": "spoofed-root"}
        with pytest.raises(ExecutionFailure, match="AGENT_SESSION_SCOPE_INVALID"):
            journal.agent_event(conn, run, node, forged, agent_id="spoofed-root", parent_agent_id=None,
                                event_type="agent.started", payload={"profile": "lead", "budget": BUDGET})
        assert agents(conn) == {} and journal.events(conn, "one", 0) == []

        event(conn, "agent.started", payload={"profile": "lead", "budget": BUDGET})
        event(conn, "agent.spawned", agent="queued", parent="root-one",
              payload={"profile": "review", "budget": BUDGET})
        with pytest.raises(ExecutionFailure, match="AGENT_CHILDREN_ACTIVE"):
            event(conn, "agent.completed")
        canceled = {"code": "EXECUTION_CANCELED"}
        event(conn, "agent.canceled", agent="queued", parent="root-one", payload=canceled)
        event(conn, "agent.canceled", agent="queued", parent="root-one", payload=canceled)
        journal.mark_unfinished(conn, journal.require_run(conn, "p", "one"),
                                "INTERRUPTED", "EXECUTION_CANCELED")

    with store.connect() as conn:
        statuses = {sid: item["status"] for sid, item in agents(conn).items()}
        assert statuses == {"root-one": "CANCELED", "queued": "CANCELED"}
        events = journal.events(conn, "one", 0)
        assert [row["agent_id"] for row in events if row["type"] == "agent.canceled"] == ["queued", "root-one"]
