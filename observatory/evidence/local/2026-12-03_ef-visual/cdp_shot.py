"""最小 CDP 截图器：不依赖 playwright/puppeteer，只用标准库 + 本机 Edge。

为什么不用 `msedge --screenshot`：页面里有 SSE 长连接与轮询定时器，
headless 的 virtual-time 不会走完，进程挂住不退出。CDP 由我们自己决定
「什么时候算加载好了」，再显式抓图。

用法：
    python cdp_shot.py <url> <out.png> [--wait "js 表达式"] [--full]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class WebSocket:
    """够用的客户端：只发文本帧、只读文本帧、回 pong。"""

    def __init__(self, url: str) -> None:
        assert url.startswith("ws://"), url
        rest = url[5:]
        host_port, _, path = rest.partition("/")
        host, _, port = host_port.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            f"GET /{path} HTTP/1.1\r\nHost: {host_port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(handshake.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                raise RuntimeError("CDP 握手失败")
            head += chunk
        if b"101" not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError(f"CDP 握手被拒绝：{head.split(b'  ', 1)[0]!r}")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        )
        if expected.lower() not in head.lower():
            raise RuntimeError("CDP 握手摘要不匹配")
        self.counter = 0

    def send(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        header = bytearray([0x81])
        length = len(body)
        if length < 126:
            header.append(0x80 | length)
        elif length < (1 << 16):
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        header += mask
        self.sock.sendall(bytes(header) + bytes(byte ^ mask[index % 4] for index, byte in enumerate(body)))

    def _read(self, size: int) -> bytes:
        buffer = b""
        while len(buffer) < size:
            chunk = self.sock.recv(size - len(buffer))
            if not chunk:
                raise ConnectionError("CDP 连接已关闭")
            buffer += chunk
        return buffer

    def recv(self) -> dict:
        while True:
            first, second = self._read(2)
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            body = self._read(length) if length else b""
            if opcode == 0x9:  # ping
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                continue
            if opcode == 0x8:
                raise ConnectionError("CDP 对端关闭")
            if opcode in (0x1, 0x2):
                return json.loads(body)

    def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self.counter += 1
        message_id = self.counter
        self.send({"id": message_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self.recv()
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError(f"{method} 失败：{message['error']}")
                return message.get("result", {})
        raise TimeoutError(method)


class Browser:
    def __init__(self) -> None:
        edge = next((path for path in EDGE_CANDIDATES if Path(path).is_file()), None)
        if edge is None:
            raise RuntimeError("本机没有 Edge，无法截图")
        self.port = free_port()
        self.profile = tempfile.mkdtemp(prefix="ef-cdp-")
        self.process = subprocess.Popen(
            [edge, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
             "--disable-extensions", f"--remote-debugging-port={self.port}",
             f"--user-data-dir={self.profile}", "--window-size=1680,1050", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        target = self._wait_target()
        self.ws = WebSocket(target)
        self.ws.call("Page.enable")
        self.ws.call("Runtime.enable")
        self.ws.call("Emulation.setDeviceMetricsOverride", {
            "width": 1680, "height": 1050, "deviceScaleFactor": 1, "mobile": False,
        })

    def _wait_target(self) -> str:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=2) as response:
                    pages = [item for item in json.load(response) if item.get("type") == "page"]
                if pages:
                    return pages[0]["webSocketDebuggerUrl"]
            except OSError:
                pass
            time.sleep(0.25)
        raise RuntimeError("Edge 没有暴露 CDP 端口")

    def wait_for(self, expression: str, timeout: float = 25.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.ws.call("Runtime.evaluate", {
                "expression": f"(() => {{ try {{ return !!({expression}); }} catch (e) {{ return false; }} }})()",
                "returnByValue": True,
            })
            if result.get("result", {}).get("value") is True:
                return True
            time.sleep(0.25)
        return False

    def capture(self, url: str, path: Path, wait_js: str | None, timeout: float, full: bool) -> dict:
        # 先回 about:blank：否则只改 hash 的导航不会触发 SPA 重新加载。
        self.ws.call("Page.navigate", {"url": "about:blank"})
        time.sleep(0.2)
        self.ws.call("Page.navigate", {"url": url})
        ready = self.wait_for("document.readyState === 'complete'", timeout=timeout)
        matched = self.wait_for(wait_js, timeout=timeout) if wait_js else ready
        where = self.ws.call("Runtime.evaluate", {
            "expression": "location.href + ' | ' + (document.getElementById('workspacePage')?.className || 'no-ws')",
            "returnByValue": True,
        }).get("result", {}).get("value")
        time.sleep(1.2)  # 让入场动画与首帧渲染稳定
        params = {"format": "png"}
        if full:
            params["captureBeyondViewport"] = True
        shot = self.ws.call("Page.captureScreenshot", params, timeout=60)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(shot["data"]))
        return {"ready": ready, "wait_matched": bool(matched), "bytes": path.stat().st_size,
                "location": where}

    def close(self) -> None:
        try:
            self.ws.call("Browser.close", timeout=5)
        except Exception:
            pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("out")
    parser.add_argument("--wait", default=None)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--full", action="store_true")
    options = parser.parse_args()
    browser = Browser()
    try:
        info = browser.capture(options.url, Path(options.out), options.wait, options.timeout, options.full)
        print(json.dumps(info, ensure_ascii=False))
    finally:
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
