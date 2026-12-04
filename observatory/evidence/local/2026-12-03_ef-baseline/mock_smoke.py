"""P0-4 冒烟验证：Mock 上游 + ExecutionService 跑通一条 MOCK Run。

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-baseline/mock_smoke.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from prototype.fixtures.mock_upstream import MockUpstream  # noqa: E402
from prototype.wf_observe.execution.service import ExecutionService  # noqa: E402


def wait(service, run_id, predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    snapshot = service.snapshot(run_id)
    while time.monotonic() < deadline:
        if predicate(snapshot):
            return snapshot
        time.sleep(0.05)
        snapshot = service.snapshot(run_id)
    raise AssertionError(f"timeout waiting for run {run_id}: {snapshot['run']['status']}")


def main() -> int:
    with tempfile.TemporaryDirectory() as folder, MockUpstream(a_port=0, b_port=0) as upstream:
        config = upstream.execution_config()
        full = upstream.cases[0]
        service = ExecutionService(folder, config)
        try:
            request = full.request("MOCK")
            created = service.create_run(request, "smoke-create")
            run_id = created["run"]["id"]
            again = service.create_run(request, "smoke-create")
            assert again["run"]["id"] == run_id, "同一幂等键必须复用同一个 Run"

            snapshot = wait(service, run_id, lambda value: bool(value["approvals"]))
            approval = snapshot["approvals"][0]
            print(f"审批等待: task={approval['task_id']} approval_id={approval['approval_id'][:8]}…")
            print(f"任务状态: {[(t['task_id'], t['status']) for t in snapshot['tasks']]}")

            service.act(run_id, {
                "action": "approve", "approval_id": approval["approval_id"],
                "expected_seq": snapshot["run"]["snapshot_seq"], "reason": "冒烟：检查通过",
            }, "smoke-approve", task_id=approval["task_id"])

            terminal = wait(service, run_id, lambda value: value["run"]["status"] == "SUCCEEDED")
            events = service.events(run_id)
            report = service.report(run_id)
            context = service.context(run_id)
            print(f"终态: {terminal['run']['status']} 事件数: {len(events)}")
            print(f"产物: {[(a['deliverable_id'], a['validation_status']) for a in terminal['artifacts']]}")
            print(f"复盘: status={report['actual']['status']} 关键路径={report['critical_path']}")
            print(f"上下文: mode={context['mode']} profile={context['profile_id']} target={context['target_id']}")
            print(f"列表摘要: {json.dumps(service.list_runs()[0], ensure_ascii=False)}")

            _, body = service.artifact(run_id, terminal["artifacts"][0]["artifact_id"])
            print(f"下载第一个产物 {len(body)} 字节")
            assert terminal["run"]["status"] == "SUCCEEDED"
        finally:
            service.close()
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
