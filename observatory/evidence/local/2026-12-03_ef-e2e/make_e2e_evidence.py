"""P4-4 证据归档：跑一整轮 MOCK（建 Run → 审批 → 终态）并把账本、快照、报告落盘。

产出目录：``evidence/local/2026-12-03_ef-e2e/``
    environment.json  input.json  events.jsonl  run-snapshot.json  report.json
    report.md         workspace.json

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-e2e/make_e2e_evidence.py
"""

from __future__ import annotations

import datetime
import json
import platform
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

from prototype.fixtures.mock_upstream import MockUpstream  # noqa: E402
from prototype.wf_observe.server import ApiHandler, Application  # noqa: E402


def git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", cwd=REPO
    )
    return result.stdout.strip()


class Client:
    def __init__(self, base: str) -> None:
        self.base = base

    def call(self, method: str, path: str, body: dict | None = None,
             headers: dict[str, str] | None = None):
        payload = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=payload, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("Origin", self.base)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urlopen(request, timeout=30) as response:
                raw = response.read()
                kind = response.headers.get("Content-Type", "")
                return response.status, (json.loads(raw) if "json" in kind else raw)
        except HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw

    def wait(self, run_id: str, predicate, timeout: float = 60.0) -> dict:
        deadline = time.monotonic() + timeout
        snapshot: dict = {}
        while time.monotonic() < deadline:
            status, snapshot = self.call("GET", f"/api/v1/runs/{run_id}")
            if status == 200 and predicate(snapshot):
                return snapshot
            time.sleep(0.1)
        raise AssertionError(f"等待超时：{snapshot.get('run', {}).get('status')}")


def write(name: str, text: str) -> None:
    (OUT / name).write_text(text, encoding="utf-8")
    print(f"写出 {name} · {len(text)} 字符")


def main() -> int:
    with tempfile.TemporaryDirectory() as folder, MockUpstream(a_port=0, b_port=0) as upstream:
        repo_path = Path(folder) / "desktop-todo"
        repo_path.mkdir()
        config = upstream.execution_config(repo=str(repo_path))
        app = Application(
            data_dir=Path(folder) / "data", step_delay=0.02, execution_config=config
        )

        class QuietHandler(ApiHandler):
            app = None

            def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003
                return

        httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), type("H", (QuietHandler,), {"app": app})
        )
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        client = Client(f"http://127.0.0.1:{httpd.server_address[1]}")
        full = upstream.cases[0]
        try:
            request = full.request("MOCK")
            status, created = client.call(
                "POST", "/api/v1/execution-runs", request, {"Idempotency-Key": "e2e-create-1"}
            )
            assert status == 201, created
            run_id = created["run"]["id"]

            waiting = client.wait(
                run_id,
                lambda value: any(item["status"] == "PENDING" for item in value["approvals"]),
            )
            approval = next(item for item in waiting["approvals"] if item["status"] == "PENDING")
            context = client.call("GET", f"/api/v1/runs/{run_id}/context")[1]
            client.call(
                "POST", f"/api/v1/runs/{run_id}/tasks/{approval['task_id']}/actions",
                {"action": "approve", "reason": "证据归档：测试报告覆盖 T01–T06，构建通过",
                 "approval_id": approval["approval_id"],
                 "expected_seq": waiting["run"]["snapshot_seq"]},
                {"Idempotency-Key": "e2e-approve-1"},
            )
            terminal = client.wait(
                run_id, lambda value: value["run"]["status"] in {"SUCCEEDED", "FAILED", "CANCELED"}
            )
            events = client.call("GET", f"/api/v1/runs/{run_id}/events?after_seq=0&limit=5000")[1]
            report = client.call("GET", f"/api/v1/runs/{run_id}/report")[1]
            markdown = client.call("GET", f"/api/v1/runs/{run_id}/report?format=md")[1]
            workspace = client.call(
                "GET", f"/api/v1/workspaces/{full.session_id}?plan_revision_id={full.plan_id}"
                       f"&binding_id={full.binding_id}"
            )[1]

            def dump(name: str, value: object) -> None:
                write(name, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

            dump("input.json", {
                "scope": "EF end-to-end evidence / MOCK only",
                "mode": "MOCK",
                "launch_request": request,
                "upstream": {
                    "discussion_url": config["discussion_url"],
                    "planning_url": config["planning_url"],
                    "note": "Mock 上游（prototype/fixtures/mock_upstream.py），非 A/B 真实服务",
                },
                "approval_decision": {
                    "task_id": approval["task_id"],
                    "approval_id": approval["approval_id"],
                    "reason": "证据归档：测试报告覆盖 T01–T06，构建通过",
                },
                "context_snapshot": context,
            })
            dump("run-snapshot.json", terminal)
            dump("report.json", report)
            dump("workspace.json", workspace)
            lines = [
                json.dumps(event, ensure_ascii=False, separators=(",", ":"))
                for event in events["events"]
            ]
            write("events.jsonl", "\n".join(lines) + "\n")
            write("report.md", markdown.decode("utf-8") if isinstance(markdown, bytes) else markdown)
            dump("environment.json", {
                "recorded_at": datetime.datetime.now(datetime.timezone.utc)
                .isoformat(timespec="seconds"),
                "scope": "EF end-to-end / MOCK",
                "repository": {
                    "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
                    "head": git("rev-parse", "HEAD"),
                    "head_short": git("rev-parse", "--short", "HEAD"),
                    "dirty": bool(git("status", "--porcelain")),
                },
                "runtime": {
                    "python": platform.python_version(),
                    "python_executable": sys.executable,
                    "platform": platform.platform(),
                    "node": subprocess.run(["node", "-v"], capture_output=True, text=True).stdout.strip(),
                },
                "run": {
                    "run_id": run_id,
                    "mode": "MOCK",
                    "status": terminal["run"]["status"],
                    "event_count": len(events["events"]),
                    "valid_artifacts": sum(
                        1 for item in terminal["artifacts"] if item["validation_status"] == "VALID"
                    ),
                },
                "screenshots": {
                    "status": "NOT_CAPTURED",
                    "reason": "本机无浏览器自动化（playwright/puppeteer 均未安装）；"
                              "页面走查由 f1/f0 的 DOM 契约冒烟与人工复查代替，P4 真机需补截图",
                },
            })
            print(f"RUN {run_id} {terminal['run']['status']} · {len(events['events'])} 事件")
        finally:
            httpd.shutdown()
            httpd.server_close()
            app.execution.close()

    print("E2E EVIDENCE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
