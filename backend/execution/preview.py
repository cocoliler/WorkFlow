"""Read-only loopback preview servers for verified delivery directories."""

from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mimetypes
from pathlib import Path, PurePosixPath
from threading import Lock, Thread
from urllib.parse import unquote, urlsplit

from .runtime import ExecutionFailure


@dataclass
class Session:
    profile_id: str
    entry_path: str
    root: Path
    server: ThreadingHTTPServer
    thread: Thread
    url: str


class StaticPreviewManager:
    def __init__(self):
        self._sessions: dict[tuple[str, str], Session] = {}
        self._lock = Lock()

    def status(self, project_id, run_id):
        with self._lock:
            session = self._sessions.get((project_id, run_id))
            return self._public(session) if session is not None else None

    def start(self, project_id, run_id, root, *, entry_path, runnable_root=".", profile_id="static-http/v1"):
        source = Path(root).resolve()
        normalized = PurePosixPath(str(entry_path).replace("\\", "/"))
        if normalized.is_absolute() or any(part in {"", ".", ".."} for part in normalized.parts):
            raise ExecutionFailure("PREVIEW_ENTRY_INVALID")
        relative_root = PurePosixPath(str(runnable_root).replace("\\", "/"))
        if relative_root.is_absolute() or any(part in {"", ".."} for part in relative_root.parts if str(relative_root) != "."):
            raise ExecutionFailure("PREVIEW_ROOT_INVALID")
        base = (
            source
            if str(relative_root) == "."
            else (source / Path(*relative_root.parts)).resolve()
        )
        if not base.is_relative_to(source) or base.is_symlink() or not base.is_dir():
            raise ExecutionFailure("PREVIEW_ROOT_INVALID")
        entry = normalized
        if str(relative_root) != ".":
            try:
                entry = normalized.relative_to(relative_root)
            except ValueError:
                raise ExecutionFailure("PREVIEW_ENTRY_INVALID") from None
        if entry.is_absolute() or any(part in {"", ".", ".."} for part in entry.parts):
            raise ExecutionFailure("PREVIEW_ENTRY_INVALID")
        target = base.joinpath(*entry.parts)
        if target.is_symlink() or not target.is_file():
            raise ExecutionFailure("PREVIEW_ENTRY_MISSING")
        with self._lock:
            existing = self._sessions.get((project_id, run_id))
            if existing is not None:
                return self._public(existing)
            handler = _handler(base, entry.as_posix())
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            server.daemon_threads = True
            server.preview_root = base
            server.preview_entry = entry.as_posix()
            thread = Thread(
                target=server.serve_forever,
                name=f"flowstudio-preview-{run_id[:8]}",
                daemon=True,
            )
            port = server.server_address[1]
            session = Session(
                profile_id=profile_id,
                entry_path=entry.as_posix(),
                root=base,
                server=server,
                thread=thread,
                url=f"http://127.0.0.1:{port}/",
            )
            self._sessions[(project_id, run_id)] = session
            thread.start()
            return self._public(session)

    def stop(self, project_id, run_id):
        with self._lock:
            session = self._sessions.pop((project_id, run_id), None)
        if session is None:
            return {"running": False}
        session.server.shutdown()
        session.server.server_close()
        session.thread.join(timeout=2)
        return {"running": False}

    def stop_all(self):
        with self._lock:
            keys = list(self._sessions)
        for project_id, run_id in keys:
            self.stop(project_id, run_id)

    @staticmethod
    def _public(session):
        return {
            "running": True,
            "profile_id": session.profile_id,
            "url": session.url,
            "entry_path": session.entry_path,
            "read_only": True,
        }


def _handler(base, entry):
    class PreviewHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _valid_host(self):
            host = self.headers.get("Host", "")
            return host in {
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            }

        def _target(self):
            parsed = urlsplit(self.path)
            try:
                raw = unquote(parsed.path)
            except ValueError:
                return None
            relative = entry if raw in {"", "/"} else raw.lstrip("/")
            normalized = PurePosixPath(relative)
            if (
                normalized.is_absolute()
                or any(part in {"", ".", ".."} or part.startswith(".") for part in normalized.parts)
            ):
                return None
            target = base.joinpath(*normalized.parts)
            try:
                resolved = target.resolve(strict=True)
            except OSError:
                return None
            if not resolved.is_relative_to(base) or not resolved.is_file():
                return None
            current = base
            for part in normalized.parts:
                current = current / part
                if current.is_symlink():
                    return None
            return resolved

        def _serve(self, body):
            if not self._valid_host():
                self.send_error(403)
                return
            target = self._target()
            if target is None:
                self.send_error(404)
                return
            try:
                data = target.read_bytes()
            except OSError:
                self.send_error(404)
                return
            mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if body:
                self.wfile.write(data)

        def do_GET(self):
            self._serve(True)

        def do_HEAD(self):
            self._serve(False)

        def do_POST(self):
            self.send_error(405)

        def do_PUT(self):
            self.send_error(405)

        def do_DELETE(self):
            self.send_error(405)

    return PreviewHandler


__all__ = ["StaticPreviewManager"]
