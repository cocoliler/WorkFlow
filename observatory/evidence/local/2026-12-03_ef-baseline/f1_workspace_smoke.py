"""F1 三阶段项目页冒烟：静态资源、DOM 契约与 /workspaces 三种 availability。

覆盖：index.html ↔ workspace.js 的元素契约、`/workspace.js` 可加载、
讨论/计划/运行三段数据形状、PENDING（未选计划）、UNAVAILABLE（上游未配置）、
非法会话 ID 的统一错误信封，以及新 Run 出现在阶段 3。

用法（仓库根目录）：
    D:\\Python312\\python.exe -B evidence/local/2026-12-03_ef-baseline/f1_workspace_smoke.py
"""

from __future__ import annotations

import json
import re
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

REPO = Path(__file__).resolve().parents[3]
WEB = REPO / "prototype" / "web"
PASSED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{label} 失败 {detail}")
    PASSED.append(label)
    print(f"[ok] {label}{(' · ' + detail) if detail else ''}")


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

    def raw(self, path: str) -> tuple[int, bytes, str]:
        request = Request(self.base + path)
        request.add_header("Origin", self.base)
        try:
            with urlopen(request, timeout=15) as response:
                return response.status, response.read(), response.headers.get("Content-Type", "")
        except HTTPError as exc:
            return exc.code, exc.read(), exc.headers.get("Content-Type", "")

    def json(self, path: str) -> tuple[int, object]:
        status, body, _ = self.raw(path)
        try:
            return status, json.loads(body)
        except ValueError:
            return status, body.decode("utf-8", "replace")

    def post(self, path: str, body: dict, headers: dict[str, str] | None = None) -> tuple[int, object]:
        request = Request(self.base + path, data=json.dumps(body).encode("utf-8"), method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("Origin", self.base)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())


def main() -> int:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "workspace.js").read_text(encoding="utf-8")

    # 1. 静态资源与 DOM 契约
    ids_in_js = set(re.findall(r'^\s+"([A-Za-z][A-Za-z0-9]+)",$', script, flags=re.M))
    missing = sorted(name for name in ids_in_js if f'id="{name}"' not in html)
    check(
        "workspace.js 需要的元素都在 index.html 里",
        not missing,
        f"缺失 {missing}" if missing else f"{len(ids_in_js)} 个元素",
    )
    check("index.html 加载了 workspace.js", 'src="/workspace.js"' in html)

    # 2. 项目页复用 app.js 的共享工具，先确认它们确实存在且脚本顺序正确
    app_js = (WEB / "app.js").read_text(encoding="utf-8")
    shared = [
        "api", "escapeHtml", "showToast", "handleError", "statusClass", "statusLabel",
        "shortRunId", "shortHash", "formatTime", "newIdempotencyKey", "modeBadge",
        "commandErrorInfo", "ApiError",
    ]
    undeclared = [
        name for name in shared
        if not re.search(rf"(?:function|class|const)\s+{name}\b", app_js)
    ]
    check(
        "workspace.js 复用的共享工具都在 app.js 中声明",
        not undeclared,
        f"缺失 {undeclared}" if undeclared else f"{len(shared)} 个",
    )
    check(
        "脚本顺序为 app.js → workspace.js",
        html.index('src="/app.js"') < html.index('src="/workspace.js"'),
    )

    with tempfile.TemporaryDirectory() as folder, MockUpstream(a_port=0, b_port=0) as upstream:
        repo = Path(folder) / "desktop-todo"
        repo.mkdir()
        app = Application(
            data_dir=Path(folder) / "data",
            step_delay=0.02,
            execution_config=upstream.execution_config(repo=str(repo)),
        )

        class QuietHandler(ApiHandler):
            app = None

            def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (QuietHandler,), {"app": app}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        client = Client(f"http://127.0.0.1:{server.server_address[1]}")
        full = upstream.cases[0]
        try:
            status, body, kind = client.raw("/")
            check("首页可加载", status == 200 and "text/html" in kind, f"HTTP {status}")
            status, body, kind = client.raw("/workspace.js")
            check(
                "项目页脚本可加载",
                status == 200 and "javascript" in kind and b"wsStageCards" in body,
                f"HTTP {status} {len(body)} 字节",
            )
            status, body, _ = client.raw("/styles.css")
            check("项目页样式含三阶段网格", status == 200 and b".ws-stage-grid" in body)

            # 2. 未选计划 → PENDING（页面显示“未选择计划”）
            status, pending = client.json(f"/api/v1/workspaces/{full.session_id}")
            check(
                "未传 plan 时计划为 PENDING",
                status == 200 and pending["plan"]["availability"] == "PENDING"
                and pending["discussion"]["availability"] == "AVAILABLE",
                f"discussion={pending['discussion']['status']}",
            )

            # 3. 选定计划与绑定 → AVAILABLE，页面可直接分层渲染
            status, workspace = client.json(
                f"/api/v1/workspaces/{full.session_id}?plan_revision_id={full.plan_id}"
                f"&binding_id={full.binding_id}"
            )
            graph = workspace["plan"]["graph"]
            check(
                "计划 AVAILABLE 且带分层批次",
                status == 200
                and workspace["plan"]["availability"] == "AVAILABLE"
                and len(graph["tasks"]) == 6
                and len(graph["parallel_batches"]) == 5
                and len(graph["edges"]) == 8,
                f"tasks={len(graph['tasks'])} batches={len(graph['parallel_batches'])}",
            )
            check(
                "讨论阶段带 view_url 与签收稿",
                workspace["discussion"]["view_url"].startswith("http://")
                and workspace["discussion"]["draft_id"] == full.draft_id,
                workspace["discussion"]["view_url"],
            )
            check(
                "计划阶段带 view_url 与 sha256 摘要",
                workspace["plan"]["view_url"].startswith("http://")
                and workspace["plan"]["plan_hash"].startswith("sha256:"),
                workspace["plan"]["plan_hash"][:24] + "…",
            )
            check("初始运行列表为空", workspace["runs"] == [], f"{len(workspace['runs'])} 条")

            # 4. 非法会话 ID → 400 统一信封（页面走 wsErrorPanel）
            status, bad = client.json("/api/v1/workspaces/bad%20id")
            error = bad.get("error", {}) if isinstance(bad, dict) else {}
            check(
                "非法会话 ID 返回 400 INVALID_REQUEST 四字段信封",
                status == 400 and error.get("code") == "INVALID_REQUEST"
                and set(error) == {"code", "message", "retryable", "path"},
                f"HTTP {status}",
            )

            # 5. 启动一个 Run 后，阶段 3 应列出它
            status, created = client.post(
                "/api/v1/execution-runs", full.request("MOCK"), {"Idempotency-Key": "f1-launch-1"}
            )
            run_id = created["run"]["id"]
            deadline = time.monotonic() + 20
            listed: list = []
            while time.monotonic() < deadline:
                _, workspace = client.json(
                    f"/api/v1/workspaces/{full.session_id}?plan_revision_id={full.plan_id}"
                )
                listed = workspace["runs"]
                if any(item["run_id"] == run_id for item in listed):
                    break
                time.sleep(0.2)
            check(
                "阶段 3 列出新 Run 且带 mode",
                status == 201 and any(
                    item["run_id"] == run_id and item["mode"] == "MOCK" for item in listed
                ),
                f"runs={[(item['run_id'][:12] + '…', item['status'], item['mode']) for item in listed]}",
            )

            # 6. 上游不可读 → 仍 200 + UNAVAILABLE（页面的 wsUnavailableHint 分支）
            import prototype.wf_observe.workspaces as workspaces_module

            original = workspaces_module.fetch_json

            def broken(url, timeout=5):
                raise OSError("upstream down")

            app.workspace_reader.fetch = broken
            status, degraded = client.json(
                f"/api/v1/workspaces/{full.session_id}?plan_revision_id={full.plan_id}"
            )
            app.workspace_reader.fetch = original
            check(
                "上游不可读仍返回 200 且 availability=UNAVAILABLE",
                status == 200
                and degraded["discussion"]["availability"] == "UNAVAILABLE"
                and degraded["plan"]["availability"] == "UNAVAILABLE",
                f"HTTP {status}",
            )
        finally:
            server.shutdown()
            server.server_close()
            app.execution.close()

    print(f"\nF1 WORKSPACE SMOKE OK · {len(PASSED)} 项断言通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
