"""Presentation guidance uses the existing role contracts and preserves evidence."""
import json
import unittest

from backend.roles.contracts import build_messages, output_model, validate_output
from tests.test_role_contracts import frozen, task


class RoleReadingGuidanceTests(unittest.TestCase):
    def test_distinct_guidance_and_the_same_schema_for_each_role(self):
        anchors = {
            "host": "暂定边界", "product": "用户明确要求", "designer": "失败或恢复",
            "architect": "实际验证结果", "critic": "不重抄问题清单", "reviewer": "仍未验证",
        }
        for role, guidance in anchors.items():
            with self.subTest(role=role):
                request = task(role, draft=frozen()) if role == "reviewer" else task(role)
                system, user = build_messages(request)
                self.assertIn(guidance, system["content"])
                self.assertIn("需求、风险、反例、验收条件及引用依据", system["content"])
                self.assertIn("不强制套用固定章节", system["content"])
                schema = json.loads(system["content"].splitlines()[-1])
                self.assertEqual(schema, output_model(request).model_json_schema())
                self.assertEqual(json.loads(user["content"])["messages"][0]["seq"], 7)

    def test_complete_markdown_and_unverified_acceptance_survive_validation(self):
        request = task("architect")
        body = (
            "## 推荐方案\n共用事务，避免超额预约。\n\n"
            "## 反例与风险\n- 拉长事务会阻塞查询。\n- 重试必须保持同一请求键。\n\n"
            "## 验收建议\n并发提交两次，仅一次成功。此验证尚未执行。依据 #7。"
        )
        output = validate_output(request, json.dumps({
            "text": body, "source_seqs": [7], "basis": "evidence",
            "plain_summary": "建议共用事务。并发验收尚未执行。",
            "verification": "并发提交两次，仅一次成功。",
        }, ensure_ascii=False))
        self.assertEqual(output.text, body)
        self.assertEqual(output.source_seqs, [7])
        self.assertEqual(output.verification, "并发提交两次，仅一次成功。")
