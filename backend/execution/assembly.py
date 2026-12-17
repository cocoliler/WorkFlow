"""把已登记的产物按冻结 IR 里的 target_path 物化成可运行目录。

组装是零 LLM 的确定性步骤：路径来自规划契约，内容来自已校验的证据，任何
缺失、越界或重名都在这里拦下，不依赖模型自述。
"""

from hashlib import sha256
from pathlib import Path

from .runtime import ExecutionFailure


ASSEMBLY_DIR = "assembled"
_ALLOWED_SUFFIXES = frozenset({".py", ".md", ".txt", ".json", ".toml", ".cfg", ".ini"})
_RESERVED_STEMS = frozenset({"con", "prn", "aux", "nul"}
                            | {f"com{index}" for index in range(1, 10)}
                            | {f"lpt{index}" for index in range(1, 10)})


def port_paths(binding):
    """冻结 IR 中每个产物在组装目录里的相对路径。"""
    paths = {}
    for node in binding["ir"]["nodes"]:
        for port in node.get("output_ports") or ():
            if port.get("target_path"):
                paths[(node["node_id"], port["id"])] = (port["target_path"], bool(port.get("target_path_inferred")))
    return paths


def path_issue(target_path):
    """返回不可用原因；None 表示可以安全落盘。"""
    if not isinstance(target_path, str) or not target_path.strip():
        return "path is empty"
    normalized = target_path.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized:
        return "path must be relative"
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return "path must not contain empty, '.' or '..' segments"
    suffix = Path(normalized).suffix.casefold()
    if suffix not in _ALLOWED_SUFFIXES:
        return f"unsupported file type {suffix or '(none)'}"
    if Path(parts[-1]).stem.casefold() in _RESERVED_STEMS:
        return "reserved file name"
    return None


def classify(target_path):
    """按文件名判断产物角色，供交付页区分测试、代码与文档。"""
    name = target_path.rsplit("/", 1)[-1].casefold()
    if "test" in name:
        return "TEST"
    if name.endswith((".md", ".txt")):
        return "DOC"
    if name.endswith(".json"):
        return "DATA"
    return "CODE"


def plan(items, paths):
    """把证据行映射成组装条目，返回 (entries, issues)。"""
    entries, issues, seen = [], [], {}
    for row in items:
        key = (row["node_id"], row["deliverable_id"])
        target, inferred = paths.get(key, (None, False))
        if target is None:
            issues.append({"code": "ASSEMBLY_PATH_MISSING", "node_id": row["node_id"],
                           "deliverable_id": row["deliverable_id"],
                           "message": "产物没有 target_path，无法确定组装文件名"})
            continue
        problem = path_issue(target)
        if problem:
            issues.append({"code": "ASSEMBLY_PATH_INVALID", "node_id": row["node_id"],
                           "deliverable_id": row["deliverable_id"], "target_path": target,
                           "message": problem})
            continue
        normalized = target.replace("\\", "/")
        previous = seen.get(normalized.casefold())
        if previous is not None:
            issues.append({"code": "ASSEMBLY_PATH_DUPLICATE", "node_id": row["node_id"],
                           "deliverable_id": row["deliverable_id"], "target_path": normalized,
                           "message": f"路径已被 {previous[0]}/{previous[1]} 使用"})
            continue
        seen[normalized.casefold()] = (row["node_id"], row["deliverable_id"])
        entries.append({**row, "target_path": normalized, "target_path_inferred": inferred})
    roles = {}
    for entry in entries:
        entry["role"] = classify(entry["target_path"])
        roles.setdefault(entry["node_id"], set()).add(entry["role"])
    for entry in entries:
        # 同节点还产出了非测试文件时，这份测试无法独立证明实现。
        entry["self_authored"] = entry["role"] == "TEST" and bool(roles[entry["node_id"]] - {"TEST"})
    return entries, issues


def materialize(directory, entries, read):
    """按路径写文件并逐个校验摘要；任一不符即中止。"""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    base = root.resolve()
    for entry in entries:
        destination = (root / entry["target_path"]).resolve()
        if not destination.is_relative_to(base):
            raise ExecutionFailure("ASSEMBLY_PATH_INVALID")
        data = read(entry)
        if sha256(data).hexdigest() != entry["sha256"] or len(data) != entry["size_bytes"]:
            raise ExecutionFailure("ASSEMBLY_CONTENT_CHANGED")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    return entries
