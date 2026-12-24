"""关键决策、相互冲突的制品与证据边界。"""
from types import SimpleNamespace

import pytest

from backend.discussions.spec_gaps import _engineering_checks
from discussion_orchestration.models import question_key


@pytest.mark.parametrize("platform,lines,expected", [
    ("Web", ["交付为可运行的 Web 应用，启动后可在本机浏览器打开页面"], set()),
    ("Web", ["提供一个单页Web应用"], set()),
    ("Android", ["交付形式：APK", "交付为可运行的 Web 应用"], {"engineering.compatibility"}),
    ("Android", ["交付形式：APK", "不再交付可运行的 Web 应用"], set()),
    ("Web", ["建议交付可运行的 Web 应用"], {"engineering.artifact"}),
    ("Web", ["交付可运行的 Web 应用截图"], {"engineering.artifact"}),
])
def test_delivery_evidence(platform, lines, expected):
    draft = SimpleNamespace(source_seqs=(1,), based_on_working_draft_id=None, scorecard_id=None)
    session = SimpleNamespace(working_base_of=lambda _: None, messages=[])
    failed = set()

    def observe(rule, scope, value, *, active, **kwargs):
        if active and not value and rule.rule_id in {"engineering.compatibility", "engineering.artifact"}:
            failed.add(rule.rule_id)

    _engineering_checks(session, draft, {"delivery_requirements": [f"目标平台：{platform}", *lines]}, {}, observe)
    assert failed == expected


def test_choices_merge_only_when_subject_and_alternatives_match():
    assert question_key("刷新页面后计数回到 0 可以接受吗？还是要求刷新后保留当前数值？") == question_key(
        "首版刷新页面后，计数值应该保留还是回到 0？")
    assert question_key("刷新后计数归零还是保留？") != question_key("刷新后筛选条件归零还是保留？")
    assert question_key("管理员刷新后计数归零还是保留？") != question_key("访客刷新后计数归零还是保留？")
