"""宿主独立验证：真实退出码决定 PASS/FAIL，输出只保留尾部。"""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import assembly_verify  # noqa: E402
from backend.execution.runtime import ExecutionFailure  # noqa: E402


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip(), encoding="utf-8")

    def statuses(self, results):
        return [(item["case_id"], item["status"]) for item in results]

    def test_passes_compile_tests_and_entry(self):
        self.write("todo.py", "def double(value):\n    return value * 2\n")
        self.write("test_todo.py", """
            from unittest import TestCase
            from todo import double

            class DoubleTest(TestCase):
                def test_double(self):
                    self.assertEqual(double(2), 4)
        """)
        self.write("demo.py", "from todo import double\nassert double(3) == 6\nprint('ok')\n")
        results = assembly_verify.run(self.root)
        self.assertEqual(self.statuses(results), [("compile", "PASS"), ("unittest", "PASS"), ("entry", "PASS")])
        self.assertTrue(all(item["exit_code"] == 0 for item in results))

    def test_failing_test_reports_fail_with_output_tail(self):
        self.write("todo.py", "def double(value):\n    return value\n")
        self.write("test_todo.py", """
            from unittest import TestCase
            from todo import double

            class DoubleTest(TestCase):
                def test_double(self):
                    self.assertEqual(double(2), 4)
        """)
        results = assembly_verify.run(self.root)
        self.assertEqual(self.statuses(results),
                         [("compile", "PASS"), ("unittest", "FAIL"), ("entry", "NOT_RUN")])
        self.assertNotEqual(results[1]["exit_code"], 0)
        self.assertIn("FAILED", results[1]["stderr_tail"])

    def test_failing_entry_is_not_accepted(self):
        self.write("self_check.py", "raise SystemExit('self check failed')\n")
        results = assembly_verify.run(self.root)
        self.assertEqual(self.statuses(results),
                         [("compile", "PASS"), ("unittest", "NOT_RUN"), ("entry", "FAIL")])
        self.assertIn("self check failed", results[2]["stderr_tail"])

    def test_absent_tests_and_entry_are_not_run(self):
        self.write("todo.py", "value = 1\n")
        results = assembly_verify.run(self.root)
        self.assertEqual(self.statuses(results),
                         [("compile", "PASS"), ("unittest", "NOT_RUN"), ("entry", "NOT_RUN")])
        self.assertEqual([item["stderr_tail"] for item in results[1:]], ["NO_TEST_FILES", "NO_ENTRY_FILE"])

    def test_suffix_named_tests_are_discovered(self):
        self.write("todo.py", "def double(value):\n    return value\n")
        self.write("d1_test.py", """
            from unittest import TestCase
            from todo import double

            class DoubleTest(TestCase):
                def test_double(self):
                    self.assertEqual(double(2), 4)
        """)
        results = assembly_verify.run(self.root)
        self.assertEqual(self.statuses(results),
                         [("compile", "PASS"), ("unittest", "FAIL"), ("entry", "NOT_RUN")])

    def test_demo_suffix_file_is_used_as_entry(self):
        self.write("d4_demo.py", "print('demo ok')\n")
        results = assembly_verify.run(self.root)
        self.assertEqual(self.statuses(results),
                         [("compile", "PASS"), ("unittest", "NOT_RUN"), ("entry", "PASS")])
        self.assertIn("demo ok", results[2]["stdout_tail"])

    def test_syntax_error_fails_compile(self):
        self.write("broken.py", "def broken(:\n    pass\n")
        results = assembly_verify.run(self.root)
        self.assertEqual(results[0]["status"], "FAIL")
        self.assertNotEqual(results[0]["exit_code"], 0)

    def test_output_tail_is_bounded(self):
        self.write("demo.py", "import sys\nsys.stdout.write('x' * 8000)\n")
        results = assembly_verify.run(self.root)
        self.assertEqual(results[-1]["status"], "PASS")
        self.assertLessEqual(len(results[-1]["stdout_tail"]), assembly_verify.MAX_TAIL)

    def test_timeout_is_not_a_pass(self):
        # 与交付验证一致，直接使用安装版解释器，避免 venv 转发器在作业限制下多起一个进程。
        argv = [str(assembly_verify.registered_interpreter()), "-c", "import time; time.sleep(5)"]
        outcome = assembly_verify._execute(self.root, argv, 0.2)
        self.assertEqual(outcome["status"], "FAIL")
        self.assertIsNone(outcome["exit_code"])

    def test_cleanup_removes_interpreter_cache(self):
        self.write("todo.py", "value = 1\n")
        assembly_verify.run(self.root)
        self.assertTrue(any(self.root.rglob("__pycache__")))
        assembly_verify.cleanup(self.root)
        self.assertEqual(list(self.root.rglob("__pycache__")), [])

    def test_cold_run_replays_checks_from_archive(self):
        self.write("todo.py", "value = 1\n")
        self.write("test_todo.py", """
            from unittest import TestCase
            from todo import value

            class ValueTest(TestCase):
                def test_value(self):
                    self.assertEqual(value, 1)
        """)
        self.write("verification/test_extra.py", """
            from unittest import TestCase
            from todo import value

            class ExtraTest(TestCase):
                def test_value(self):
                    self.assertEqual(value, 1)
        """)
        from zipfile import ZipFile
        archive = self.root.parent / "delivery.zip"
        with ZipFile(archive, "w") as bundle:
            for name in ("todo.py", "test_todo.py", "verification/test_extra.py"):
                bundle.write(self.root / name, name)
        target = self.root / "cold"
        results = assembly_verify.cold_run(archive, target)
        self.assertEqual([(item["case_id"], item["status"]) for item in results],
                         [("cold:compile", "PASS"), ("cold:unittest", "PASS"),
                          ("cold:entry", "NOT_RUN"), ("cold:agent", "PASS")])

    def test_extract_refuses_entries_outside_target(self):
        from zipfile import ZipFile
        archive = self.root.parent / "escape.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("../escape.py", "print(1)\n")
        with self.assertRaises(ExecutionFailure) as caught:
            assembly_verify.extract(archive, self.root / "cold")
        self.assertEqual(caught.exception.code, "ASSEMBLY_PATH_INVALID")


if __name__ == "__main__":
    unittest.main()
