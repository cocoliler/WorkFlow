"""Regression coverage for the lifecycle optimization loop."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import (  # noqa: E402
    artifact_bundle, assembly, assembly_verify, browser_gate, canonical_vectors,
    node_cache, node_checkpoint, release_manifest,
)
from backend.execution.compiler import digest  # noqa: E402
from backend.execution.graph_runner import edge_matches  # noqa: E402
from backend.execution.real_runtime import WorkspaceTools, execute_real_node  # noqa: E402
from backend.execution.runtime import ExecutionFailure, _Workspace, prepare_workspace  # noqa: E402
from backend.planning.contracts import (  # noqa: E402
    change_classification, compile_task_contract, verify_spec,
)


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
              material_json TEXT, created_at TEXT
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
            _Workspace(workspace).write("result.py", payload)
            evidence = [{
                "id": "a1", "deliverable_id": "app", "path": "result.py",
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


class CanonicalVectorTest(unittest.TestCase):
    def test_registry_is_host_owned_and_rejects_bad_profile_targets(self):
        registry = canonical_vectors.profiles()
        profile, = registry["profiles"]
        self.assertEqual(profile["profile_id"], "snake-core-v1")
        self.assertEqual(len(profile["profile_hash"]), 64)
        with self.assertRaises(ExecutionFailure) as caught:
            canonical_vectors.validate_bindings([{
                "profile_id": "snake-core-v1", "target_path": "../outside.js",
            }])
        self.assertEqual(caught.exception.code, "CANONICAL_VECTOR_PROFILE_INVALID")

    @unittest.skipUnless((ROOT / "snake-game" / "game-core.js").is_file(), "snake case fixture missing")
    def test_named_case_passes_builtin_vectors_and_bad_module_fails(self):
        passed = canonical_vectors.run(
            ROOT / "snake-game",
            [{"profile_id": "snake-core-v1", "target_path": "game-core.js"}],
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
            )
            self.assertEqual(failed[0]["status"], "FAIL")


class ReleaseManifestTest(unittest.TestCase):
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
              run_id TEXT, case_id TEXT, status TEXT, exit_code INTEGER, duration_ms INTEGER, origin TEXT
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
            "INSERT INTO execution_verifications VALUES (?,'compile','PASS',0,10,'HOST')", (run_id,),
        )
        connection.execute(
            "INSERT INTO execution_verifications VALUES (?,'unittest','PASS',0,10,'HOST')", (run_id,),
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
            statuses = {
                row["case_id"]: row["status"] for row in assembly_verify.run(root, profile)
            }
            self.assertEqual(statuses["browser"], "PASS")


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
                self.assertEqual(
                    vectors.json()["profiles"][0]["profile_id"], "snake-core-v1",
                )


if __name__ == "__main__":
    unittest.main()
