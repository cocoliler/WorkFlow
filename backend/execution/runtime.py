"""S4.1 可信工作区内的文件工具、确定性模型替身和独立验证。"""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from time import monotonic
from uuid import UUID

from backend.planning.se_contracts.constants import MAX_BODY_BYTES, MAX_TASK_DELIVERABLES, MAX_TASK_INPUTS
from backend.platform.contracts import new_id


NODE_DEADLINE_SECONDS = 15


class ExecutionFailure(RuntimeError):
    """仅向调用方暴露稳定错误码，避免泄漏绝对路径或原始文档。

    ``detail`` 用于宿主内部把可归因的失败证据（例如哪个模块/用例失败）交给
    同进程的修复闭环，不进入模型自由文本。
    """

    def __init__(self, code: str, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _io_path(path: Path) -> Path:
    """Windows 长路径形式只用于服务端派生的绝对工作区路径。"""
    name = str(path)
    if os.name != "nt" or len(name.encode("utf-16-le", errors="surrogatepass")) < 480 or name.startswith("\\\\?\\"):
        return path
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


def _check_directories(path: Path, *, allow_missing=False):
    if ".." in path.parts:
        raise ExecutionFailure("PATH_DENIED")
    for component in (*reversed(path.parents), path):
        try:
            info = _io_path(component).lstat()
        except FileNotFoundError:
            if allow_missing:
                return
            raise ExecutionFailure("WORKSPACE_UNAVAILABLE") from None
        if _reparse(info) or not stat.S_ISDIR(info.st_mode):
            raise ExecutionFailure("PATH_DENIED")


def prepare_workspace(root: Path, run_id: str, *, resume=False) -> Path:
    """在受信任缓存根下为指定运行新建专属目录。"""
    try:
        canonical_id = str(UUID(run_id))
    except ValueError:
        raise ExecutionFailure("PATH_DENIED") from None
    if run_id != canonical_id:
        raise ExecutionFailure("PATH_DENIED")
    root = root.absolute()
    try:
        _check_directories(root, allow_missing=True)
        _io_path(root).mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_directories(root)
        workspace = root / run_id
        _io_path(workspace).mkdir(mode=0o700, exist_ok=resume)
        _check_directories(workspace)
        return workspace
    except OSError:
        raise ExecutionFailure("WORKSPACE_UNAVAILABLE") from None


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _file_name(kind, *identities):
    # 文件名由受控任务/产物身份派生，模型、项目数据和 API 都不能给出路径。
    return f"{kind}-{sha256(_json_bytes(identities)).hexdigest()}.json"


def _check_regular(info):
    if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ExecutionFailure("PATH_DENIED")


class _Workspace:
    """只读写本运行根目录内由宿主派生的纯文件名。"""

    def __init__(self, root: Path):
        self.root = root.absolute()

    def _path(self, name):
        if "/" in name or "\\" in name or ":" in name or name in ("", ".", ".."):
            raise ExecutionFailure("PATH_DENIED")
        _check_directories(self.root)
        return _io_path(self.root / name)

    def read(self, name):
        try:
            path = self._path(name)
            before = path.lstat()
            _check_regular(before)
            if before.st_size > MAX_BODY_BYTES:
                raise ExecutionFailure("FILE_BUDGET_EXCEEDED")
            with path.open("rb") as file:
                opened = os.fstat(file.fileno())
                _check_regular(opened)
                if not os.path.samestat(before, opened):
                    raise ExecutionFailure("PATH_DENIED")
                data = file.read(MAX_BODY_BYTES + 1)
                if not os.path.samestat(opened, self._path(name).lstat()):
                    raise ExecutionFailure("PATH_DENIED")
        except OSError:
            raise ExecutionFailure("WORKSPACE_IO_FAILED") from None
        if len(data) > MAX_BODY_BYTES:
            raise ExecutionFailure("FILE_BUDGET_EXCEEDED")
        return data

    def write(self, name, data):
        if len(data) > MAX_BODY_BYTES:
            raise ExecutionFailure("FILE_BUDGET_EXCEEDED")
        try:
            # 原子独占创建，拒绝已有文件、链接及此前失败遗留的内容。
            path = self._path(name)
            with path.open("xb") as file:
                opened = os.fstat(file.fileno())
                _check_regular(opened)
                if not os.path.samestat(opened, self._path(name).lstat()):
                    raise ExecutionFailure("PATH_DENIED")
                file.write(data)
                # 持久化文件内容后，调用方才可在 SQLite 注册该证据。
                file.flush()
                os.fsync(file.fileno())
                if not os.path.samestat(opened, self._path(name).lstat()):
                    raise ExecutionFailure("PATH_DENIED")
        except FileExistsError:
            raise ExecutionFailure("PATH_DENIED") from None
        except OSError:
            raise ExecutionFailure("WORKSPACE_IO_FAILED") from None

    def discard(self, name):
        """撤回宿主此前写入的派生文件；不存在视为已撤回。"""
        try:
            path = self._path(name)
            info = path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            raise ExecutionFailure("WORKSPACE_IO_FAILED") from None
        _check_regular(info)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise ExecutionFailure("WORKSPACE_IO_FAILED") from None

    def discard_prefix(self, prefix):
        """撤回同一派生前缀下的全部修订文件，用于返工前清理残留候选。"""
        if not prefix or any(char in prefix for char in "/\\:") or prefix in (".", ".."):
            raise ExecutionFailure("PATH_DENIED")
        try:
            _check_directories(self.root)
            with os.scandir(_io_path(self.root)) as entries:
                names = [entry.name for entry in entries if entry.name.startswith(prefix)]
        except OSError:
            raise ExecutionFailure("WORKSPACE_IO_FAILED") from None
        for name in names:
            self.discard(name)


@dataclass(frozen=True)
class _ToolCall:
    name: str
    arguments: dict


class _FixtureModel:
    """按读取到的冻结任务内容请求工具，无权接触文件系统。"""

    @staticmethod
    def respond(request=None):
        if request is None:
            return [_ToolCall("read_text", {})]
        return [
            _ToolCall("write_text", {
                "deliverable_id": deliverable,
                "document": {
                    "schema_version": "execution-fixture-evidence/v1",
                    "source": request["source"],
                    "task_id": request["task_id"],
                    "deliverable_id": deliverable,
                    "objective": request["objective"],
                    "requirement_ids": sorted(request["requirements"]),
                    "acceptance_criteria": request["acceptance_criteria"],
                    "input_artifacts": request["input_artifacts"],
                },
            })
            for deliverable in request["deliverable_ids"]
        ]


def _check_deadline(deadline):
    if monotonic() >= deadline:
        raise ExecutionFailure("NODE_DEADLINE_EXCEEDED")


def _activity(emit, event_kind, identity, operation, deadline):
    _check_deadline(deadline)
    activity_id = new_id()
    start = monotonic()
    emit(f"{event_kind}.started", identity, activity_id)
    try:
        result = operation()
        _check_deadline(deadline)
    except ExecutionFailure as error:
        emit(f"{event_kind}.completed", {
            **identity, "status": "FAILED", "code": error.code,
            "duration_ms": round((monotonic() - start) * 1000),
        }, activity_id)
        raise
    emit(f"{event_kind}.completed", {
        **identity, "status": "SUCCEEDED", "duration_ms": round((monotonic() - start) * 1000),
    }, activity_id)
    return result


def _verified_inputs(files, input_artifacts, *, staged=False):
    verified = []
    for artifact in input_artifacts:
        name = artifact["path"] if staged else _file_name("artifact", artifact["node_id"], artifact["deliverable_id"])
        if artifact["path"] != name:
            raise ExecutionFailure("PATH_DENIED")
        data = files.read(name)
        digest = sha256(data).hexdigest()
        if len(data) != artifact["size_bytes"] or digest != artifact["sha256"]:
            raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
        verified.append({"id": artifact["id"], "sha256": digest,
                         **({"input_port": artifact["input_port"]} if staged else {})})
    return verified


def _read_request(files, request_name, trusted_request):
    data = files.read(request_name)
    if data != _json_bytes(trusted_request):
        raise ExecutionFailure("FROZEN_INPUT_MISMATCH")
    return json.loads(data)


def _validate_write_calls(calls, allowed):
    targets = set()
    for call in calls:
        args = call.arguments
        if (call.name != "write_text" or set(args) != {"document", "deliverable_id"}
                or not isinstance(args["deliverable_id"], str)
                or not isinstance(args["document"], dict)):
            raise ExecutionFailure("TOOL_CALL_DENIED")
        target = args["deliverable_id"]
        if target not in allowed or target in targets:
            raise ExecutionFailure("TOOL_CALL_DENIED")
        targets.add(target)
    if targets != allowed:
        raise ExecutionFailure("REQUIRED_OUTPUT_MISSING")


def _verify(files, request):
    """读取磁盘内容并使用宿主保留的冻结输入逐项验收。"""
    artifacts = []
    for deliverable in request["deliverable_ids"]:
        name = _file_name("artifact", request["task_id"], deliverable)
        data = files.read(name)
        try:
            candidate = json.loads(data)
        except (ValueError, RecursionError):
            raise ExecutionFailure("VERIFICATION_FAILED") from None
        expected = {
            "schema_version": "execution-fixture-evidence/v1",
            "source": request["source"],
            "task_id": request["task_id"],
            "deliverable_id": deliverable,
            "objective": request["objective"],
            "requirement_ids": sorted(request["requirements"]),
            "acceptance_criteria": request["acceptance_criteria"],
            "input_artifacts": request["input_artifacts"],
        }
        if candidate != expected or data != _json_bytes(expected):
            raise ExecutionFailure("VERIFICATION_FAILED")
        artifacts.append({
            "id": new_id(),
            "deliverable_id": deliverable,
            "path": name,
            "sha256": sha256(data).hexdigest(),
            "size_bytes": len(data),
        })
    return artifacts


def execute_node(workspace: Path, *, node: dict, source: dict, requirements: dict[str, dict],
                 input_artifacts: list[dict], emit: Callable[[str, dict, str | None], None],
                 staged_inputs: bool = False) -> list[dict]:
    """驱动有限模型工具回合，产物通过独立读回验证后才返回。"""
    deadline = monotonic() + NODE_DEADLINE_SECONDS
    task_id = node["node_id"]
    deliverables = [port["id"] for port in node["output_ports"]]
    allowed = set(deliverables)
    if not allowed or len(allowed) != len(deliverables) or len(allowed) > MAX_TASK_DELIVERABLES:
        raise ExecutionFailure("INVALID_OUTPUT_PORTS")
    if len(input_artifacts) > MAX_TASK_INPUTS or set(node["requirement_refs"]) - requirements.keys():
        raise ExecutionFailure("REQUIRED_INPUT_MISSING")
    files = _Workspace(workspace)
    request = {
        "source": source,
        "task_id": task_id,
        "objective": node["objective"],
        "requirements": requirements,
        "acceptance_criteria": node["acceptance_criteria"],
        "deliverable_ids": deliverables,
        "input_artifacts": _verified_inputs(files, input_artifacts, staged=staged_inputs),
    }
    request_name = _file_name("request", task_id)
    _check_deadline(deadline)
    files.write(request_name, _json_bytes(request))
    model = {"model": "deterministic_fixture"}
    calls = _activity(emit, "model", model, _FixtureModel.respond, deadline)
    if calls != [_ToolCall("read_text", {})]:
        raise ExecutionFailure("TOOL_CALL_DENIED")
    read = _activity(emit, "tool", {"tool": "read_text"}, lambda: _read_request(files, request_name, request), deadline)
    proposal = _activity(emit, "model", model, lambda: _FixtureModel.respond(read), deadline)
    _validate_write_calls(proposal, allowed)
    for call in proposal:
        deliverable = call.arguments["deliverable_id"]
        data = _json_bytes(call.arguments["document"])
        name = _file_name("artifact", task_id, deliverable)
        _activity(emit, "tool", {"tool": call.name, "deliverable_id": deliverable}, lambda: files.write(name, data), deadline)
    try:
        _check_deadline(deadline)
        artifacts = _verify(files, request)
        _check_deadline(deadline)
    except ExecutionFailure as error:
        emit("verification.completed", {"status": "FAILED", "code": error.code}, None)
        raise
    return artifacts
