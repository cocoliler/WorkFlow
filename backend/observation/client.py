"""观测服务的只读 HTTP 客户端。

端点来自 ``WORKFLOW_OBSERVATORY_URL``（默认 ``http://127.0.0.1:8010``）。只允许
无凭据的 http/https 地址；其余情况按「未配置」处理，避免把凭据写进日志或错误信封。
"""

from __future__ import annotations

import json
from ipaddress import ip_address
import os
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from backend.discussions.errors import ApiError

DEFAULT_BASE_URL = "http://127.0.0.1:8010"
DEFAULT_TIMEOUT = 5.0
_UNAVAILABLE = "观测服务不可用，请先启动 observatory（scripts/run-observatory.ps1）并确认 WORKFLOW_OBSERVATORY_URL。"


def _unavailable(reason: str = "") -> ApiError:
    return ApiError("OBSERVATORY_UNAVAILABLE", _UNAVAILABLE + (f"（{reason}）" if reason else ""), status=503)


class ObservatoryClient:
    def __init__(self, base_url: str | None = None, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("WORKFLOW_OBSERVATORY_URL", "")).strip()
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def endpoint(self) -> str:
        raw = self.base_url or DEFAULT_BASE_URL
        try:
            parsed = urlsplit(raw)
            hostname = parsed.hostname
            parsed.port  # validate the port syntax before attempting a request
        except ValueError:
            raise _unavailable("WORKFLOW_OBSERVATORY_URL 格式无效") from None
        try:
            local_host = hostname == "localhost" or (hostname is not None and ip_address(hostname).is_loopback)
        except ValueError:
            local_host = False
        if (parsed.scheme not in {"http", "https"} or not local_host
                or parsed.path not in {"", "/"} or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise _unavailable("WORKFLOW_OBSERVATORY_URL 必须是本机 http(s) 地址")
        return raw.rstrip("/")

    def get(self, path: str, params: dict | None = None):
        query = {key: value for key, value in (params or {}).items() if value is not None}
        url = self.endpoint() + path + ("?" + urlencode(query) if query else "")
        request = Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except HTTPError as error:
            if error.code == 404:
                raise ApiError("NOT_FOUND", "观测服务中没有这个运行", status=404) from None
            raise _unavailable(f"HTTP {error.code}") from None
        except (URLError, socket.timeout, TimeoutError, OSError) as error:
            raise _unavailable(type(error).__name__) from None
        try:
            return json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            raise ApiError("INTERNAL_ERROR", "观测服务返回了无法解析的响应", status=502) from None

    # 读操作 -------------------------------------------------------------

    def list_runs(self) -> list[dict]:
        body = self.get("/api/v1/runs")
        runs = body.get("runs") if isinstance(body, dict) else None
        return [item for item in runs if isinstance(item, dict)] if isinstance(runs, list) else []

    def snapshot(self, run_id: str, at_seq: int | None = None) -> dict:
        return self.get(f"/api/v1/runs/{run_id}", {"at_seq": at_seq})

    def events(self, run_id: str, after_seq: int, limit: int) -> list[dict]:
        body = self.get(f"/api/v1/runs/{run_id}/events", {"after_seq": after_seq, "limit": limit})
        items = body.get("events") if isinstance(body, dict) else None
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    def report(self, run_id: str) -> dict:
        return self.get(f"/api/v1/runs/{run_id}/report")

    def evidence(self, run_id: str, at_seq: int | None = None) -> dict:
        """读取 E 的只读证据视图；JSON 导出保持与历史序号一致。"""
        return self.get(f"/api/v1/runs/{run_id}/export", {"at_seq": at_seq})
