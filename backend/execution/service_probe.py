"""L4 验收：启动真实本机服务并执行 HTTP / API 集成探测。

静态检查与进程内函数调用都无法证明"服务能启动、路由能响应、接口不崩溃"。
这里在组装目录的临时副本上启动识别出的 Python HTTP 服务入口，通过真实
TCP/HTTP 轮询首页、健康检查和冻结契约声明的 API 端点，把连接失败、5xx、
404 未实现接口作为宿主失败证据返回，并按契约 owner_package 定位责任模块。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from .acceptance import contract_definition
from .assembly_verify import MAX_TAIL
from .delivery_process import registered_interpreter

SERVICE_START_TIMEOUT = 4.0
PROBE_TIMEOUT = 2.0
MAX_ENDPOINTS = 12
PREFERRED_ENTRIES = ("server.py", "app.py", "main.py", "web.py", "api.py", "run.py")
_SERVICE_SIGNALS = (
    ("HTTPServer", "http-server"), ("BaseHTTPRequestHandler", "http-server"),
    ("ThreadingHTTPServer", "http-server"), ("serve_forever", "http-server"),
    ("Flask(", "web-framework"), ("FastAPI(", "web-framework"),
    ("uvicorn.run", "web-framework"), ("app.run(", "web-framework"),
    ("aiohttp.web", "web-framework"), ("web.Application(", "web-framework"),
)
_PORT_PATTERN = re.compile(r"(?i)\b(?:port|PORT)\s*=\s*(?:int\s*\(\s*)?[\"']?(\d{4,5})")
_ARG_PORT_PATTERN = re.compile(r"--port[^\n]{0,80}?default\s*=\s*(\d{4,5})")
_ADDRESS_PORT_PATTERN = re.compile(
    r"[(,]\s*[\"'](?:127\.0\.0\.1|localhost|0\.0\.0\.0|::1)[\"']\s*,\s*(\d{4,5})\s*[,)]")
_DEFAULT_FRAMEWORK_PORTS = (5000, 8000, 8080)
_FRAMEWORK_HINTS = ("Flask(", "FastAPI(", "uvicorn.run", "app.run(", "aiohttp.web")


def _signals(text):
    return sorted({label for needle, label in _SERVICE_SIGNALS if needle in text})


def _port_hints(text):
    values = []
    for pattern in (_PORT_PATTERN, _ARG_PORT_PATTERN, _ADDRESS_PORT_PATTERN):
        for match in pattern.finditer(text):
            port = int(match.group(1))
            if 1024 <= port <= 65535 and port not in values:
                values.append(port)
    if not values and any(hint in text for hint in _FRAMEWORK_HINTS):
        # Flask/FastAPI 的 app.run()/uvicorn.run() 默认端口无法从源码字面量提取。
        values.extend(_DEFAULT_FRAMEWORK_PORTS)
    return values


def detect_service_entries(root, entries):
    """按文件名优先级与源码信号识别可作为服务启动入口的 Python 文件。"""
    root = Path(root)
    candidates = []
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("target_path") or "").replace("\\", "/")
        if not raw.casefold().endswith(".py"):
            continue
        name = raw.rsplit("/", 1)[-1].casefold()
        if "test" in name or raw.casefold().startswith("verification/"):
            continue
        path = root / raw
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        signals = _signals(text)
        if not signals:
            continue
        priority = PREFERRED_ENTRIES.index(name) if name in PREFERRED_ENTRIES else len(PREFERRED_ENTRIES)
        candidates.append({"path": raw, "name": name, "priority": priority, "signals": signals,
                           "port_hints": _port_hints(text), "source": text})
    return sorted(candidates, key=lambda item: (item["priority"], item["path"]))


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _request(url, *, method="GET", body=None, timeout=PROBE_TIMEOUT):
    data = None
    headers = {"Accept": "application/json, text/html;q=0.9, */*;q=0.5"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
            payload = response.read(4096)
            return {"status": int(status), "body": payload[:400].decode("utf-8", "replace")}
    except HTTPError as error:
        try:
            payload = error.read(4096)
        except Exception:
            payload = b""
        return {"status": int(error.code), "body": payload[:400].decode("utf-8", "replace")}
    except (URLError, OSError, TimeoutError, ValueError):
        return {"status": None, "body": ""}


def _field_value(name):
    low = str(name).casefold()
    if "password" in low or "secret" in low:
        return "Secret#123"
    if "email" in low or "mail" in low:
        return "probe@example.test"
    if low == "id" or low.endswith("_id") or low.endswith("id"):
        return "probe-1"
    if any(key in low for key in ("amount", "price", "count", "quantity", "qty", "stock", "number", "age", "total")):
        return 1
    if "date" in low or "time" in low:
        return "2027-01-01 00:00:00"
    if "status" in low:
        return "pending"
    if "name" in low or "title" in low or "role" in low:
        return "probe"
    return "probe"


def _endpoint_payload(endpoint):
    fields = endpoint.get("request_fields") or []
    payload = {}
    for item in fields:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name:
            payload[name] = _field_value(name)
    return payload


def _endpoint_path(endpoint):
    path = str(endpoint.get("path") or "/")
    if not path.startswith("/"):
        path = "/" + path
    return re.sub(r"\{[^/{}]+\}", "probe", path)


def _stop(process):
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
    except OSError:
        pass


def _child_env(port, work=None):
    env = {key: value for key, value in os.environ.items()
           if key in {"SystemRoot", "PATH", "PATHEXT", "COMSPEC", "WINDIR", "SYSTEMROOT"}}
    env.update({
        "PORT": str(port), "FLOWSTUDIO_PORT": str(port), "APP_PORT": str(port),
        "HOST": "127.0.0.1", "FLOWSTUDIO_HOST": "127.0.0.1",
        "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
    })
    if work is not None:
        existing = os.environ.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(work) + (os.pathsep + existing if existing else "")
    return env


def _attempt(entry, work, *, ready_timeout=SERVICE_START_TIMEOUT):
    """在临时工作副本里按可能端口/参数启动入口；成功返回 (process, port, work, detail)。"""
    text = entry["source"]
    first_port = _free_port()
    ports = [first_port]
    for hint in entry.get("port_hints") or ():
        if hint not in ports and _port_free(hint):
            ports.append(hint)
    ports = ports[:3]
    variants = []
    if "--port" in text or "argparse" in text:
        variants.append("--port")
    variants.append("env")
    python = str(registered_interpreter())
    last_detail = "SERVICE_START_FAILED"
    for variant in variants:
        argv = [python, entry["path"], "--port", str(first_port)] if variant == "--port" else [python, entry["path"]]
        process = subprocess.Popen(
            argv, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_child_env(first_port, work), shell=False,
            creationflags=0x00000200 if os.name == "nt" else 0,
            start_new_session=(os.name != "nt"),
        )
        deadline = time.monotonic() + ready_timeout
        ready_port = None
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                for port in ports:
                    response = _request(f"http://127.0.0.1:{port}/", timeout=0.35)
                    if response["status"] is not None:
                        ready_port = port
                        break
                if ready_port is not None:
                    break
                time.sleep(0.1)
        except Exception:
            _stop(process)
            raise
        if ready_port is not None:
            return process, ready_port, f"http://127.0.0.1:{ready_port}"
        tail = ""
        if process.poll() is not None:
            try:
                _, stderr = process.communicate(timeout=1)
                tail = (stderr or b"").decode("utf-8", "replace").strip()[-300:]
            except (subprocess.TimeoutExpired, OSError, ValueError):
                tail = ""
        else:
            _stop(process)
            tail = "startup_timeout"
        last_detail = f"{variant}:{tail or 'no_http_response'}"
    return None, None, last_detail


def _probe_checks(base_url, contract):
    checks = []
    home = _request(base_url + "/")
    checks.append({
        "case_id": "service:startup", "status": "PASS" if home["status"] is not None and home["status"] < 500 else "FAIL",
        "exit_code": 0 if home["status"] is not None and home["status"] < 500 else 1, "duration_ms": 0,
        "stdout_tail": json.dumps({"url": base_url, "homepage": home["status"]}, ensure_ascii=False),
        "stderr_tail": "" if home["status"] is not None and home["status"] < 500 else (
            f"SERVICE_START_FAILED: GET / 返回 {home['status'] if home['status'] is not None else '无响应'}"),
        "code": None if home["status"] is not None and home["status"] < 500 else "SERVICE_START_FAILED",
    })
    health = _request(base_url + "/health")
    if health["status"] is not None and health["status"] != 404:
        healthy = 200 <= health["status"] < 400
        checks.append({
            "case_id": "api:health", "status": "PASS" if healthy else "FAIL",
            "exit_code": 0 if healthy else 1, "duration_ms": 0,
            "stdout_tail": f"GET /health -> {health['status']}", "stderr_tail": "" if healthy else
            f"HEALTH_CHECK_FAILED: GET /health 返回 {health['status']}",
            "code": None if healthy else "HEALTH_CHECK_FAILED",
        })
    definition = contract_definition(contract)
    endpoints = definition.get("api_endpoints") if isinstance(definition.get("api_endpoints"), list) else []
    for endpoint in endpoints[:MAX_ENDPOINTS]:
        if not isinstance(endpoint, dict):
            continue
        method = str(endpoint.get("method") or "GET").upper()
        path = _endpoint_path(endpoint)
        owner = endpoint.get("owner_package") if isinstance(endpoint.get("owner_package"), str) else None
        payload = None if method == "GET" else _endpoint_payload(endpoint)
        response = _request(base_url + path, method=method, body=payload)
        status = response["status"]
        if status is None:
            code, reason = "API_ENDPOINT_UNREACHABLE", f"{method} {path} 无响应"
        elif status >= 500:
            code, reason = "API_ENDPOINT_ERROR", f"{method} {path} 返回 {status}（服务端异常）"
        elif status == 404:
            code, reason = "API_ENDPOINT_NOT_FOUND", f"{method} {path} 返回 404，契约声明的接口未实现"
        else:
            code, reason = None, ""
        checks.append({
            "case_id": f"api:{method}:{path}", "status": "PASS" if code is None else "FAIL",
            "exit_code": 0 if code is None else 1, "duration_ms": 0,
            "stdout_tail": json.dumps({"method": method, "path": path, "status": status}, ensure_ascii=False),
            "stderr_tail": reason, "code": code,
            **({"module": owner} if owner else {}),
        })
    return checks


def probe_service(root, entries, contract=None):
    """在真实 HTTP 端口上验收服务启动与接口；没有识别到服务入口时返回空列表。"""
    root = Path(root)
    candidates = detect_service_entries(root, entries)
    if not candidates:
        return []
    entry = candidates[0]
    directory = tempfile.mkdtemp(prefix="fs-service-probe-")
    work = Path(directory) / "project"
    process = None
    try:
        shutil.copytree(root, work)
        process, port, detail = _attempt(entry, work)
        if process is None:
            return [{
                "case_id": "service:startup", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                "stdout_tail": json.dumps({"entry": entry["path"], "signals": entry["signals"]}, ensure_ascii=False),
                "stderr_tail": f"SERVICE_START_FAILED: {entry['path']} 未能启动 HTTP 服务（{detail}）"[-MAX_TAIL:],
                "code": "SERVICE_START_FAILED",
            }]
        return _probe_checks(detail, contract)
    except Exception as error:  # 探针属于宿主验收，异常必须显式记为失败
        return [{
            "case_id": "service:startup", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
            "stdout_tail": "", "stderr_tail": f"SERVICE_PROBE_ERROR: {type(error).__name__}: {error}"[:MAX_TAIL],
            "code": "SERVICE_PROBE_ERROR",
        }]
    finally:
        _stop(process)
        shutil.rmtree(directory, ignore_errors=True)
