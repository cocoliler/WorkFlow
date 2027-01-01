"""原生 Agent 的受信任 Git 基线、只读输入与补丁证据。"""
from collections import defaultdict
from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha1, sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event, Timer
from time import monotonic
import unicodedata

from pydantic import Field

from backend.discussions.errors import ApiError
from backend.planning.se_contracts.base import Identifier
from backend.platform.contracts import Contract, new_id
from .compiler import digest, dump
from .real_runtime import CHECK_EXTENSIONS, MAX_ARTIFACT_BYTES, _private, _strict_object
from .runtime import ExecutionFailure, _Workspace, _check_directories, _check_regular, _file_name, _io_path, _reparse


REPOSITORIES_ENV = "FLOWSTUDIO_EXECUTION_GIT_REPOSITORIES"
MAX_FILES = 4096
MAX_OBJECT_FILES = 8192
MAX_BYTES = 64 * 1024 * 1024
MAX_GIT_OUTPUT = 2 * 1024 * 1024
MAX_CAPTURE_SECONDS = 15
MAX_CLAIMS = 16
#: 宿主项目只读上下文（角色/权限/模型/约定片段）的数量与体量上限，防止基线快照无限膨胀。
MAX_CONTEXT_FILES = 12
MAX_CONTEXT_CHARS = 16_000
CONTEXT_FILE_CHARS = 2_000
CONTEXT_BLOB_LIMIT = 200_000
CONTEXT_SUFFIXES = (".py", ".js", ".ts", ".jsx", ".tsx", ".md", ".json", ".yml", ".yaml", ".sql", ".txt",
                    ".java", ".go", ".rb", ".php", ".vue")
_CONTEXT_HINT = re.compile(
    r"(readme|roles?|perms?|permission|auth|rbac|acl|security|users?|accounts?|members?|models?|schema|enums?|"
    r"constants?|polic|access|session|identity|token|middleware)", re.IGNORECASE)
_CONTEXT_SKIP_DIRS = {"node_modules", "__pycache__", "venv", "dist", "build", "target", "vendor", ".git"}
REPOSITORY_ID = r"[a-z][a-z0-9_-]{0,39}"
OID = r"[0-9a-f]{40}"
FILE_MODES = {"100644", "100755"}
WINDOWS_RESERVED = re.compile(r"con|prn|aux|nul|conin\$|conout\$|com[0-9]|lpt[0-9]")
WINDOWS_SHORT_NAME = re.compile(r"~[0-9]+(?:\.|$)")
ENV_TEMPLATES = {f".env.{suffix}" for suffix in ("example", "sample", "template", "dist", "defaults")}
SENSITIVE_NAMES = re.compile(r"(?:\.env(?:\..*)?|\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|credentials?(?:\..*)?|"
                             r"id_(?:rsa|ed25519|ecdsa)(?:\..*)?|.*\.(?:key|pem|p12|pfx))")

ERRORS = {
    "GIT_REPOSITORY_UNAUTHORIZED": (409, "本机未登记所选 Git 仓库"),
    "GIT_REPOSITORY_INVALID": (409, "登记目录须为可读取的本地 Git 仓库根目录"),
    "GIT_BASE_MODE_UNSUPPORTED": (422, "Git 源码修改需要显式工作流和 DeepSeek 静态验收"),
    "GIT_BASE_BUILD_UNSUPPORTED": (422, "Git 源码修改支持静态验收，当前构建配置无法执行该源码"),
    "GIT_BASE_PATH_INVALID": (422, "Git 源码路径必须是安全的仓库相对路径，且匹配所选静态校验"),
    "GIT_BASE_PORT_INVALID": (422, "Git 源码必须绑定到工作流 Agent 的必需输出端口"),
    "GIT_BASE_FILE_UNTRACKED": (422, "Git 源码路径必须与 HEAD 中的普通文件路径完全一致"),
    "GIT_BASE_UNSUPPORTED_ENTRY": (422, "仓库含链接、无效路径别名或不支持的 Git 对象"),
    "GIT_BASE_WRITE_CONFLICT": (422, "同一路径或输出端口只能由一个 Git 修改声明占用"),
    "GIT_BASE_BUDGET_EXCEEDED": (422, "Git 基线超出本机文件数量、大小或校验时限"),
    "GIT_BASE_CONTENT_INVALID": (422, "授权源码须为满足大小限制的 UTF-8 文本且不含凭据"),
    "GIT_BASE_DIRTY": (409, "Git 暂存区或工作目录与干净的 HEAD 不一致"),
    "GIT_BASE_MOVED": (409, "Git 根目录、HEAD 或已冻结源码已变化，请重新绑定"),
}


class GitFile(Contract):
    node_id: Identifier
    output_port: Identifier
    path: str = Field(min_length=1, max_length=240)


class GitBase(Contract):
    repository_id: str = Field(pattern=f"^{REPOSITORY_ID}$")
    files: list[GitFile] = Field(min_length=1, max_length=MAX_CLAIMS)


def _deny(code):
    status, message = ERRORS[code]
    raise ApiError(code, message, status=status)


def repositories_from_environment(value: str | None) -> dict[str, Path]:
    """本机操作者登记仓库，HTTP 只接受登记名和仓库内路径。"""
    if not value:
        return {}
    try:
        if len(value) > 16 * 1024:
            raise ValueError
        configured = json.loads(value, object_pairs_hook=_strict_object)
        if not isinstance(configured, dict) or len(configured) > 16:
            raise ValueError
        result = {}
        for name, location in configured.items():
            if (not re.fullmatch(REPOSITORY_ID, name) or not isinstance(location, str)
                    or not location or len(location) > 1024 or any(ord(char) < 32 for char in location)):
                raise ValueError
            path = Path(location)
            if not path.is_absolute() or ".." in path.parts or (
                os.name == "nt" and (not re.fullmatch("[A-Za-z]:", path.drive) or ":" in str(path)[2:])
            ):
                raise ValueError
            if os.name == "nt":
                for component in path.parts[1:]:
                    _path_key(component, "GIT_REPOSITORY_INVALID")
            result[name] = path
        return result
    except (ApiError, TypeError, ValueError):
        raise RuntimeError(f"{REPOSITORIES_ENV} 须为登记名到本机绝对 Git 路径的 JSON 对象") from None


def _path_key(path, code):
    """同一套规则验证导入路径与 Git 索引，覆盖 Windows 别名和设备名。"""
    if len(path) > 240 or unicodedata.normalize("NFC", path) != path:
        _deny(code)
    parts = []
    for part in path.split("/"):
        key = unicodedata.normalize("NFKC", part).upper().casefold()
        device = key.split(".", 1)[0].rstrip(" ")
        if (not key or key in {".", "..", ".git"} or key.endswith((" ", "."))
                or any(char in '/\\:<>"|?*' or unicodedata.category(char).startswith("C") for char in part + key)
                or WINDOWS_RESERVED.fullmatch(device) or WINDOWS_SHORT_NAME.search(key)
                or (key not in ENV_TEMPLATES and SENSITIVE_NAMES.fullmatch(key))):
            _deny(code)
        parts.append(key)
    return "/".join(parts)


def _claims(ir, source, check, secret):
    ports = {(node["node_id"], port["id"]) for node in ir["nodes"] if node["kind"] == "agent"
             for port in node["output_ports"] if port["required"]}
    used_ports, used_paths = set(), set()
    claims = [claim.model_dump() for claim in source.files]
    extension = "." + CHECK_EXTENSIONS[check["kind"]]
    for claim in claims:
        port = claim["node_id"], claim["output_port"]
        path = claim["path"]
        path_key = _path_key(path, "GIT_BASE_PATH_INVALID")
        if not path.endswith(extension) or _private(path, secret):
            _deny("GIT_BASE_PATH_INVALID")
        if port not in ports:
            _deny("GIT_BASE_PORT_INVALID")
        if port in used_ports or path_key in used_paths:
            _deny("GIT_BASE_WRITE_CONFLICT")
        used_ports.add(port)
        used_paths.add(path_key)
    return sorted(claims, key=lambda item: (item["node_id"], item["output_port"]))


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _regular_file(path, limit, *, invalid="GIT_BASE_UNSUPPORTED_ENTRY"):
    """只读取普通文件，比较读取前后句柄和路径状态。"""
    path = _io_path(path)
    try:
        _check_directories(path.parent, allow_missing=True)
        before = path.lstat()
        _check_regular(before)
        if before.st_size > limit:
            _deny("GIT_BASE_BUDGET_EXCEEDED")
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            _check_regular(opened)
            if _identity(before) != _identity(opened):
                _deny(invalid)
            data = handle.read(limit + 1)
            _check_directories(path.parent)
            if (_identity(opened) != _identity(os.fstat(handle.fileno()))
                    or _identity(opened) != _identity(path.lstat()) or len(data) != opened.st_size):
                _deny(invalid)
    except ExecutionFailure:
        _deny(invalid)
    return data


def _head(admin):
    """读取标准本地 Git 的 loose 或 packed 分支引用，不采纳配置重定向。"""
    current = _regular_file(admin / "HEAD", 1024).decode("utf-8").strip()
    if re.fullmatch(OID, current):
        return current
    if not current.startswith("ref: refs/heads/"):
        _deny("GIT_REPOSITORY_INVALID")
    ref = current.removeprefix("ref: ")
    _path_key(ref, "GIT_REPOSITORY_INVALID")
    try:
        value = _regular_file(admin.joinpath(*ref.split("/")), 1024).decode("ascii").strip()
    except FileNotFoundError:
        lines = _regular_file(admin / "packed-refs", MAX_GIT_OUTPUT).splitlines()
        suffix = b" " + ref.encode()
        result = [line.removesuffix(suffix).decode("ascii") for line in lines if line.endswith(suffix)]
        value = result[0] if len(result) == 1 else ""
    if not re.fullmatch(OID, value):
        _deny("GIT_REPOSITORY_INVALID")
    return value


def _checked_dir(path, code):
    try:
        _check_directories(path)
        return _io_path(path).lstat()
    except ExecutionFailure:
        _deny(code)


def _entries(path):
    with os.scandir(_io_path(path)) as entries:
        for entry in entries:
            yield path / entry.name


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        _deny("GIT_BASE_BUDGET_EXCEEDED")
    return seconds


def _objects(admin, sandbox, deadline):
    """只复制有界的普通 Git 对象文件，Git 进程无法接触原始配置、索引或引用。"""
    total = count = 0
    source = admin / "objects"
    _checked_dir(source, "GIT_REPOSITORY_INVALID")
    target = sandbox / "objects"
    target.mkdir()
    for folder in _entries(source):
        _remaining(deadline)
        _checked_dir(folder, "GIT_BASE_UNSUPPORTED_ENTRY")
        if folder.name == "info":
            for item in _entries(folder):
                _remaining(deadline)
                count += 1
                if count > MAX_OBJECT_FILES:
                    _deny("GIT_BASE_BUDGET_EXCEEDED")
                if item.name.casefold() in {"alternates", "http-alternates"} or _reparse(_io_path(item).lstat()):
                    _deny("GIT_BASE_UNSUPPORTED_ENTRY")
            continue
        packing = folder.name == "pack"
        if not packing and not re.fullmatch(r"[0-9a-f]{2}", folder.name):
            _deny("GIT_BASE_UNSUPPORTED_ENTRY")
        destination = target / folder.name
        destination.mkdir()
        for item in _entries(folder):
            _remaining(deadline)
            count += 1
            if count > MAX_OBJECT_FILES:
                _deny("GIT_BASE_BUDGET_EXCEEDED")
            if packing:
                if item.name.endswith(".promisor") or _reparse(_io_path(item).lstat()):
                    _deny("GIT_BASE_UNSUPPORTED_ENTRY")
                if not re.fullmatch(f"pack-{OID}\\.(?:pack|idx)", item.name):
                    continue
            elif not re.fullmatch(r"[0-9a-f]{38}", item.name):
                _deny("GIT_BASE_UNSUPPORTED_ENTRY")
            data = _regular_file(item, MAX_BYTES - total)
            total += len(data)
            (destination / item.name).write_bytes(data)


class _Git:
    """在空配置目录执行固定 Git 只读命令，限制输出、环境和等待时间。"""

    def __init__(self, sandbox, deadline):
        filename = "git.exe" if os.name == "nt" else "git"
        candidates = (Path(folder) / filename for folder in os.environ.get("PATH", "").split(os.pathsep))
        executable = next((path for path in candidates
                           if path.is_absolute() and path.is_file() and os.access(path, os.X_OK)), None)
        if executable is None:
            _deny("GIT_REPOSITORY_INVALID")
        self.executable = str(executable.resolve(strict=True))
        self.sandbox = sandbox
        self.deadline = deadline
        self.env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
        self.env.update({
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_LAZY_FETCH": "1",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
        })

    def read(self, *args, worktree=None, batch=None):
        command = [self.executable, "--no-replace-objects", f"--git-dir={self.sandbox}"]
        if worktree is not None:
            command.append(f"--work-tree={worktree}")
        command.extend(args)
        expired = Event()
        wait = min(5, _remaining(self.deadline))
        with TemporaryFile(dir=self.sandbox) as stdin:
            if batch is not None:
                stdin.write(batch)
                stdin.seek(0)
            with subprocess.Popen(command, cwd=worktree or self.sandbox, env=self.env, stdin=stdin,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                def stop():
                    expired.set()
                    if process.poll() is None:
                        process.kill()

                timeout = Timer(wait, stop)
                timeout.start()
                try:
                    data = process.stdout.read(MAX_GIT_OUTPUT + 1)
                    if len(data) > MAX_GIT_OUTPUT:
                        process.kill()
                        _deny("GIT_BASE_BUDGET_EXCEEDED")
                    status = process.wait()
                    if expired.is_set():
                        _deny("GIT_BASE_BUDGET_EXCEEDED")
                    if status:
                        _deny("GIT_REPOSITORY_INVALID")
                    return data
                finally:
                    timeout.cancel()


def _line_endings(git, config):
    # 只解析本地配置；Git 在隔离目录内始终只使用下方显式传入的内置属性。
    copied_config = git.sandbox / "source-config"
    copied_config.write_bytes(config)
    raw = git.read("config", "--no-includes", "--file", str(copied_config), "--null", "--list")
    settings = {}
    for record in raw.split(b"\0")[:-1]:
        key, sep, value = record.partition(b"\n")
        if (key.startswith((b"include.", b"includeif.", b"extensions."))
                or key in {b"core.worktree", b"core.attributesfile"}):
            _deny("GIT_REPOSITORY_INVALID")
        if key in {b"core.autocrlf", b"core.eol", b"core.bare", b"core.repositoryformatversion"}:
            settings[key] = value.strip().lower() if sep else b"true"
    false = {b"false", b"no", b"off", b"0", b""}
    true = {b"true", b"yes", b"on", b"1"}
    if (settings.get(b"core.bare", b"false") not in false
            or settings.get(b"core.repositoryformatversion", b"0") != b"0"):
        _deny("GIT_REPOSITORY_INVALID")
    raw_crlf = settings.get(b"core.autocrlf", b"false")
    autocrlf = "true" if raw_crlf in true else ("false" if raw_crlf in false else raw_crlf.decode("ascii"))
    eol = settings.get(b"core.eol", b"native").decode("ascii")
    if autocrlf not in {"true", "false", "input"} or eol not in {"lf", "crlf", "native"}:
        _deny("GIT_REPOSITORY_INVALID")
    return {"autocrlf": autocrlf, "eol": eol}


def _verify_converted_files(git, admin, worktree, expected, line_endings):
    if not expected:
        return
    # Git 只对隔离目录的副本执行内置换行检查，仓库自定义 filter 及外部配置均不加载。
    try:
        _io_path(admin / "info" / "attributes").lstat()
    except FileNotFoundError:
        pass
    else:
        _deny("GIT_BASE_UNSUPPORTED_ENTRY")
    paths = sorted(expected)
    batch = ("\n".join(paths) + "\n").encode("utf-8")
    raw = git.read("-c", f"core.autocrlf={line_endings['autocrlf']}", "-c", f"core.eol={line_endings['eol']}",
                   "-c", f"core.attributesFile={os.devnull}", "hash-object", "--stdin-paths",
                   worktree=worktree, batch=batch)
    if raw.decode("ascii").splitlines() != [expected[path] for path in paths]:
        _deny("GIT_BASE_DIRTY")


def _object_id(kind, data):
    header = kind + b" " + str(len(data)).encode("ascii") + b"\0"
    return sha1(header + data, usedforsecurity=False).hexdigest()


def _tree(git, head):
    commit = git.read("cat-file", "commit", head)
    header = commit.split(b"\n", 1)[0]
    if _object_id(b"commit", commit) != head or not re.fullmatch(rb"tree [0-9a-f]{40}", header):
        _deny("GIT_REPOSITORY_INVALID")
    root_tree = header[5:].decode()
    trees, children = {"": root_tree}, defaultdict(bytearray)
    paths, blobs = set(), {}
    raw = git.read("ls-tree", "--full-tree", "-rtz", head)
    for record in raw.split(b"\0")[:-1]:
        name, separator, path_bytes = record.partition(b"\t")
        mode, kind, oid = name.decode("ascii").split()
        path = path_bytes.decode("utf-8")
        if not separator or not re.fullmatch(OID, oid):
            _deny("GIT_REPOSITORY_INVALID")
        alias = _path_key(path, "GIT_BASE_UNSUPPORTED_ENTRY")
        if alias in paths:
            _deny("GIT_BASE_UNSUPPORTED_ENTRY")
        paths.add(alias)
        if len(paths) > MAX_FILES:
            _deny("GIT_BASE_BUDGET_EXCEEDED")
        parent, _, filename = path.rpartition("/")
        if parent not in trees:
            _deny("GIT_BASE_UNSUPPORTED_ENTRY")
        children[parent].extend(mode.lstrip("0").encode() + b" " + filename.encode() + b"\0" + bytes.fromhex(oid))
        if kind == "tree" and mode == "040000":
            trees[path] = oid
        elif kind == "blob" and mode in FILE_MODES:
            blobs[path] = (mode, oid)
        else:
            _deny("GIT_BASE_UNSUPPORTED_ENTRY")
    if any(_object_id(b"tree", children[path]) != oid for path, oid in trees.items()):
        _deny("GIT_REPOSITORY_INVALID")
    return root_tree, blobs, set(trees)


def _require_clean_index(git, blobs):
    entries = {}
    for record in git.read("ls-files", "-v", "--stage", "-z").split(b"\0")[:-1]:
        meta, _, name = record.partition(b"\t")
        tag, mode, oid, stage = meta.decode("ascii").split()
        path = name.decode("utf-8")
        if tag != "H" or stage != "0" or path in entries:
            _deny("GIT_BASE_DIRTY")
        entries[path] = (mode, oid)
    if entries != blobs:
        _deny("GIT_BASE_DIRTY")


def _working_sources(root, admin, git, blobs, dirs, claims, secret, line_endings):
    expected = {item["path"]: item for item in claims}
    if expected.keys() - blobs.keys():
        _deny("GIT_BASE_FILE_UNTRACKED")
    verified, converted, found, total = {}, {}, set(), 0
    worktree = git.sandbox / "worktree"
    pending = [("", root)]
    while pending:
        parent, directory = pending.pop()
        _checked_dir(directory, "GIT_BASE_UNSUPPORTED_ENTRY")
        for item in _entries(directory):
            _remaining(git.deadline)
            if not parent and item.name == ".git":
                continue
            path = f"{parent}/{item.name}" if parent else item.name
            mode = _io_path(item).lstat()
            if _reparse(mode):
                _deny("GIT_BASE_UNSUPPORTED_ENTRY")
            if stat.S_ISDIR(mode.st_mode) and path in dirs:
                pending.append((path, item))
                continue
            if path not in blobs:
                _deny("GIT_BASE_DIRTY")
            length = mode.st_size
            if path in expected and length > MAX_ARTIFACT_BYTES:
                _deny("GIT_BASE_CONTENT_INVALID")
            data = _regular_file(item, MAX_BYTES - total, invalid="GIT_BASE_DIRTY")
            total += len(data)
            git_mode, blob = blobs[path]
            if os.name != "nt" and bool(mode.st_mode & stat.S_IXUSR) != (git_mode == "100755"):
                _deny("GIT_BASE_DIRTY")
            if _object_id(b"blob", data) != blob:
                canonical = data.replace(b"\r\n", b"\n")
                if _object_id(b"blob", canonical) != blob:
                    _deny("GIT_BASE_DIRTY")
                target = _io_path(worktree.joinpath(*path.split("/")))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                converted[path] = blob
                data = canonical
            elif item.name.casefold() == ".gitattributes":
                target = _io_path(worktree.joinpath(*path.split("/")))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            found.add(path)
            if path in expected:
                try:
                    if not data or b"\0" in data or _private(data.decode("utf-8"), secret):
                        _deny("GIT_BASE_CONTENT_INVALID")
                except UnicodeError:
                    _deny("GIT_BASE_CONTENT_INVALID")
                verified[path] = data
    if found != blobs.keys():
        _deny("GIT_BASE_DIRTY")
    _verify_converted_files(git, admin, worktree, converted, line_endings)
    return verified


def _root_identity(root, admin):
    identities = []
    for path in (root, admin):
        info = _checked_dir(path, "GIT_REPOSITORY_INVALID")
        identities.append([info.st_dev, info.st_ino])
    # 这些元数据会将真实 Git 的管理目录指向登记根以外；拒绝这类工作树。
    for marker in ("commondir", "gitdir"):
        try:
            _io_path(admin / marker).lstat()
        except FileNotFoundError:
            continue
        _deny("GIT_REPOSITORY_INVALID")
    return digest([str(root), identities])


def _context_candidates(blobs):
    """按文件名与目录语义挑选宿主只读上下文候选：角色/权限/认证/模型/约定/文档。"""
    ranked = []
    for path in sorted(blobs):
        parts = path.split("/")
        if any(part.startswith(".") or part in _CONTEXT_SKIP_DIRS for part in parts):
            continue
        if not path.casefold().endswith(CONTEXT_SUFFIXES):
            continue
        name = parts[-1]
        score = 0
        if name.casefold().startswith("readme"):
            score += 3
        elif _CONTEXT_HINT.search(name):
            score += 2
        if len(parts) > 1 and _CONTEXT_HINT.search(parts[-2]):
            score += 1
        if score:
            ranked.append((-score, path))
    ranked.sort()
    return [path for _, path in ranked][:MAX_CONTEXT_FILES * 4]


def _host_context(git, blobs, secret):
    """从基线仓库 HEAD 提取限量的只读上下文片段，供执行节点复用宿主既有角色/权限/接口口径。

    只读普通文本 blob，跳过敏感凭据内容与二进制/超限文件；结果是确定性的（同一 HEAD
    同一快照），因此 verify 重新计算出的快照可与冻结值逐字段比对。
    """
    picked, total = [], 0
    for path in _context_candidates(blobs):
        if len(picked) >= MAX_CONTEXT_FILES or total >= MAX_CONTEXT_CHARS:
            break
        oid = blobs[path][1]
        try:
            size = int(git.read("cat-file", "-s", oid).decode("ascii").strip())
        except (ApiError, ExecutionFailure, ValueError, UnicodeError):
            continue
        if size <= 0 or size > CONTEXT_BLOB_LIMIT:
            continue
        try:
            raw = git.read("cat-file", "blob", oid)
        except (ApiError, ExecutionFailure, UnicodeError):
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeError:
            continue
        if "\0" in text or _private(text, secret):
            continue
        excerpt = text[:min(CONTEXT_FILE_CHARS, MAX_CONTEXT_CHARS - total)]
        picked.append({"path": path, "sha256": sha256(raw).hexdigest(), "size_bytes": len(raw), "excerpt": excerpt})
        total += len(excerpt)
    return picked


def _capture(repositories, repository_id, claims, secret, expected=None):
    root = repositories.get(repository_id)
    if root is None:
        _deny("GIT_REPOSITORY_UNAUTHORIZED")
    admin = root / ".git"
    deadline = monotonic() + MAX_CAPTURE_SECONDS
    try:
        identity = _root_identity(root, admin)
        head = _head(admin)
        if expected and (identity != expected["root_sha256"] or head != expected["head"]):
            _deny("GIT_BASE_MOVED")
        index = _regular_file(admin / "index", MAX_GIT_OUTPUT)
        config = _regular_file(admin / "config", 64 * 1024)
        with TemporaryDirectory(prefix="flowstudio-git-") as scratch:
            sandbox = Path(scratch)
            _objects(admin, sandbox, deadline)
            (sandbox / "refs").mkdir()
            (sandbox / "HEAD").write_text(head + "\n", encoding="ascii")
            (sandbox / "index").write_bytes(index)
            git = _Git(sandbox, deadline)
            line_endings = _line_endings(git, config)
            tree, blobs, directories = _tree(git, head)
            _require_clean_index(git, blobs)
            contents = _working_sources(root, admin, git, blobs, directories, claims, secret, line_endings)
            context = _host_context(git, blobs, secret)
        if (_root_identity(root, admin) != identity or _head(admin) != head
                or _regular_file(admin / "config", 64 * 1024) != config):
            _deny("GIT_BASE_MOVED")
        if _regular_file(admin / "index", MAX_GIT_OUTPUT) != index:
            _deny("GIT_BASE_DIRTY")
    except (OSError, UnicodeError, ValueError):
        _deny("GIT_REPOSITORY_INVALID")
    files = [{**claim, "git_blob": blobs[claim["path"]][1], "git_mode": blobs[claim["path"]][0],
              "sha256": sha256(contents[claim["path"]]).hexdigest(), "size_bytes": len(contents[claim["path"]])}
             for claim in claims]
    metadata = {"kind": "git", "repository_id": repository_id, "root_sha256": identity, "head": head,
                "tree": tree, "state": "clean", "line_endings": line_endings, "files": files,
                "context": context}
    snapshot = {**metadata, "sha256": digest(metadata)}
    if expected is not None and snapshot != expected:
        _deny("GIT_BASE_MOVED")
    if _private(dump(snapshot), secret):
        _deny("GIT_BASE_CONTENT_INVALID")
    return Baseline(snapshot, contents)


def bind(repositories, source, ir, check, secret):
    return _capture(repositories, source.repository_id, _claims(ir, source, check, secret), secret).snapshot


def verify(repositories, snapshot, secret):
    claims = [{key: item[key] for key in ("node_id", "output_port", "path")} for item in snapshot["files"]]
    return _capture(repositories, snapshot["repository_id"], claims, secret, expected=snapshot)


@dataclass(frozen=True)
class Baseline:
    """一个 Run 的基线输入由 HEAD 和已授权内容摘要固定。"""
    snapshot: dict
    contents: dict[str, bytes]

    def files_for(self, node_id):
        return {item["output_port"]: item for item in self.snapshot["files"] if item["node_id"] == node_id}

    def context(self):
        """宿主项目只读上下文片段（角色/权限/模型/约定/文档）；历史快照可能没有该字段。"""
        rows = self.snapshot.get("context")
        return [item for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []

    def stage(self, workspace, claims):
        files = _Workspace(workspace)
        rows = []
        for port, item in claims.items():
            name = _file_name("git-base", self.snapshot["sha256"], port)
            files.write(name, self.contents[item["path"]])
            rows.append({"id": new_id(), "node_id": "git-base", "deliverable_id": port, "path": name,
                         "sha256": item["sha256"], "size_bytes": item["size_bytes"]})
        return rows

    def changes(self, workspace, claims, artifacts):
        files = _Workspace(workspace)
        result = []
        for artifact in artifacts:
            if (item := claims.get(artifact["deliverable_id"])) is None:
                result.append(artifact)
                continue
            data = files.read(artifact["path"])
            actual = sha256(data).hexdigest()
            if (actual != artifact["sha256"] or len(data) != artifact["size_bytes"]
                    or actual == item["sha256"]):
                raise ExecutionFailure("GIT_BASE_PATCH_INVALID")
            path = item["path"]
            diff = unified_diff(StringIO(self.contents[path].decode()).readlines(), StringIO(data.decode()).readlines(),
                                fromfile=f"a/{path}", tofile=f"b/{path}")
            patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff)
            result.append({**artifact, "git_change": {
                "repository_id": self.snapshot["repository_id"], "head": self.snapshot["head"],
                "snapshot_sha256": self.snapshot["sha256"], "path": path, "base_git_blob": item["git_blob"],
                "base_sha256": item["sha256"], "sha256": actual, "diff": patch,
            }})
        return result
