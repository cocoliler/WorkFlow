"""History-aware node budget adjustment for real model execution."""

from __future__ import annotations

from copy import deepcopy


TOKENS_PER_CALL = 12_000
_HARD_FAILURES = {
    "NODE_DEADLINE_EXCEEDED",
    "TOKEN_BUDGET_EXCEEDED",
    "MODEL_CALL_BUDGET_EXCEEDED",
    "CANDIDATE_NO_PROGRESS",
    "MODEL_NO_TOOL_PROGRESS",
    "REPAIR_LIMIT_REACHED",
}


def eligible(node):
    """Only history-adjust nodes whose execution consumes a model budget."""
    return (
        node.get("kind") in {"agent", "llm"}
        or node.get("review_mode") == "semantic"
    )


def adapt(base, node, history):
    """Increase budget after recoverable failures and trim simple stable tasks."""
    budget = deepcopy(base)
    rows = list(history or ())[-20:]
    failures = [
        row for row in rows
        if row.get("error_code") in _HARD_FAILURES
    ]
    if failures:
        recent = failures[-4:]
        extra_calls = min(4, 1 + len(recent) // 2)
        budget["model_calls"] += extra_calls
        budget["tool_calls"] += extra_calls * 3
        budget["total_tokens"] = max(
            budget["total_tokens"],
            budget["model_calls"] * TOKENS_PER_CALL,
        )
        budget["duration_seconds"] = min(
            300, max(budget["duration_seconds"] + 30, int(budget["duration_seconds"] * 1.25)),
        )
        return {
            "budget": budget,
            "reason": "RECOVERABLE_HISTORY",
            "sample_size": len(recent),
        }
    capability = (node.get("task_context") or {}).get("capability")
    simple = (
        node.get("kind") == "agent"
        and capability not in {"engineering.documentation", "engineering.verification"}
        and len(node.get("output_ports", ())) == 1
        and len(node.get("input_ports", ())) <= 2
    )
    if simple and len(rows) >= 2 and all(
        row.get("status") == "SUCCEEDED"
        and row.get("outcome") in {"success", "reused"}
        for row in rows[-2:]
    ) and budget["model_calls"] > 4:
        budget["model_calls"] -= 1
        budget["tool_calls"] = max(8, budget["tool_calls"] - 2)
        budget["total_tokens"] = min(
            budget["total_tokens"],
            budget["model_calls"] * TOKENS_PER_CALL,
        )
        return {
            "budget": budget,
            "reason": "STABLE_SIMPLE_TASK",
            "sample_size": len(rows),
        }
    return {
        "budget": budget,
        "reason": "BASE",
        "sample_size": len(rows),
    }


__all__ = ["adapt", "eligible"]
