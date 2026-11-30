"""Compare two offline benchmark_context_usage JSONL files without printing prompt content."""

import argparse
import json
from pathlib import Path
from statistics import median


def measurements(path):
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                rows[row["scenario"]] = row
    return rows


def prompt_totals(row, task_kind=None):
    prompts = [item["prompt"] for item in row["prompt_attempts"]
               if item["prompt"] is not None and (task_kind is None or item["task_kind"] == task_kind)]
    prefixes = [item["common_prefix_bytes"] for item in prompts if item["common_prefix_bytes"] is not None]
    return {
        "calls": len(prompts),
        "estimated_input": sum(item["estimated_prompt_tokens"] for item in prompts),
        "comparable_prefixes": len(prefixes),
        "median_prefix_bytes": median(prefixes) if prefixes else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("optimized", type=Path)
    parser.add_argument("--task-kind")
    args = parser.parse_args()
    baseline, optimized = measurements(args.baseline), measurements(args.optimized)
    if baseline.keys() != optimized.keys():
        parser.error("the files must cover the same scenarios")
    for scenario, row in baseline.items():
        print(json.dumps({"scenario": scenario, "task_kind": args.task_kind,
                          "before": prompt_totals(row, args.task_kind),
                          "after": prompt_totals(optimized[scenario], args.task_kind)}))


if __name__ == "__main__":
    main()
