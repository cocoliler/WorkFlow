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
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

MAX_BYTES = 64 * 1024
PROGRESS_PREFIX = "flowstudio-progress/1"
PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>本地应用工作台</title>
<style>
:root { color-scheme: light; --bg: #f4f6fb; --surface: #ffffff; --ink: #172033; --muted: #667085;
  --line: #e3e8f0; --accent: #2563eb; --accent-hover: #1d4ed8; --ok: #067647; --bad: #b42318;
  --radius: 14px; --shadow: 0 1px 2px rgba(16, 24, 40, .04), 0 12px 28px rgba(16, 24, 40, .06); }
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; background: radial-gradient(circle at 12% 0%, #e8efff 0, transparent 34%), var(--bg);
  color: var(--ink); font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  line-height: 1.55; }
.shell { width: min(100% - 32px, 980px); margin: 0 auto; padding: 32px 0 48px; }
.hero { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 12px 24px; align-items: end; margin-bottom: 22px; }
.eyebrow { margin: 0 0 6px; color: var(--accent); font-size: 12px; font-weight: 700; letter-spacing: .12em; }
h1 { margin: 0; font-size: clamp(24px, 4vw, 32px); letter-spacing: -.02em; }
.subtitle { margin: 6px 0 0; color: var(--muted); font-size: 14px; }
.badge { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border: 1px solid var(--line);
  border-radius: 999px; background: var(--surface); color: var(--muted); font-size: 12px; }
.badge::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--ok); }
.grid { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, .95fr); gap: 18px; align-items: start; }
.panel { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); box-shadow: var(--shadow); padding: 20px; }
.panel-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }
h2 { margin: 0; font-size: 16px; }
.hint { margin: 0 0 12px; color: var(--muted); font-size: 13px; }
label { display: block; margin-bottom: 6px; font-size: 13px; font-weight: 650; }
textarea { display: block; width: 100%; min-height: 190px; resize: vertical; padding: 12px 14px; border: 1px solid #cfd8e6;
  border-radius: 10px; background: #fbfcfe; color: var(--ink); font: 13px/1.6 ui-monospace, SFMono-Regular, Consolas, monospace; }
textarea:focus-visible, button:focus-visible { outline: 3px solid rgba(37, 99, 235, .22); outline-offset: 2px; border-color: var(--accent); }
.actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 14px; }
button { border: 1px solid var(--line); border-radius: 10px; padding: 10px 16px; background: var(--surface); color: var(--ink);
  font: inherit; font-weight: 650; cursor: pointer; transition: background .15s, border-color .15s, transform .05s; }
button:hover { border-color: #c3cfe3; }
button:active { transform: translateY(1px); }
button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
button.primary:hover { background: var(--accent-hover); }
button:disabled { opacity: .55; cursor: not-allowed; }
.status { display: inline-flex; align-items: center; gap: 6px; color: var(--muted); font-size: 12px; }
.status[data-tone="ok"] { color: var(--ok); }
.status[data-tone="busy"] { color: var(--accent); }
.status[data-tone="bad"] { color: var(--bad); }
#result { margin: 0; min-height: 160px; max-height: 420px; overflow: auto; padding: 14px; border: 1px solid var(--line);
  border-radius: 10px; background: #f8fafc; color: #334155; font: 13px/1.65 ui-monospace, SFMono-Regular, Consolas, monospace;
  white-space: pre-wrap; overflow-wrap: anywhere; }
@media (max-width: 760px) { .grid { grid-template-columns: 1fr; } .shell { padding-top: 20px; } .panel { padding: 16px; } }
</style>
</head>
<body>
<div class="shell">
  <header class="hero">
    <div><p class="eyebrow">本地应用</p><h1>操作工作台</h1>
      <p class="subtitle">输入请求参数，查看应用处理结果。</p></div>
    <span class="badge">离线运行 · 本机数据</span>
  </header>
  <main class="grid">
    <form id="app" class="panel" aria-labelledby="request-title">
      <div class="panel-head"><h2 id="request-title">请求参数</h2></div>
      <p class="hint" id="request-hint">填写 JSON 对象后执行操作，例如 <code>{"action": "list"}</code>。</p>
      <label for="request">操作参数（JSON）</label>
      <textarea id="request" rows="9" required spellcheck="false" aria-describedby="request-hint">{}</textarea>
      <div class="actions">
        <button class="primary" id="run" type="submit">执行操作</button>
        <button id="clear" type="button">清空</button>
      </div>
    </form>
    <section class="panel" aria-labelledby="result-title">
      <div class="panel-head"><h2 id="result-title">处理结果</h2>
        <span id="status" class="status" role="status" aria-live="polite">等待操作</span></div>
      <pre id="result" role="status" aria-live="polite">尚未执行操作。</pre>
    </section>
  </main>
</div>
<script>
const form = document.getElementById('app');
const request = document.getElementById('request');
const result = document.getElementById('result');
const status = document.getElementById('status');
const run = document.getElementById('run');
function setStatus(text, tone) { status.textContent = text; status.dataset.tone = tone || ''; }
document.getElementById('clear').onclick = () => { request.value = ''; setStatus('等待操作', ''); result.textContent = '尚未执行操作。'; request.focus(); };
request.addEventListener('input', () => setStatus('待提交', ''));
form.onsubmit = async event => {
  event.preventDefault();
  let input;
  try {
    input = JSON.parse(request.value || '{}');
    if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('请输入 JSON 对象');
  } catch (error) {
    setStatus('参数格式错误', 'bad');
    result.textContent = error.message;
    request.focus();
    return;
  }
  run.disabled = true;
  setStatus('正在处理…', 'busy');
  try {
    const response = await fetch('/api/action', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input) });
    const body = await response.json().catch(() => null);
    if (!response.ok || body === null) throw new Error((body && body.error) || ('请求失败（HTTP ' + response.status + '）'));
    result.textContent = JSON.stringify(body, null, 2);
    setStatus('处理完成', 'ok');
  } catch (error) {
    setStatus('处理失败', 'bad');
    result.textContent = error instanceof Error ? error.message : String(error);
  } finally {
    run.disabled = false;
  }
};
</script>
</body>
</html>"""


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


def _http_request(opener, url, payload=None, timeout=2):
    headers = {}
    data = None
    if payload is not None:
        data = encode(payload)
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_BYTES + 1)
    except HTTPError as error:
        return error.code, error.read(MAX_BYTES + 1) if error.fp else b""


def run_http_checks(cases, root, progress):
    """L4：每个用例启动真实本机 HTTP 服务，通过 TCP/HTTP 完成健康检查与 /api/action 集成测试。"""
    results = []
    progress("suite-ready", len(cases))
    opener = build_opener(ProxyHandler({}))
    for i, case in enumerate(cases):
        state = root / f"http-state-{i}.json"
        first_failure = None
        with server(0, state) as httpd:
            worker = Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                base = f"http://127.0.0.1:{httpd.server_port}"
                status, body = _http_request(opener, base + "/health")
                try:
                    health_ok = status == 200 and json.loads(body) == {"ok": True}
                except (ValueError, TypeError):
                    health_ok = False
                if not health_ok:
                    first_failure = {"code": "HTTP_HEALTH_FAILED", "step": 0}
                if first_failure is None:
                    status, body = _http_request(opener, base + "/")
                    if status != 200 or b'id="app"' not in body:
                        first_failure = {"code": "HTTP_HOMEPAGE_FAILED", "step": 0}
                for j, step in enumerate(case["steps"]):
                    if first_failure is not None:
                        break
                    status, data = _http_request(opener, base + "/api/action", step["request"])
                    if status != 200:
                        first_failure = {"code": "HTTP_STATUS", "step": j + 1, "status": status,
                                         "request_fields": sorted(step["request"])}
                        break
                    try:
                        actual = json.loads(data)
                    except (ValueError, TypeError):
                        first_failure = {"code": "HTTP_INVALID_JSON", "step": j + 1,
                                         "request_fields": sorted(step["request"])}
                        break
                    if encode(actual) != encode(step["expected"]):
                        first_failure = {"code": "VALUE_MISMATCH", "step": j + 1,
                                         "expected": step["expected"], "actual": actual,
                                         "request_fields": sorted(step["request"])}
            except (URLError, OSError, TimeoutError, ValueError, TypeError) as error:
                first_failure = {"code": "HTTP_REQUEST_FAILED", "step": 0, "detail": type(error).__name__}
            finally:
                httpd.shutdown()
                worker.join(timeout=2)
        results.append({"case_id": case["id"], "steps": len(case["steps"]),
                        "status": "FAIL" if first_failure else "PASS",
                        **({"failure": first_failure} if first_failure else {})})
        progress("case-fail" if first_failure else "case-pass", i + 1, len(cases))
    print(encode({"checks": results, "transport": "http"}).decode("ascii"))
    return 0 if all(row["status"] == "PASS" for row in results) else 1


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--check", nargs="?", const="verification-cases.json")
    mode.add_argument("--http-check", nargs="?", const="verification-cases.json")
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
    cases_file = Path(options.smoke or options.http_check or options.check).absolute()
    with cases_file.open("rb") as stream, TemporaryDirectory(dir=cases_file.parent) as root:
        cases = json.loads(stream.read(MAX_BYTES + 1))
        progress = emit_progress if options.workflow_progress else lambda *_: None
        if options.smoke:
            return run_smoke(cases[0], Path(root) / "smoke-state.json", progress)
        if options.http_check:
            return run_http_checks(cases, Path(root), progress)
        return run_checks(cases, Path(root), progress)


if __name__ == "__main__":
    sys.exit(main())
