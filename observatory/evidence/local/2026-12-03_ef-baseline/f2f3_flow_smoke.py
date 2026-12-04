"""F2/F3 流程冒烟：暂停可见性、服务重启中断、审批通过与驳回、复盘与交付。

覆盖：
- F2-e 暂停期间已完成任务保持 SUCCEEDED，后继任务不推进
- F2-d 服务重启后 Run 变 INTERRUPTED，只给 resume/cancel
- F2-b 审批理由必填、通过后继续、驳回后产生 APPROVAL_REJECTED 阻断
- F3-b 交付清单数据：VALID 产物可下载且摘要与快照一致
- F3-d 双 Run 对比数据：同一 profile 下不同结论的两份报告可并列
- F3-e 报告 Markdown 导出

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-baseline/f2f3_flow_smoke.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from prototype.fixtures.mock_upstream import MockUpstream  # noqa: E402
from prototype.wf_observe.server import ApiHandler, Application  # noqa: E402

PASSED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{label} 失败 {detail}")
    PASSED.append(label)
    print(f"[ok] {label}{(' · ' + detail) if detail else ''}")


class Server:
    """可关闭/重启的 Application + HTTP 服务，用来演练服务重启后的 INTERRUPTED。"""

    def __init__(self, data_dir: Path, config: dict) -> None:
        self.data_dir = data_dir
        self.config = config
        self.app: Application | None = None
        self.httpd: ThreadingHTTPServer | None = None
        self.base = ""

    def start(self) -> None:
        self.app = Application(data_dir=self.data_dir, step_delay=0.02, execution_config=self.config)

        class QuietHandler(ApiHandler):
            app = None

            def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003
                return

        self.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), type("H", (QuietHandler,), {"app": self.app})
        )
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        if self.app is not None and self.app.execution is not None:
            self.app.execution.close()
        self.app = None

    # ------------------------------------------------------------ HTTP 便捷方法
    def call(self, method: str, path: str, body: dict | None = None,
             headers: dict[str, str] | None = None) -> tuple[int, object]:
        payload = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=payload, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("Origin", self.base)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urlopen(request, timeout=20) as response:
                raw = response.read()
                kind = response.headers.get("Content-Type", "")
                return response.status, (json.loads(raw) if "json" in kind else raw)
        except HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw

    def wait(self, run_id: str, predicate, timeout: float = 40.0) -> dict:
        deadline = time.monotonic() + timeout
        snapshot: dict = {}
        while time.monotonic() < deadline:
            status, snapshot = self.call("GET", f"/api/v1/runs/{run_id}")
            if status == 200 and predicate(snapshot):
                return snapshot
            time.sleep(0.1)
        raise AssertionError(f"等待超时：{snapshot.get('run', {}).get('status')}")


def pause_run(server: Server, run_id: str) -> dict:
    """与 UI 一致：每次点击前重取快照，遇到 STALE_SNAPSHOT 就重取重试。"""
    for attempt in range(1, 20):
        snapshot = server.wait(run_id, lambda value: value["run"]["status"] in {"RUNNING", "PAUSED"})
        if snapshot["run"]["status"] == "PAUSED":
            return snapshot
        status, body = server.call(
            "POST", f"/api/v1/runs/{run_id}/actions",
            {"action": "pause", "reason": "UI pause",
             "expected_seq": snapshot["run"]["snapshot_seq"]},
            {"Idempotency-Key": f"pause-{run_id[-6:]}-{attempt}"},
        )
        if status == 200:
            return body
        if isinstance(body, dict) and body.get("error", {}).get("code") != "STALE_SNAPSHOT":
            raise AssertionError(f"暂停失败：HTTP {status} {body}")
    raise AssertionError("暂停重试次数用尽")


def main() -> int:
    with tempfile.TemporaryDirectory() as folder, MockUpstream(a_port=0, b_port=0) as upstream:
        data_dir = Path(folder) / "data"
        repo = Path(folder) / "desktop-todo"
        repo.mkdir()
        config = upstream.execution_config(repo=str(repo))
        full, lite = upstream.cases[0], upstream.cases[1]
        server = Server(data_dir, config)
        server.start()
        try:
            # ---------------------------------------------------------- Run A：暂停→重启→恢复→通过
            status, created = server.call(
                "POST", "/api/v1/execution-runs", full.request("MOCK"),
                {"Idempotency-Key": "flow-a-create"},
            )
            run_a = created["run"]["id"]
            paused = pause_run(server, run_a)

            done = [task for task in paused["tasks"] if task["status"] == "SUCCEEDED"]
            waiting = [task for task in paused["tasks"] if task["status"] in {"PENDING", "READY"}]
            check(
                "F2-e 暂停时已完成任务保留、后继任务不推进",
                bool(done) and bool(waiting)
                and all(task["attempt_count"] >= 1 for task in done),
                f"SUCCEEDED={[task['task_id'] for task in done]} 等待={[task['task_id'] for task in waiting]}",
            )
            check(
                "F2-e 暂停状态提供 resume/cancel，不再提供 pause",
                {"resume", "cancel"} <= set(paused["allowed_actions"])
                and "pause" not in paused["allowed_actions"]
                and "retry_task" not in paused["allowed_actions"],
                str(paused["allowed_actions"]),
            )
            status, context = server.call("GET", f"/api/v1/runs/{run_a}/context")
            action_set = {action for actions in context["task_actions"].values() for action in actions}
            check(
                "F2-a 暂停时不提供 retry（前端不会渲染重试按钮）",
                status == 200 and "retry" not in action_set,
                json.dumps(context["task_actions"], ensure_ascii=False),
            )

            # 服务重启：C 的 close() 会把 RUNNING/PAUSED 标记为中断
            server.stop()
            server.start()
            interrupted = server.wait(run_a, lambda value: value["run"]["status"] == "INTERRUPTED")
            check(
                "F2-d 服务重启后 Run 变 INTERRUPTED 且提供 resume/cancel",
                interrupted["run"]["status"] == "INTERRUPTED"
                and {"resume", "cancel"} <= set(interrupted["allowed_actions"]),
                str(interrupted["allowed_actions"]),
            )

            status, resumed = server.call(
                "POST", f"/api/v1/runs/{run_a}/actions",
                {"action": "resume", "reason": "UI resume",
                 "expected_seq": interrupted["run"]["snapshot_seq"]},
                {"Idempotency-Key": "flow-a-resume"},
            )
            check("F2-d 中断后 resume 被接受并重新推进", status == 200, f"HTTP {status}")

            waiting_snapshot = server.wait(
                run_a, lambda value: any(item["status"] == "PENDING" for item in value["approvals"])
            )
            approval = next(item for item in waiting_snapshot["approvals"] if item["status"] == "PENDING")
            status, approval_context = server.call("GET", f"/api/v1/runs/{run_a}/context")
            check(
                "F2-a 待审批时 task_actions 精确给出 approve/reject",
                status == 200
                and approval_context["task_actions"].get(approval["task_id"]) == ["approve", "reject"],
                json.dumps(approval_context["task_actions"], ensure_ascii=False),
            )
            status, approved = server.call(
                "POST", f"/api/v1/runs/{run_a}/tasks/{approval['task_id']}/actions",
                {"action": "approve", "reason": "测试报告覆盖 T01–T06，构建通过",
                 "approval_id": approval["approval_id"],
                 "expected_seq": waiting_snapshot["run"]["snapshot_seq"]},
                {"Idempotency-Key": "flow-a-approve"},
            )
            final_a = server.wait(run_a, lambda value: value["run"]["status"] in {"SUCCEEDED", "FAILED"})
            check("F2-b 审批通过后 Run 正常完成", final_a["run"]["status"] == "SUCCEEDED",
                  f"status={final_a['run']['status']}")

            # ---------------------------------------------------------- Run B：审批驳回
            status, created_b = server.call(
                "POST", "/api/v1/execution-runs", full.request("MOCK"),
                {"Idempotency-Key": "flow-b-create"},
            )
            run_b = created_b["run"]["id"]
            waiting_b = server.wait(
                run_b, lambda value: any(item["status"] == "PENDING" for item in value["approvals"])
            )
            approval_b = next(item for item in waiting_b["approvals"] if item["status"] == "PENDING")
            status, rejected = server.call(
                "POST", f"/api/v1/runs/{run_b}/tasks/{approval_b['task_id']}/actions",
                {"action": "reject", "reason": "构建产物缺少启动自检记录",
                 "approval_id": approval_b["approval_id"],
                 "expected_seq": waiting_b["run"]["snapshot_seq"]},
                {"Idempotency-Key": "flow-b-reject"},
            )
            final_b = server.wait(run_b, lambda value: value["run"]["status"] in {"SUCCEEDED", "FAILED"})
            failed_attempts = [
                attempt for attempt in final_b["attempts"]
                if attempt.get("error", {}).get("code") == "APPROVAL_REJECTED"
            ]
            check(
                "F2-b 驳回产生 APPROVAL_REJECTED 且 Attempt 保留错误与可重试性",
                final_b["run"]["status"] == "FAILED" and bool(failed_attempts)
                and failed_attempts[0]["error"]["retryable"] is False,
                f"attempt={failed_attempts[0]['attempt_id'][:12]}…" if failed_attempts else "无",
            )

            # ---------------------------------------------------------- F3：复盘与交付
            status, report_a = server.call("GET", f"/api/v1/runs/{run_a}/report")
            status_b, report_b = server.call("GET", f"/api/v1/runs/{run_b}/report")
            check(
                "F3-a 复盘含任务/决策/关键路径",
                status == 200 and report_a["tasks"] and report_a["decisions"]
                and report_a["critical_path"],
                f"tasks={len(report_a['tasks'])} decisions={len(report_a['decisions'])} "
                f"path={'→'.join(report_a['critical_path'])}",
            )
            rejected_decision = report_b["decisions"][0]
            check(
                "F2-b 复盘记录驳回理由与阻断",
                status_b == 200
                and rejected_decision["status"] == "REJECTED"
                and "启动自检" in (rejected_decision["reason"] or "")
                and any(block["code"] == "APPROVAL_REJECTED" for block in report_b["blocks"]),
                f"blocks={[block['code'] for block in report_b['blocks']]}",
            )
            check(
                "F3-d 两条 Run 的复盘可按 profile/execution/metrics 并列",
                report_a["profile"]["id"] == report_b["profile"]["id"]
                and report_a["actual"]["status"] != report_b["actual"]["status"]
                and report_a["execution"]["max_attempts"] == report_b["execution"]["max_attempts"],
                f"A={report_a['actual']['status']} B={report_b['actual']['status']}",
            )

            valid = [item for item in final_a["artifacts"] if item["validation_status"] == "VALID"]
            check("F3-b 交付清单非空且都带 deliverable_id", bool(valid)
                  and all(item["deliverable_id"] for item in valid), f"{len(valid)} 个 VALID 产物")
            artifact = valid[0]
            status, body = server.call(
                "GET", f"/api/v1/runs/{run_a}/artifacts/{artifact['artifact_id']}"
            )
            check(
                "F3-b 下载字节与 content_hash 一致",
                status == 200
                and "sha256:" + hashlib.sha256(body).hexdigest() == artifact["content_hash"],
                f"{artifact['deliverable_id']} {len(body)} 字节",
            )

            status, markdown = server.call("GET", f"/api/v1/runs/{run_b}/report?format=md")
            text = markdown.decode("utf-8") if isinstance(markdown, bytes) else str(markdown)
            check(
                "F3-e Markdown 导出含驳回理由与阻断段",
                status == 200 and "启动自检记录" in text and "阻断" in text,
                f"{len(text)} 字符",
            )
        finally:
            server.stop()

    print(f"\nF2/F3 FLOW SMOKE OK · {len(PASSED)} 项断言通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
