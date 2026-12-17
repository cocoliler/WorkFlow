"""组装阶段的路径约束：越界、重名、保留名与内容摘要。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import assembly  # noqa: E402
from backend.execution.runtime import ExecutionFailure  # noqa: E402


def evidence(node_id, deliverable_id, data=b"ok\n"):
    return {"id": deliverable_id, "node_id": node_id, "deliverable_id": deliverable_id,
            "path": deliverable_id, "sha256": sha256(data).hexdigest(), "size_bytes": len(data)}


class PathIssueTest(unittest.TestCase):
    def test_accepts_nested_relative_path(self):
        self.assertIsNone(assembly.path_issue("src/todo/main.py"))

    def test_normalizes_backslashes(self):
        self.assertIsNone(assembly.path_issue("pkg\\mod.py"))

    def test_rejects_absolute_and_drive_paths(self):
        self.assertEqual(assembly.path_issue("/etc/todo.py"), "path must be relative")
        self.assertEqual(assembly.path_issue("C:/todo.py"), "path must be relative")

    def test_rejects_traversal_and_empty_segments(self):
        for value in ("../todo.py", "src/../../todo.py", "src//todo.py", "src/./todo.py", "src/"):
            with self.subTest(value=value):
                self.assertIsNotNone(assembly.path_issue(value))

    def test_rejects_unsupported_suffix(self):
        self.assertIn("unsupported file type", assembly.path_issue("todo.exe"))
        self.assertIn("unsupported file type", assembly.path_issue("Makefile"))

    def test_rejects_reserved_windows_names(self):
        self.assertEqual(assembly.path_issue("CON.py"), "reserved file name")
        self.assertEqual(assembly.path_issue("pkg/lpt1.md"), "reserved file name")

    def test_rejects_blank_path(self):
        self.assertEqual(assembly.path_issue("  "), "path is empty")
        self.assertEqual(assembly.path_issue(None), "path is empty")


class PortPathsTest(unittest.TestCase):
    def test_reads_paths_and_inferred_flags(self):
        binding = {"ir": {"nodes": [{"node_id": "T1", "output_ports": [
            {"id": "D1", "target_path": "todo_store.py", "target_path_inferred": False},
            {"id": "D2", "target_path": "d2.py", "target_path_inferred": True},
            {"id": "D3"}]}]}}
        self.assertEqual(assembly.port_paths(binding), {("T1", "D1"): ("todo_store.py", False),
                                                        ("T1", "D2"): ("d2.py", True)})


class PlanTest(unittest.TestCase):
    def test_missing_target_is_reported(self):
        entries, issues = assembly.plan([evidence("T1", "D1")], {})
        self.assertEqual(entries, [])
        self.assertEqual([item["code"] for item in issues], ["ASSEMBLY_PATH_MISSING"])

    def test_duplicate_path_is_case_insensitive(self):
        paths = {("T1", "D1"): ("Todo.py", False), ("T1", "D2"): ("todo.py", False)}
        entries, issues = assembly.plan([evidence("T1", "D1"), evidence("T1", "D2")], paths)
        self.assertEqual([item["target_path"] for item in entries], ["Todo.py"])
        self.assertEqual([item["code"] for item in issues], ["ASSEMBLY_PATH_DUPLICATE"])

    def test_invalid_path_keeps_other_entries(self):
        paths = {("T1", "D1"): ("../escape.py", False), ("T1", "D2"): ("safe.py", True)}
        entries, issues = assembly.plan([evidence("T1", "D1"), evidence("T1", "D2")], paths)
        self.assertEqual([item["target_path"] for item in entries], ["safe.py"])
        self.assertTrue(entries[0]["target_path_inferred"])
        self.assertEqual([item["code"] for item in issues], ["ASSEMBLY_PATH_INVALID"])


class MaterializeTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / assembly.ASSEMBLY_DIR
        self.payload = b"print('ok')\n"

    def tearDown(self):
        self.directory.cleanup()

    def entries(self, target_path):
        return [{"target_path": target_path, "sha256": sha256(self.payload).hexdigest(),
                 "size_bytes": len(self.payload)}]

    def test_writes_nested_files_with_verified_content(self):
        entries = self.entries("pkg/todo.py")
        assembly.materialize(self.root, entries, lambda item: self.payload)
        self.assertEqual((self.root / "pkg/todo.py").read_bytes(), self.payload)

    def test_digest_mismatch_stops_assembly(self):
        with self.assertRaises(ExecutionFailure) as caught:
            assembly.materialize(self.root, self.entries("todo.py"), lambda item: b"changed\n")
        self.assertEqual(caught.exception.code, "ASSEMBLY_CONTENT_CHANGED")
        self.assertFalse((self.root / "todo.py").exists())

    def test_escaping_path_is_refused_even_if_plan_was_bypassed(self):
        with self.assertRaises(ExecutionFailure) as caught:
            assembly.materialize(self.root, self.entries("../escape.py"), lambda item: self.payload)
        self.assertEqual(caught.exception.code, "ASSEMBLY_PATH_INVALID")


class ClassificationTest(unittest.TestCase):
    def test_test_deliverable_on_implementation_node_is_self_authored(self):
        paths = {("T1", "D1"): ("todo_store.py", False), ("T1", "D2"): ("test_store.py", False),
                 ("T2", "D3"): ("test_ui.py", False)}
        entries, _ = assembly.plan([evidence("T1", "D1"), evidence("T1", "D2"), evidence("T2", "D3")], paths)
        roles = {entry["target_path"]: (entry["role"], entry["self_authored"]) for entry in entries}
        self.assertEqual(roles["todo_store.py"], ("CODE", False))
        self.assertEqual(roles["test_store.py"], ("TEST", True))
        self.assertEqual(roles["test_ui.py"], ("TEST", False))

    def test_classify_recognizes_docs_and_data(self):
        self.assertEqual(assembly.classify("README.md"), "DOC")
        self.assertEqual(assembly.classify("notes.txt"), "DOC")
        self.assertEqual(assembly.classify("fixtures.json"), "DATA")
        self.assertEqual(assembly.classify("pkg/todo.py"), "CODE")


if __name__ == "__main__":
    unittest.main()
