"""Safe deterministic bundle protocol for multi-file agent deliverables."""

from __future__ import annotations

import ast
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
import tarfile


MAX_BUNDLE_BYTES = 65_536
MAX_BUNDLE_FILES = 64
MAX_MEMBER_BYTES = 32_768
_RESERVED_STEMS = frozenset({"con", "prn", "aux", "nul"}
                            | {f"com{index}" for index in range(1, 10)}
                            | {f"lpt{index}" for index in range(1, 10)})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class BundleError(ValueError):
    def __init__(self, code, message=""):
        super().__init__(code)
        self.code = code
        self.message = message


def member_path(value):
    """Validate and normalize a portable archive member path."""
    if not isinstance(value, str) or not value or len(value) > 200:
        raise BundleError("BUNDLE_PATH_INVALID", "path must be 1..200 characters")
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized or _CONTROL.search(normalized):
        raise BundleError("BUNDLE_PATH_INVALID", "path must be a clean relative path")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise BundleError("BUNDLE_PATH_INVALID", "path contains an unsafe segment")
    if PurePosixPath(parts[-1]).stem.casefold() in _RESERVED_STEMS:
        raise BundleError("BUNDLE_PATH_INVALID", "reserved file name")
    return "/".join(parts)


class BundleWriter:
    """Collect bounded text files and emit one deterministic tar archive."""

    def __init__(self, *, max_bytes=MAX_BUNDLE_BYTES, secret=""):
        self.max_bytes = max_bytes
        self.secret = secret
        self.files = {}
        self.used_bytes = 0

    @property
    def remaining_bytes(self):
        return self.max_bytes - self.used_bytes

    def write_file(self, path, content):
        path = member_path(path)
        if any(existing.casefold() == path.casefold() and existing != path for existing in self.files):
            raise BundleError("BUNDLE_PATH_CONFLICT", "paths must be case-insensitively unique")
        if not isinstance(content, str):
            raise BundleError("BUNDLE_CONTENT_INVALID", "content must be text")
        try:
            data = content.encode("utf-8")
        except UnicodeError:
            raise BundleError("BUNDLE_CONTENT_INVALID", "content must be UTF-8") from None
        if not data:
            raise BundleError("BUNDLE_CONTENT_INVALID", "content must not be empty")
        if len(data) > MAX_MEMBER_BYTES:
            raise BundleError("BUNDLE_FILE_TOO_LARGE", f"member exceeds {MAX_MEMBER_BYTES} bytes")
        if self.secret and self.secret in content:
            raise BundleError("CREDENTIAL_MATERIAL_DETECTED", "credential material is not allowed")
        previous = self.files.get(path)
        if len(self.files) + (previous is None) > MAX_BUNDLE_FILES:
            raise BundleError("BUNDLE_FILE_LIMIT", f"at most {MAX_BUNDLE_FILES} files")
        if self.used_bytes - (len(previous) if previous else 0) + len(data) > self.max_bytes:
            raise BundleError("BUNDLE_SIZE_INVALID", f"bundle exceeds {self.max_bytes} bytes")
        self.files[path] = data
        self.used_bytes += len(data) - (len(previous) if previous is not None else 0)
        return {
            "path": path,
            "bytes_written": len(data),
            "available_bytes": self.remaining_bytes,
            "file_count": len(self.files),
        }

    def archive(self):
        if not self.files:
            raise BundleError("BUNDLE_EMPTY", "bundle needs at least one file")
        output = BytesIO()
        try:
            with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
                for path, data in sorted(self.files.items()):
                    info = tarfile.TarInfo(path)
                    info.size = len(data)
                    info.mtime = 0
                    info.mode = 0o644
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    archive.addfile(info, BytesIO(data))
        except (tarfile.TarError, ValueError, OSError):
            raise BundleError("BUNDLE_INVALID", "bundle could not be encoded") from None
        return output.getvalue()


def read_archive(data, *, max_bytes=MAX_BUNDLE_BYTES):
    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > max_bytes + 65_536:
        raise BundleError("BUNDLE_INVALID", "bundle is empty or exceeds its transport bound")
    files, seen = {}, set()
    total = 0
    try:
        with tarfile.open(fileobj=BytesIO(bytes(data)), mode="r:") as archive:
            members = archive.getmembers()
            if not members or len(members) > MAX_BUNDLE_FILES:
                raise BundleError("BUNDLE_INVALID", "bundle has an invalid member count")
            for info in members:
                if not info.isfile() or info.issym() or info.islnk():
                    raise BundleError("BUNDLE_PATH_INVALID", "only regular files are allowed")
                path = member_path(info.name)
                key = path.casefold()
                if key in seen:
                    raise BundleError("BUNDLE_PATH_CONFLICT", "duplicate normalized path")
                seen.add(key)
                if info.size < 0 or info.size > MAX_MEMBER_BYTES:
                    raise BundleError("BUNDLE_FILE_TOO_LARGE", "member exceeds the single-file limit")
                total += info.size
                if total > max_bytes:
                    raise BundleError("BUNDLE_SIZE_INVALID", "uncompressed bundle exceeds its bound")
                handle = archive.extractfile(info)
                if handle is None:
                    raise BundleError("BUNDLE_INVALID", "member cannot be read")
                content = handle.read(MAX_MEMBER_BYTES + 1)
                if len(content) != info.size:
                    raise BundleError("BUNDLE_INVALID", "member size does not match the header")
                content.decode("utf-8")
                files[path] = content
    except BundleError:
        raise
    except (tarfile.TarError, OSError, UnicodeError, ValueError):
        raise BundleError("BUNDLE_INVALID", "bundle is not a valid UTF-8 tar archive") from None
    if not files:
        raise BundleError("BUNDLE_EMPTY", "bundle contains no files")
    return files


def validate_archive(data, check=None):
    """Return a structured validation issue, or None when the bundle is valid."""
    try:
        files = read_archive(data)
    except BundleError as error:
        return {"code": error.code, "message": error.message}
    check = check or {}
    kind = check.get("kind")
    declared = set()
    if kind == "python":
        for path, content in files.items():
            if not path.endswith(".py"):
                continue
            try:
                tree = ast.parse(content.decode("utf-8"), filename=path)
                compile(tree, path, "exec", dont_inherit=True)
            except (SyntaxError, ValueError, RecursionError) as error:
                issue = {"code": "PYTHON_SYNTAX", "path": path}
                if isinstance(error, SyntaxError):
                    issue["line"] = error.lineno
                return issue
            declared.update(
                node.name for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            )
    elif kind == "json":
        for path, content in files.items():
            if not path.endswith(".json"):
                continue
            try:
                document = json.loads(content)
            except (ValueError, RecursionError):
                return {"code": "JSON_SYNTAX", "path": path}
            if isinstance(document, dict):
                declared.update(document)
    required = set(check.get("required_names") or ())
    if missing := sorted(required - declared):
        return {"code": "REQUIRED_NAMES_MISSING", "names": missing}
    return None


def files_for_read(data):
    return {path: content.decode("utf-8") for path, content in read_archive(data).items()}


def extract(data, destination, *, prefix=""):
    """Materialize verified bundle bytes beneath an already validated root."""
    files = read_archive(data)
    written = []
    for path, content in sorted(files.items()):
        relative = PurePosixPath(prefix, path) if prefix else PurePosixPath(path)
        target = destination.joinpath(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        written.append(str(relative))
    return written


__all__ = [
    "BundleError",
    "BundleWriter",
    "MAX_BUNDLE_BYTES",
    "MAX_BUNDLE_FILES",
    "extract",
    "files_for_read",
    "member_path",
    "read_archive",
    "validate_archive",
]
