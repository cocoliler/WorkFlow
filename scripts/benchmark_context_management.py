"""Measure context growth for a service-entry node that reads six upstream modules.

Run the same script from a baseline checkout (without the context-management
changes) and from the optimized checkout to compare prompt bytes, reported input
tokens and whether the node finishes inside the same node budget.

    python -B scripts/benchmark_context_management.py --repeat 3
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

sys.path.insert(0, str(Path.cwd()))

from backend.execution import real_runtime  # noqa: E402
from backend.execution.runtime import ExecutionFailure, _Workspace, prepare_workspace  # noqa: E402


SOURCE = {"spec_revision_id": "fixed-spec", "plan_revision_id": "fixed-plan"}
REQUIREMENTS = {"R-1": {"id": "R-1", "text": "实现服务入口，复用六个业务模块"}}
CHECK = {"kind": "python", "required_names": ["handle"]}
SERVICE_CODE = "def handle():\n    return {'ok': True}\n"
BUDGET = {"model_calls": 16, "tool_calls": 24, "total_tokens": 120_000,
          "output_tokens": 4096, "duration_seconds": 60, "max_repairs": 1}


def _compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def module_source(index, target_bytes=15_000, functions=8):
    parts = [f'"""Business module {index} consumed by the service entry."""',
             "import json", f"MODULE_{index}_LIMIT = {index * 10}"]
    padding = max(4, (target_bytes - 150 - functions * 430) // (functions * 28))
    for step in range(functions):
        body = [f"def mod{index}_fn{step}(payload, limit=10):",
                f'    """Validate, normalize and complete step {step} for module {index}."""',
                "    values = []"]
        body.extend(f"    item_{line} = str(limit) + {line}" for line in range(padding))
        body.extend([
            "    for item in payload:",
            "        normalized = str(item).strip()",
            "        if normalized:",
            "            values.append(normalized)",
            '    return {"ok": True, "step": ' + str(step) + ', "count": len(values), "limit": limit}',
        ])
        parts.append("\n".join(body))
    return "\n".join(parts)


def _artifact(workspace, index, content, *, node_id="UP", deliverable_id=None):
    files = _Workspace(workspace)
    deliverable = deliverable_id or f"mod{index}"
    stem = real_runtime._candidate_stem(node_id, deliverable)
    path = f"{stem}.v1.py"
    data = content.encode("utf-8")
    files.write(path, data)
    return {"id": f"in-{index}", "node_id": node_id, "deliverable_id": deliverable, "path": path,
            "size_bytes": len(data), "sha256": sha256(data).hexdigest()}


class Scripted:
    """Reads one module per turn, then writes and submits the service entry."""

    model = "offline-scripted"

    def __init__(self, inputs):
        self.inputs = inputs
        self.requests, self.prompt_bytes, self.usage = [], [], []

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        self.requests.append(messages)
        prompt_bytes = len(_compact({"messages": messages, "tools": tools}))
        self.prompt_bytes.append(prompt_bytes)
        turn = len(self.requests) - 1
        if turn < len(self.inputs):
            calls = [(f"read-{turn}", "read_content", {"source_kind": "input", "id": self.inputs[turn]["id"]})]
        else:
            calls = [("write", "write_candidate", {"deliverable_id": "service", "expected_sha256": None,
                                                   "content": SERVICE_CODE}),
                     ("submit", "submit", {})]
        raw = len(_compact([[name, args] for _, name, args in calls]))
        input_tokens = prompt_bytes // 3
        output_tokens = min(max_tokens, max(24, raw // 4))
        total = input_tokens + output_tokens
        self.usage.append({"input": input_tokens, "output": output_tokens, "total": total})
        from types import SimpleNamespace
        return SimpleNamespace(text="", calls=tuple(SimpleNamespace(id=call_id, name=name, arguments=args)
                                                    for call_id, name, args in calls),
                               input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total,
                               finish_reason="tool_calls")


def one_run(target_bytes):
    with TemporaryDirectory() as directory:
        workspace = prepare_workspace(Path(directory) / "runs", str(uuid4()))
        inputs = [_artifact(workspace, index, module_source(index, target_bytes)) for index in range(6)]
        provider = Scripted(inputs)
        events = []
        node = {"node_id": "SERVICE", "title": "服务入口", "objective": "实现服务入口，复用上游业务模块",
                "requirement_refs": ["R-1"], "acceptance_criteria": ["声明 handle 并复用上游模块"],
                "output_ports": [{"id": "service", "required": True, "description": "服务入口模块"}]}
        outcome, error = "SUCCEEDED", None
        try:
            real_runtime.execute_real_node(
                workspace, node=node, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=inputs,
                emit=lambda *event: events.append(event), provider=provider, budget=dict(BUDGET), check=CHECK,
                cancelled=lambda: False, secret="")
        except ExecutionFailure as failure:
            outcome, error = "FAILED", failure.code
        return {
            "outcome": outcome, "error": error,
            "model_calls": len(provider.prompt_bytes),
            "prompt_bytes": provider.prompt_bytes,
            "sum_prompt_bytes": sum(provider.prompt_bytes),
            "peak_prompt_bytes": max(provider.prompt_bytes or [0]),
            "reported_total_tokens": sum(item["total"] for item in provider.usage),
            "trimmed_events": sum(1 for kind, _, _ in events if kind == "agent.context.trimmed"),
            "input_outline_bytes": len(_compact(json.loads(provider.requests[0][1]["content"]).get("input_outlines", [])))
            if provider.requests else 0,
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--module-bytes", type=int, default=15_000)
    args = parser.parse_args()
    runs = [one_run(args.module_bytes) for _ in range(args.repeat)]
    summary = {
        "repeat": args.repeat, "module_bytes": args.module_bytes,
        "outcomes": [run["outcome"] if run["outcome"] == "FAILED" else "SUCCEEDED" for run in runs],
        "errors": [run["error"] for run in runs],
        "model_calls": [run["model_calls"] for run in runs],
        "sum_prompt_bytes": [run["sum_prompt_bytes"] for run in runs],
        "peak_prompt_bytes": [run["peak_prompt_bytes"] for run in runs],
        "reported_total_tokens": [run["reported_total_tokens"] for run in runs],
        "trimmed_events": [run["trimmed_events"] for run in runs],
        "input_outline_bytes": [run["input_outline_bytes"] for run in runs],
        "median_sum_prompt_bytes": statistics.median(run["sum_prompt_bytes"] for run in runs),
        "median_reported_total_tokens": statistics.median(run["reported_total_tokens"] for run in runs),
    }
    print(json.dumps({"summary": summary, "runs": runs}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
