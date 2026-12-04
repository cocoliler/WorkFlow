"""复盘报告的 Markdown 渲染（E2-d）。

只读取 ``RunStore.report_events`` 产出的报告对象，不再访问事件或磁盘，
因此同一份报告可以同时以 JSON 与 Markdown 交付，且两者内容必然一致。
"""

from __future__ import annotations

from typing import Any

MODE_LABELS = {"MOCK": "Mock 执行", "REAL": "真实执行", None: "演示/未知"}
DECISION_LABELS = {"PENDING": "待审批", "APPROVED": "已批准", "REJECTED": "已驳回"}


def _cell(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    return text if text else "—"


def _ms(value: Any) -> str:
    return f"{value} ms" if type(value) is int else "—"


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    lines.extend("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows)
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    """把一份 PostmortemReport 渲染成可读、可归档的 Markdown。"""
    actual = report.get("actual") or {}
    execution = report.get("execution") or {}
    profile = report.get("profile") or {}
    profile_label = (
        f"{profile.get('id')}@{profile.get('version')}" if profile.get("id") else "—"
    )
    event_range = report.get("event_range") or {}

    lines = [
        f"# 复盘报告 · {report.get('run_id')}",
        "",
        f"> 由执行事件生成于 {report.get('generated_at')}；schema {report.get('schema_version')}",
        "",
    ]
    lines += _table(["项", "值"], [
        ["Run 状态", actual.get("status")],
        ["执行模式", MODE_LABELS.get(report.get("mode"), report.get("mode"))],
        ["Profile", profile_label],
        ["计划版本", (report.get("plan") or {}).get("revision_id")],
        ["开始", actual.get("started_at")],
        ["结束", actual.get("ended_at")],
        ["总耗时", _ms(actual.get("duration_ms"))],
        ["任务数", f"{actual.get('completed')}/{actual.get('task_count')} 完成，{actual.get('failed')} 失败"],
        ["重试次数", actual.get("retried")],
        ["人工介入", actual.get("human_interventions")],
        ["事件区间", f"#{event_range.get('first_seq')}–#{event_range.get('last_seq')}"
                     f"（{event_range.get('count')} 条）"],
    ])

    lines += ["", "## 执行参数", ""]
    parameters = [
        ("最大并发", execution.get("max_concurrency")),
        ("单任务尝试上限", execution.get("max_attempts")),
        ("需要审批", "是" if execution.get("approval_required") else
         ("否" if execution.get("approval_required") is False else None)),
        ("编程 Agent 启动额度", execution.get("max_agent_launches")),
    ]
    lines += [f"- {name}：{_cell(value)}" for name, value in parameters]

    critical_path = report.get("critical_path") or []
    lines += ["", "## 关键路径", "", " → ".join(critical_path) if critical_path else "—"]

    lines += ["", "## 任务", ""]
    lines += _table(
        ["任务", "阶段", "状态", "尝试", "开始", "结束", "执行耗时"],
        [
            [task.get("task_id"), task.get("stage_id"), task.get("status"),
             task.get("attempt_count"), task.get("started_at"), task.get("ended_at"),
             _ms(task.get("duration_ms"))]
            for task in report.get("tasks") or []
        ],
    ) or ["（无任务记录）"]

    metrics = report.get("metrics") or {}
    lines += ["", "## 指标", ""]
    lines += _table(["指标", "值"], [
        ["排队等待", _ms(metrics.get("queue_wait_ms"))],
        ["执行耗时合计", _ms(metrics.get("execution_ms"))],
        ["审批等待", _ms(metrics.get("approval_wait_ms"))],
        ["输入 Token", metrics.get("token_input")],
        ["输出 Token", metrics.get("token_output")],
        ["估算成本", "—" if metrics.get("estimated_cost") is None else metrics.get("estimated_cost")],
    ])

    decisions = report.get("decisions") or []
    lines += ["", "## 人工决策", ""]
    if decisions:
        lines += _table(
            ["审批 ID", "任务", "结论", "操作者", "等待", "理由"],
            [
                [decision.get("approval_id"), decision.get("task_id"),
                 DECISION_LABELS.get(decision.get("status"), decision.get("status")),
                 decision.get("resolved_by"), _ms(decision.get("waited_ms")), decision.get("reason")]
                for decision in decisions
            ],
        )
        for decision in decisions:
            evidence = decision.get("evidence_event_ids") or []
            if evidence:
                lines.append(
                    f"- `{decision.get('approval_id')}` 证据事件："
                    + "、".join(f"`{event_id}`" for event_id in evidence)
                )
    else:
        lines.append("本次 Run 没有人工审批记录。")

    blocks = report.get("blocks") or []
    lines += ["", "## 阻断与失败", ""]
    if blocks:
        lines += _table(
            ["范围", "任务", "错误码", "可重试", "尝试", "说明"],
            [
                ["运行级" if block.get("scope") == "run" else "任务级",
                 block.get("task_id"), block.get("code"),
                 "是" if block.get("retryable") else "否",
                 block.get("attempt_count"), block.get("message")]
                for block in blocks
            ],
        )
    else:
        lines.append("没有阻断或失败记录。")

    lines += ["", "## 发现", ""]
    for finding in report.get("findings") or []:
        lines.append(
            f"- **{finding.get('id')}**（{finding.get('severity')}）{finding.get('summary')}"
        )
        lines.append(f"  - 建议：{finding.get('action')}")
        evidence = finding.get("evidence_event_ids") or []
        if evidence:
            lines.append("  - 证据事件：" + "、".join(f"`{event_id}`" for event_id in evidence))

    lineage = report.get("artifact_lineage") or []
    lines += ["", "## 产物谱系", ""]
    if lineage:
        lines += _table(
            ["产物", "生产任务", "内容摘要"],
            [[item.get("artifact_id"), item.get("producer_task_id"), item.get("content_hash")]
             for item in lineage],
        )
    else:
        lines.append("本次 Run 没有登记产物。")

    lines.append("")
    return "\n".join(lines)
