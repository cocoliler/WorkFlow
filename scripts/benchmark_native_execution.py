"""Measure deterministic native-loop cases. Run from the selected FlowStudio checkout."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

sys.path.insert(0, str(Path.cwd()))

from backend.execution.model import ModelReply, ToolCall
from backend.execution.real_runtime import execute_real_node
from backend.execution.runtime import _Workspace, _json_bytes, prepare_workspace


SOURCE = {"spec_revision_id": "fixed-spec", "plan_revision_id": "fixed-plan"}
GOOD = "def answer():\n    return 42\n"
HELPER = "def helper():\n    return 7\n"
LIMITS = {"model_calls": 6, "tool_calls": 16, "total_tokens": 16000,
          "output_tokens": 512, "duration_seconds": 30, "max_repairs": 2}


def write(content, sha=None, port="answer", *, submit=False):
    return ("write_and_submit" if submit else "write_candidate",
            {"deliverable_id": port, "expected_sha256": sha, "content": content})


def measure(root, case):
    workspace = prepare_workspace(root, str(uuid4()))
    files = _Workspace(workspace)
    data = ("# Upstream implementation reference.\n" * 79 + GOOD).encode()
    inputs = []
    if case in ("predecessor", "pressure"):
        path = "verified.py"
        files.write(path, data)
        inputs.append({"id": "parent-artifact", "node_id": "parent", "deliverable_id": "reference",
                       "path": path, "sha256": sha256(data).hexdigest(), "size_bytes": len(data)})
    read = ("read_content", {"source_kind": "input", "id": "parent-artifact"})
    submit = ("submit", {})
    bad = "def wrong():\n    return 0\n"
    scripts = {
        "single": [[write(GOOD), submit]],
        "predecessor": [[read], [write(GOOD), submit]],
        "repair": [[write(bad), submit], [write(GOOD, sha256(bad.encode()).hexdigest()), submit]],
        "pressure": [[read], [read], [read], [read], [write(GOOD), submit]],
    }
    multi_file = case in {"multi_direct", "multi_delegated"}
    expected = {"answer": GOOD, **({"helper": HELPER} if multi_file else {})}
    size, outputs, events = [], [], []

    class Provider:
        model = "offline-scripted"

        def complete(self, messages, tools, **_):
            size.append(len(_json_bytes({"messages": messages, "tools": tools})))
            turn = len(size)
            if case in scripts:
                actions = scripts[case][turn - 1]
            elif case == "multi_direct":
                actions = [write(GOOD), write(HELPER, port="helper"), submit]
            else:
                task = json.loads(messages[1]["content"])
                receipts = [json.loads(row["content"]) for row in messages if row["role"] == "tool"]
                if task.get("agent_profile") == "implementation":
                    actions = [write(HELPER, port="helper", submit=True)]
                elif not receipts:
                    actions = [("spawn_agent", {"profile": "implementation", "objective": "Produce the helper only",
                                                 "requirement_ids": [], "input_ids": [], "deliverable_ids": ["helper"],
                                                 "budget_tokens": 6200}), write(GOOD)]
                elif len(receipts) == 2:
                    actions = [("wait_agent", {"child_id": receipts[0]["child_id"]})]
                else:
                    assert receipts[-1]["status"] == "SUCCEEDED"
                    actions = [("adopt_agent_output", {"child_id": receipts[0]["child_id"], "deliverable_id": "helper",
                                                      "expected_sha256": None}), submit]
            outputs.extend(actions)
            return ModelReply("", tuple(ToolCall(f"{turn}-{index}", name, args)
                                       for index, (name, args) in enumerate(actions)), 300, 40, 340, "tool_calls")

    def record_child(job, event, payload, activity_id):
        events.append((event, payload, activity_id))

    started = monotonic()
    artifacts = execute_real_node(workspace, node={
        "node_id": "answer-task", "objective": "Implement the signed requirement using the granted inputs",
        "requirement_refs": ["R1"], "acceptance_criteria": ["The output must define answer."],
        "output_ports": [{"id": port, "required": True, "description": "Python source"} for port in expected],
    }, source=SOURCE, requirements={"R1": {"id": "R1", "text": "Return 42"}},
        input_artifacts=inputs, staged_inputs=True, emit=lambda *event: events.append(event), provider=Provider(),
        budget=({**LIMITS, "model_calls": 10, "tool_calls": 28, "total_tokens": 22000} if multi_file else
                {**LIMITS, "total_tokens": 12000} if case == "pressure" else LIMITS),
        check={"kind": "python", "required_names": [] if multi_file else ["answer"]},
        record_child=record_child if multi_file else None, cancelled=lambda: False)
    elapsed = monotonic() - started
    assert {item["deliverable_id"]: files.read(item["path"]) for item in artifacts} == {
        port: content.encode() for port, content in expected.items()
    }
    kinds = [kind for kind, _, _ in events]
    return {"verified": 1, "prompt_bytes": sum(size), "largest_request_bytes": max(size),
            "model_calls": len(size), "fixture_prompt_tokens": 300 * len(size), "fixture_output_tokens": 40 * len(size),
            "tool_calls": kinds.count("tool.started"),
            "repeated_read_requests": sum(action == read for action in outputs) - int(bool(inputs)),
            "compactions": kinds.count("agent.context.compacted"), "repairs": kinds.count("agent.repair.requested"),
            "delegations": kinds.count("agent.spawned"),
            "child_fixture_tokens": sum(payload["budget_consumed"]["total_tokens"] for kind, payload, _ in events
                                        if kind == "agent.completed"),
            "duration_ms": round(elapsed * 1000, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    with TemporaryDirectory() as folder:
        for case in ("single", "predecessor", "repair", "pressure", "multi_direct", "multi_delegated"):
            samples = [measure(Path(folder), case) for _ in range(args.repeat)]
            print(json.dumps({"case": case, "repeats": args.repeat,
                              **{key: statistics.median(row[key] for row in samples) for key in samples[0]}}))


if __name__ == "__main__":
    main()
