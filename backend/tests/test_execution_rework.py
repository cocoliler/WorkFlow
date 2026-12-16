"""验证失败后的有界返工：尝试上限、失败证据、签名熔断与节点撤回。"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import journal, rework  # noqa: E402
from backend.execution.compiler import run_budget_limits  # noqa: E402
from backend.execution.runtime import ExecutionFailure  # noqa: E402
from backend.execution.service import ExecutionService  # noqa: E402
from backend.platform.storage import SQLiteStore  # noqa: E402


def _check(case_id, status, exit_code=0, stderr="", stdout=""):
    return {"case_id": case_id, "status": status, "exit_code": exit_code,
            "duration_ms": 1, "stderr_tail": stderr, "stdout_tail": stdout}


class AttemptLimitTest(unittest.TestCase):
    def test_default_is_group1_parity(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FLOWSTUDIO_DELIVERY_ATTEMPTS", None)
            self.assertEqual(rework.attempt_limit(), 3)

    def test_environment_is_clamped(self):
        self.assertEqual(rework.attempt_limit("1"), 1)
        self.assertEqual(rework.attempt_limit("2"), 2)
        self.assertEqual(rework.attempt_limit("9"), 3)
        self.assertEqual(rework.attempt_limit("0"), 1)
        self.assertEqual(rework.attempt_limit("abc"), 3)


class SignatureTest(unittest.TestCase):
    def test_same_failures_share_signature(self):
        first = [_check("unittest", "FAIL", 1, "FAIL: test_a (m.T)\nline 1"),
                 _check("compile", "PASS")]
        second = [_check("unittest", "FAIL", 1, "FAIL: test_a (m.T)\nline 9"),
                  _check("compile", "PASS")]
        self.assertEqual(rework.failure_signature(first), rework.failure_signature(second))

    def test_other_failing_case_changes_signature(self):
        first = [_check("unittest", "FAIL", 1, "FAIL: test_a (m.T)")]
        second = [_check("unittest", "FAIL", 1, "FAIL: test_b (m.T)")]
        self.assertNotEqual(rework.failure_signature(first), rework.failure_signature(second))

    def test_timeout_differs_from_failed_exit_code(self):
        first = [_check("entry", "FAIL", None)]
        second = [_check("entry", "FAIL", 1)]
        self.assertNotEqual(rework.failure_signature(first), rework.failure_signature(second))

    def test_all_pass_is_stable(self):
        passed = [_check("compile", "PASS"), _check("unittest", "PASS")]
        other = [_check("compile", "PASS", stderr="noise"), _check("unittest", "PASS")]
        self.assertEqual(rework.failure_signature(passed), rework.failure_signature(other))

    def test_issue_code_is_part_of_signature(self):
        checks = []
        self.assertNotEqual(rework.failure_signature(checks, [{"code": "ASSEMBLY_PATH_MISSING"}]),
                            rework.failure_signature(checks, [{"code": "ASSEMBLY_PATH_DUPLICATE"}]))


class EvidenceTest(unittest.TestCase):
    def test_only_failures_are_forwarded(self):
        checks = [_check("compile", "PASS"), _check("unittest", "FAIL", 1, "x" * 5000)]
        payload = rework.evidence(checks, [], 2)
        self.assertEqual(payload["attempt"], 2)
        self.assertEqual([item["case_id"] for item in payload["failures"]], ["unittest"])
        self.assertLessEqual(len(payload["failures"][0]["stderr_tail"]), rework.MAX_TAIL_CHARS)
        self.assertTrue(payload["failures"][0]["stderr_tail"].endswith("x"))

    def test_failure_count_is_capped(self):
        checks = [_check(f"case{index}", "FAIL", 1) for index in range(20)]
        self.assertEqual(len(rework.evidence(checks, [], 2)["failures"]), rework.MAX_FAILURES)


class DecideTest(unittest.TestCase):
    def test_passed_stops(self):
        self.assertEqual(rework.decide(passed=True, attempt=1, attempts=3, current="a", previous=None), "passed")

    def test_last_attempt_is_exhausted(self):
        self.assertEqual(rework.decide(passed=False, attempt=2, attempts=2, current="a", previous="b"),
                         "exhausted")

    def test_repeated_signature_breaks_the_loop(self):
        self.assertEqual(rework.decide(passed=False, attempt=2, attempts=3, current="a", previous="a"),
                         "stalled")

    def test_new_signature_continues(self):
        self.assertEqual(rework.decide(passed=False, attempt=1, attempts=3, current="a", previous="b"),
                         "rework")


class BudgetTest(unittest.TestCase):
    def test_attempts_scale_the_run_ceiling(self):
        budget = {"model_calls": 10, "total_tokens": 50_000}
        ir = {"nodes": [{"model_budget": budget}]}
        single, doubled = run_budget_limits(ir, 1), run_budget_limits(ir, 2)
        self.assertEqual(doubled["model_calls"], single["model_calls"] * 2)
        self.assertEqual(doubled["total_tokens"], single["total_tokens"] * 2)


IR = {
    "nodes": [{"node_id": "n1", "kind": "agent"}, {"node_id": "n2", "kind": "agent"},
              {"node_id": "h1", "kind": "human"}],
    "control_edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "h1"}],
    "data_bindings": [],
}


class ReworkLedgerTest(unittest.TestCase):
    """返工台账与节点撤回：签名必须落库，下游节点要一起重跑。"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = SQLiteStore(self.root / "execution.sqlite")
        with self.store.connect() as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.executescript((ROOT / "backend" / "execution" / "schema.sql").read_text(encoding="utf-8"))
            conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES ('run-1','n1','s1','n1','agent','SUCCEEDED')")
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES ('run-1','n2','s1','n2','agent','SUCCEEDED')")
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES ('run-1','h1','s1','h1','human','SUCCEEDED')")
            for node_id in ("n1", "n2", "h1"):
                conn.execute("INSERT INTO execution_evidence VALUES (?,?,?,?,?,?,?)",
                             (f"e-{node_id}", "run-1", node_id, "d1", f"nodes/{node_id}/f.py", "0" * 64, 1))
        self.service = ExecutionService.__new__(ExecutionService)
        self.service.store = self.store
        self.service.root = self.root
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.run = journal.require_run(conn, "p1", "run-1")

    def test_first_attempt_then_rework_then_terminal(self):
        self.assertEqual(self.service._next_attempt("run-1"), 1)
        outcome = {"signature": "sig-1", "checks": [_check("unittest", "FAIL", 1)], "issues": [],
                   "node_ids": ["n1"]}
        with self.store._write() as conn:
            self.service._settle_rework(conn, self.run, 1, "FAILED", outcome)
        self.assertEqual(self.service._next_attempt("run-1"), 2)
        self.assertEqual(self.service._previous_signature("run-1", 2), "sig-1")
        with self.store._write() as conn:
            self.service._settle_rework(conn, self.run, 2, "STALLED", outcome)
        self.assertIsNone(self.service._next_attempt("run-1"))

    def test_attempt_scope_includes_descendants_but_not_human_gates(self):
        self.assertEqual(self.service._rework_scope(IR, ["n1"]), ["n1", "n2"])
        self.assertEqual(self.service._rework_scope(IR, ["n2"]), ["n2"])

    def test_prepare_attempt_retracts_evidence_and_resets_nodes(self):
        outcome = {"signature": "sig-1", "checks": [_check("unittest", "FAIL", 1)], "issues": [],
                   "node_ids": ["n1"]}
        with self.store._write() as conn:
            self.service._settle_rework(conn, self.run, 1, "FAILED", outcome)
        failures = {}
        with mock.patch("backend.execution.service.load_checkpoint", return_value=(self.root, {})):
            failures, checkpoint = self.service._prepare_attempt(self.run, IR, 2, {})
        self.assertEqual(checkpoint, {})
        self.assertEqual(set(failures), {"n1", "n2"})
        self.assertEqual(failures["n1"]["failures"][0]["case_id"], "unittest")
        with self.store.connect() as conn:
            rows = {row["node_id"]: row["status"] for row in conn.execute(
                "SELECT node_id,status FROM execution_nodes WHERE run_id='run-1'")}
            evidence = [row["node_id"] for row in conn.execute(
                "SELECT node_id FROM execution_evidence WHERE run_id='run-1'")]
            events = [row["type"] for row in conn.execute(
                "SELECT json_extract(body_json,'$.type') AS type FROM run_events WHERE run_id='run-1'")]
        self.assertEqual(rows, {"n1": "PENDING", "n2": "PENDING", "h1": "SUCCEEDED"})
        self.assertEqual(evidence, ["h1"])
        self.assertEqual(events, ["rework.started"])

    def test_runs_attempt_ledger_is_readable(self):
        outcome = {"signature": "sig-1", "checks": [_check("unittest", "FAIL", 1)], "issues": [],
                   "node_ids": ["n1"]}
        with self.store._write() as conn:
            self.service._settle_rework(conn, self.run, 1, "FAILED", outcome)
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            rows = self.service._rework(conn, "run-1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "FAILED")
        self.assertEqual(rows[0]["signature"], "sig-1")
        self.assertEqual(rows[0]["nodes"], ["n1"])

    def test_assembly_failure_still_yields_a_signature(self):
        self.service._assemble_and_verify_strict = mock.Mock(
            side_effect=ExecutionFailure("ASSEMBLY_FAILED"))
        outcome = self.service._assemble_and_verify(self.run, {}, self.root, False)
        self.assertEqual(outcome["status"], "FAILED")
        self.assertEqual(outcome["node_ids"], [])
        self.assertEqual(len(outcome["signature"]), 64)
        # 宿主侧组装异常没有可重写节点，调用方会直接判定轮次用尽。
        self.assertFalse(any(item.get("status") == "FAIL" for item in outcome["checks"]))


if __name__ == "__main__":
    unittest.main()
