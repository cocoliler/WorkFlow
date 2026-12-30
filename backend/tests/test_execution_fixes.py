"""并行批次交叉校验、并发上限解析与交付清单真实状态。"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.discussions.errors import ApiError  # noqa: E402
from backend.execution import model  # noqa: E402
from backend.execution.compiler import (DEEPSEEK_BUDGET, DELEGATION_BUDGET, MODEL_CALLS_PER_EXTRA_OUTPUT,  # noqa: E402
                                        TOKENS_PER_EXTRA_OUTPUT, TOKENS_PER_INPUT_ARTIFACT, TOKENS_PER_MODEL_CALL,
                                        TOOL_CALLS_PER_EXTRA_OUTPUT, derive_batches, granularity_issues,
                                        node_budget, run_budget_limits, verify_parallel_batches)
from backend.execution import journal  # noqa: E402
from backend.execution.delivery_manifest import case_results, create  # noqa: E402
from backend.execution.graph_runner import MAX_PARALLEL_NODES, parallel_limit  # noqa: E402
from backend.execution.runtime import ExecutionFailure  # noqa: E402
from backend.execution.delegation import (CHILD_MAX_TOKENS, CHILD_MIN_TOKENS, CHILD_TOKENS_PER_CALL,  # noqa: E402
                                          Budget, _child_tokens)
from backend.execution.real_runtime import (  # noqa: E402
    BYTES_PER_TOKEN, CONTEXT_LIMIT_TOKENS, MAX_ARTIFACT_BYTES, MAX_CONTEXT_BYTES, _charge_unknown,
    _compact_context, _context_tokens, _output_token_cap, _over_context_limit, _run_tool, _run_turns)
from backend.execution.model import ModelReply, ToolCall  # noqa: E402
from backend.execution.service import ExecutionService, _checklist  # noqa: E402
from backend.platform.storage import SQLiteStore  # noqa: E402


def dependencies(edges):
    graph = {task_id: [] for task_id in {node for edge in edges for node in edge}}
    for parent, child in edges:
        graph[child].append(parent)
    return {task_id: sorted(parents) for task_id, parents in graph.items()}


class DeriveBatchesTest(unittest.TestCase):
    def test_matches_planning_frontier_semantics(self):
        deps = dependencies([("T1", "T2"), ("T1", "T3"), ("T2", "T4"), ("T3", "T4")])
        self.assertEqual(derive_batches(deps), [["T1"], ["T2", "T3"], ["T4"]])

    def test_independent_tasks_share_one_batch(self):
        self.assertEqual(derive_batches({"A": [], "B": [], "C": []}), [["A", "B", "C"]])

    def test_cycle_is_reported(self):
        with self.assertRaises(ApiError) as caught:
            derive_batches({"A": ["B"], "B": ["A"]})
        self.assertEqual(caught.exception.code, "INVALID_EXECUTION_GRAPH")

    def test_unknown_dependency_is_reported(self):
        with self.assertRaises(ApiError):
            derive_batches({"A": ["missing"]})


class VerifyParallelBatchesTest(unittest.TestCase):
    def test_matching_batches_pass(self):
        deps = dependencies([("T1", "T2"), ("T1", "T3")])
        verify_parallel_batches([["T1"], ["T2", "T3"]], deps)

    def test_order_inside_batch_does_not_matter(self):
        deps = dependencies([("T1", "T2"), ("T1", "T3")])
        verify_parallel_batches([["T1"], ["T3", "T2"]], deps)

    def test_declared_drift_is_rejected(self):
        deps = dependencies([("T1", "T2"), ("T1", "T3")])
        with self.assertRaises(ApiError) as caught:
            verify_parallel_batches([["T1", "T2"], ["T3"]], deps)
        self.assertEqual(caught.exception.code, "EXECUTION_BATCH_MISMATCH")
        self.assertEqual(caught.exception.status, 409)

    def test_missing_declaration_is_ignored(self):
        verify_parallel_batches([], dependencies([("T1", "T2")]))


class ParallelLimitTest(unittest.TestCase):
    def test_absent_declaration_is_serial(self):
        self.assertEqual(parallel_limit({"source": {}}), 1)

    def test_numeric_declaration_is_honoured_beyond_two(self):
        self.assertEqual(parallel_limit({"source": {}, "max_parallel": 4}), 4)

    def test_declaration_is_capped(self):
        self.assertEqual(parallel_limit({"source": {}, "max_parallel": 99}), MAX_PARALLEL_NODES)

    def test_boolean_and_invalid_values_fall_back_to_serial(self):
        self.assertEqual(parallel_limit({"source": {}, "max_parallel": True}), 1)
        self.assertEqual(parallel_limit({"source": {}, "max_parallel": "4"}), 1)
        self.assertEqual(parallel_limit({"source": {}, "max_parallel": 0}), 1)

    def test_explicit_workflow_keeps_two_way_parallelism(self):
        self.assertEqual(parallel_limit({"source": {"workflow_revision_id": "wf"}}), 2)


class CaseResultsTest(unittest.TestCase):
    profile = {"cases": [{"id": "C1", "requirement_ids": ["R1"]},
                         {"id": "C2", "requirement_ids": ["R2"]}]}

    def test_recorded_pass_is_pass(self):
        rows = case_results(self.profile, {"cases": [{"case_id": "C1", "steps": 2, "status": "PASS"}]})
        self.assertEqual([row["status"] for row in rows], ["PASS", "NOT_RUN"])
        self.assertEqual(rows[0]["steps"], 2)

    def test_recorded_failure_never_reports_pass(self):
        rows = case_results(self.profile, {"cases": [
            {"case_id": "C1", "steps": 2, "status": "FAIL", "failure": {"code": "VALUE_MISMATCH"}},
            {"case_id": "C2", "steps": 1, "status": "PASS"},
        ]})
        self.assertEqual([row["status"] for row in rows], ["FAIL", "PASS"])
        self.assertEqual(rows[0]["failure"], {"code": "VALUE_MISMATCH"})

    def test_missing_record_is_not_run(self):
        rows = case_results(self.profile, {})
        self.assertEqual({row["status"] for row in rows}, {"NOT_RUN"})
        self.assertTrue(all(row["failure"] is None for row in rows))


class SSEStreamLimitTest(unittest.IsolatedAsyncioTestCase):
    """流式字节上限必须容纳完整输出预算的 SSE 分块开销。"""

    class _Response:
        def __init__(self, payload):
            self.payload = payload

        async def aiter_bytes(self):
            yield self.payload

    async def test_stream_above_one_megabyte_is_accepted(self):
        payload = b"data: " + b"x" * (2 * 1024 * 1024) + b"\n\n"
        self.assertEqual(len([chunk async for chunk in model._sse_data(self._Response(payload))]), 1)

    async def test_stream_over_limit_is_rejected(self):
        original = model._MAX_STREAM_BYTES
        model._MAX_STREAM_BYTES = 1024
        self.addCleanup(setattr, model, "_MAX_STREAM_BYTES", original)
        with self.assertRaises(ExecutionFailure) as caught:
            [chunk async for chunk in model._sse_data(self._Response(b"data: " + b"x" * 2048 + b"\n\n"))]
        self.assertEqual(caught.exception.code, "MODEL_RESPONSE_TOO_LARGE")


class CandidateSizeRecoveryTest(unittest.TestCase):
    """超限写入是可修复的模型错误，应作为工具结果回传而不是终止节点。"""

    def test_oversized_candidate_is_returned_to_model(self):
        from types import SimpleNamespace

        class Tools:
            deliverables = {"D1"}
            candidates = {}
            secret = ""

            @staticmethod
            def write_candidate(**_kwargs):
                raise ExecutionFailure("CANDIDATE_SIZE_INVALID")

        call = SimpleNamespace(id="c1", name="write_candidate",
                               arguments={"deliverable_id": "D1", "expected_sha256": None, "content": "x"})
        result = _run_tool(Tools(), call, lambda *args, **kwargs: None, lambda: None,
                           {"write_candidate": Tools.write_candidate},
                           {"write_candidate": {"deliverable_id", "expected_sha256", "content"}})
        self.assertEqual(result["code"], "CANDIDATE_SIZE_INVALID")
        self.assertEqual(result["max_bytes"], MAX_ARTIFACT_BYTES)


class ToolArgumentRecoveryTest(unittest.TestCase):
    """模型写错工具参数时应拿到纠正信息继续，而不是让整个节点失败。"""

    class Tools:
        deliverables = {"D1"}
        candidates = {}
        secret = ""

    @staticmethod
    def _explode(**_kwargs):
        raise AssertionError("参数错误时不应调用宿主工具")

    @staticmethod
    def _call(name, arguments):
        from types import SimpleNamespace
        return SimpleNamespace(id="c1", name=name, arguments=arguments)

    def test_wrong_argument_keys_are_reported(self):
        result = _run_tool(self.Tools(), self._call("read_content", {"deliverable_id": "D1"}),
                           lambda *args, **kwargs: None, lambda: None,
                           {"read_content": self._explode}, {"read_content": {"id"}})
        self.assertEqual(result["code"], "TOOL_ARGUMENTS_INVALID")
        self.assertEqual(result["expected"], ["id"])
        self.assertEqual(result["received"], ["deliverable_id"])

    def test_unknown_tool_lists_available_names(self):
        result = _run_tool(self.Tools(), self._call("read_file", {}),
                           lambda *args, **kwargs: None, lambda: None,
                           {"read_content": self._explode}, {"read_content": {"id"}})
        self.assertEqual(result["code"], "TOOL_UNKNOWN")
        self.assertEqual(result["available"], ["read_content"])

    def test_delegation_failure_carries_guidance(self):
        def spawn(**_kwargs):
            raise ExecutionFailure("DELEGATION_TEXT_INVALID")

        result = _run_tool(self.Tools(), self._call("spawn_agent", {"profile": "implementation"}),
                           lambda *args, **kwargs: None, lambda: None,
                           {"spawn_agent": spawn}, {"spawn_agent": {"profile"}})
        self.assertEqual(result["code"], "DELEGATION_TEXT_INVALID")
        self.assertIn("4000", result["message"])

    def test_missing_read_target_lists_available_ids(self):
        from types import SimpleNamespace

        def read(**_kwargs):
            raise ExecutionFailure("READ_TARGET_NOT_FOUND")

        tools = SimpleNamespace(inputs={"i1": object()}, candidates={"D9": object()},
                                deliverables={"D1"}, secret="")
        result = _run_tool(tools, self._call("read_content", {"source_kind": "candidate", "id": "D2"}),
                           lambda *args, **kwargs: None, lambda: None,
                           {"read_content": read}, {"read_content": {"source_kind", "id"}})
        self.assertEqual(result["code"], "READ_TARGET_NOT_FOUND")
        self.assertEqual(result["available_inputs"], ["i1"])
        self.assertEqual(result["available_candidates"], ["D9"])

    def test_denied_call_is_rejected_recoverably(self):
        def write(**_kwargs):
            raise ExecutionFailure("TOOL_CALL_DENIED")

        result = _run_tool(self.Tools(), self._call(
            "write_candidate", {"deliverable_id": "D1", "expected_sha256": None, "content": "x"}),
            lambda *args, **kwargs: None, lambda: None,
            {"write_candidate": write}, {"write_candidate": {"deliverable_id", "expected_sha256", "content"}})
        self.assertEqual(result["code"], "TOOL_CALL_REJECTED")
        self.assertEqual(result["available_outputs"], ["D1"])


class NodeBudgetTest(unittest.TestCase):
    """节点预算必须随产物数量派生，否则多产物任务必然撞调用上限。"""

    def test_single_output_uses_base_budget(self):
        self.assertEqual(node_budget(1), DEEPSEEK_BUDGET)
        self.assertEqual(node_budget(1)["token_budget_mode"], "soft")
        self.assertEqual(node_budget(1, allow_delegation=True), DELEGATION_BUDGET)

    def test_extra_outputs_raise_calls_and_tokens(self):
        budget = node_budget(3)
        self.assertEqual(budget["model_calls"], DEEPSEEK_BUDGET["model_calls"] + 2 * MODEL_CALLS_PER_EXTRA_OUTPUT)
        self.assertEqual(budget["tool_calls"], DEEPSEEK_BUDGET["tool_calls"] + 2 * TOOL_CALLS_PER_EXTRA_OUTPUT)
        self.assertGreaterEqual(budget["total_tokens"], DEEPSEEK_BUDGET["total_tokens"] + 2 * TOKENS_PER_EXTRA_OUTPUT)
        self.assertEqual(budget["max_repairs"], DEEPSEEK_BUDGET["max_repairs"])

    def test_tokens_cover_every_authorized_call(self):
        # 回归：调用次数还剩，token 却不够一轮累计上下文，节点在最后一轮被截断后失败。
        for output_count, input_count in ((1, 0), (2, 5), (4, 20)):
            for delegation in (False, True):
                budget = node_budget(output_count, input_count, allow_delegation=delegation)
                self.assertGreaterEqual(budget["total_tokens"], budget["model_calls"] * TOKENS_PER_MODEL_CALL)

    def test_inputs_raise_tokens_beyond_the_call_floor(self):
        # 汇总类任务要读完所有上游产物，输入超出调用兜底时必须继续加额度。
        self.assertEqual(node_budget(4, 20)["total_tokens"] - node_budget(4, 15)["total_tokens"],
                         5 * TOKENS_PER_INPUT_ARTIFACT)

    def test_delegation_budget_covers_child_sessions(self):
        # 委派时父子各持上下文，同一产物处理两遍：额度必须容纳子会话预留。
        budget = node_budget(2, allow_delegation=True)
        self.assertGreaterEqual(budget["model_calls"], 2 * 5 + 8)
        self.assertGreaterEqual(budget["total_tokens"], 2 * 24_000 + 32_000)

    def test_granularity_limit_flags_oversized_tasks(self):
        from types import SimpleNamespace
        tasks = {"T1": SimpleNamespace(deliverables=[1, 2]),
                 "T2": SimpleNamespace(deliverables=[1, 2, 3, 4, 5])}
        issues = granularity_issues(tasks)
        self.assertEqual([issue["task_id"] for issue in issues], ["T2"])

    def test_granularity_limit_accepts_boundary(self):
        from types import SimpleNamespace
        self.assertEqual(granularity_issues({"T1": SimpleNamespace(deliverables=[1, 2, 3, 4])}), [])

    def test_artifact_budget_has_single_source(self):
        from backend.planning.se_contracts import constants
        self.assertEqual(MAX_ARTIFACT_BYTES, constants.MAX_ARTIFACT_BYTES)


class CompactionLimitTest(unittest.TestCase):
    """压缩阈值只看上下文窗口；跟着剩余预算收缩会把刚读到的结果丢掉，导致重复读取。"""

    class _Budget:
        tokens = 512

    class _Tools:
        @staticmethod
        def list_workspace():
            return {"candidates": []}

    def _messages(self, size):
        return [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                {"role": "user", "content": "x" * size}]

    def test_compaction_ignores_remaining_token_budget(self):
        messages = self._messages(12_000)
        compacted = _compact_context(messages, [], self._Budget(), self._Tools(), None, [], [], None,
                                     lambda *args, **kwargs: None)
        self.assertFalse(compacted)
        self.assertEqual(len(messages), 3)

    def test_compaction_still_runs_past_context_window(self):
        messages = self._messages(MAX_CONTEXT_BYTES + 1_000)
        compacted = _compact_context(messages, [], self._Budget(), self._Tools(), None, [], [], None,
                                     lambda *args, **kwargs: None)
        self.assertTrue(compacted)
        self.assertEqual(len(messages), 3)

    def test_compaction_shortens_old_reads_before_dropping_recent_ones(self):
        messages = self._messages(MAX_CONTEXT_BYTES + 1_000)
        facts = [
            {"tool": "read_content", "result": "old-tail " + "o" * 140_000},
            {"tool": "read_content", "result": "NEW-MARKER " + "n" * 20_000},
        ]
        compacted = _compact_context(messages, [], self._Budget(), self._Tools(), None, facts, [], None,
                                     lambda *args, **kwargs: None)
        self.assertTrue(compacted)
        content = messages[-1]["content"]
        self.assertIn("NEW-MARKER", content)
        self.assertIn("n" * 20_000, content)
        self.assertNotIn("o" * 2_000, content)


class TokenAccountingTest(unittest.TestCase):
    """字节与 token 必须分开记账；把提示词字节当 token 扣会让节点提前报预算耗尽。"""

    def test_context_tokens_rounds_up_and_never_zero(self):
        self.assertEqual(_context_tokens(0), 1)
        self.assertEqual(_context_tokens(BYTES_PER_TOKEN), 1)
        self.assertEqual(_context_tokens(BYTES_PER_TOKEN + 1), 2)
        self.assertEqual(_context_tokens(32_184), 10_728)

    def test_output_cap_keeps_full_output_when_balance_allows(self):
        # 回归：此前 min(8192, 32000 - 32184 - 128) 直接为负，32KB 提示词必然耗尽预算。
        self.assertEqual(_output_token_cap(32_184, 32_000, 8_192), 8_192)

    def test_output_cap_follows_remaining_balance(self):
        self.assertEqual(_output_token_cap(3_000, 2_000, 8_192), 2_000 - 1_000 - 128)

    def test_output_cap_reports_exhaustion_without_negative_allowance(self):
        self.assertLessEqual(_output_token_cap(30_000, 5_000, 8_192), 0)

    def test_reservation_leaves_balance_after_context_heavy_turn(self):
        reserved = _context_tokens(32_184) + 128 + _output_token_cap(32_184, 32_000, 8_192)
        self.assertLess(reserved, 32_000)

    def test_compaction_threshold_sits_below_byte_ceiling(self):
        self.assertLessEqual(CONTEXT_LIMIT_TOKENS * BYTES_PER_TOKEN, MAX_CONTEXT_BYTES)
        self.assertFalse(_over_context_limit(CONTEXT_LIMIT_TOKENS * BYTES_PER_TOKEN))
        self.assertTrue(_over_context_limit(CONTEXT_LIMIT_TOKENS * BYTES_PER_TOKEN + 1))
        self.assertTrue(_over_context_limit(MAX_CONTEXT_BYTES))

    @staticmethod
    def _budget(total_tokens):
        return Budget({"total_tokens": total_tokens, "model_calls": 3, "tool_calls": 3,
                       "output_tokens": 1_024, "max_repairs": 0, "duration_seconds": 30})

    def test_unknown_usage_is_charged(self):
        budget = self._budget(1_000)
        _charge_unknown(budget, 400)
        self.assertEqual(budget.tokens, 600)

    def test_unknown_usage_overrun_keeps_original_error_visible(self):
        budget = self._budget(1_000)
        _charge_unknown(budget, 5_000)
        self.assertEqual(budget.tokens, 0)
        with self.assertRaises(ExecutionFailure) as caught:
            budget.ensure_solvent()
        self.assertEqual(caught.exception.code, "TOKEN_BUDGET_EXCEEDED")


class RunReservationCeilingTest(unittest.TestCase):
    """整轮上限必须容纳节点预算之和，否则合法节点会被 RUN_MODEL_BUDGET_EXCEEDED 拦下。"""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript((ROOT / "backend" / "execution" / "schema.sql").read_text(encoding="utf-8"))

    def _start(self, activity_id, reservation, limits=None):
        journal.track_model_reservation(self.conn, {"id": "run-1", "project_id": "p1"}, "model.started",
                                        {"reservation_tokens": reservation}, activity_id, limits)

    def test_floor_still_rejects_unbudgeted_reservation(self):
        with self.assertRaises(ExecutionFailure) as caught:
            self._start("a1", 200_000)
        self.assertEqual(caught.exception.code, "RUN_MODEL_BUDGET_EXCEEDED")

    def test_derived_ceiling_admits_declared_node_calls_beyond_floor(self):
        budget = node_budget(4)
        self.assertGreater(budget["model_calls"], 28)
        limits = run_budget_limits({"nodes": [{"model_budget": budget}]})
        for index in range(budget["model_calls"]):
            self._start(f"a{index}", 1, limits)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM execution_model_reservations").fetchone()[0],
                         budget["model_calls"])

    def test_settled_usage_cannot_exceed_the_run_token_ceiling(self):
        self._start("a1", 1, {
            "model_calls": 4,
            "total_tokens": 1_000,
        })
        with self.assertRaises(ExecutionFailure) as caught:
            journal.track_model_reservation(
                self.conn,
                {"id": "run-1", "project_id": "p1"},
                "model.completed",
                {"total_tokens": 1_001},
                "a1",
                {"model_calls": 4, "total_tokens": 1_000},
            )
        self.assertEqual(caught.exception.code, "RUN_MODEL_BUDGET_EXCEEDED")


class ChildBudgetTest(unittest.TestCase):
    """实现类子代理要独立写完文件；额度不够时输出上限被压到一千多 token，必然截断。"""

    @staticmethod
    def _parent():
        return Budget({"total_tokens": 96_000, "model_calls": 26, "tool_calls": 48,
                       "output_tokens": 8_192, "max_repairs": 2, "duration_seconds": 120})

    def test_single_deliverable_gets_a_writable_budget(self):
        # 回归：24k 只够写完文件再读一次，修复轮次必然在上下文上超额。
        self.assertGreaterEqual(_child_tokens("implementation", {"out"}, CHILD_MIN_TOKENS), 45_000)

    def test_budget_scales_with_deliverables_and_caps(self):
        self.assertEqual(_child_tokens("implementation", {"a", "b"}, CHILD_MIN_TOKENS), 48_000)
        self.assertEqual(_child_tokens("implementation", {"a", "b", "c"}, CHILD_MIN_TOKENS), CHILD_MAX_TOKENS)

    def test_review_child_budget_covers_reading_inputs(self):
        # 回归：7k 连两份输入都装不下，评审子代理在第一次读取后必然超额。
        self.assertEqual(_child_tokens("review", set(), 4_000, 1), 36_000)
        self.assertEqual(_child_tokens("review", set(), 4_000, 2), 45_000)

    def test_child_budget_covers_its_own_calls(self):
        for profile, outputs, inputs, calls in (("implementation", {"out"}, 0, 5), ("review", set(), 2, 3)):
            self.assertGreaterEqual(_child_tokens(profile, outputs, CHILD_MIN_TOKENS, inputs),
                                    calls * CHILD_TOKENS_PER_CALL)

    def test_implementation_child_gets_more_turns_and_tools(self):
        parent = self._parent()
        child = parent.reserve(24_000, implementation=True)
        self.assertEqual(child.model_calls, 5)
        self.assertEqual(child.tool_calls, 12)
        self.assertEqual(parent.tokens, 72_000)

    def test_reserve_rejects_budget_above_ceiling(self):
        with self.assertRaises(ExecutionFailure) as caught:
            self._parent().reserve(CHILD_MAX_TOKENS + 1)
        self.assertEqual(caught.exception.code, "DELEGATION_BUDGET_EXCEEDED")


class DeliveryManifestGateTest(unittest.TestCase):
    """清单必须按验收记录写真实状态；记录不合格就不产出交付。"""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.executescript((ROOT / "backend" / "execution" / "schema.sql").read_text(encoding="utf-8"))
        self.run = {"id": "run-1", "project_id": "p1", "correlation_id": "c1", "seq": 0, "status": "SUCCEEDED"}
        self.binding = {"id": "b1", "ir_hash": "sha256:" + "0" * 64,
                        "ir": {"source": {"project_id": "p1", "spec_revision_id": "s1", "spec_hash": "0" * 64,
                                          "plan_revision_id": "pl1", "plan_hash": "0" * 64,
                                          "origin_mode": "REAL"},
                               "delivery": {"build_node_id": "build", "check_node_id": "check",
                                            "profile": "fixture", "runtime": "CPython 3.11",
                                            "cases": [{"id": "C1", "requirement_ids": ["R1"]}]}}}

    def _seed(self, cases, requirements=("R1",)):
        app = b"fake-app-bytes"
        verification = {"schema_version": "native-python-check/v1",
                        "sources": [{"name": "logic.py", "port": "in-1", "id": "src-1", "sha256": "0" * 64}],
                        "cases": cases, "suite_hash": "0" * 64,
                        "tested_app_sha256": sha256(app).hexdigest(),
                        "app_sha256": sha256(app).hexdigest(), "runtime": "CPython 3.11",
                        "smoke": {"smoke": "PASS"}}
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("app.pyz", app)
            archive.writestr("verification.json", json.dumps(verification))
        blobs = {"pkg": buffer.getvalue(), "rep": json.dumps(verification).encode(), "src-1": b"print(1)"}
        self.conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          ("run-1", "p1", "b1", "pl1", "idem", "c1", "SUCCEEDED", "now", "now", None, 0, 0))
        for node_id in ("build", "check", "src-node"):
            self.conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                              "VALUES (?,?,?,?,?,?)", ("run-1", node_id, "s", node_id, "agent", "SUCCEEDED"))
            self.conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) "
                              "VALUES (?,?,?,?,?)", (f"a-{node_id}", "run-1", node_id, "g", "SUCCEEDED"))
        for artifact_id, node_id, deliverable, path in (("pkg", "build", "package", "pkg.zip"),
                                                        ("rep", "check", "report", "report.json"),
                                                        ("src-1", "src-node", "logic", "logic.py")):
            self.conn.execute("INSERT INTO execution_evidence VALUES (?,?,?,?,?,?,?)",
                              (artifact_id, "run-1", node_id, deliverable, path, "0" * 64, len(blobs[artifact_id])))
        spec = {"requirements": [{"id": requirement} for requirement in requirements],
                "delivery_requirements": [], "technical_constraints": [], "development_constraints": []}
        return spec, lambda row: blobs[row["id"]]

    def _create(self, cases, requirements=("R1",)):
        spec, read = self._seed(cases, requirements)
        return create(self.conn, self.run, self.binding, spec, read)

    def test_passing_cases_are_recorded_with_evidence(self):
        self._create([{"case_id": "C1", "steps": 2, "status": "PASS"}])
        manifest = json.loads(self.conn.execute(
            "SELECT manifest_json FROM execution_deliveries WHERE run_id='run-1'").fetchone()[0])
        self.assertEqual(manifest["checks"][0]["status"], "PASS")
        self.assertEqual(manifest["checks"][0]["steps"], 2)
        self.assertEqual(manifest["coverage"][0]["status"], "PASS")

    def test_recorded_failure_blocks_delivery(self):
        with self.assertRaises(ExecutionFailure) as caught:
            self._create([{"case_id": "C1", "steps": 2, "status": "FAIL", "failure": {"code": "VALUE_MISMATCH"}}])
        self.assertEqual(caught.exception.code, "DELIVERY_CHECK_FAILED")

    def test_missing_case_record_blocks_delivery(self):
        with self.assertRaises(ExecutionFailure) as caught:
            self._create([])
        self.assertEqual(caught.exception.code, "DELIVERY_CHECK_FAILED")

    def test_uncovered_requirement_is_not_verified(self):
        self._create([{"case_id": "C1", "steps": 2, "status": "PASS"}], requirements=("R1", "R2"))
        manifest = json.loads(self.conn.execute(
            "SELECT manifest_json FROM execution_deliveries WHERE run_id='run-1'").fetchone()[0])
        coverage = {row["requirement_id"]: row["status"] for row in manifest["coverage"]}
        self.assertEqual(coverage, {"R1": "PASS", "R2": "NOT_VERIFIED"})


class _StubProvider:
    """先按次数抛出畸形工具调用，再返回一次合法提交。"""

    model = "stub"

    def __init__(self, failures=1):
        self.failures = failures
        self.calls = 0
        self.reply = ModelReply("", (ToolCall("call-1", "submit", {}),), 10, 5, 15, "tool_calls")

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        self.calls += 1
        if self.failures:
            self.failures -= 1
            raise ExecutionFailure("MODEL_INVALID_TOOL_CALL")
        return self.reply


class RunTurnsFormatRetryTest(unittest.TestCase):
    def harness(self, provider):
        tools = SimpleNamespace(deliverables={}, candidates={}, inputs={}, secret="",
                                list_workspace=lambda: {"candidates": []})
        budget = Budget({"total_tokens": 20_000, "model_calls": 4, "tool_calls": 4,
                         "output_tokens": 4_000, "max_repairs": 0, "duration_seconds": 30})
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        events = []
        artifacts = _run_turns(tools, provider, [], {"submit": lambda: ([{"id": "artifact"}], [])},
                               {"submit": set()}, budget, messages,
                               lambda kind, payload, activity: events.append(kind), lambda: None,
                               lambda: False, "", None)
        return artifacts, events

    def test_malformed_tool_call_is_retried_once(self):
        provider = _StubProvider()
        artifacts, events = self.harness(provider)
        self.assertEqual(artifacts, [{"id": "artifact"}])
        self.assertEqual(provider.calls, 2)
        self.assertIn("agent.model.retrying", events)

    def test_second_malformed_call_fails_the_node(self):
        provider = _StubProvider(failures=2)
        with self.assertRaises(ExecutionFailure) as caught:
            self.harness(provider)
        self.assertEqual(caught.exception.code, "MODEL_INVALID_TOOL_CALL")
        self.assertEqual(provider.calls, 2)


class AssemblyProgressTest(unittest.TestCase):
    """收尾阶段必须逐条提交进度事件，Run 仍为 RUNNING 时界面才能看到推进。"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = SQLiteStore(Path(directory.name) / "execution.sqlite")
        with self.store.connect() as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.executescript((ROOT / "backend" / "execution" / "schema.sql").read_text(encoding="utf-8"))
            conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.run = journal.require_run(conn, "p1", "run-1")

    def test_progress_event_is_visible_to_other_readers_immediately(self):
        service = ExecutionService.__new__(ExecutionService)
        service.store = self.store
        service._progress(self.run, "assembly.started", {"files": 2})
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            rows = journal.events(conn, "run-1", 0)
        self.assertEqual([row["type"] for row in rows], ["assembly.started"])
        self.assertEqual(rows[0]["payload"]["files"], 2)

    def test_checklist_summarises_case_status(self):
        rows = [{"case_id": "compile", "status": "PASS"}, {"case_id": "unittest", "status": "FAIL"}]
        self.assertEqual(_checklist(rows), {"status": "FAILED", "checks": [
            {"case_id": "compile", "status": "PASS"}, {"case_id": "unittest", "status": "FAIL"}]})


if __name__ == "__main__":
    unittest.main()
