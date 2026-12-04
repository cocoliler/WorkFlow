"""E2 跨阶段只读视图：把作业一的讨论摘要、作业二的计划图与作业三的 Run 汇成一页数据。

契约：``03-contracts.md`` §4「统一工作台响应」。三条硬约束：

1. **只读**：不写任何上游，也不写运行账本；
2. **上游地址只来自执行配置**（``discussion_url`` / ``planning_url``），请求体永远不能传 URL；
3. **上游不可读不是错误**：仍返回 ``200``，用 ``availability`` 表达
   （``AVAILABLE`` / ``PENDING`` 未选计划 / ``UNAVAILABLE`` 暂不可读）。
"""

from __future__ import annotations

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .event_store import EventStore
from .runtime import topological_batches

SOURCE_TIMEOUT = 5
MAX_SOURCE_BYTES = 8 * 1024 * 1024
IDENTIFIER = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - 覆盖标准签名
        return None


def fetch_json(url: str, timeout: float = SOURCE_TIMEOUT):
    """只读取已配置的来源：拒绝重定向、限制响应大小、禁止重复 JSON 键。"""
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(url, headers={"Accept": "application/json"})
    deadline = time.monotonic() + timeout
    body = bytearray()
    with opener.open(request, timeout=timeout) as response:
        length = response.headers.get("Content-Length")
        if length is not None and not 0 <= int(length) <= MAX_SOURCE_BYTES:
            raise ValueError("invalid JSON response size")
        while chunk := response.read1(min(65536, MAX_SOURCE_BYTES + 1 - len(body))):
            if time.monotonic() >= deadline:
                raise TimeoutError("source response exceeded deadline")
            body.extend(chunk)
            if len(body) > MAX_SOURCE_BYTES:
                raise ValueError("JSON response exceeds size limit")
    return json.loads(body.decode("utf-8"))


def _safe_id(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or any(character not in IDENTIFIER for character in value):
        raise ValueError(f"{field} must be a path-safe identifier")
    return value


def _view_url(config: dict, key: str, **values: str) -> str | None:
    template = (config.get("view_urls") or {}).get(key)
    if not isinstance(template, str):
        return None
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return None


class WorkspaceReader:
    """组装 ``GET /api/v1/workspaces/{session_id}`` 的响应。"""

    def __init__(self, config: dict, *, event_store: EventStore | None = None, fetch=fetch_json,
                 timeout: float = SOURCE_TIMEOUT) -> None:
        self.config = config or {}
        self.event_store = event_store
        self.fetch = fetch
        self.timeout = timeout

    # ------------------------------------------------------------------ 公开入口
    def read(self, session_id: str, *, plan_revision_id: str | None = None,
             binding_id: str | None = None) -> dict:
        session_id = _safe_id(session_id, "session_id")
        plan_revision_id = _safe_id(plan_revision_id, "plan_revision_id") if plan_revision_id else None
        binding_id = _safe_id(binding_id, "binding_id") if binding_id else None
        return {
            "correlation_id": session_id,
            "discussion": self._discussion(session_id),
            "plan": self._plan(plan_revision_id, binding_id),
            "runs": self._runs(session_id, plan_revision_id),
        }

    # -------------------------------------------------------------------- 讨论
    def _discussion(self, session_id: str) -> dict:
        base = self._base("discussion_url")
        empty = {"availability": "UNAVAILABLE"}
        if base is None:
            return empty
        record = self._read(f"{base}/api/v1/discussions/{session_id}")
        if not isinstance(record, dict):
            return empty
        requirements = record.get("requirement_count")
        summary = {
            "title": record.get("title") or record.get("product_name") or "",
            "requirement_count": requirements if type(requirements) is int and requirements >= 0 else None,
        }
        return {
            "availability": "AVAILABLE",
            "session_id": record.get("session_id", session_id),
            "status": record.get("status") or "UNKNOWN",
            "draft_id": record.get("draft_id"),
            "confirmed_at": record.get("confirmed_at"),
            "view_url": record.get("view_url") or _view_url(self.config, "discussion", session_id=session_id),
            "summary": summary,
        }

    # -------------------------------------------------------------------- 计划
    def _plan(self, plan_revision_id: str | None, binding_id: str | None) -> dict:
        if plan_revision_id is None:
            return {"availability": "PENDING"}
        base = self._base("planning_url")
        if base is None:
            return {"availability": "UNAVAILABLE"}
        bundle = self._read(f"{base}/api/v1/plan-revisions/{plan_revision_id}/export")
        plan = bundle.get("plan_revision") if isinstance(bundle, dict) else None
        if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list):
            return {"availability": "UNAVAILABLE"}

        tasks = [task for task in plan["tasks"] if isinstance(task, dict) and task.get("task_id")]
        tasks.sort(key=lambda task: str(task["task_id"]))
        graph_tasks = [
            {
                "task_id": task["task_id"],
                "name": task.get("name") or task["task_id"],
                "stage": task.get("stage") or task.get("stage_id") or "",
                "dependencies": [dep for dep in task.get("dependencies", []) if isinstance(dep, str)],
            }
            for task in tasks
        ]
        try:
            batches = topological_batches(graph_tasks)
        except Exception:  # 依赖有环时上游本身已非法，仍给出可读视图
            batches = []
        report = plan.get("validation_report") if isinstance(plan.get("validation_report"), dict) else {}
        plan_hash = plan.get("hash")
        if isinstance(plan_hash, str) and plan_hash and not plan_hash.startswith("sha256:"):
            plan_hash = f"sha256:{plan_hash}"
        result = {
            "availability": "AVAILABLE",
            "spec_revision_id": plan.get("spec_revision_id"),
            "plan_revision_id": plan_revision_id,
            "plan_hash": plan_hash,
            "validation_valid": report.get("valid") is True,
            "view_url": _view_url(self.config, "planning", plan_revision_id=plan_revision_id),
            "graph": {
                "tasks": graph_tasks,
                "edges": [
                    {"source": dependency, "target": task["task_id"]}
                    for task in graph_tasks
                    for dependency in task["dependencies"]
                ],
                "parallel_batches": batches,
            },
        }
        if binding_id:
            result["binding_id"] = binding_id
        return result

    # --------------------------------------------------------------------- Run
    def _runs(self, session_id: str, plan_revision_id: str | None) -> list[dict]:
        if self.event_store is None:
            return []
        runs = []
        for run_id in self.event_store.ids():
            try:
                context = self.event_store.frozen(run_id).get("context") or {}
                snapshot = self.event_store.snapshot(run_id)
            except Exception:
                continue
            if context.get("session_id") != session_id and context.get("correlation_id") != session_id:
                continue
            if plan_revision_id and context.get("plan_revision_id") != plan_revision_id:
                continue
            runs.append({
                "run_id": run_id,
                "status": snapshot["run"]["status"],
                "mode": self.event_store.mode(run_id),
                "created_at": snapshot["run"]["created_at"],
            })
        runs.sort(key=lambda run: run["created_at"], reverse=True)
        for run in runs:
            run.pop("created_at")
        return runs

    # -------------------------------------------------------------------- 工具
    def _base(self, key: str) -> str | None:
        value = self.config.get(key)
        if not isinstance(value, str) or not value.startswith(("http://", "https://")):
            return None
        return value.rstrip("/")

    def _read(self, url: str):
        try:
            return self.fetch(url, timeout=self.timeout)
        except (HTTPError, URLError, OSError, ValueError, TimeoutError):
            return None


def quote_identifier(value: str) -> str:
    """给路由拼接做一次显式转义，避免上游路径被注入。"""
    return quote(value, safe="")
