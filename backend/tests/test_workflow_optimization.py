"""Regression coverage for the lifecycle optimization loop."""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import (  # noqa: E402
    adaptive_budget, artifact_bundle, assembly, assembly_verify, browser_gate, canonical_vectors,
    journal, node_cache, node_checkpoint, release_manifest, verification_cache,
)
from backend.execution.compiler import digest  # noqa: E402
from backend.execution.graph_runner import edge_matches  # noqa: E402
from backend.execution.real_runtime import WorkspaceTools, execute_real_node  # noqa: E402
from backend.execution.runtime import ExecutionFailure, _Workspace, prepare_workspace  # noqa: E402
from backend.planning.contracts import (  # noqa: E402
    change_classification, compile_task_contract, verify_spec,
)
from backend.execution.profile_pack import VerificationProfileRegistry  # noqa: E402


def _json_conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    return connection


class SpecContractTest(unittest.TestCase):
    def test_gate_finds_ambiguous_units_and_vague_acceptance(self):
        spec = {
            "acceptance_criteria": ["完成"],
            "requirements": [{
                "id": "FR-01",
                "text": "每次移动后刷新位置",
                "acceptance_criteria": ["dt=159 时移动节拍已经到达边界 159/160"],
            }],
        }
        report = verify_spec(spec)
        self.assertTrue(report["blocked"])
        codes = {row["code"] for row in report["issues"]}
        self.assertIn("VAGUE_ACCEPTANCE", codes)
        self.assertIn("UNIT_AMBIGUOUS", codes)

    def test_task_contract_separates_repair_history_from_identity(self):
        spec = {
            "requirements": [{
                "id": "FR-01",
                "text": "实现排队",
                "acceptance_criteria": ["输入 up 后立即返回 queued"],
            }],
        }
        task = {
            "task_id": "T1",
            "description": "实现输入队列",
            "source_requirement_ids": ["FR-01"],
            "acceptance_criteria": ["非 running 时不得修改 queue"],
            "deliverables": [{"id": "core", "text": "实现逻辑", "target_path": "core.py"}],
        }
        first = compile_task_contract(task, spec, check={"kind": "python", "required_names": ["queue"]})
        repaired = compile_task_contract(
            task, spec, check={"kind": "python", "required_names": ["queue"]},
            repair_history=[{"attempt": 1, "issues": [{"code": "TEST_FAILED"}]}],
        )
        self.assertEqual(first["contract_hash"], repaired["contract_hash"])
        self.assertEqual(repaired["repair_history"][0]["code"], None)
        self.assertEqual(repaired["api"]["exports"], ["queue"])
        self.assertIn("非 running 时不得修改 queue", repaired["forbidden"])

    def test_documentation_only_change_is_classified_for_reuse(self):
        parent = {"tasks": [
            {"task_id": "T1", "name": "核心代码", "category": "implementation", "dependencies": []},
            {"task_id": "T2", "name": "README", "category": "documentation", "dependencies": ["T1"]},
        ]}
        current = {"tasks": [
            parent["tasks"][0],
            {**parent["tasks"][1], "description": "补充运行说明"},
        ]}
        result = change_classification(parent, current, {"requirements": []}, {"requirements": []})
        self.assertTrue(result["documentation_only"])
        self.assertEqual(result["changed_tasks"], ["T2"])
        self.assertEqual(result["reuse_candidates"], ["T1"])


class BundleRuntimeTest(unittest.TestCase):
    class Provider:
        model = "bundle-test"

        def __init__(self, reply):
            self.reply = reply
            self.requests = []

        def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
            self.requests.append((messages.copy(), tools))
            return self.reply

    @staticmethod
    def _reply(*calls):
        return SimpleNamespace(
            text="", calls=calls, input_tokens=50, output_tokens=30,
            total_tokens=80, finish_reason="tool_calls",
        )

    @staticmethod
    def _call(index, name, **arguments):
        return SimpleNamespace(id=f"call-{index}", name=name, arguments=arguments)

    def test_bundle_tools_create_and_validate_multifile_tar(self):
        provider = self.Provider(self._reply(
            self._call(1, "begin_artifact", deliverable_id="project", format="bundle/tar"),
            self._call(2, "write_file", deliverable_id="project", path="logic.py",
                       content="def handle(state, request):\n    return helper()\n"),
            self._call(3, "write_file", deliverable_id="project", path="lib/helper.py",
                       content="def helper():\n    return 'ok'\n"),
            self._call(4, "write_file", deliverable_id="project", path="README.md",
                       content="# demo\n"),
            self._call(5, "commit_artifact", deliverable_id="project", expected_sha256=None),
            self._call(6, "submit"),
        ))
        with tempfile.TemporaryDirectory() as directory:
            workspace = prepare_workspace(Path(directory) / "runs", "11111111-1111-4111-8111-111111111111")
            artifacts = execute_real_node(
                workspace,
                source={"spec_revision_id": "spec", "plan_revision_id": "plan"},
                requirements={"R1": {"id": "R1", "text": "实现入口"}},
                input_artifacts=[],
                emit=lambda *_: None,
                provider=provider,
                budget={
                    "model_calls": 2, "tool_calls": 10, "total_tokens": 4000,
                    "output_tokens": 512, "duration_seconds": 30, "max_repairs": 1,
                },
                check={"kind": "python", "required_names": ["handle"]},
                cancelled=lambda: False,
                node={
                    "node_id": "T1", "objective": "生成多文件源码",
                    "requirement_refs": ["R1"], "acceptance_criteria": ["存在 handle"],
                    "output_ports": [{"id": "project", "required": True, "format": "bundle/tar"}],
                },
            )
            artifact, = artifacts
            self.assertTrue(artifact["path"].endswith(".tar"))
            data = (workspace / artifact["path"]).read_bytes()
            self.assertEqual(set(artifact_bundle.read_archive(data)), {"README.md", "logic.py", "lib/helper.py"})
            tool_names = {tool["function"]["name"] for tool in provider.requests[0][1]}
            self.assertTrue({"begin_artifact", "write_file", "commit_artifact"} <= tool_names)
            item = {**artifact, "node_id": "T1"}
            entries, issues = assembly.plan(
                [item],
                {("T1", "project"): ("project.tar", False)},
                {("T1", "project"): "bundle/tar"},
            )
            self.assertEqual(issues, [])
            assembled = workspace.parent / "assembled"
            materialized = assembly.materialize(assembled, entries, lambda _: data)
            self.assertEqual(
                {row["target_path"] for row in materialized},
                {"project/README.md", "project/logic.py", "project/lib/helper.py"},
            )
            self.assertTrue((assembled / "project" / "lib" / "helper.py").is_file())
            self.assertEqual(
                next(row["role"] for row in materialized if row["target_path"].endswith("README.md")),
                "DOC",
            )


class NodeCacheTest(unittest.TestCase):
    def _database(self):
        connection = _json_conn()
        connection.executescript("""
            CREATE TABLE execution_runs(id TEXT, project_id TEXT, status TEXT);
            CREATE TABLE execution_assemblies(run_id TEXT, status TEXT);
            CREATE TABLE execution_deliveries(run_id TEXT);
            CREATE TABLE execution_node_cache(
              cache_key TEXT PRIMARY KEY, project_id TEXT, source_run_id TEXT,
              source_node_id TEXT, source_attempt_id TEXT, artifacts_json TEXT,
              material_json TEXT, created_at TEXT, last_hit_at TEXT,
              hit_count INTEGER DEFAULT 0
            );
        """)
        return connection

    def test_key_invalidation_and_verified_lookup(self):
        source = {"project_id": "p1", "plan_hash": "a" * 64}
        resource = {
            "executor": "engineering.native", "profile_revision": "engineering.native.deepseek/v1",
            "model_ref": "model", "tool_registry_version": "tools/v1",
            "verification_profile_ref": "static-source/v1",
        }
        configuration = {"profile_revision": resource["profile_revision"],
                         "check": {"kind": "python", "required_names": []}}
        node = {
            "node_id": "T1", "kind": "agent", "source_task_id": "T1",
            "objective": "写文件", "requirement_refs": ["R1"],
            "acceptance_criteria": ["存在文件"], "task_context": {},
            "output_ports": [{"id": "app", "required": True, "description": "源码"}],
        }
        first = node_cache.material_key(node, source, resource, configuration, [])
        changed = node_cache.material_key(
            node, source, resource,
            {**configuration, "check": {"kind": "python", "required_names": ["run"]}},
            [],
        )
        self.assertNotEqual(first["cache_key"], changed["cache_key"])
        instructed = node_cache.material_key(
            {**node, "objective": "写入带修复说明的新契约"}, source, resource, configuration, [],
        )
        self.assertNotEqual(first["cache_key"], instructed["cache_key"])

        connection = self._database()
        self.addCleanup(connection.close)
        connection.execute("INSERT INTO execution_runs VALUES ('r1','p1','RUNNING')")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "r1"
            workspace.mkdir()
            payload = b"def run():\n    return 1\n"
            _Workspace(workspace).write("result.js", payload)
            evidence = [{
                "id": "a1", "deliverable_id": "app", "path": "result.js",
                "sha256": sha256(payload).hexdigest(), "size_bytes": len(payload),
            }]
            self.assertTrue(node_cache.store(
                connection, root, {"id": "r1", "project_id": "p1"},
                node, {"id": "attempt"}, evidence, workspace, first,
            ))
            with self.assertRaises(node_cache.CacheMiss):
                node_cache.lookup(connection, root, "p1", first["cache_key"])
            connection.execute("UPDATE execution_runs SET status='SUCCEEDED'")
            connection.execute("INSERT INTO execution_assemblies VALUES ('r1','PASSED')")
            cached = node_cache.lookup(connection, root, "p1", first["cache_key"])
            self.assertEqual(cached["artifacts"][0]["data"], b"def run():\n    return 1\n")
            self.assertEqual(cached["artifacts"][0]["suffix"], ".js")
            connection.execute("UPDATE execution_assemblies SET status='FAILED' WHERE run_id='r1'")
            with self.assertRaises(node_cache.CacheMiss):
                node_cache.lookup(connection, root, "p1", first["cache_key"])
            connection.execute("UPDATE execution_assemblies SET status='PASSED' WHERE run_id='r1'")
            object_path = node_cache._object_path(root, evidence[0]["sha256"])
            object_path.write_bytes(b"tampered")
            with self.assertRaises(node_cache.CacheMiss):
                node_cache.lookup(connection, root, "p1", first["cache_key"])
            self.assertTrue(node_cache.store(
                connection, root, {"id": "r1", "project_id": "p1"},
                node, {"id": "attempt"}, evidence, workspace, first,
            ))
            self.assertEqual(
                node_cache.lookup(connection, root, "p1", first["cache_key"])["artifacts"][0]["data"],
                payload,
            )

    def test_reused_outcome_activates_success_edges(self):
        self.assertTrue(edge_matches(
            {"from": "T1", "to": "T2", "on": "success"}, "reused", set(), {},
        ))

    def test_gc_uses_lru_quota_and_preserves_other_projects(self):
        connection = self._database()
        self.addCleanup(connection.close)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def object_for(data):
                digest = sha256(data).hexdigest()
                node_cache._write_object(root, data)
                return digest, len(data)

            old = object_for(b"a" * 100)
            recent = object_for(b"b" * 10)
            other = object_for(b"c" * 20)
            unreferenced = object_for(b"d" * 30)
            for run_id, project, stamp, artifact in (
                ("r1", "p1", "2026-01-01T00:00:00Z", old),
                ("r2", "p1", "2026-02-01T00:00:00Z", recent),
                ("r3", "p2", "2026-01-01T00:00:00Z", other),
            ):
                connection.execute(
                    "INSERT INTO execution_runs VALUES (?,?,'SUCCEEDED')",
                    (run_id, project),
                )
                connection.execute(
                    "INSERT INTO execution_assemblies VALUES (?,'PASSED')", (run_id,),
                )
                key = sha256(run_id.encode()).hexdigest()
                artifacts = json.dumps([{
                    "deliverable_id": "app",
                    "sha256": artifact[0],
                    "size_bytes": artifact[1],
                    "suffix": ".py",
                }])
                connection.execute(
                    """INSERT INTO execution_node_cache
                       (cache_key,project_id,source_run_id,source_node_id,source_attempt_id,
                        artifacts_json,material_json,created_at,last_hit_at,hit_count)
                       VALUES (?,?,?,?,?,?,?,?,?,0)""",
                    (key, project, run_id, "T1", "a", artifacts, "{}", stamp, stamp),
                )
            removed = node_cache.gc(
                connection, root, project_id="p1", max_bytes=20,
            )
            self.assertEqual(removed["entries_deleted"], 1)
            self.assertEqual(removed["objects_deleted"], 2)
            keys = {
                row[0] for row in connection.execute(
                    "SELECT project_id FROM execution_node_cache"
                )
            }
            self.assertEqual(keys, {"p1", "p2"})
            self.assertFalse(node_cache._object_path(root, old[0]).exists())
            self.assertTrue(node_cache._object_path(root, recent[0]).exists())
            self.assertTrue(node_cache._object_path(root, other[0]).exists())
            self.assertFalse(node_cache._object_path(root, unreferenced[0]).exists())

    def test_gc_can_protect_the_run_committing_its_verified_cache(self):
        connection = self._database()
        self.addCleanup(connection.close)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = b"const answer = 42;\n"
            object_sha = sha256(payload).hexdigest()
            node_cache._write_object(root, payload)
            connection.execute("INSERT INTO execution_runs VALUES ('r1','p1','RUNNING')")
            connection.execute(
                """INSERT INTO execution_node_cache
                   (cache_key,project_id,source_run_id,source_node_id,source_attempt_id,
                    artifacts_json,material_json,created_at,last_hit_at,hit_count)
                   VALUES (?,?,?,?,?,?,?,?,?,0)""",
                (
                    "a" * 64, "p1", "r1", "T1", "attempt-1",
                    json.dumps([{
                        "deliverable_id": "app", "sha256": object_sha,
                        "size_bytes": len(payload), "suffix": ".js",
                    }]),
                    "{}", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z",
                ),
            )
            kept = node_cache.gc(
                connection, root, project_id="p1", protected_run_ids=("r1",),
            )
            self.assertEqual(kept["entries_deleted"], 0)
            self.assertEqual(kept["objects_deleted"], 0)
            self.assertTrue(node_cache._object_path(root, object_sha).exists())
            removed = node_cache.gc(connection, root, project_id="p1")
            self.assertEqual(removed["entries_deleted"], 1)
            self.assertEqual(removed["objects_deleted"], 1)


class VerificationCacheTest(unittest.TestCase):
    def test_key_tracks_runtime_and_code_but_ignores_rendered_docs(self):
        entries = [
            {"target_path": "game.js", "sha256": "a" * 64, "size_bytes": 10, "role": "CODE"},
            {"target_path": "README.md", "sha256": "b" * 64, "size_bytes": 5, "role": "DOC"},
        ]
        first, _ = verification_cache.cache_key(
            entries, profile={"profile_id": "web"}, runtime={"node": "22.1"},
        )
        docs_changed, _ = verification_cache.cache_key(
            [{**entries[0]}, {**entries[1], "sha256": "c" * 64}],
            profile={"profile_id": "web"}, runtime={"node": "22.1"},
        )
        runtime_changed, _ = verification_cache.cache_key(
            entries, profile={"profile_id": "web"}, runtime={"node": "22.2"},
        )
        code_changed, _ = verification_cache.cache_key(
            [{**entries[0], "sha256": "d" * 64}, entries[1]],
            profile={"profile_id": "web"}, runtime={"node": "22.1"},
        )
        self.assertEqual(first, docs_changed)
        self.assertNotEqual(first, runtime_changed)
        self.assertNotEqual(first, code_changed)

    def test_corrupt_cache_falls_back_and_is_removed(self):
        connection = _json_conn()
        self.addCleanup(connection.close)
        connection.executescript("""
            CREATE TABLE execution_verification_cache(
              cache_key TEXT PRIMARY KEY, project_id TEXT, results_hash TEXT,
              results_json TEXT, material_json TEXT, hit_count INTEGER,
              created_at TEXT, last_hit_at TEXT
            );
        """)
        key, material = verification_cache.cache_key(
            [{"target_path": "app.py", "sha256": "a" * 64, "size_bytes": 1}],
            runtime={"python": "3.13"},
        )
        results = [{"case_id": "unittest", "status": "PASS", "exit_code": 0}]
        self.assertTrue(verification_cache.store(connection, "p1", key, results, material))
        self.assertEqual(verification_cache.lookup(connection, "p1", key), results)
        connection.execute(
            "UPDATE execution_verification_cache SET results_json='not-json' WHERE cache_key=?",
            (key,),
        )
        self.assertIsNone(verification_cache.lookup(connection, "p1", key))
        self.assertIsNone(connection.execute(
            "SELECT 1 FROM execution_verification_cache WHERE cache_key=?", (key,),
        ).fetchone())


class RetryBudgetTest(unittest.TestCase):
    def test_only_settled_reservations_are_released(self):
        connection = _json_conn()
        self.addCleanup(connection.close)
        connection.executescript("""
            CREATE TABLE execution_model_reservations(
              run_id TEXT, activity_id TEXT, reservation_tokens INTEGER,
              settled_tokens INTEGER, released INTEGER DEFAULT 0
            );
        """)
        connection.executemany(
            "INSERT INTO execution_model_reservations VALUES (?,?,?,?,0)",
            [("r1", "settled", 2000, 1200), ("r1", "unknown", 3000, None)],
        )
        result = journal.release_settled_reservations(connection, "r1")
        self.assertEqual(result, {
            "released_calls": 1,
            "recovered_tokens": 1200,
            "unknown_calls_retained": 1,
            "unknown_tokens_reserved": 3000,
        })
        flags = {
            row["activity_id"]: row["released"]
            for row in connection.execute(
                "SELECT activity_id,released FROM execution_model_reservations"
            )
        }
        self.assertEqual(flags, {"settled": 1, "unknown": 0})


class AdaptiveBudgetTest(unittest.TestCase):
    def setUp(self):
        self.budget = {
            "model_calls": 6,
            "tool_calls": 18,
            "total_tokens": 72_000,
            "output_tokens": 4_096,
            "duration_seconds": 120,
            "max_repairs": 1,
        }
        self.node = {
            "node_id": "T1",
            "kind": "agent",
            "input_ports": [{"id": "requirement"}],
            "output_ports": [{"id": "code"}],
            "task_context": {"capability": "engineering.implementation"},
        }

    def test_recoverable_failures_expand_the_next_model_budget(self):
        result = adaptive_budget.adapt(
            self.budget,
            self.node,
            [
                {"status": "FAILED", "outcome": None, "error_code": "NODE_DEADLINE_EXCEEDED"},
                {"status": "FAILED", "outcome": None, "error_code": "TOKEN_BUDGET_EXCEEDED"},
            ],
        )
        self.assertEqual(result["reason"], "RECOVERABLE_HISTORY")
        self.assertEqual(result["sample_size"], 2)
        self.assertEqual(result["budget"]["model_calls"], 8)
        self.assertEqual(result["budget"]["tool_calls"], 24)
        self.assertEqual(result["budget"]["total_tokens"], 96_000)
        self.assertEqual(result["budget"]["duration_seconds"], 150)
        self.assertEqual(self.budget["model_calls"], 6)

    def test_only_stable_simple_model_nodes_are_trimmed(self):
        history = [
            {"status": "SUCCEEDED", "outcome": "success", "error_code": None},
            {"status": "SUCCEEDED", "outcome": "reused", "error_code": None},
        ]
        result = adaptive_budget.adapt(self.budget, self.node, history)
        self.assertEqual(result["reason"], "STABLE_SIMPLE_TASK")
        self.assertEqual(result["budget"]["model_calls"], 5)
        self.assertEqual(result["budget"]["tool_calls"], 16)

        documentation = {
            **self.node,
            "task_context": {"capability": "engineering.documentation"},
        }
        self.assertEqual(
            adaptive_budget.adapt(self.budget, documentation, history)["reason"],
            "BASE",
        )

    def test_tool_and_gate_nodes_do_not_enter_model_budget_adaptation(self):
        for node in (
            {"node_id": "build", "kind": "build"},
            {"node_id": "gate", "kind": "human"},
            {"node_id": "checks", "kind": "tool"},
        ):
            self.assertFalse(adaptive_budget.eligible(node))
        self.assertTrue(adaptive_budget.eligible(
            {"node_id": "review", "kind": "review", "review_mode": "semantic"},
        ))


class RecoveryCheckpointTest(unittest.TestCase):
    def test_candidate_and_stream_checkpoint_restore_across_workspace(self):
        key = "a" * 64
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = prepare_workspace(root / "first", "11111111-1111-4111-8111-111111111111")
            checkpoint = node_checkpoint.NodeCheckpoint(root, key)
            tools = WorkspaceTools(
                _Workspace(first), "T1", {"app", "report"},
                {}, {"kind": "python", "required_names": []}, "",
                formats={"report": "artifact/stream"},
                target_suffixes={"app": ".py", "report": ".md"},
                on_checkpoint=checkpoint.save,
            )
            tools.write_candidate("app", None, "def run():\n    return 1\n")
            tools.begin_stream("report", False)
            tools.append_stream("report", "# Report\n")
            saved = checkpoint.load()
            self.assertIn("app", saved["candidates"])
            self.assertEqual(saved["streams"]["report"], "# Report\n")
            raw = checkpoint.raw()
            self.assertNotIn("data", raw["candidates"]["app"])
            self.assertIn("sha256", raw["streams"]["report"])
            self.assertNotIn("# Report", checkpoint.path.read_text(encoding="utf-8"))

            second = prepare_workspace(root / "second", "22222222-2222-4222-8222-222222222222")
            restored = WorkspaceTools(
                _Workspace(second), "T1", {"app", "report"},
                {}, {"kind": "python", "required_names": []}, "",
                formats={"report": "artifact/stream"},
                target_suffixes={"app": ".py", "report": ".md"},
                resume_state=saved, on_checkpoint=checkpoint.save,
            )
            resumed = restored.begin_stream("report", False)
            self.assertTrue(resumed["resumed"])
            restored.append_stream("report", "passed=3\n")
            restored.finish_stream("report", None)
            artifacts, issues = restored.submit()
            self.assertEqual(issues, [])
            self.assertEqual({item["deliverable_id"] for item in artifacts}, {"app", "report"})
            report = next(item for item in artifacts if item["deliverable_id"] == "report")
            self.assertTrue(report["path"].endswith(".md"))
            self.assertEqual(
                (second / report["path"]).read_text(encoding="utf-8"),
                "# Report\npassed=3\n",
            )


class StreamRuntimeTest(unittest.TestCase):
    document = "# Acceptance\n3 passed\n" + ("x" * 20_000)

    class Provider:
        model = "stream-test"

        def complete(self, _messages, _tools, **_kwargs):
            return SimpleNamespace(
                text="",
                calls=(
                    SimpleNamespace(
                        id="begin", name="begin_stream",
                        arguments={"deliverable_id": "report", "reset": False},
                    ),
                    SimpleNamespace(
                        id="append-1", name="append_stream",
                        arguments={"deliverable_id": "report", "chunk": StreamRuntimeTest.document[:10_000]},
                    ),
                    SimpleNamespace(
                        id="append-2", name="append_stream",
                        arguments={"deliverable_id": "report", "chunk": StreamRuntimeTest.document[10_000:]},
                    ),
                    SimpleNamespace(
                        id="finish", name="finish_stream",
                        arguments={"deliverable_id": "report", "expected_sha256": None},
                    ),
                    SimpleNamespace(id="submit", name="submit", arguments={}),
                ),
                input_tokens=40, output_tokens=40, total_tokens=80,
                finish_reason="tool_calls",
            )

    def test_long_document_stream_bypasses_source_language_syntax_check(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = prepare_workspace(Path(directory) / "runs", "33333333-3333-4333-8333-333333333333")
            artifacts = execute_real_node(
                workspace,
                source={"spec_revision_id": "spec", "plan_revision_id": "plan"},
                requirements={"R1": {"id": "R1", "text": "生成验收文档"}},
                input_artifacts=[], emit=lambda *_: None, provider=self.Provider(),
                budget={
                    "model_calls": 2, "tool_calls": 8, "total_tokens": 4000,
                    "output_tokens": 512, "duration_seconds": 30, "max_repairs": 1,
                },
                check={"kind": "python", "required_names": []},
                cancelled=lambda: False,
                node={
                    "node_id": "T5", "objective": "生成完整验收文档",
                    "requirement_refs": ["R1"], "acceptance_criteria": ["准确引用验证结果"],
                    "output_ports": [{
                        "id": "report", "required": True, "format": "artifact/stream",
                        "target_path": "docs/acceptance-report.md",
                    }],
                },
            )
            artifact, = artifacts
            self.assertTrue(artifact["path"].endswith(".md"))
            written = (workspace / artifact["path"]).read_text(encoding="utf-8")
            self.assertEqual(written, self.document)
            self.assertGreater(len(written.encode("utf-8")), 16_384)


SNAKE_CORE_PROFILE = (
    ROOT / "backend" / "execution" / "profiles" / "packs"
    / "cases" / "snake-core-v1" / "profile.json"
)
SNAKE_WEB_PROFILE = (
    ROOT / "backend" / "execution" / "profiles" / "packs"
    / "cases" / "snake-web-v1" / "profile.json"
)


@unittest.skipUnless(SNAKE_CORE_PROFILE.is_file(), "snake profile pack is absent")
class CanonicalVectorTest(unittest.TestCase):
    def test_registry_is_host_owned_and_rejects_bad_profile_targets(self):
        profiles = VerificationProfileRegistry([
            ROOT / "backend" / "execution" / "profiles" / "packs",
        ])
        bound, = profiles.bind(["snake-core-v1@1.0.0"])
        profile = bound["profile"]
        self.assertEqual(profile["profile_id"], "snake-core-v1")
        self.assertEqual(len(bound["manifest_hash"]), 71)
        with self.assertRaises(ExecutionFailure) as caught:
            canonical_vectors.validate_bindings([{
                "profile_id": "snake-core-v1", "target_path": "../outside.js",
            }], {"snake-core-v1": profile})
        self.assertEqual(caught.exception.code, "CANONICAL_VECTOR_PROFILE_INVALID")

    @unittest.skipUnless((ROOT / "snake-game" / "game-core.js").is_file(), "snake case fixture missing")
    def test_named_case_passes_builtin_vectors_and_bad_module_fails(self):
        profiles = VerificationProfileRegistry([
            ROOT / "backend" / "execution" / "profiles" / "packs",
        ])
        profile, = profiles.bind(["snake-core-v1@1.0.0"])
        passed = canonical_vectors.run(
            ROOT / "snake-game",
            [{"profile_id": "snake-core-v1", "target_path": "game-core.js"}],
            {profile["profile_id"]: profile["profile"]},
        )
        self.assertEqual(passed[0]["status"], "PASS", passed)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "game-core.js").write_text(
                "module.exports = { createInitialState: () => ({columns: 5}) };\n",
                encoding="utf-8",
            )
            failed = canonical_vectors.run(
                root, [{"profile_id": "snake-core-v1", "target_path": "game-core.js"}],
                {profile["profile_id"]: profile["profile"]},
            )
            self.assertEqual(failed[0]["status"], "FAIL")


class ReleaseManifestTest(unittest.TestCase):
    def test_named_browser_profiles_are_behavior_evidence(self):
        for case_id in (
            "browser", "browser:snake-web-v1", "cold:browser",
            "cold:browser:snake-web-v1",
        ):
            self.assertTrue(release_manifest._behavior_proved([{
                "case_id": case_id, "status": "PASS",
            }]))
        self.assertFalse(release_manifest._behavior_proved([{
            "case_id": "browser:snake-web-v1", "status": "FAIL",
        }]))

    def test_compose_release_is_immutable_and_traceable(self):
        connection = _json_conn()
        self.addCleanup(connection.close)
        connection.executescript("""
            CREATE TABLE execution_runs(
              id TEXT PRIMARY KEY, project_id TEXT, binding_id TEXT,
              plan_revision_id TEXT, status TEXT
            );
            CREATE TABLE execution_bindings(id TEXT PRIMARY KEY, project_id TEXT, binding_json TEXT);
            CREATE TABLE execution_evidence(
              id TEXT PRIMARY KEY, run_id TEXT, node_id TEXT, deliverable_id TEXT,
              path TEXT, sha256 TEXT, size_bytes INTEGER
            );
            CREATE TABLE execution_verifications(
              run_id TEXT, case_id TEXT, status TEXT, exit_code INTEGER, duration_ms INTEGER, origin TEXT,
              evidence_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE execution_assemblies(
              run_id TEXT PRIMARY KEY, status TEXT, entries_json TEXT, issues_json TEXT,
              archive_path TEXT, archive_sha256 TEXT, created_at TEXT
            );
            CREATE TABLE execution_deliveries(run_id TEXT PRIMARY KEY, manifest_json TEXT);
            CREATE TABLE execution_releases(
              id TEXT PRIMARY KEY, project_id TEXT, idempotency_key TEXT, request_hash TEXT,
              manifest_hash TEXT, manifest_json TEXT, archive_path TEXT, archive_sha256 TEXT,
              status TEXT, created_at TEXT, UNIQUE(project_id, idempotency_key)
            );
            CREATE TABLE platform_events(
              seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE,
              project_id TEXT, envelope_json TEXT
            );
        """)
        content = b"def handle(state, request):\n    return {'state': state, 'result': state}\n"
        sha = sha256(content).hexdigest()
        project_id = "11111111-1111-4111-8111-111111111111"
        run_id = "22222222-2222-4222-8222-222222222222"
        binding = {
            "configuration": {"profile_revision": "engineering.native.deepseek/v1"},
            "ir": {"nodes": [{
                "node_id": "T1", "kind": "agent",
                "task_context": {"contract": {"contract_hash": "c" * 64}},
                "output_ports": [{"id": "app", "target_path": "src/app.py", "format": "bundle/json"}],
            }]},
        }
        connection.execute(
            "INSERT INTO execution_bindings VALUES ('b1',?,?)", (project_id, json.dumps(binding)),
        )
        connection.execute(
            "INSERT INTO execution_runs VALUES (? ,?, 'b1','plan1','SUCCEEDED')", (run_id, project_id),
        )
        connection.execute(
            "INSERT INTO execution_evidence VALUES ('a1',?,'T1','app','nodes/attempt/src.py',?,?)",
            (run_id, sha, len(content)),
        )
        connection.execute(
            "INSERT INTO execution_verifications VALUES (?,'compile','PASS',0,10,'HOST','{}')", (run_id,),
        )
        connection.execute(
            "INSERT INTO execution_verifications VALUES (?,'unittest','PASS',0,10,'HOST','{}')", (run_id,),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manual = root / "manual_scratch"
            manual.mkdir()
            (manual / "manual.py").write_text("MANUAL = True\n", encoding="utf-8")
            source = root / run_id / "nodes" / "attempt" / "src.py"
            source.parent.mkdir(parents=True)
            source.write_bytes(content)

            def read(selected_run, artifact):
                return (root / selected_run / artifact["path"]).read_bytes()

            manifest = release_manifest.create(
                connection, root, project_id, [{"run_id": run_id}],
                idempotency_key="key-1",
                request_digest=release_manifest.request_hash(project_id, [{"run_id": run_id}], None),
                name="demo", read=read, request_id="request-1",
            )
            self.assertEqual(manifest["status"], "DELIVERED")
            self.assertEqual(manifest["artifacts"][0]["path"], "src/app.py")
            self.assertEqual(manifest["artifacts"][0]["source_run_id"], run_id)
            self.assertEqual(manifest["artifacts"][0]["task_contract_hash"], "c" * 64)
            source.write_bytes(b"manual modification after release")
            archive, archive_sha = release_manifest.archive_bytes(
                connection, root, project_id, manifest["release_id"],
            )
            self.assertEqual(sha256(archive).hexdigest(), archive_sha)
            from io import BytesIO
            from zipfile import ZipFile
            with ZipFile(BytesIO(archive)) as bundle:
                self.assertTrue({
                    "src/app.py", "RELEASE_MANIFEST.json", "SHA256SUMS",
                    "RELEASE_README.md", "ACCEPTANCE_REPORT.md",
                } <= set(bundle.namelist()))
                self.assertNotIn("manual.py", " ".join(bundle.namelist()))
                self.assertEqual(bundle.read("src/app.py"), content)
            again = release_manifest.create(
                connection, root, project_id, [{"run_id": run_id}],
                idempotency_key="key-1",
                request_digest=release_manifest.request_hash(project_id, [{"run_id": run_id}], None),
                name="demo", read=read, request_id="request-1",
            )
            self.assertEqual(again["release_id"], manifest["release_id"])
            with self.assertRaises(ExecutionFailure) as caught:
                release_manifest.create(
                    connection, root, project_id, [{"run_id": run_id}],
                    idempotency_key="key-1", request_digest="different",
                    name="other", read=read,
                )
            self.assertEqual(caught.exception.code, "RELEASE_IDEMPOTENCY_CONFLICT")


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class JavaScriptGateTest(unittest.TestCase):
    def test_node_syntax_and_test_are_host_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            (root / "src" / "math.js").write_text(
                "export const double = value => value * 2;\n", encoding="utf-8",
            )
            (root / "tests" / "math.test.mjs").write_text(
                "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
                "import { double } from '../src/math.js';\n"
                "test('double', () => assert.equal(double(2), 4));\n",
                encoding="utf-8",
            )
            statuses = {
                row["case_id"]: row["status"] for row in assembly_verify.run(root)
            }
            self.assertEqual(statuses["node-syntax"], "PASS")
            self.assertEqual(statuses["node-test"], "PASS")


@unittest.skipUnless(
    shutil.which("node") and browser_gate.executable(),
    "Node.js and a local Chromium browser are required",
)
class BrowserGateTest(unittest.TestCase):
    def test_host_profile_checks_dom_interaction_and_console(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text(
                "<!doctype html><meta name='viewport' content='width=device-width'>"
                "<style>body{margin:0}#pad{position:absolute;left:0;top:60px;width:100px;height:100px}</style>"
                "<button id='counter' onclick=\"this.textContent=Number(this.textContent)+1\">0</button>"
                "<div id='pad' data-dy='0'></div>"
                "<script>const pad=document.querySelector('#pad');let start=0;"
                "pad.addEventListener('pointerdown',event=>{start=event.clientY});"
                "pad.addEventListener('pointermove',event=>{if(event.buttons)pad.dataset.dy=String(event.clientY-start)});"
                "</script>",
                encoding="utf-8",
            )
            profile = {
                "profile_id": "static-web-smoke/v1",
                "steps": [
                    {"action": "click", "selector": "#counter"},
                    {"action": "expect", "expression": "document.querySelector('#counter').textContent", "expect": "1"},
                    {"action": "pointer", "x1": 20, "y1": 80, "x2": 20, "y2": 100},
                    {"action": "expect", "expression": "document.querySelector('#pad').dataset.dy", "expect": "20"},
                ],
            }
            outcome = browser_gate.run(root, profile)
            self.assertEqual(outcome["status"], "PASS", outcome)
            self.assertTrue(outcome["evidence"]["browser_version"])
            statuses = {
                row["case_id"]: row["status"] for row in assembly_verify.run(root, profile)
            }
            self.assertEqual(statuses["browser"], "PASS")

    def test_duplicate_dom_ids_return_structured_failure_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text(
                "<!doctype html><meta name='viewport' content='width=device-width'>"
                "<span id='score'>0</span><span id='score'>0</span>",
                encoding="utf-8",
            )
            outcome = browser_gate.run(root, {
                "profile_id": "duplicate-id-test",
                "baseline_checks": {"duplicate_ids": True},
            })
            self.assertEqual(outcome["status"], "FAIL", outcome)
            evidence = outcome["evidence"]
            self.assertEqual(
                evidence["failure"]["code"], "duplicate-id",
            )
            self.assertEqual(
                evidence["failure"]["duplicate_ids"],
                [{"id": "score", "count": 2}],
            )
            self.assertEqual(evidence["affected_paths"], ["index.html"])
            self.assertTrue(evidence["browser_version"])


class BrowserRetryTest(unittest.TestCase):
    def test_only_transient_browser_startup_failure_is_retried(self):
        launches = []

        class Process:
            def __init__(self, index):
                self.index = index
                self.returncode = 0

            def communicate(self, timeout=None):
                launches.append(self.index)
                if self.index == 1:
                    self.returncode = 1
                    return b"", b"browser did not expose a debugging endpoint"
                return b'{"status":"PASS"}', b""

        @contextmanager
        def limited(*_args, **_kwargs):
            yield Process(len(launches) + 1)

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(browser_gate, "executable", return_value="browser"), \
                    patch.object(browser_gate.shutil, "which", return_value="node"), \
                    patch.object(browser_gate, "_limited_process", limited):
                result = browser_gate.run(Path(directory), {"steps": []})
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(launches, [1, 2])


@unittest.skipUnless(
    shutil.which("node") and browser_gate.executable()
    and (ROOT / "snake-game" / "index.html").is_file()
    and SNAKE_WEB_PROFILE.is_file(),
    "Node.js, Chromium and snake fixture are required",
)
class SnakeWebProfileTest(unittest.TestCase):
    def test_builtin_profile_enforces_dom_hud_swipe_persistence_and_audio(self):
        registry = VerificationProfileRegistry([
            ROOT / "backend" / "execution" / "profiles" / "packs",
        ])
        profile, = registry.bind(["snake-web-v1@1.0.0"])
        self.assertEqual(profile["profile_id"], "snake-web-v1")
        self.assertEqual(len(profile["manifest_hash"]), 71)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "snake"
            shutil.copytree(ROOT / "snake-game", root)
            script = root / "game.js"
            text = script.read_text(encoding="utf-8")
            text = text.replace(
                "let soundEnabled = true;",
                "let soundEnabled = (() => { try { return localStorage.getItem('snake-club-sound') !== '0'; } "
                "catch (error) { return true; } })();",
            )
            text = text.replace(
                "soundEnabled = !soundEnabled;\n"
                "    elements.soundToggle.setAttribute",
                "soundEnabled = !soundEnabled;\n"
                "    try { localStorage.setItem('snake-club-sound', soundEnabled ? '1' : '0'); } catch (error) {}\n"
                "    elements.soundToggle.setAttribute",
            )
            text = text.replace(
                "  updateInterface();\n  window.requestAnimationFrame",
                "  updateInterface();\n"
                "  elements.soundToggle.setAttribute('aria-pressed', String(soundEnabled));\n"
                "  elements.soundLabel.textContent = soundEnabled ? '音效 开' : '音效 关';\n"
                "  window.requestAnimationFrame",
            )
            script.write_text(text, encoding="utf-8")
            styles = root / "styles.css"
            styles.write_text(
                styles.read_text(encoding="utf-8").replace(
                    ".game-overlay[hidden] {\n  visibility: hidden;",
                    ".game-overlay[hidden] {\n  display: none;\n  visibility: hidden;",
                ),
                encoding="utf-8",
            )
            result, = browser_gate.run_template_profiles(root, [{
                **profile, "entry_path": "index.html",
            }])
            self.assertEqual(result["status"], "PASS", result)
            self.assertEqual(result["case_id"], "browser:snake-web-v1@1.0.0")


class ApiSurfaceTest(unittest.TestCase):
    def test_quality_and_release_routes_are_registered(self):
        from fastapi.testclient import TestClient
        from backend.main import create_app

        with tempfile.TemporaryDirectory() as directory:
            with TestClient(create_app(Path(directory) / "quality.sqlite3")) as client:
                project = client.post(
                    "/api/v1/projects",
                    json={"name": "质量视图", "description": ""},
                    headers={"Idempotency-Key": str(uuid4())},
                )
                self.assertEqual(project.status_code, 201, project.text)
                base = f"/api/v1/projects/{project.json()['id']}"
                quality = client.get(base + "/execution-quality")
                self.assertEqual(quality.status_code, 200, quality.text)
                self.assertFalse(quality.json()["tags"]["delivered"])
                releases = client.get(base + "/execution-releases")
                self.assertEqual(releases.status_code, 200, releases.text)
                self.assertEqual(releases.json()["items"], [])
                vectors = client.get(base + "/canonical-vectors")
                self.assertEqual(vectors.status_code, 200, vectors.text)
                self.assertEqual(vectors.json()["schema_version"], "canonical-vectors/v1")
                browsers = client.get(base + "/browser-profiles")
                self.assertEqual(browsers.status_code, 200, browsers.text)
                self.assertIn(
                    "verification/browser-baseline",
                    {row["profile_id"] for row in browsers.json()["profiles"]},
                )
                templates = client.get(base + "/template-packs")
                self.assertEqual(templates.status_code, 200, templates.text)
                self.assertEqual(
                    [
                        (row["template_id"], row["version"])
                        for row in templates.json()["packs"]
                    ],
                    [
                        ("docs/acceptance-report", "1.0.0"),
                        ("docs/acceptance-report", "2.0.0"),
                        ("node-test/base", "2.0.0"),
                        ("static-web/single-page", "2.0.0"),
                        ("static-web/single-page", "2.1.0"),
                        ("verification/static-web-baseline", "1.0.0"),
                        ("verification/static-web-baseline", "2.0.0"),
                    ],
                )
                detail = client.get(
                    base + "/template-packs/docs/acceptance-report/1.0.0",
                )
                self.assertEqual(detail.status_code, 200, detail.text)
                self.assertEqual(
                    detail.json()["manifest_hash"],
                    templates.json()["packs"][0]["manifest_hash"],
                )
                profiles = client.get(base + "/verification-profiles")
                self.assertEqual(profiles.status_code, 200, profiles.text)
                self.assertIn(
                    "verification/browser-baseline",
                    {row["profile_id"] for row in profiles.json()["profiles"]},
                )
                missing = client.get(
                    base + "/template-packs/docs/acceptance-report/9.9.9",
                )
                self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
