"""从一条真实 Mock Run 生成 contracts/examples/postmortem-report.v1.1.json。

仓库根目录执行：
    D:\\Python312\\python.exe -X utf8 -B evidence/local/2026-12-03_ef-baseline/make_report_example.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from prototype.fixtures.mock_upstream import MockUpstream  # noqa: E402
from prototype.wf_observe.execution.service import ExecutionService  # noqa: E402
from prototype.wf_observe.runtime import RunStore  # noqa: E402


def wait(engine, run_id, predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    snapshot = engine.snapshot(run_id)
    while time.monotonic() < deadline:
        if predicate(snapshot):
            return snapshot
        time.sleep(0.02)
        snapshot = engine.snapshot(run_id)
    raise AssertionError("timeout")


def main() -> int:
    with tempfile.TemporaryDirectory() as folder, MockUpstream(a_port=0, b_port=0) as upstream:
        case = upstream.cases[0]
        engine = ExecutionService(folder, upstream.execution_config())
        try:
            run_id = engine.create_run(case.request("MOCK"), "example-create")["run"]["id"]
            snapshot = wait(engine, run_id, lambda value: bool(value["approvals"]))
            approval = snapshot["approvals"][0]
            engine.act(run_id, {
                "action": "approve", "approval_id": approval["approval_id"],
                "expected_seq": snapshot["run"]["snapshot_seq"], "reason": "检查通过，批准构建",
            }, "example-approve", task_id=approval["task_id"])
            wait(engine, run_id, lambda value: value["run"]["status"] == "SUCCEEDED")
            report = RunStore.report_events(
                engine.events(run_id, limit=5000), frozen=engine.journal.frozen(run_id))
        finally:
            engine.close()

    target = REPO / "contracts" / "examples" / "postmortem-report.v1.1.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {target}")
    print(f"schema={report['schema_version']} mode={report['mode']} "
          f"tasks={len(report['tasks'])} decisions={len(report['decisions'])} blocks={len(report['blocks'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
