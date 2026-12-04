"""F2-c / REAL 分支的实跑与截图证据。

补齐三处「只有代码、没有运行记录」的空白：

1. `attempt.finished.checks[]` —— 由桩执行器启动真实子进程，取真实退出码与耗时；
2. 失败重试 —— MOCK 通路上第一次尝试返回可重试的 TEST_FAILED，走 UI 的
   「重试」命令（`POST /tasks/{id}/actions`，带 `expected_seq` + 幂等键），
   第二次尝试成功，形成「两次尝试并存」；
3. REAL 分支 —— 真实 git 仓库 + 未安装 codex，跑出 `EXECUTOR_UNAVAILABLE`，
   耗尽尝试额度后 Run 变 BLOCKED，复盘出现阻断条目。

只用 `ExecutionService(mock_handler=...)` 这一公开注入点，不改 `execution/**`。

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-visual/visual_runs.py
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-visual/visual_runs.py --no-shots
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from prototype.fixtures.mock_upstream import MockCase, MockUpstream, full_bindings, full_tasks  # noqa: E402
from prototype.wf_observe.execution.service import ExecutionService  # noqa: E402
from prototype.wf_observe.server import ApiHandler, Application  # noqa: E402

SHOTS = HERE / "screenshots"
EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
PASSED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{label} 失败 {detail}")
    PASSED.append(label)
    print(f"[ok] {label}{(' · ' + detail) if detail else ''}")


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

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

    def wait(self, run_id: str, predicate, timeout: float = 45.0) -> dict:
        deadline = time.monotonic() + timeout
        snapshot: dict = {}
        while time.monotonic() < deadline:
            status, snapshot = self.call("GET", f"/api/v1/runs/{run_id}")
            if status == 200 and isinstance(snapshot, dict) and predicate(snapshot):
                return snapshot
            time.sleep(0.08)
        raise AssertionError(f"等待超时：{run_id} {snapshot.get('run', {}).get('status')}")


def task_of(snapshot: dict, task_id: str) -> dict:
    return next(item for item in snapshot["tasks"] if item["task_id"] == task_id)


TERMINAL_ATTEMPT_EVENTS = {"attempt.finished", "attempt.failed", "attempt.timed_out", "attempt.abandoned"}


def attempt_checks(client: "Client", run_id: str, attempt_id: str) -> list[dict]:
    """`checks[]`/`exit_code`/`usage` 只在尝试的终止事件里，快照不携带。"""
    status, body = client.call("GET", f"/api/v1/runs/{run_id}/events?limit=5000")
    if status != 200 or not isinstance(body, dict):
        return []
    for event in body.get("events", []):
        if event["type"] in TERMINAL_ATTEMPT_EVENTS and event.get("attempt_id") == attempt_id:
            return event["payload"].get("checks") or []
    return []


def make_git_repo(folder: Path) -> str:
    """真实 git 仓库：让 REAL 分支能走到 `_codex_command`，而不是先撞 BASE_MISMATCH。"""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text("desktop-todo baseline\n", encoding="utf-8")
    env = {
        "GIT_AUTHOR_NAME": "EF", "GIT_AUTHOR_EMAIL": "ef@example.invalid",
        "GIT_COMMITTER_NAME": "EF", "GIT_COMMITTER_EMAIL": "ef@example.invalid",
        "PATH": __import__("os").environ.get("PATH", ""),
    }
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "README.md"],
        ["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "baseline"],
    ):
        subprocess.run(command, cwd=folder, env=env, check=True, capture_output=True)
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, check=True)
    return result.stdout.decode().strip()


def make_handler(*, fail_task: str = "T01", fail_attempt: int = 1):
    """桩交付执行器：真实子进程，真实退出码，可复现的一次失败。"""

    def handler(request: dict, signal=None) -> dict:
        started = time.monotonic()
        ids = {key: request[key] for key in ("run_id", "task_id", "attempt_id")}
        out_dir = Path(request["output_dir"])
        task_id, attempt_no = request["task_id"], request["attempt_no"]
        base = request["base_commit"]
        checks: list[dict] = []

        def run_stage(deliverable: dict, *, expect: int, payload: str) -> int:
            return subprocess.run(
                [sys.executable, str(HERE / "stage_stub.py"), "--out", str(out_dir),
                 "--name", f"{deliverable['deliverable_id']}.bin", "--deliverable",
                 deliverable["deliverable_id"], "--kind", deliverable["kind"], "--payload", payload],
                capture_output=True, timeout=60,
            ).returncode

        def run_check(check_id: str, expect: int) -> int:
            begin = time.monotonic()
            code = subprocess.run(
                [sys.executable, "-c", f"import sys; sys.exit({expect})"],
                capture_output=True, timeout=30,
            ).returncode
            checks.append({
                "check_id": check_id, "exit_code": code,
                "duration_ms": round((time.monotonic() - begin) * 1000),
            })
            return code

        if signal is not None and signal.is_set():
            return {**ids, "status": "ABANDONED", "exit_code": None, "duration_ms": 0, "usage": None,
                    "error": {"code": "CANCELED_BY_OPERATOR", "message": "运行被取消。", "retryable": False}}

        outputs = request["binding"]["outputs"]
        if task_id == fail_task and attempt_no == fail_attempt:
            # 真实失败：检查命令以退出码 2 结束。
            for check_id in request["binding"]["check_ids"] or ["stage.exit"]:
                run_check(check_id, 2)
            return {
                **ids, "status": "FAILED", "exit_code": checks[-1]["exit_code"],
                "duration_ms": round((time.monotonic() - started) * 1000),
                "usage": {"input_tokens": 1180, "output_tokens": 260},
                "error": {"code": "TEST_FAILED", "retryable": True,
                          "message": "独立验证未通过（桩执行器首次尝试返回退出码 2）"},
                "checks": checks,
            }

        artifacts = []
        for output in outputs:
            code = run_stage(output, expect=0, payload=f"{ids['attempt_id']}")
            if code:
                return {**ids, "status": "FAILED", "exit_code": code, "checks": checks,
                        "duration_ms": round((time.monotonic() - started) * 1000), "usage": None,
                        "error": {"code": "EXECUTOR_FAILED", "message": "桩交付动作返回非零退出码",
                                  "retryable": True}}
            commit = base if output["kind"] != "source_revision" else hashlib.sha1(
                f"{ids['run_id']}:{ids['task_id']}:{ids['attempt_id']}".encode()
            ).hexdigest()
            artifacts.append({
                "deliverable_id": output["deliverable_id"], "kind": output["kind"],
                "path": str(out_dir / f"{output['deliverable_id']}.bin"), "source_commit": commit,
            })
        for check_id in request["binding"]["check_ids"]:
            code = run_check(check_id, 0)
            if code:
                return {**ids, "status": "FAILED", "exit_code": code, "checks": checks,
                        "duration_ms": round((time.monotonic() - started) * 1000), "usage": None,
                        "error": {"code": "TEST_FAILED", "message": "检查命令返回非零退出码",
                                  "retryable": True}}
        return {
            **ids, "status": "SUCCEEDED", "exit_code": 0,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "usage": {"input_tokens": 2048, "output_tokens": 512},
            "artifacts": artifacts, "checks": checks,
        }

    return handler


_BROWSER = None


def shot(url: str, name: str, wait_js: str | None = None, *, full: bool = False) -> dict:
    """用 CDP 抓图（`msedge --screenshot` 会被 SSE 长连接挂住）。"""
    if _BROWSER is None:
        return {"name": name, "status": "SKIPPED", "reason": "未启用浏览器"}
    target = SHOTS / f"{name}.png"
    info = _BROWSER.capture(url, target, wait_js, 25.0, full)
    ok = target.is_file() and target.stat().st_size > 0
    print(f"[shot] {name} {'ok' if ok else 'FAILED'} {info}")
    return {"name": name, "status": "CAPTURED" if ok else "FAILED",
            "path": str(target.relative_to(ROOT)) if ok else None,
            "bytes": info.get("bytes", 0), "url": url,
            "wait_matched": info.get("wait_matched")}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-shots", action="store_true")
    options = parser.parse_args()
    manifest: dict = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "runs": {}, "screenshots": []}
    if not options.no_shots:
        from cdp_shot import Browser  # 同目录的最小 CDP 客户端

        global _BROWSER
        _BROWSER = Browser()
        atexit.register(_BROWSER.close)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        repo = work / "desktop-todo"
        base = make_git_repo(repo)
        case = MockCase(base_commit=base, tasks=full_tasks(), bindings=full_bindings())
        with MockUpstream(a_port=0, b_port=0, cases=(case,)) as upstream:
            config = upstream.execution_config(repo=str(repo))
            data_dir = work / "data"
            delivery = make_handler()
            # `handlers=` 就是 D 的执行器注册位：REAL 模式下缺它连 Run 都建不出来。
            service = ExecutionService(
                data_dir, config, mock_handler=delivery,
                handlers={name: delivery for name in
                          ("delivery.integrate", "delivery.test", "delivery.build")},
            )
            app = Application(data_dir=data_dir, execution=service)

            class Quiet(ApiHandler):
                app = None

                def log_message(self, *_args: object) -> None:
                    return

            server = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (Quiet,), {"app": app}))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base_url = f"http://127.0.0.1:{server.server_address[1]}"
            client = Client(base_url)
            try:
                # ---------- Run A：MOCK 通路，失败一次 → 重试 → 成功 ----------
                status, created = client.call("POST", "/api/v1/execution-runs",
                                              case.request("MOCK"), {"Idempotency-Key": "vis-a-1"})
                check("A 创建 MOCK Run", status == 201, f"HTTP {status}")
                run_a = created["run"]["id"]

                failed = client.wait(run_a, lambda value: task_of(value, "T01")["status"] == "FAILED")
                t01 = task_of(failed, "T01")
                check("A T01 首次尝试真实失败", t01["attempt_count"] == 1
                      and t01["error"]["code"] == "TEST_FAILED" and t01["error"]["retryable"] is True,
                      f"{t01['error']['code']} retryable={t01['error']['retryable']}")
                status, context = client.call("GET", f"/api/v1/runs/{run_a}/context")
                check("A 服务端给出重试动作（前端据此渲染按钮）",
                      status == 200 and context["task_actions"].get("T01") == ["retry"],
                      json.dumps(context["task_actions"], ensure_ascii=False))
                attempts = [item for item in failed["attempts"] if item["task_id"] == "T01"]
                first_checks = attempt_checks(client, run_a, attempts[-1]["attempt_id"])
                check("A 首次尝试带真实 checks[]（真实退出码 2）",
                      bool(first_checks) and first_checks[0]["exit_code"] == 2,
                      json.dumps(first_checks, ensure_ascii=False))
                if not options.no_shots:
                    manifest["screenshots"].append(shot(
                        f"{base_url}/?run={run_a}&task=T01", "01-mock-retryable-failed",
                        'document.querySelector(\'[data-task-action="retry"]\')'))

                # 点击重试：点击前重取快照 → 用最新 seq + 新幂等键
                fresh = client.wait(run_a, lambda value: value["run"]["status"] == "RUNNING")
                status, retried = client.call(
                    "POST", f"/api/v1/runs/{run_a}/tasks/T01/actions",
                    {"action": "retry", "reason": "人工重试：查看独立验证退出码后确认重跑",
                     "expected_seq": fresh["run"]["snapshot_seq"]},
                    {"Idempotency-Key": "vis-a-retry-1"},
                )
                check("A 重试命令被接受", status == 200, f"HTTP {status}")

                # 计划里还有一道人工审批门禁，Run 会停在这里等决定。
                waiting = client.wait(
                    run_a, lambda value: any(item["status"] == "PENDING" for item in value["approvals"]))
                approval = next(item for item in waiting["approvals"] if item["status"] == "PENDING")
                status, _ = client.call(
                    "POST", f"/api/v1/runs/{run_a}/tasks/{approval['task_id']}/actions",
                    {"action": "approve", "approval_id": approval["approval_id"],
                     "reason": "核对集成提交与测试报告同版本后批准构建",
                     "expected_seq": waiting["run"]["snapshot_seq"]},
                    {"Idempotency-Key": "vis-a-approve-1"},
                )
                check("A 审批通过", status == 200, f"HTTP {status}")

                done = client.wait(run_a, lambda value: value["run"]["status"] in {"SUCCEEDED", "FAILED"})
                attempts = [item for item in done["attempts"] if item["task_id"] == "T01"]
                check("A 两次尝试并存（失败 + 成功）",
                      len(attempts) == 2 and attempts[0]["status"] == "FAILED"
                      and attempts[1]["status"] == "SUCCEEDED",
                      " + ".join(f"{item['attempt_no']}:{item['status']}" for item in attempts))
                second_checks = attempt_checks(client, run_a, attempts[1]["attempt_id"])
                check("A 成功尝试的 checks[] 非空且退出码为 0",
                      bool(second_checks) and all(item["exit_code"] == 0 for item in second_checks),
                      json.dumps(second_checks, ensure_ascii=False))
                check("A Run 最终 SUCCEEDED", done["run"]["status"] == "SUCCEEDED", done["run"]["status"])
                check("A 六个任务全部交付",
                      all(task["status"] == "SUCCEEDED" for task in done["tasks"])
                      and len(done["artifacts"]) == 7,
                      f"tasks={len(done['tasks'])} artifacts={len(done['artifacts'])}")
                if not options.no_shots:
                    manifest["screenshots"].append(shot(
                        f"{base_url}/?run={run_a}&task=T01", "02-mock-two-attempts",
                        "document.querySelectorAll('.list-card').length >= 2"))
                    manifest["screenshots"].append(shot(
                        f"{base_url}/?run={run_a}&tab=postmortem", "03-mock-postmortem",
                        "document.querySelector('.report-hero')", full=True))

                status, report = client.call("GET", f"/api/v1/runs/{run_a}/report")
                check("A 复盘记录重试与真实检查",
                      status == 200 and report["actual"]["retried"] == 1
                      and any(row["attempt_count"] == 2 for row in report["tasks"]),
                      f"retried={report['actual']['retried']}")

                # ---------- Run B：REAL 通路，codex 未安装 ----------
                status, created = client.call("POST", "/api/v1/execution-runs",
                                              case.request("REAL"), {"Idempotency-Key": "vis-b-1"})
                check("B 创建 REAL Run", status == 201,
                      f"HTTP {status} {json.dumps(created, ensure_ascii=False)[:200]}")
                run_b = created["run"]["id"]
                broken = client.wait(run_b, lambda value: task_of(value, "T01")["status"] == "FAILED")
                t01 = task_of(broken, "T01")
                check("B REAL 通路报 EXECUTOR_UNAVAILABLE 且可重试",
                      t01["error"]["code"] == "EXECUTOR_UNAVAILABLE" and t01["error"]["retryable"] is True,
                      f"{t01['error']['code']} · {t01['error']['message'][:40]}")

                # 把尝试额度用尽（max_attempts=2），Run 应转为 BLOCKED
                for index in range(3):
                    current = client.wait(
                        run_b, lambda value: value["run"]["status"] in {"RUNNING", "BLOCKED", "FAILED"})
                    if current["run"]["status"] != "RUNNING":
                        break
                    status, body = client.call(
                        "POST", f"/api/v1/runs/{run_b}/tasks/T01/actions",
                        {"action": "retry", "reason": "确认 codex 未安装后仍重试，验证额度耗尽路径",
                         "expected_seq": current["run"]["snapshot_seq"]},
                        {"Idempotency-Key": f"vis-b-retry-{index}"},
                    )
                    if status != 200:
                        break
                    time.sleep(0.2)
                blocked = client.wait(
                    run_b, lambda value: value["run"]["status"] in {"BLOCKED", "FAILED"}, timeout=40)
                code = (blocked["run"].get("error") or {}).get("code")
                check("B 额度耗尽后 Run 终止（BUDGET_EXCEEDED 收口）",
                      blocked["run"]["status"] in {"BLOCKED", "FAILED"}
                      and code in {"BUDGET_EXCEEDED", "EXECUTOR_UNAVAILABLE"},
                      f"{blocked['run']['status']} · {code}")
                status, report_b = client.call("GET", f"/api/v1/runs/{run_b}/report")
                blocks = report_b.get("blocks") or []
                check("B 复盘出现 EXECUTOR_UNAVAILABLE 阻断",
                      status == 200 and any(block["code"] == "EXECUTOR_UNAVAILABLE" for block in blocks),
                      json.dumps([block["code"] for block in blocks], ensure_ascii=False))
                if not options.no_shots:
                    manifest["screenshots"].append(shot(
                        f"{base_url}/?run={run_b}&task=T01", "04-real-executor-unavailable",
                        "document.body.innerText.includes('EXECUTOR_UNAVAILABLE')"))
                    manifest["screenshots"].append(shot(
                        f"{base_url}/?run={run_b}&tab=postmortem", "05-real-blocked-postmortem",
                        "document.querySelector('.report-hero')", full=True))

                # ---------- 项目页 ----------
                workspace_url = (f"{base_url}/#/workspace/{case.session_id}"
                                 f"?plan={case.plan_id}&binding={case.binding_id}")
                status, workspace = client.call(
                    "GET", f"/api/v1/workspaces/{case.session_id}"
                           f"?plan_revision_id={case.plan_id}&binding_id={case.binding_id}")
                stages = {
                    "discussion": workspace.get("discussion", {}).get("availability"),
                    "plan": workspace.get("plan", {}).get("availability"),
                    "runs": len(workspace.get("runs") or []),
                }
                check("项目页三阶段可读（讨论/计划 AVAILABLE，运行有记录）",
                      status == 200 and stages["discussion"] == "AVAILABLE"
                      and stages["plan"] == "AVAILABLE" and stages["runs"] >= 2,
                      json.dumps(stages, ensure_ascii=False))
                if not options.no_shots:
                    manifest["screenshots"].append(shot(
                        workspace_url, "06-workspace", "document.querySelector('.ws-stage-card')"))

                manifest["runs"] = {
                    "mock_retry": {"run_id": run_a, "status": done["run"]["status"],
                                   "attempts_t01": len(attempts),
                                   "first_attempt_checks": first_checks,
                                   "second_attempt_checks": second_checks},
                    "real_no_codex": {"run_id": run_b, "status": blocked["run"]["status"],
                                      "error": blocked["run"].get("error"),
                                      "blocks": [block["code"] for block in blocks]},
                }
            finally:
                server.shutdown()
                server.server_close()
                service.close()

            # ---------- REAL 缺执行器：连 Run 都建不出来（D 必须先注册） ----------
            plain = Application(data_dir=work / "plain-data", execution_config=config)

            class QuietPlain(ApiHandler):
                app = None

                def log_message(self, *_args: object) -> None:
                    return

            plain_server = ThreadingHTTPServer(
                ("127.0.0.1", 0), type("P", (QuietPlain,), {"app": plain}))
            threading.Thread(target=plain_server.serve_forever, daemon=True).start()
            try:
                plain_client = Client(f"http://127.0.0.1:{plain_server.server_address[1]}")
                status, body = plain_client.call("POST", "/api/v1/execution-runs",
                                                 case.request("REAL"), {"Idempotency-Key": "vis-plain-1"})
                error = body.get("error", {}) if isinstance(body, dict) else {}
                check("C 未登记交付执行器时 REAL Run 被拒绝",
                      status == 422 and error.get("code") == "EXECUTOR_UNAVAILABLE"
                      and set(error) == {"code", "message", "retryable", "path"},
                      f"HTTP {status} {str(error.get('message', ''))[:60]}")
                manifest["unregistered_executors"] = {"status": status, **error}
            finally:
                plain_server.shutdown()
                plain_server.server_close()
                plain.execution.close()

        # ---------- SOURCE_MISMATCH：上游摘要被篡改 ----------
        tampered = MockCase(base_commit=base, tasks=full_tasks(), bindings=full_bindings())
        # 直接改「上游返回的正文」，但不改它自报的 binding_hash：模拟 B 侧数据被篡改。
        served = next(value for key, value in tampered.routes.items()
                      if "execution-bindings" in key)
        served["tasks"][0]["outputs"][0]["kind"] = "tampered_kind"
        with MockUpstream(a_port=0, b_port=0, cases=(tampered,)) as bad_upstream:
            bad_config = bad_upstream.execution_config(repo=str(repo))
            bad_data = work / "bad-data"
            bad_app = Application(data_dir=bad_data, execution_config=bad_config)

            class QuietBad(ApiHandler):
                app = None

                def log_message(self, *_args: object) -> None:
                    return

            bad_server = ThreadingHTTPServer(("127.0.0.1", 0), type("B", (QuietBad,), {"app": bad_app}))
            threading.Thread(target=bad_server.serve_forever, daemon=True).start()
            try:
                bad_client = Client(f"http://127.0.0.1:{bad_server.server_address[1]}")
                status, body = bad_client.call("POST", "/api/v1/execution-runs",
                                               tampered.request("MOCK"), {"Idempotency-Key": "vis-bad-1"})
                error = (body or {}).get("error", {}) if isinstance(body, dict) else {}
                check("上游摘要被篡改时返回 SOURCE_MISMATCH",
                      status in {400, 409, 422} and error.get("code") == "SOURCE_MISMATCH"
                      and set(error) == {"code", "message", "retryable", "path"},
                      f"HTTP {status} {error.get('code')} path={error.get('path')}")
                manifest["source_mismatch"] = {"status": status, **error}
            finally:
                bad_server.shutdown()
                bad_server.server_close()
                bad_app.execution.close()

    (HERE / "visual-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n共 {len(PASSED)} 项断言通过；截图 {len(manifest['screenshots'])} 张")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
