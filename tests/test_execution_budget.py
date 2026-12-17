"""Regression coverage for byte-safe prompt accounting and derived budgets."""

from collections import deque
from types import SimpleNamespace

from backend.execution.compiler import DEEPSEEK_PROFILE, node_budget, run_budget_limits
from backend.execution.delegation import Budget
from backend.execution.real_runtime import (
    BYTES_PER_TOKEN,
    MAX_CONTEXT_TOKENS,
    OUTPUT_TOKEN_LIMIT,
    TOKEN_ENVELOPE_RESERVE,
    _compact_context,
    _prompt_bytes,
    _run_model,
    _token_estimate,
)


class Provider:
    model = "budget-test"

    def __init__(self):
        self.max_tokens = None

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        self.max_tokens = max_tokens
        return SimpleNamespace(
            text="",
            calls=(),
            input_tokens=2500,
            output_tokens=500,
            total_tokens=3000,
            finish_reason="stop",
        )


def limits(total_tokens=12000):
    return {
        "model_calls": 6,
        "tool_calls": 16,
        "total_tokens": total_tokens,
        "output_tokens": OUTPUT_TOKEN_LIMIT,
        "duration_seconds": 90,
        "max_repairs": 2,
    }


def test_screenshot_sized_prompt_is_charged_in_tokens_not_bytes():
    messages = [
        {"role": "system", "content": "s" * 1200},
        {"role": "user", "content": "u" * 10800},
        {"role": "assistant", "content": None, "tool_calls": []},
        {"role": "tool", "tool_call_id": "x", "content": "r" * 1200},
    ]
    prompt_bytes = _prompt_bytes(messages, [])
    context_tokens = _token_estimate(prompt_bytes)
    assert prompt_bytes > 12000
    assert context_tokens == (prompt_bytes + BYTES_PER_TOKEN - 1) // BYTES_PER_TOKEN
    assert context_tokens < prompt_bytes

    budget, provider, events = Budget(limits()), Provider(), []
    _run_model(
        provider,
        messages,
        [],
        budget,
        lambda kind, payload, activity_id=None: events.append((kind, payload)),
        lambda: None,
        lambda: False,
    )

    started = next(payload for kind, payload in events if kind == "model.started")
    assert started["prompt_bytes"] == prompt_bytes
    assert started["context_tokens"] == context_tokens
    assert started["reservation_tokens"] == context_tokens + TOKEN_ENVELOPE_RESERVE + started["max_tokens"]
    assert started["reservation_tokens"] <= 12000
    assert provider.max_tokens == min(
        OUTPUT_TOKEN_LIMIT,
        12000 - context_tokens - TOKEN_ENVELOPE_RESERVE,
    )
    assert budget.tokens == 9000


def test_node_and_run_budgets_scale_with_verified_outputs():
    one = node_budget(1)
    two = node_budget(2)
    assert (one["model_calls"], one["tool_calls"], one["total_tokens"], one["output_tokens"]) == (
        6, 16, 32000, 8192,
    )
    assert two["model_calls"] > one["model_calls"]
    assert two["tool_calls"] > one["tool_calls"]
    assert two["total_tokens"] > one["total_tokens"]

    ir = {
        "resource_bindings": [{
            "binding_id": "deepseek",
            "profile_revision": DEEPSEEK_PROFILE,
        }],
        "nodes": [
            {"kind": "agent", "resource_binding_id": "deepseek", "output_ports": [{"id": f"out-{index}"}]}
            for index in range(4)
        ],
    }
    calculated = run_budget_limits(ir)
    assert calculated["model_calls"] >= 24
    assert calculated["total_tokens"] == 128000


def test_compaction_threshold_uses_context_tokens():
    frozen = [
        {"role": "system", "content": "s" * 3000},
        {"role": "user", "content": "u" * 5000},
    ]
    messages = [
        *frozen,
        {"role": "assistant", "content": "a" * 5000},
        {"role": "tool", "tool_call_id": "x", "content": "r" * 5000},
    ]
    tools = SimpleNamespace(list_workspace=lambda: {"candidates": []})
    events = []
    assert _compact_context(
        messages,
        [],
        SimpleNamespace(tokens=12000, output_tokens=OUTPUT_TOKEN_LIMIT),
        tools,
        None,
        deque([{"tool": "read_content", "result": "retained fact"}], maxlen=4),
        [],
        None,
        lambda kind, payload, activity_id=None: events.append((kind, payload)),
    )
    assert messages[:2] == frozen
    compacted = next(payload for kind, payload in events if kind == "agent.context.compacted")
    assert compacted["before_tokens"] > compacted["after_tokens"]
    assert compacted["after_tokens"] <= MAX_CONTEXT_TOKENS
