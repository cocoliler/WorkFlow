"""S4.4 受管节点的静态检查、条件路由和确定性归档。"""

from hashlib import sha256
from io import BytesIO
import json
import re
from time import monotonic
from zipfile import ZipFile, ZipInfo

from backend.planning.se_contracts.constants import MAX_BODY_BYTES, MAX_TASK_INPUTS
from backend.platform.contracts import new_id
from .real_runtime import _finite_float, _guard, _inspect_content, _non_finite, _private, _strict_object
from .runtime import ExecutionFailure, NODE_DEADLINE_SECONDS, _Workspace, _activity, _file_name, _json_bytes


_CHECK_REPORT = "workflow-check-report/v1"
_SOURCE_FORMATS = {"py": "python", "json": "json"}
_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,230}\.(?:py|json)", re.IGNORECASE)
_SAFE_HTML_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,230}\.html", re.IGNORECASE)
_RESERVED_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)", re.IGNORECASE)
_HASH = re.compile(r"[a-f0-9]{64}")
_TOOLS = {
    "review": "workflow.static_review",
    "condition": "workflow.review_route",
    "tool": "workflow.static_check",
    "build": "workflow.package",
}


def _read_input(files, artifact, secret, *, html=False):
    """在节点私有目录内重新检查文件位置、字节数、摘要和正文。"""
    name = artifact.get("path")
    allowed_name = _SAFE_HTML_NAME if html else _SAFE_NAME
    if not isinstance(name, str) or not allowed_name.fullmatch(name) or _RESERVED_NAME.match(name):
        raise ExecutionFailure("PATH_DENIED")
    identities = [artifact.get(key) for key in ("id", "node_id", "deliverable_id")]
    if any(not isinstance(value, str) or not value or len(value) > 256 for value in identities):
        raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
    if any(_private(value, secret) for value in identities):
        raise ExecutionFailure("CREDENTIAL_MATERIAL_DETECTED")
    size = artifact.get("size_bytes")
    digest = artifact.get("sha256")
    if type(size) is not int or not 0 <= size <= MAX_BODY_BYTES or not isinstance(digest, str) or not _HASH.fullmatch(digest):
        raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
    data = files.read(name)
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
    try:
        content = data.decode("utf-8")
    except UnicodeError:
        raise ExecutionFailure("INPUT_ARTIFACT_INVALID") from None
    if _private(content, secret):
        raise ExecutionFailure("CREDENTIAL_MATERIAL_DETECTED")
    return data, content


def _save(files, path, deliverable_id, data, guard):
    guard()
    files.write(path, data)
    return {
        "id": new_id(), "deliverable_id": deliverable_id, "path": path,
        "sha256": sha256(data).hexdigest(), "size_bytes": len(data),
    }


def _check_sources(files, node, inputs, guard, secret):
    checks = []
    for artifact in inputs:
        guard()
        _, content = _read_input(files, artifact, secret)
        extension = artifact["path"].rsplit(".", 1)[-1].lower()
        issue = _inspect_content(content, {"kind": _SOURCE_FORMATS[extension],
                                            "required_names": node.get("required_names", [])})
        checks.append({
            "artifact_id": artifact["id"], "node_id": artifact["node_id"],
            "deliverable_id": artifact["deliverable_id"], "sha256": artifact["sha256"], "issue": issue,
        })
    failed = any(check["issue"] is not None for check in checks)
    if failed and node["kind"] == "tool":
        raise ExecutionFailure("STATIC_CHECK_FAILED")
    report = {
        "schema_version": _CHECK_REPORT, "kind": node["kind"], "node_id": node["node_id"],
        "decision": "changes_required" if failed else "pass", "checks": checks,
    }
    result = _save(files, _file_name("builtin-report", node["node_id"]), "report", _json_bytes(report), guard)
    return [result], report["decision"] if node["kind"] == "review" else "success"


def _review_route(files, node, inputs, guard, secret):
    """只接受匹配已绑定生产者的审查报告，避免从任意候选文件推断分支。"""
    if len(inputs) != 1 or inputs[0].get("deliverable_id") != "report":
        raise ExecutionFailure("REVIEW_REPORT_INVALID")
    source = inputs[0]
    _, content = _read_input(files, source, secret)
    try:
        report = json.loads(content, object_pairs_hook=_strict_object, parse_constant=_non_finite,
                            parse_float=_finite_float)
    except (ValueError, RecursionError):
        raise ExecutionFailure("REVIEW_REPORT_INVALID") from None
    if isinstance(report, dict) and report.get("schema_version") == "workflow-semantic-review/v1":
        from .model_nodes import read_review

        try:
            if report["node_id"] != source["node_id"]:
                raise ValueError
            verified = read_review({"findings": report["findings"]}, report["input_lines"])
        except (ValueError, KeyError, TypeError):
            raise ExecutionFailure("REVIEW_REPORT_INVALID") from None
        guard()
        return [], "changes_required" if any(row["severity"] == "blocking" for row in verified["findings"]) else "pass"
    if (not isinstance(report, dict) or set(report) != {"schema_version", "kind", "node_id", "decision", "checks"}
            or report["schema_version"] != _CHECK_REPORT or report["kind"] != "review"
            or report["node_id"] != source["node_id"]):
        raise ExecutionFailure("REVIEW_REPORT_INVALID")
    checks = report["checks"]
    check_fields = {"artifact_id", "node_id", "deliverable_id", "sha256", "issue"}
    if not isinstance(checks, list) or not checks or len(checks) > MAX_TASK_INPUTS or any(
        not isinstance(check, dict) or set(check) != check_fields
        or any(not isinstance(check[field], str) or not check[field] for field in check_fields - {"issue"})
        or not _HASH.fullmatch(check["sha256"])
        or (check["issue"] is not None and (
            not isinstance(check["issue"], dict) or not isinstance(check["issue"].get("code"), str)
        ))
        for check in checks
    ):
        raise ExecutionFailure("REVIEW_REPORT_INVALID")
    decision = "changes_required" if any(check["issue"] is not None for check in checks) else "pass"
    if decision != report["decision"]:
        raise ExecutionFailure("REVIEW_REPORT_INVALID")
    guard()
    return [], decision


def _zip_member(archive, name, content):
    """用固定时间和属性写入未压缩成员，避免主机差异与解压放大。"""
    item = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    item.create_system = 3
    item.external_attr = 0o100644 << 16
    archive.writestr(item, content)


def _package(files, node, inputs, guard, secret):
    content_by_name = {}
    manifest = []
    total = 0
    for artifact in inputs:
        guard()
        data, _ = _read_input(files, artifact, secret)
        identity = (artifact["node_id"], artifact["deliverable_id"])
        extension = artifact["path"].rsplit(".", 1)[-1].lower()
        member = _file_name("source", *identity).removesuffix(".json") + "." + extension
        if member in content_by_name:
            if content_by_name[member] != data:
                raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
            continue
        total += len(data)
        if total > MAX_BODY_BYTES:
            raise ExecutionFailure("FILE_BUDGET_EXCEEDED")
        content_by_name[member] = data
        manifest.append({
            "member": member, "node_id": identity[0], "deliverable_id": identity[1],
            "sha256": artifact["sha256"], "size_bytes": artifact["size_bytes"],
        })
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        _zip_member(archive, "manifest.json", _json_bytes({
            "schema_version": "workflow-package/v1",
            "files": sorted(manifest, key=lambda item: item["member"]),
        }))
        for member, data in sorted(content_by_name.items()):
            guard()
            _zip_member(archive, member, data)
    path = _file_name("builtin-package", node["node_id"]).removesuffix(".json") + ".zip"
    result = _save(files, path, "package", output.getvalue(), guard)
    return [result], "success"


def execute_builtin(workspace, *, node, inputs, emit, cancelled, secret=""):
    """运行服务器注册的确定性节点，返回已落盘的证据及控制结果。"""
    kind = node["kind"]
    deadline = monotonic() + NODE_DEADLINE_SECONDS

    def guard():
        _guard(deadline, cancelled)

    guard()
    if kind in {"start", "end", "human"}:
        return [], "success"
    if kind not in _TOOLS:
        raise ExecutionFailure("UNSUPPORTED_NODE_TYPE")
    if not 1 <= len(inputs) <= MAX_TASK_INPUTS:
        raise ExecutionFailure("REQUIRED_INPUT_MISSING")

    files = _Workspace(workspace)
    operation = {"condition": _review_route, "build": _package}.get(kind, _check_sources)

    def invoke():
        guard()
        result = operation(files, node, inputs, guard, secret)
        guard()
        return result

    artifacts, outcome = _activity(emit, "tool", {"tool": _TOOLS[kind]}, invoke, deadline)
    if kind == "review":
        emit("review.completed", {"status": outcome.upper(), "outcome": outcome}, None)
    if kind == "condition":
        emit("condition.resolved", {"outcome": outcome, "report_artifact_id": inputs[0]["id"]}, None)
    return artifacts, outcome
