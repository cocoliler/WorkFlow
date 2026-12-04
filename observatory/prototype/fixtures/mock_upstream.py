"""本机 Mock 上游夹具：模拟作业一（讨论签收）与作业二（规划）的只读接口。

用途：
- A1/A2、B1/B2 的真实接口就绪前，供 E/F 做契约测试和浏览器联调；
- 让 ``ExecutionService`` 以 ``MOCK`` 模式从"可信上游"读取签收凭证、规格、计划与执行绑定，
  跑完一条完整 Run（不依赖 A/B 仓库）。

只用标准库。默认 A 端口 18003、B 端口 18002（见 EF 总控方案 R-05）。

命令行：
    python -m prototype.fixtures.mock_upstream --a-port 18003 --b-port 18002
    python -m prototype.fixtures.mock_upstream --write-config D:/AI_Lab/wf-execution.ef.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

DEFAULT_SESSION_ID = "desktop-todo-001"
DEFAULT_DRAFT_ID = "draft-001"
DEFAULT_REVIEW_ID = "review-001"
DEFAULT_SPEC_ID = "spec-desktop-todo-1"
DEFAULT_PLAN_ID = "plan-desktop-todo-full-1"
DEFAULT_BINDING_ID = "binding-desktop-todo-full-1"
DEFAULT_LITE_PLAN_ID = "plan-desktop-todo-lite-1"
DEFAULT_LITE_BINDING_ID = "binding-desktop-todo-lite-1"
DEFAULT_PROFILE_ID = "desktop-software-v1"
DEFAULT_LITE_PROFILE_ID = "desktop-software-lite-v1"
PROFILE_VERSION = "1.0.0"
DEFAULT_TARGET_ID = "desktop-todo"
CONFIRMED_AT = "2026-12-03T05:00:00Z"

# 目标项目基线：MOCK 模式不读取仓库，但契约要求 40 位十六进制提交。
DEFAULT_BASE_COMMIT = hashlib.sha1(b"desktop-todo-base").hexdigest()


def digest(value: Any) -> str:
    """沿用 SE-lib 的规范化 JSON 摘要（UTF-8、键排序、紧凑分隔、禁止 NaN）。"""
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def spec_content() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "product_name": "桌面待办",
        "background": "离线可用的 Windows 待办程序，用于验证作业三的真实交付闭环。",
        "goals": ["新增并查看待办", "标记完成", "关闭重开后仍能读取"],
        "target_users": ["课程验收人"],
        "technical_constraints": ["Windows 10+", "Python 3.12", "Tkinter", "SQLite"],
        "development_constraints": ["只允许修改执行绑定给定的 write_paths"],
        "delivery_requirements": ["提供可运行的 Windows EXE", "附测试报告与构建日志"],
        "acceptance_criteria": ["打开 EXE 后可现场完成新增、标记完成、重开校验"],
        "supplemental_text": "",
        "confirmed_assumptions": [],
        "requirements": [
            {
                "id": "FR-01", "kind": "functional", "text": "新增并查看待办。",
                "priority": "must", "acceptance_criteria": ["新增后出现在列表末尾。"],
            },
            {
                "id": "FR-02", "kind": "functional", "text": "标记待办为完成。",
                "priority": "must", "acceptance_criteria": ["勾选后状态持久化。"],
            },
            {
                "id": "FR-03", "kind": "functional", "text": "关闭并重开后仍能读取待办。",
                "priority": "must", "acceptance_criteria": ["重启程序后数据仍在。"],
            },
        ],
    }


def _task(
    task_id: str, name: str, stage: str, dependencies: list[str],
    inputs: list[dict[str, str]], deliverables: list[str], requirements: list[str],
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "name": name,
        "description": f"{name}（Mock 上游生成的固定任务）。",
        "stage": stage,
        "category": "software",
        "assigned_role": "engineer",
        "priority": "high",
        "rationale": "",
        "assumptions": [],
        "estimated_effort": None,
        "dependencies": list(dependencies),
        "inputs": inputs,
        "deliverables": [{"id": item, "text": item} for item in deliverables],
        "source_requirement_ids": list(requirements),
        "acceptance_criteria": ["对应检查命令通过。"],
    }


def _spec_input(requirement_id: str) -> dict[str, str]:
    return {"kind": "spec", "requirement_id": requirement_id}


def _task_input(task_id: str, deliverable_id: str) -> dict[str, str]:
    return {"kind": "task", "task_id": task_id, "deliverable_id": deliverable_id}


def full_tasks() -> list[dict[str, Any]]:
    """06-acceptance 的 T01–T06：两条并行开发 + 集成 + 测试 + 审批 + 构建。"""
    return [
        _task("T01", "实现存储层及其独立测试", "implement", [],
              [_spec_input("FR-01"), _spec_input("FR-03")], ["storage-patch"], ["FR-01", "FR-03"]),
        _task("T02", "实现界面及其独立测试", "implement", [],
              [_spec_input("FR-01"), _spec_input("FR-02")], ["ui-patch"], ["FR-01", "FR-02"]),
        _task("T03", "按顺序集成两个补丁", "integrate", ["T01", "T02"],
              [_task_input("T01", "storage-patch"), _task_input("T02", "ui-patch")],
              ["integrated-source"], []),
        _task("T04", "运行集成回归测试", "verify", ["T03"],
              [_task_input("T03", "integrated-source")], ["integration-tests"], []),
        _task("T05", "根据测试结果批准构建", "release", ["T03", "T04"],
              [_task_input("T03", "integrated-source"), _task_input("T04", "integration-tests")],
              ["build-approval"], []),
        _task("T06", "打包 Windows EXE 并做启动检查", "release", ["T03", "T04", "T05"],
              [_task_input("T03", "integrated-source"), _task_input("T04", "integration-tests"),
               _task_input("T05", "build-approval")],
              ["windows-exe", "delivery-manifest"], []),
    ]


def lite_tasks() -> list[dict[str, Any]]:
    """轻量 Profile 的对照计划：单并发、无审批节点。"""
    return [
        _task("T01", "实现存储层及其独立测试", "implement", [],
              [_spec_input("FR-01"), _spec_input("FR-03")], ["storage-patch"], ["FR-01", "FR-03"]),
        _task("T02", "实现界面及其独立测试", "implement", [],
              [_spec_input("FR-01"), _spec_input("FR-02")], ["ui-patch"], ["FR-01", "FR-02"]),
        _task("T03", "按顺序集成两个补丁", "integrate", ["T01", "T02"],
              [_task_input("T01", "storage-patch"), _task_input("T02", "ui-patch")],
              ["integrated-source"], []),
        _task("T04", "运行集成回归测试", "verify", ["T03"],
              [_task_input("T03", "integrated-source")], ["integration-tests"], []),
        _task("T05", "打包 Windows EXE 并做启动检查", "release", ["T03", "T04"],
              [_task_input("T03", "integrated-source"), _task_input("T04", "integration-tests")],
              ["windows-exe", "delivery-manifest"], []),
    ]


def _bound(task_id: str, executor_id: str, *, write_paths=(), check_ids=(), outputs=()) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "executor_id": executor_id,
        "write_paths": list(write_paths),
        "check_ids": list(check_ids),
        "outputs": [{"deliverable_id": key, "kind": kind} for key, kind in outputs],
    }


def full_bindings() -> list[dict[str, Any]]:
    return [
        _bound("T01", "coding.codex", write_paths=["todo/store.py", "tests/test_store.py"],
               check_ids=["todo.storage-tests"], outputs=[("storage-patch", "patch")]),
        _bound("T02", "coding.codex", write_paths=["todo/ui.py", "tests/test_ui.py"],
               check_ids=["todo.ui-tests"], outputs=[("ui-patch", "patch")]),
        _bound("T03", "delivery.integrate", outputs=[("integrated-source", "source_revision")]),
        _bound("T04", "delivery.test", outputs=[("integration-tests", "test_report")]),
        _bound("T05", "human.approval", outputs=[("build-approval", "approval_record")]),
        _bound("T06", "delivery.build", outputs=[("windows-exe", "executable"),
                                                 ("delivery-manifest", "delivery_manifest")]),
    ]


def lite_bindings() -> list[dict[str, Any]]:
    return [
        _bound("T01", "coding.codex", write_paths=["todo/store.py", "tests/test_store.py"],
               check_ids=["todo.storage-tests"], outputs=[("storage-patch", "patch")]),
        _bound("T02", "coding.codex", write_paths=["todo/ui.py", "tests/test_ui.py"],
               check_ids=["todo.ui-tests"], outputs=[("ui-patch", "patch")]),
        _bound("T03", "delivery.integrate", outputs=[("integrated-source", "source_revision")]),
        _bound("T04", "delivery.test", outputs=[("integration-tests", "test_report")]),
        _bound("T05", "delivery.build", outputs=[("windows-exe", "executable"),
                                                 ("delivery-manifest", "delivery_manifest")]),
    ]


class MockCase:
    """一份可被 ExecutionService 校验通过的冻结计划及其上游响应。"""

    def __init__(
        self,
        *,
        session_id: str = DEFAULT_SESSION_ID,
        draft_id: str = DEFAULT_DRAFT_ID,
        review_id: str = DEFAULT_REVIEW_ID,
        spec_id: str = DEFAULT_SPEC_ID,
        plan_id: str = DEFAULT_PLAN_ID,
        binding_id: str = DEFAULT_BINDING_ID,
        profile_id: str = DEFAULT_PROFILE_ID,
        target_id: str = DEFAULT_TARGET_ID,
        base_commit: str = DEFAULT_BASE_COMMIT,
        tasks: list[dict[str, Any]] | None = None,
        bindings: list[dict[str, Any]] | None = None,
        approval: bool = True,
    ) -> None:
        self.session_id = session_id
        self.draft_id = draft_id
        self.spec_id = spec_id
        self.plan_id = plan_id
        self.binding_id = binding_id
        self.profile_id = profile_id
        self.target_id = target_id
        self.base_commit = base_commit
        self.approval = approval

        self.content = spec_content()
        self.signoff = {
            "session_id": session_id, "draft_id": draft_id, "review_id": review_id,
            "review_verdict": "PASS", "draft_version": 1, "input_version": 1,
            "confirmed_at": CONFIRMED_AT, "content_hash": digest(self.content),
        }
        self.spec = {
            "id": spec_id, "revision": 1, "hash": digest(self.content),
            "content": deepcopy(self.content), "created_at": CONFIRMED_AT,
        }
        self.plan = {
            "id": plan_id,
            "spec_revision_id": spec_id,
            "revision": 1,
            "tasks": list(tasks if tasks is not None else full_tasks()),
            "policy_snapshot": None,
            "source": "MANUAL",
            "origin_mode": "NONE",
            "planning_run_id": None,
            "confirmed_assumption_ids": [],
            "validation_report": {"valid": True, "issues": []},
            "ordered_task_ids": [task["task_id"] for task in (tasks if tasks is not None else full_tasks())],
            "created_at": CONFIRMED_AT,
        }
        self.bundle = {
            "schema_version": "1.0",
            "spec_snapshot": deepcopy(self.content),
            "policy_snapshot": None,
            "plan_revision": self.plan,
            "layout": {
                "positions": {
                    task_id: {"x": 80 + 220 * index, "y": 80}
                    for index, task_id in enumerate(self.plan["ordered_task_ids"])
                }
            },
        }
        self.binding = {
            "schema_version": "1.0", "id": binding_id, "plan_revision_id": plan_id,
            "profile_id": profile_id, "profile_version": PROFILE_VERSION, "target_id": target_id,
            "created_at": CONFIRMED_AT,
            "tasks": list(bindings if bindings is not None else full_bindings()),
        }
        self.rehash()
        self.routes = self._routes()

    def rehash(self) -> None:
        self.plan["hash"] = digest({
            "spec_revision_id": self.plan["spec_revision_id"],
            "tasks": sorted(self.plan["tasks"], key=lambda item: item["task_id"]),
            "policy": self.plan["policy_snapshot"],
            "source": self.plan["source"],
            "origin_mode": self.plan["origin_mode"],
            "confirmed_assumption_ids": sorted(self.plan["confirmed_assumption_ids"]),
        })
        self.binding["plan_hash"] = self.plan["hash"]
        self.binding["binding_hash"] = digest({
            key: self.binding[key] for key in (
                "schema_version", "plan_revision_id", "plan_hash",
                "profile_id", "profile_version", "target_id", "tasks",
            )
        })

    def _routes(self) -> dict[str, Any]:
        session, draft = self.session_id, self.draft_id
        plan, binding, spec = self.plan_id, self.binding_id, self.spec_id
        return {
            f"/api/v1/discussions/{session}": {
                "session_id": session,
                "status": "SIGNED_OFF",
                "draft_id": draft,
                "draft_version": 1,
                "confirmed_at": CONFIRMED_AT,
                "title": self.content["product_name"],
                "requirement_count": len(self.content["requirements"]),
            },
            f"/api/v1/discussions/{session}/activity": {
                "session_id": session,
                "events": [
                    {"type": "discussion.opened", "occurred_at": "2026-12-03T04:10:00Z",
                     "summary": "确认交付范围为离线待办。"},
                    {"type": "review.passed", "occurred_at": "2026-12-03T04:50:00Z",
                     "summary": "评审通过，进入签收。"},
                    {"type": "spec.signed", "occurred_at": CONFIRMED_AT,
                     "summary": "用户签收规格 v1。"},
                ],
            },
            f"/api/v1/discussions/{session}/handoffs/{draft}": deepcopy(self.signoff),
            f"/api/v1/spec-revisions/{spec}": deepcopy(self.spec),
            f"/api/v1/plan-revisions/{plan}": deepcopy(self.plan),
            f"/api/v1/plan-revisions/{plan}/export": deepcopy(self.bundle),
            f"/api/v1/plan-revisions/{plan}/execution-bindings/{binding}": deepcopy(self.binding),
        }

    def request(self, mode: str = "MOCK") -> dict[str, str]:
        """可直接提交给 POST /api/v1/execution-runs 的启动请求。"""
        return {
            "session_id": self.session_id, "draft_id": self.draft_id,
            "plan_revision_id": self.plan_id, "binding_id": self.binding_id, "mode": mode,
        }


def make_case_set(**overrides: Any) -> tuple[MockCase, MockCase]:
    """完整计划 + 轻量对照计划，共用同一份规格与签收凭证。"""
    common = {
        "session_id": overrides.get("session_id", DEFAULT_SESSION_ID),
        "draft_id": overrides.get("draft_id", DEFAULT_DRAFT_ID),
        "review_id": overrides.get("review_id", DEFAULT_REVIEW_ID),
        "spec_id": overrides.get("spec_id", DEFAULT_SPEC_ID),
        "target_id": overrides.get("target_id", DEFAULT_TARGET_ID),
        "base_commit": overrides.get("base_commit", DEFAULT_BASE_COMMIT),
    }
    full = MockCase(plan_id=overrides.get("plan_id", DEFAULT_PLAN_ID),
                    binding_id=overrides.get("binding_id", DEFAULT_BINDING_ID),
                    profile_id=DEFAULT_PROFILE_ID, approval=True, **common)
    lite = MockCase(plan_id=overrides.get("lite_plan_id", DEFAULT_LITE_PLAN_ID),
                    binding_id=overrides.get("lite_binding_id", DEFAULT_LITE_BINDING_ID),
                    profile_id=DEFAULT_LITE_PROFILE_ID, approval=False,
                    tasks=lite_tasks(), bindings=lite_bindings(), **common)
    return full, lite


A_PREFIXES = ("/api/v1/discussions/",)
B_PREFIXES = ("/api/v1/spec-revisions/", "/api/v1/plan-revisions/")


def make_handler(
    routes: dict[str, Any],
    *,
    prefixes: Iterable[str] = ("/api/v1/",),
    delay: float = 0.0,
    unavailable: Iterable[str] = (),
) -> type[BaseHTTPRequestHandler]:
    """构造只读 GET 处理器。unavailable 中的路径前缀返回 503，用于演练上游不可达。"""
    allowed = tuple(prefixes)
    down = tuple(unavailable)

    class MockUpstreamHandler(BaseHTTPRequestHandler):
        server_version = "MockUpstream/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - 标准签名
            return

        def do_GET(self) -> None:  # noqa: N802 - 标准签名
            path = urlparse(self.path).path
            if delay:
                time.sleep(delay)
            if any(path.startswith(prefix) for prefix in down):
                self._send(503, {"error": {"code": "SOURCE_UNAVAILABLE", "message": "mock outage"}})
                return
            if not any(path.startswith(prefix) for prefix in allowed):
                self._send(404, {"error": {"code": "NOT_FOUND", "message": f"wrong service: {path}"}})
                return
            payload = routes.get(path)
            if payload is None:
                self._send(404, {"error": {"code": "NOT_FOUND", "message": path}})
                return
            self._send(200, payload)

        def _send(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # 客户端主动超时断开（演练慢上游时）不算夹具错误。
                self.close_connection = True

    return MockUpstreamHandler


class MockUpstream:
    """在同一进程内启动 A、B 两个端口的 Mock 服务，供测试与联调复用。"""

    def __init__(
        self, *, a_port: int = 18003, b_port: int = 18002,
        delay: float = 0.0, a_unavailable: Iterable[str] = (), b_unavailable: Iterable[str] = (),
        cases: tuple[MockCase, ...] | None = None,
    ) -> None:
        self.cases = cases or make_case_set()
        routes: dict[str, Any] = {}
        for case in self.cases:
            routes.update(case.routes)
        self.routes = routes
        self.a_server = ThreadingHTTPServer(
            ("127.0.0.1", a_port), make_handler(routes, prefixes=A_PREFIXES,
                                                delay=delay, unavailable=a_unavailable))
        self.b_server = ThreadingHTTPServer(
            ("127.0.0.1", b_port), make_handler(routes, prefixes=B_PREFIXES,
                                                delay=delay, unavailable=b_unavailable))
        self.a_port = self.a_server.server_address[1]
        self.b_port = self.b_server.server_address[1]
        self._threads = [
            threading.Thread(target=self.a_server.serve_forever, daemon=True, name="mock-a"),
            threading.Thread(target=self.b_server.serve_forever, daemon=True, name="mock-b"),
        ]

    def start(self) -> "MockUpstream":
        for thread in self._threads:
            thread.start()
        return self

    def stop(self) -> None:
        for server in (self.a_server, self.b_server):
            server.shutdown()
            server.server_close()
        for thread in self._threads:
            thread.join(timeout=5)

    def __enter__(self) -> "MockUpstream":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    @property
    def discussion_url(self) -> str:
        return f"http://127.0.0.1:{self.a_port}"

    @property
    def planning_url(self) -> str:
        return f"http://127.0.0.1:{self.b_port}"

    def execution_config(self, *, repo: str = "./desktop-todo") -> dict[str, Any]:
        """生成可直接传给 server --execution-config 的配置。"""
        full = self.cases[0]
        return {
            "discussion_url": self.discussion_url,
            "planning_url": self.planning_url,
            "view_urls": {
                "discussion": f"{self.discussion_url}/sessions/{{session_id}}",
                "planning": f"{self.planning_url}/plans/{{plan_revision_id}}",
            },
            "profiles": {
                DEFAULT_PROFILE_ID: {
                    "id": DEFAULT_PROFILE_ID, "version": PROFILE_VERSION,
                    "execution": {"max_concurrency": 2, "max_attempts": 2, "task_timeout_seconds": 600},
                    "approvals": [{"id": "release", "stage_id": "release",
                                   "required_role": "reviewer", "reason": "核对验收证据"}],
                },
                DEFAULT_LITE_PROFILE_ID: {
                    "id": DEFAULT_LITE_PROFILE_ID, "version": PROFILE_VERSION,
                    "execution": {"max_concurrency": 1, "max_attempts": 1, "task_timeout_seconds": 600},
                    "approvals": [],
                },
            },
            "targets": {
                DEFAULT_TARGET_ID: {
                    "repo": repo,
                    "base_commit": full.base_commit,
                    "max_agent_launches": 3,
                    "check_commands": {
                        "todo.storage-tests": ["python", "-B", "-m", "unittest",
                                               "discover", "-s", "tests", "-p", "test_store.py"],
                        "todo.ui-tests": ["python", "-B", "-m", "unittest",
                                          "discover", "-s", "tests", "-p", "test_ui.py"],
                        "todo.regression": ["python", "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
                    },
                },
            },
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 A/B 两端口 Mock 上游服务。")
    parser.add_argument("--a-port", type=int, default=18003, help="作业一（讨论）Mock 端口")
    parser.add_argument("--b-port", type=int, default=18002, help="作业二（规划）Mock 端口")
    parser.add_argument("--delay", type=float, default=0.0, help="每个响应的固定延迟秒数，用于演练超时")
    parser.add_argument("--write-config", type=Path, default=None, help="把执行服务配置写到此路径")
    parser.add_argument("--repo", default="./desktop-todo", help="执行配置中的目标项目路径")
    args = parser.parse_args(argv)

    upstream = MockUpstream(a_port=args.a_port, b_port=args.b_port, delay=args.delay)
    if args.write_config is not None:
        args.write_config.parent.mkdir(parents=True, exist_ok=True)
        args.write_config.write_text(
            json.dumps(upstream.execution_config(repo=args.repo), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"执行配置已写入 {args.write_config}", flush=True)
    upstream.start()
    print(f"Mock A（讨论）: {upstream.discussion_url}", flush=True)
    print(f"Mock B（规划）: {upstream.planning_url}", flush=True)
    for case in upstream.cases:
        print(f"  计划 {case.plan_id} / 绑定 {case.binding_id} / profile {case.profile_id}", flush=True)
    print("启动请求：", json.dumps(upstream.cases[0].request(), ensure_ascii=False), flush=True)
    print("Ctrl+C 停止。", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        upstream.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
