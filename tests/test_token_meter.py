"""Content-aware token estimation, adaptive budget, deterministic compaction summary and cost accounting."""

import json
from time import monotonic

from backend.execution import real_runtime, token_meter
from backend.execution.delegation import Budget


def budget(total=200_000, calls=5, seconds=30):
    return Budget({"total_tokens": total, "model_calls": calls, "tool_calls": 10,
                   "output_tokens": 4096, "max_repairs": 0, "duration_seconds": seconds})


def test_content_aware_token_estimate_distinguishes_cjk_ascii_and_code():
    assert token_meter.estimate_text_tokens("") == 0
    chinese = token_meter.estimate_text_tokens("影院在线选座系统")
    ascii_word = token_meter.estimate_text_tokens("cinemaseatbooking")
    assert chinese == 8  # 8 个汉字按 ~1 token/字估算，不再按字节统一除 3 低估
    assert ascii_word == 5  # 16 个英文字符按 ~4 字符/token 计数
    assert ascii_word < chinese
    digits = token_meter.estimate_text_tokens("20270101123456")
    assert digits < len("20270101123456")
    long_code = token_meter.estimate_text_tokens("def handle(state, request):\n    return {'state': state}")
    assert 5 <= long_code <= 30
    assert token_meter.estimate_text_tokens("a" * 400) == 100


def test_prompt_estimate_counts_messages_tools_and_applies_calibration():
    messages = [{"role": "system", "content": "权限约束 " * 50},
                {"role": "assistant", "content": None,
                 "tool_calls": [{"id": "c1", "function": {"name": "write_candidate",
                                                          "arguments": json.dumps({"deliverable_id": "page", "content": "x" * 400})}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    tools = [{"type": "function", "function": {"name": "submit", "description": "提交产物", "parameters": {"type": "object"}}}]
    base = token_meter.estimate_prompt_tokens(messages)
    with_tools = token_meter.estimate_prompt_tokens(messages, tools)
    assert with_tools > base > 40
    calibrated = token_meter.estimate_prompt_tokens(messages, tools, calibration=1.5)
    assert calibrated >= int(with_tools * 1.5)
    # 校准系数被限制在安全区间，异常值不会把预算放大/缩小到失控。
    assert token_meter.estimate_prompt_tokens(messages, tools, calibration=99) == token_meter.estimate_prompt_tokens(
        messages, tools, calibration=token_meter.MAX_CALIBRATION)
    assert token_meter.estimate_prompt_tokens(messages, tools, calibration=0.001) == token_meter.estimate_prompt_tokens(
        messages, tools, calibration=token_meter.MIN_CALIBRATION)


def test_calibration_ewma_learns_from_actual_usage_and_bounds_outliers():
    calibration, samples = token_meter.update_calibration(1.0, 0, estimated=1000, actual=1500)
    assert samples == 1 and calibration == 1.5
    calibration, samples = token_meter.update_calibration(calibration, samples, estimated=1000, actual=1000)
    assert samples == 2 and abs(calibration - (1.5 * 0.65 + 1.0 * 0.35)) < 1e-6
    assert token_meter.update_calibration(1.0, 0, 1000, 50_000)[0] == token_meter.MAX_CALIBRATION
    assert token_meter.update_calibration(1.0, 0, 1000, 10)[0] == token_meter.MIN_CALIBRATION
    assert token_meter.update_calibration(1.7, 2, 0, 500) == (1.7, 2)


def test_budget_observes_latency_pressure_and_shrinks_output_cap(monkeypatch):
    current = budget(calls=5, seconds=30)
    assert current.time_pressure() == 1.0  # 尚无观测延迟
    assert current.adaptive_output_cap(2000) == 2000
    current.observe_model_call(400, estimated_tokens=1000, actual_input_tokens=1500, output_tokens=200)
    current.observe_model_call(400)
    current.observe_model_call(400)
    assert current.latency_ms == 400
    assert current.calibration == 1.5 and current.calibration_samples == 1
    pressure = current.time_pressure()
    assert 0 < pressure < 1  # 5 次 ×0.4s = 2s，预算 30s，时间充裕
    assert current.adaptive_output_cap(2000) == 2000
    current.deadline = monotonic() + 0.5  # 剩余 0.5s 无法覆盖 5 次调用 → 压力约 4
    tight = current.time_pressure()
    assert tight > 1
    shrunk = current.adaptive_output_cap(2000)
    assert 256 <= shrunk < 2000
    assert current.adaptive_output_cap(200) == 200  # 接近下限时不再收缩
    current.deadline = monotonic() - 1  # 已过期视作最大压力
    assert current.time_pressure() == 10.0
    assert 256 <= current.adaptive_output_cap(4096) < 4096
    # 子会话继承模型名、延迟观测与校准系数
    parent = Budget({"total_tokens": 200_000, "model_calls": 20, "tool_calls": 40,
                     "output_tokens": 4096, "max_repairs": 0, "duration_seconds": 40})
    parent.model_name = "deepseek-test"
    parent.observe_model_call(250, 1000, 1200, 50)
    child = parent.reserve(20_000, implementation=True)
    assert child.model_name == "deepseek-test" and child.latency_ms == 250
    assert child.calibration == parent.calibration and child.calibration_samples == 1


def test_cost_accounting_uses_rates_cache_hits_and_env_overrides(monkeypatch):
    monkeypatch.delenv("FLOWSTUDIO_MODEL_RATES", raising=False)
    monkeypatch.delenv("FLOWSTUDIO_PRICE_INPUT_PER_MILLION", raising=False)
    monkeypatch.delenv("FLOWSTUDIO_PRICE_OUTPUT_PER_MILLION", raising=False)
    chat = token_meter.estimate_cost_usd("deepseek-chat", 1_000_000, 1_000_000)
    assert abs(chat - (0.27 + 1.10)) < 1e-6
    cached = token_meter.estimate_cost_usd("deepseek-chat", 1_000_000, 0, cache_hit_tokens=500_000)
    assert abs(cached - (500_000 * 0.27 + 500_000 * 0.07) / 1_000_000) < 1e-6
    assert cached < token_meter.estimate_cost_usd("deepseek-chat", 1_000_000, 0)
    unknown = token_meter.estimate_cost_usd("some-other-model", 1_000_000, 1_000_000)
    assert abs(unknown - (0.50 + 1.50)) < 1e-6
    monkeypatch.setenv("FLOWSTUDIO_PRICE_INPUT_PER_MILLION", "2")
    monkeypatch.setenv("FLOWSTUDIO_PRICE_OUTPUT_PER_MILLION", "4")
    assert abs(token_meter.estimate_cost_usd("deepseek-chat", 1_000_000, 1_000_000) - 6.0) < 1e-6
    monkeypatch.setenv("FLOWSTUDIO_MODEL_RATES", json.dumps({"deepseek-chat": {"input": 1, "output": 2}}))
    assert abs(token_meter.estimate_cost_usd("deepseek-chat", 1_000_000, 1_000_000) - 3.0) < 1e-6


def test_usage_summary_aggregates_successful_calls_by_model_and_ignores_failed_or_invalid():
    payloads = [
        {"status": "SUCCEEDED", "model": "deepseek-chat", "input_tokens": 1000, "output_tokens": 200,
         "total_tokens": 1200, "estimated_cost_usd": 0.012},
        {"status": "SUCCEEDED", "model": "deepseek-chat", "input_tokens": 500, "output_tokens": 100,
         "total_tokens": 600, "cache_hit_tokens": 300},
        {"status": "FAILED", "model": "deepseek-chat", "input_tokens": 9000, "output_tokens": 10, "total_tokens": 9010},
        {"status": "SUCCEEDED", "model": "deepseek-chat", "input_tokens": 10, "output_tokens": 10, "total_tokens": 999},
        {"status": "SUCCEEDED", "model": "deepseek-reasoner", "input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
    ]
    summary = token_meter.summarize_usage(payloads)
    assert summary["model_calls"] == 3
    assert summary["input_tokens"] == 1600 and summary["output_tokens"] == 350 and summary["total_tokens"] == 1950
    assert set(summary["models"]) == {"deepseek-chat", "deepseek-reasoner"}
    assert summary["models"]["deepseek-chat"]["calls"] == 2
    expected_second = token_meter.estimate_cost_usd("deepseek-chat", 500, 100, 300)
    assert abs(summary["models"]["deepseek-chat"]["estimated_cost_usd"] - (0.012 + expected_second)) < 1e-6
    assert summary["estimated_cost_usd"] > summary["models"]["deepseek-chat"]["estimated_cost_usd"]


def test_compaction_builds_deterministic_history_summary_and_reports_metrics():
    from types import SimpleNamespace

    digest = "a" * 64
    history = [
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "write_candidate",
                                      "arguments": json.dumps({"deliverable_id": "page", "expected_sha256": None,
                                                               "content": "页" * 60_000})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"deliverable_id": "page", "sha256": digest})},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c2", "type": "function",
                         "function": {"name": "submit", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2",
         "content": json.dumps({"status": "FAILED", "issues": [{"code": "PYTHON_SYNTAX", "message": "bad"}]})},
    ]
    frozen = [{"role": "system", "content": "permissions"}, {"role": "user", "content": "signed constraints"}]
    messages = [*frozen, *history]
    tools = SimpleNamespace(list_workspace=lambda: {"candidates": [{"deliverable_id": "page", "sha256": digest}]})
    events = []
    current = budget(total=500_000, calls=10, seconds=60)
    current.model_name = "deepseek-chat"
    assert real_runtime._compact_context(messages, [], current, tools, None, [], ["记住约束"], None,
                                         lambda *event: events.append(event)) is True
    assert messages[:2] == frozen
    state = json.loads(messages[-1]["content"].removeprefix("Current work state: "))
    assert state["earlier_action_count"] == 2
    actions = state["earlier_actions"]
    assert [item["tool"] for item in actions] == ["write_candidate", "submit"]
    assert actions[0]["target"] == "page" and actions[0]["detail"] == "sha256:" + digest[:12]
    assert actions[1]["status"] == "FAILED" and actions[1]["detail"] == "PYTHON_SYNTAX"
    assert state["parent_notes"] == ["记住约束"]
    payload = events[0][1]
    assert events[0][0] == "agent.context.compacted"
    assert payload["summarized_actions"] == 2
    assert payload["estimated_tokens_after"] < payload["estimated_tokens_before"]
    # 再次运行结果需确定（同一历史得到同样摘要），避免上下文漂移。
    messages_again = [*frozen, *history]
    real_runtime._compact_context(messages_again, [], current, tools, None, [], ["记住约束"], None, lambda *_: None)
    assert json.loads(messages_again[-1]["content"].removeprefix("Current work state: ")) == state


def test_journal_usage_summary_reads_persisted_model_completed_events():
    import sqlite3

    from backend.execution import journal

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE run_events (run_id TEXT, seq INTEGER, event_id TEXT, body_json TEXT)")
    events = [
        {"type": "model.completed", "payload": {"status": "SUCCEEDED", "model": "deepseek-chat", "input_tokens": 1000,
                                                "output_tokens": 200, "total_tokens": 1200, "estimated_cost_usd": 0.01}},
        {"type": "model.completed", "payload": {"status": "SUCCEEDED", "model": "deepseek-chat", "input_tokens": 400,
                                                "output_tokens": 100, "total_tokens": 500, "cache_hit_tokens": 100}},
        {"type": "model.completed", "payload": {"status": "FAILED", "model": "deepseek-chat", "input_tokens": 9000,
                                                "output_tokens": 0, "total_tokens": 9000}},
        {"type": "tool.completed", "payload": {"tool": "submit", "status": "SUCCEEDED"}},
    ]
    for seq, event in enumerate(events, 1):
        conn.execute("INSERT INTO run_events VALUES (?,?,?,?)",
                     ("run-1", seq, f"e{seq}", json.dumps(event, ensure_ascii=False)))
    usage = journal.usage_summary(conn, "run-1")
    assert usage["model_calls"] == 2
    assert usage["input_tokens"] == 1400 and usage["output_tokens"] == 300 and usage["total_tokens"] == 1700
    expected_cost = 0.01 + token_meter.estimate_cost_usd("deepseek-chat", 400, 100, 100)
    assert abs(usage["estimated_cost_usd"] - expected_cost) < 1e-6
    assert usage["models"]["deepseek-chat"]["calls"] == 2
    empty = journal.usage_summary(conn, "missing-run")
    assert empty["model_calls"] == 0 and empty["estimated_cost_usd"] == 0.0
