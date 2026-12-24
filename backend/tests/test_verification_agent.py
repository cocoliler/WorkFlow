"""独立验证代理：输出约束、独立测试执行与归因。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import verification_agent  # noqa: E402
from backend.execution.model import ModelReply  # noqa: E402
from backend.execution.runtime import ExecutionFailure  # noqa: E402

SERVICE = "def double(value):\n    return value * 2\n"
PASSING_TEST = """
from unittest import TestCase
from todo import double

class DoubleTest(TestCase):
    def test_double(self):
        self.assertEqual(double(2), 4)
"""


def reply(text):
    return ModelReply(text, (), 100, 50, 150, "stop")


class _Provider:
    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = 0

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        self.calls += 1
        text = self.texts.pop(0)
        if isinstance(text, Exception):
            raise text
        return reply(text)


def payload(content, path="verification/test_todo.py"):
    return json.dumps({"tests": [{"path": path, "content": content}]})


class ParseTest(unittest.TestCase):
    def test_accepts_single_valid_test(self):
        tests = verification_agent._parse(reply(payload(PASSING_TEST)), "")
        self.assertEqual([item["path"] for item in tests], ["verification/test_todo.py"])

    def test_rejects_path_outside_verification(self):
        with self.assertRaises(ExecutionFailure) as caught:
            verification_agent._parse(reply(payload(PASSING_TEST, "test_todo.py")), "")
        self.assertEqual(caught.exception.code, "AGENT_TEST_INVALID")

    def test_rejects_syntax_error_before_writing(self):
        with self.assertRaises(ExecutionFailure) as caught:
            verification_agent._parse(reply(payload("def broken(:\n")), "")
        self.assertEqual(caught.exception.code, "AGENT_TEST_INVALID")

    def test_rejects_malformed_envelope(self):
        with self.assertRaises(ExecutionFailure) as caught:
            verification_agent._parse(reply("not json"), "")
        self.assertEqual(caught.exception.code, "AGENT_OUTPUT_INVALID")

    def test_rejects_credential_material(self):
        with self.assertRaises(ExecutionFailure) as caught:
            verification_agent._parse(reply(payload("SECRET_KEY = 'sk-live-1234567890abcdef'\n")), "sk-live")
        self.assertEqual(caught.exception.code, "CREDENTIAL_MATERIAL_DETECTED")


class ExecuteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "todo.py").write_text(SERVICE, encoding="utf-8")
        self.entries = [{"target_path": "todo.py", "role": "CODE"}]
        self.binding = {"ir": {"nodes": [{"node_id": "T1", "objective": "double",
                                          "acceptance_criteria": ["double(2) == 4"]}]}}

    def tearDown(self):
        self.directory.cleanup()

    def execute(self, provider, secret=""):
        return verification_agent.execute(provider, secret, self.root, self.entries, self.binding,
                                          lambda item: (self.root / item["target_path"]).read_bytes())

    def test_independent_tests_run_and_pass(self):
        provider = _Provider([payload(PASSING_TEST)])
        result = self.execute(provider)
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual(result["attempts"], 1)
        self.assertEqual([item["case_id"] for item in result["checks"]], ["agent:compile", "agent:unittest"])
        self.assertTrue(all(item["status"] == "PASS" for item in result["checks"]))
        self.assertEqual([item["path"] for item in result["files"]], ["verification/test_todo.py"])

    def test_invalid_output_is_retried_once(self):
        provider = _Provider(["{}", payload(PASSING_TEST)])
        result = self.execute(provider)
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(provider.calls, 2)

    def test_two_invalid_replies_fail_the_agent(self):
        provider = _Provider(["{}", "{}"])
        result = self.execute(provider)
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual(result["message"], "AGENT_TESTS_INVALID")
        self.assertEqual(provider.calls, 2)

    def test_provider_failure_is_an_agent_error(self):
        result = self.execute(_Provider([ExecutionFailure("MODEL_RATE_LIMIT")]))
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual(result["message"], "MODEL_RATE_LIMIT")

    def test_failing_independent_test_is_reported_with_output(self):
        failing = PASSING_TEST.replace("4", "5")
        result = self.execute(_Provider([payload(failing)]))
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("FAILED", result["checks"][1]["stderr_tail"])


class RouteTest(unittest.TestCase):
    def test_route_reflects_which_suite_failed(self):
        passed = {"status": "PASSED", "checks": [], "files": [], "usage": {}, "attempts": 1, "message": ""}
        failed = {**passed, "status": "FAILED"}
        broken = {**passed, "status": "ERROR"}
        self.assertEqual(verification_agent.route(True, passed), "PASSED")
        self.assertEqual(verification_agent.route(False, passed), "SELF_TEST_DEFECT")
        self.assertEqual(verification_agent.route(True, failed), "TEST_DEFECT")
        self.assertEqual(verification_agent.route(False, failed), "IMPLEMENTATION_DEFECT")
        self.assertEqual(verification_agent.route(True, broken), "AGENT_ERROR")
        self.assertIsNone(verification_agent.route(True, None))


if __name__ == "__main__":
    unittest.main()
