"""F3 渲染契约：复盘页与交付清单读取的每个字段，都必须真实出现在 E 的产物里。

对照 `prototype/web/app.js` 里 `renderReport / deliveryList / renderCompareTable`
实际读取的字段，逐项断言 `report.json` 与 `run-snapshot.json` 的形状。
E 侧一旦改字段名，这里先红，而不是等浏览器渲染出 `undefined`。

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-e2e/f3_report_contract.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PASSED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{label} 失败 {detail}")
    PASSED.append(label)
    print(f"[ok] {label}{(' · ' + detail) if detail else ''}")


def require(mapping: dict, fields: list[str], where: str) -> None:
    missing = [name for name in fields if name not in mapping]
    check(f"{where} 字段齐全", not missing, f"缺失 {missing}" if missing else f"{len(fields)} 个字段")


def main() -> int:
    report = json.loads((HERE / "report.json").read_text(encoding="utf-8"))
    snapshot = json.loads((HERE / "run-snapshot.json").read_text(encoding="utf-8"))

    require(report, ["schema_version", "run_id", "generated_at", "mode", "profile", "execution",
                     "plan", "actual", "metrics", "critical_path", "tasks", "decisions",
                     "blocks", "event_range", "findings", "artifact_lineage"], "report")
    require(report["profile"], ["id", "version", "hash"], "report.profile")
    require(report["execution"], ["max_concurrency", "max_attempts", "approval_required",
                                  "max_agent_launches"], "report.execution")
    require(report["plan"], ["revision_id", "hash"], "report.plan")
    require(report["actual"], ["status", "duration_ms", "completed", "task_count", "failed",
                               "retried", "human_interventions"], "report.actual")
    require(report["metrics"], ["queue_wait_ms", "execution_ms", "approval_wait_ms",
                                "token_input", "token_output", "estimated_cost"], "report.metrics")
    require(report["event_range"], ["first_seq", "last_seq", "count"], "report.event_range")

    check("report.critical_path 为任务 ID 列表",
          isinstance(report["critical_path"], list)
          and all(isinstance(item, str) for item in report["critical_path"])
          and bool(report["critical_path"]),
          "→".join(report["critical_path"]))
    require(report["tasks"][0], ["task_id", "name", "stage_id", "status", "attempt_count",
                                 "duration_ms"], "report.tasks[0]")
    require(report["decisions"][0], ["approval_id", "task_id", "status", "waited_ms", "reason",
                                     "evidence_event_ids"], "report.decisions[0]")
    require(report["findings"][0], ["id", "severity", "summary", "action", "evidence_event_ids"],
            "report.findings[0]")
    require(report["artifact_lineage"][0], ["artifact_id", "producer_task_id", "content_hash"],
            "report.artifact_lineage[0]")

    # 证据事件 ID 必须真能落到账本里，否则时间线高亮是空点。
    ledger = {
        json.loads(line)["event_id"]
        for line in (HERE / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    referenced = {
        event_id
        for item in report["decisions"] + report["findings"]
        for event_id in item["evidence_event_ids"]
    }
    check("复盘引用的证据事件都在 events.jsonl 中",
          referenced and referenced <= ledger, f"{len(referenced)} 个引用")

    # 交付清单读快照：只有 VALID 才可下载。
    valid = [item for item in snapshot["artifacts"] if item["validation_status"] == "VALID"]
    require(valid[0], ["artifact_id", "producer_task_id", "deliverable_id", "content_hash",
                       "validation_status", "uri"], "snapshot.artifacts[VALID][0]")
    check("交付清单只取 VALID 且都有 deliverable_id",
          bool(valid) and all(item["deliverable_id"] for item in valid),
          f"{len(valid)}/{len(snapshot['artifacts'])} 条")
    require(snapshot["approvals"][0], ["approval_id", "task_id", "status", "reason", "requested_at"],
            "snapshot.approvals[0]")
    require(snapshot["attempts"][0], ["attempt_id", "task_id", "attempt_no", "status"],
            "snapshot.attempts[0]")
    require(snapshot["run"], ["id", "status", "snapshot_seq", "plan_revision_id",
                              "profile_version", "correlation_id"], "snapshot.run")

    # 审批证据在事件里，不在快照里（快照结构冻结）。
    lines = [json.loads(line) for line in
             (HERE / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    requested = [event for event in lines if event["type"] == "approval.requested"]
    check("审批证据来自 approval.requested 事件负载",
          bool(requested) and {"source_commit", "test_report_artifact_id", "test_report_sha256"}
          <= set(requested[0]["payload"]),
          f"{len(requested)} 条 approval.requested")
    finished = [event for event in lines if event["type"] == "attempt.finished"]
    check("checks[] 来自 attempt.finished 事件负载",
          bool(finished) and isinstance(finished[0]["payload"].get("checks"), list),
          f"checks={len(finished[0]['payload'].get('checks', [])) if finished else 0}")

    print(f"\nF3 REPORT CONTRACT OK · {len(PASSED)} 项断言通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
