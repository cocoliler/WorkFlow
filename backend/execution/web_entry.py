"""内置 Python Web 壳。构建产物中的 logic.py 只负责纯业务逻辑。"""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Thread
from time import monotonic
from urllib.request import ProxyHandler, Request, build_opener

MAX_BYTES = 64 * 1024
PROGRESS_PREFIX = "flowstudio-progress/1"
PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>本地应用</title><body><main><h1>本地应用</h1>
<form id="app"><label>操作参数（JSON） <textarea id="request" rows="6" required>{}</textarea></label>
<button>执行操作</button></form><pre id="result" role="status"></pre></main>
<script>
document.getElementById('app').onsubmit = async event => {
  event.preventDefault();
  const result = document.getElementById('result');
  try {
    const input = JSON.parse(document.getElementById('request').value);
    const response = await fetch('/api/action', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(input)});
    result.textContent = JSON.stringify(await response.json(), null, 2);
  } catch (error) { result.textContent = error.message; }
};
</script></body></html>"""


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")


def action(path, request):
    from logic import handle

    if not isinstance(request, dict):
        raise ValueError("invalid request")
    try:
        data_info = path.lstat()
    except FileNotFoundError:
        previous = {}
    else:
        if not stat.S_ISREG(data_info.st_mode) or data_info.st_nlink != 1 or data_info.st_size > MAX_BYTES:
            raise ValueError("invalid persisted state")
        with path.open("rb") as stream:
            previous = json.loads(stream.read(MAX_BYTES + 1))
    deadline = monotonic() + 1
    previous_trace = sys.gettrace()

    def bounded(frame, event, arg):
        if monotonic() > deadline:
            raise TimeoutError("handler deadline")
        return bounded

    try:
        sys.settrace(bounded)
        response = handle(previous, request)
    finally:
        sys.settrace(previous_trace)
    if not isinstance(response, dict) or response.keys() != {"state", "result"} or not isinstance(response["state"], dict):
        raise ValueError("invalid handler output")
    state, result = encode(response["state"]), encode(response["result"])
    if max(len(state), len(result)) > MAX_BYTES:
        raise ValueError("state too large")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(state)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return response["result"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def write(self, status, data, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}

    def do_GET(self):
        if not self.valid_host():
            self.write(403, b'{"error":"denied"}', "application/json")
            return
        if self.path == "/health":
            self.write(200, b'{"ok":true}', "application/json")
        elif self.path == "/":
            self.write(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        else:
            self.write(404, b'{"error":"not_found"}', "application/json")

    def do_POST(self):
        # 只接受应用的 JSON 请求，避免任意外部网页向本机状态提交跨站表单。
        if (not self.valid_host() or self.path != "/api/action" or self.headers.get_content_type() != "application/json"
                or (self.headers.get("Origin") and self.headers.get("Origin") != f"http://{self.headers.get('Host')}")):
            self.write(403, b'{"error":"denied"}', "application/json")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BYTES:
                raise ValueError("size")
            response = action(self.server.state_path, json.loads(self.rfile.read(size)))
            self.write(200, encode(response), "application/json")
        except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, TimeoutError):
            self.write(400, b'{"error":"invalid_request"}', "application/json")


class LocalServer(HTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address


def server(port, state):
    result = LocalServer(("127.0.0.1", port), Handler)
    result.state_path = state
    result.timeout = 3
    return result


def emit_progress(stage, *counts):
    # 进度帧只含本验证器的固定阶段和计数，报告 JSON 仍单独写到 stdout。
    print(PROGRESS_PREFIX, stage, *counts, file=sys.stderr, flush=True)


def run_checks(cases, root, progress):
    results = []
    progress("suite-ready", len(cases))
    for i, case in enumerate(cases):
        state = root / f"verification-state-{i}.json"
        first_failure = None
        for j, step in enumerate(case["steps"]):
            try:
                actual = action(state, step["request"])
                if encode(actual) != encode(step["expected"]):
                    first_failure = {"code": "VALUE_MISMATCH", "step": j + 1, "expected": step["expected"],
                                     "actual": actual}
            except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError, TimeoutError) as error:
                first_failure = {"code": type(error).__name__, "step": j + 1}
            if first_failure:
                first_failure["request_fields"] = sorted(step["request"])
                break
        results.append({"case_id": case["id"], "steps": len(case["steps"]), "status": "FAIL" if first_failure else "PASS",
                        **({"failure": first_failure} if first_failure else {})})
        progress("case-fail" if first_failure else "case-pass", i + 1, len(cases))
    print(encode({"checks": results}).decode("ascii"))
    return 0 if all(row["status"] == "PASS" for row in results) else 1


def run_smoke(case, state, progress):
    with server(0, state) as httpd:
        worker = Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            progress("http-ready")
            opener = build_opener(ProxyHandler({}))
            root = f"http://127.0.0.1:{httpd.server_port}"
            with opener.open(root + "/health", timeout=2) as response:
                if response.status != 200 or json.load(response) != {"ok": True}:
                    return 1
            progress("http-health")
            with opener.open(root, timeout=2) as response:
                if response.status != 200 or b'id="app"' not in response.read(MAX_BYTES):
                    return 1
            progress("http-home")
            for index, step in enumerate(case["steps"], start=1):
                request = Request(root + "/api/action", data=encode(step["request"]),
                                  headers={"Content-Type": "application/json"}, method="POST")
                with opener.open(request, timeout=2) as response:
                    if response.status != 200 or encode(json.loads(response.read(MAX_BYTES + 1))) != encode(step["expected"]):
                        return 1
                progress("http-step", index, len(case["steps"]))
            if not state.is_file() or not isinstance(json.loads(state.read_bytes()), dict):
                return 1
            progress("state-written")
        finally:
            httpd.shutdown()
            worker.join(timeout=2)
    print(encode({"smoke": "PASS", "health": 200, "homepage": 200, "case_id": case["id"],
                  "http_steps": len(case["steps"]), "state_persisted": True}).decode("ascii"))
    return 0


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--check", nargs="?", const="verification-cases.json")
    mode.add_argument("--smoke", nargs="?", const="verification-cases.json")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--workflow-progress", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.serve:
        with server(options.port, Path("state.json")) as app:
            app.serve_forever()
        return 0
    if sys.platform != "win32":
        import resource
        memory = 192 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    cases_file = Path(options.smoke or options.check).absolute()
    with cases_file.open("rb") as stream, TemporaryDirectory(dir=cases_file.parent) as root:
        cases = json.loads(stream.read(MAX_BYTES + 1))
        progress = emit_progress if options.workflow_progress else lambda *_: None
        if options.smoke:
            return run_smoke(cases[0], Path(root) / "smoke-state.json", progress)
        return run_checks(cases, Path(root), progress)


if __name__ == "__main__":
    sys.exit(main())
