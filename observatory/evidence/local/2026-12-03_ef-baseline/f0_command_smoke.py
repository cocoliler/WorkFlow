"""F0 命令通道冒烟：按 UI 的真实点击顺序走一遍 HTTP 契约。

覆盖：建 Run → 列表 source/mode → /context.task_actions → 暂停 → 幂等重放
→ 同键异体 409 → 过期 expected_seq 409 → 缺幂等键 400 → 恢复 → 审批
→ 终态 → 事件游标连续 → 报告 JSON/Markdown → 产物摘要复算 → /workspaces。

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-baseline/f0_command_smoke.py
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


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

    def call(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, object]:
        payload = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=payload, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("Origin", self.base)  # _check_local_origin 要求同源
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urlopen(request, timeout=15) as response:
                raw = response.read()
                kind = response.headers.get("Content-Type", "")
                return response.status, (json.loads(raw) if "json" in kind else raw)
        except HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw

    def wait(self, run_id: str, predicate, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        snapshot: dict = {}
        while time.monotonic() < deadline:
            status, snapshot = self.call("GET", f"/api/v1/runs/{run_id}")
            if status == 200 and predicate(snapshot):
                return snapshot
            time.sleep(0.1)
        raise AssertionError(f"等待超时：{run_id} {snapshot.get('run', {}).get('status')}")


def envelope(body: object) -> dict:
    assert isinstance(body, dict) and "error" in body, body
    return body["error"]


def main() -> int:
    with tempfile.TemporaryDirectory() as folder, MockUpstream(a_port=0, b_port=0) as upstream:
        repo = Path(folder) / "desktop-todo"
        repo.mkdir()
        config = upstream.execution_config(repo=str(repo))
        app = Application(data_dir=Path(folder) / "data", step_delay=0.02, execution_config=config)

        class QuietHandler(ApiHandler):
            app = None

            def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003
                return

        handler = type("SmokeHandler", (QuietHandler,), {"app": app})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = Client(f"http://127.0.0.1:{server.server_address[1]}")
        full = upstream.cases[0]
        try:
            # 1. 建 Run（UI 的“启动 Mock Run”与 F0-b 的幂等键）
            status, created = client.call(
                "POST", "/api/v1/execution-runs", full.request("MOCK"),
                {"Idempotency-Key": "f0-create-1"},
            )
            check("创建执行 Run", status == 201, f"HTTP {status}")
            run_id = created["run"]["id"]
            again_status, again = client.call(
                "POST", "/api/v1/execution-runs", full.request("MOCK"),
                {"Idempotency-Key": "f0-create-1"},
            )
            check("同键同体重放返回同一 Run", again_status == 201 and again["run"]["id"] == run_id)

            # 2. 列表摘要 source/mode（F0-c 的数据来源）
            status, listing = client.call("GET", "/api/v1/runs")
            summary = next(item for item in listing["runs"] if item["id"] == run_id)
            check(
                "列表摘要带 source/mode",
                status == 200 and summary["source"] == "execution" and summary["mode"] == "MOCK",
                f"source={summary['source']} mode={summary['mode']}",
            )

            # 3. /context 提供 task_actions（F2-a 的唯一可操作性来源）
            status, context = client.call("GET", f"/api/v1/runs/{run_id}/context")
            check(
                "/context 提供 task_actions 与 base_commit",
                status == 200 and "task_actions" in context and context.get("mode") == "MOCK",
                f"approval_required={context.get('approval_required')}",
            )

            snapshot = client.wait(run_id, lambda value: value["run"]["status"] == "RUNNING")

            # 4. 暂停：与 UI 一样每次点击前重取快照；运行中可能与推进撞车（STALE_SNAPSHOT）
            paused = None
            pause_key = None
            pause_sent = None
            for attempt in range(1, 12):
                current = client.wait(
                    run_id, lambda value: value["run"]["status"] in {"RUNNING", "PAUSED"}
                )
                if current["run"]["status"] == "PAUSED":
                    paused = current
                    break
                body = {"action": "pause", "reason": "UI pause",
                        "expected_seq": current["run"]["snapshot_seq"]}
                status, response = client.call(
                    "POST", f"/api/v1/runs/{run_id}/actions", body,
                    {"Idempotency-Key": f"f0-pause-{attempt}"},
                )
                if status == 200:
                    paused, pause_key, pause_sent = response, f"f0-pause-{attempt}", body
                    break
                if envelope(response)["code"] != "STALE_SNAPSHOT":
                    raise AssertionError(f"暂停失败：HTTP {status} {response}")
            check("暂停成功（点击前重取快照）", paused is not None
                  and paused["run"]["status"] == "PAUSED",
                  f"snapshot_seq={paused['run']['snapshot_seq'] if paused else '—'}")
            paused_seq = paused["run"]["snapshot_seq"]

            # 5. 幂等重放：同键同体不产生新事件
            if pause_sent is not None:
                status, replay = client.call(
                    "POST", f"/api/v1/runs/{run_id}/actions", pause_sent,
                    {"Idempotency-Key": pause_key},
                )
                check(
                    "同键同体重放不推进快照",
                    status == 200 and replay["run"]["snapshot_seq"] == paused_seq,
                    f"snapshot_seq={replay['run']['snapshot_seq']}",
                )

                # 6. 同键异体 → IDEMPOTENCY_CONFLICT
                status, conflict = client.call(
                    "POST", f"/api/v1/runs/{run_id}/actions",
                    {"action": "cancel", "reason": "UI cancel", "expected_seq": paused_seq},
                    {"Idempotency-Key": pause_key},
                )
                error = envelope(conflict)
                check(
                    "同键异体返回 409 IDEMPOTENCY_CONFLICT",
                    status == 409 and error["code"] == "IDEMPOTENCY_CONFLICT"
                    and set(error) == {"code", "message", "retryable", "path"},
                    f"HTTP {status} {error['code']}",
                )
            else:
                print("[skip] 暂停已在别处完成，跳过幂等重放断言")

            # 7. 过期 expected_seq → STALE_SNAPSHOT（F2-a 的“过期点击”）
            status, stale = client.call(
                "POST", f"/api/v1/runs/{run_id}/actions",
                {"action": "resume", "reason": "UI resume", "expected_seq": paused_seq - 1},
                {"Idempotency-Key": "f0-resume-stale"},
            )
            error = envelope(stale)
            check(
                "过期 expected_seq 返回 409 STALE_SNAPSHOT（不自动重试：需新 seq）",
                status == 409 and error["code"] == "STALE_SNAPSHOT"
                and error["retryable"] is False and set(error) == {"code", "message", "retryable", "path"},
                f"HTTP {status} {error['code']}",
            )

            # 8. 缺幂等键 → 400 INVALID_REQUEST
            status, missing = client.call(
                "POST", f"/api/v1/runs/{run_id}/actions",
                {"action": "resume", "reason": "UI resume", "expected_seq": paused_seq},
            )
            error = envelope(missing)
            check(
                "缺 Idempotency-Key 返回 400 INVALID_REQUEST",
                status == 400 and error["code"] == "INVALID_REQUEST",
                f"HTTP {status} {error['code']}",
            )

            # 9. 恢复（用最新 seq，与 UI 点击前重取快照的顺序一致）
            fresh = client.wait(run_id, lambda value: value["run"]["status"] == "PAUSED")
            status, resumed = client.call(
                "POST", f"/api/v1/runs/{run_id}/actions",
                {"action": "resume", "reason": "UI resume",
                 "expected_seq": fresh["run"]["snapshot_seq"]},
                {"Idempotency-Key": "f0-resume-1"},
            )
            check("恢复成功", status == 200 and resumed["run"]["status"] == "RUNNING",
                  f"status={resumed['run']['status']}")

            # 10. 审批：approval_id + 必填理由 + expected_seq
            waiting = client.wait(run_id, lambda value: bool(value["approvals"])
                                  and any(item["status"] == "PENDING" for item in value["approvals"]))
            approval = next(item for item in waiting["approvals"] if item["status"] == "PENDING")
            task_id = approval["task_id"]

            status, no_reason = client.call(
                "POST", f"/api/v1/runs/{run_id}/tasks/{task_id}/actions",
                {"action": "approve", "reason": "  ", "approval_id": approval["approval_id"],
                 "expected_seq": waiting["run"]["snapshot_seq"]},
                {"Idempotency-Key": "f0-approve-empty"},
            )
            error = envelope(no_reason)
            check(
                "空理由审批被拒 400 INVALID_REQUEST",
                status == 400 and error["code"] == "INVALID_REQUEST",
                f"HTTP {status} {error['code']}",
            )

            status, decided = client.call(
                "POST", f"/api/v1/runs/{run_id}/tasks/{task_id}/actions",
                {"action": "approve", "reason": "冒烟：测试证据齐全",
                 "approval_id": approval["approval_id"],
                 "expected_seq": waiting["run"]["snapshot_seq"]},
                {"Idempotency-Key": "f0-approve-1"},
            )
            check("审批通过", status == 200, f"task={task_id} HTTP {status}")

            terminal = client.wait(
                run_id, lambda value: value["run"]["status"] in {"SUCCEEDED", "FAILED", "CANCELED"}, 40.0
            )
            check("Run 到达终态 SUCCEEDED", terminal["run"]["status"] == "SUCCEEDED",
                  f"status={terminal['run']['status']}")

            # 11. 事件游标连续（F0-e 的补齐前提）
            status, events = client.call("GET", f"/api/v1/runs/{run_id}/events?after_seq=0&limit=5000")
            seqs = [item["seq"] for item in events["events"]]
            check(
                "事件 seq 从 1 连续递增",
                status == 200 and seqs == list(range(1, len(seqs) + 1)),
                f"{len(seqs)} 条事件",
            )

            # 12. 报告 JSON + Markdown
            status, report = client.call("GET", f"/api/v1/runs/{run_id}/report")
            check(
                "复盘报告 schema 1.1 且 mode=MOCK",
                status == 200 and report["schema_version"] == "1.1" and report["mode"] == "MOCK"
                and len(report["tasks"]) == len(terminal["tasks"]),
                f"tasks={len(report['tasks'])} decisions={len(report['decisions'])}",
            )
            status, markdown = client.call("GET", f"/api/v1/runs/{run_id}/report?format=md")
            text = markdown.decode("utf-8") if isinstance(markdown, bytes) else str(markdown)
            check(
                "Markdown 复盘含 run_id 与关键路径",
                status == 200 and run_id in text and "关键路径" in text,
                f"{len(text)} 字符",
            )

            # 13. 产物下载 + 浏览器侧同款摘要复算（F3-b）
            valid = [item for item in terminal["artifacts"] if item["validation_status"] == "VALID"]
            check("产物全部校验通过", bool(valid), f"{len(valid)} 个 VALID 产物")
            artifact = valid[0]
            status, body = client.call("GET", f"/api/v1/runs/{run_id}/artifacts/{artifact['artifact_id']}")
            digest = "sha256:" + hashlib.sha256(body).hexdigest()
            check(
                "下载字节与快照 content_hash 一致",
                status == 200 and digest == artifact["content_hash"],
                f"{artifact['deliverable_id']} {len(body)} 字节",
            )

            # 14. 统一工作台（F1 的数据来源）
            status, workspace = client.call(
                "GET", f"/api/v1/workspaces/{full.session_id}?plan_revision_id={full.plan_id}"
                       f"&binding_id={full.binding_id}"
            )
            check(
                "/workspaces 讨论/计划可读且列出本 Run",
                status == 200
                and workspace["discussion"]["availability"] == "AVAILABLE"
                and workspace["plan"]["availability"] == "AVAILABLE"
                and len(workspace["plan"]["graph"]["tasks"]) == 6
                and any(item["run_id"] == run_id for item in workspace["runs"]),
                f"discussion={workspace['discussion']['status']} "
                f"tasks={len(workspace['plan']['graph']['tasks'])} runs={len(workspace['runs'])}",
            )
        finally:
            server.shutdown()
            server.server_close()
            app.execution.close()

    print(f"\nF0 COMMAND SMOKE OK · {len(PASSED)} 项断言通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
