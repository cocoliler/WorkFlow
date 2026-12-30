"""把已登记的产物按冻结 IR 里的 target_path 物化成可运行目录。

组装是零 LLM 的确定性步骤：路径来自规划契约，内容来自已校验的证据，任何
缺失、越界或重名都在这里拦下，不依赖模型自述。
"""

from hashlib import sha256
from pathlib import Path, PurePosixPath

from . import artifact_bundle
from .runtime import ExecutionFailure


ASSEMBLY_DIR = "assembled"
_ALLOWED_SUFFIXES = frozenset({
    ".py", ".md", ".txt", ".json", ".toml", ".cfg", ".ini",
    ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".svg", ".xml", ".yaml", ".yml", ".zip", ".tar",
})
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


def port_formats(binding):
    """多文件产物格式由冻结 IR 决定，不依赖模型自述。"""
    formats = {}
    for node in binding["ir"]["nodes"]:
        for port in node.get("output_ports") or ():
            formats[(node["node_id"], port["id"])] = port.get("format", "bundle/json")
    return formats


def path_issue(target_path):
    """返回不可用原因；None 表示可以安全落盘。"""
    if not isinstance(target_path, str) or not target_path.strip():
        return "path is empty"
    normalized = target_path.replace("\\", "/")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        return "path contains control characters"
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


def plan(items, paths, formats=None, host_files=()):
    """把证据行映射成组装条目，返回 (entries, issues)。"""
    formats = formats or {}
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
        entries.append({
            **row, "target_path": normalized, "target_path_inferred": inferred,
            "asset_origin": "MODEL_ARTIFACT",
            "format": formats.get(key, row.get("format", "bundle/json")),
        })
    for host in host_files:
        target = str(host.get("path") or "").replace("\\", "/")
        problem = path_issue(target)
        if problem:
            issues.append({
                "code": "ASSEMBLY_PATH_INVALID",
                "target_path": target,
                "message": problem,
            })
            continue
        previous = seen.get(target.casefold())
        if previous is not None:
            issues.append({
                "code": "ASSEMBLY_PATH_DUPLICATE",
                "target_path": target,
                "message": "路径与模型或宿主模板产物冲突",
            })
            continue
        seen[target.casefold()] = ("HOST_TEMPLATE", host.get("template_ref"))
        entries.append({
            "node_id": None,
            "deliverable_id": None,
            "target_path": target,
            "target_path_inferred": False,
            "format": "bundle/json",
            "sha256": host["sha256"],
            "size_bytes": host["size_bytes"],
            "asset_origin": "HOST_TEMPLATE",
            "template_ref": host.get("template_ref"),
            "template_refs": host.get("template_refs", ()),
        })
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
    materialized, occupied = [], set()
    for entry in entries:
        data = read(entry)
        if sha256(data).hexdigest() != entry["sha256"] or len(data) != entry["size_bytes"]:
            raise ExecutionFailure("ASSEMBLY_CONTENT_CHANGED")
        if entry.get("format") == "bundle/tar":
            try:
                files = artifact_bundle.read_archive(data)
            except artifact_bundle.BundleError:
                raise ExecutionFailure("ASSEMBLY_BUNDLE_INVALID") from None
            prefix = PurePosixPath(entry["target_path"])
            if prefix.suffix.casefold() == ".tar":
                prefix = prefix.with_suffix("")
            for member, content in sorted(files.items()):
                relative = (prefix / member).as_posix()
                destination = (root / relative).resolve()
                key = relative.casefold()
                if not destination.is_relative_to(base) or key in occupied:
                    raise ExecutionFailure("ASSEMBLY_PATH_DUPLICATE")
                occupied.add(key)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
                materialized.append({
                    **entry,
                    "target_path": relative,
                    "sha256": sha256(content).hexdigest(),
                    "size_bytes": len(content),
                })
            continue
        destination = (root / entry["target_path"]).resolve()
        key = entry["target_path"].casefold()
        if not destination.is_relative_to(base) or key in occupied:
            raise ExecutionFailure("ASSEMBLY_PATH_INVALID")
        occupied.add(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        materialized.append(entry)
    roles = {}
    for item in materialized:
        item["role"] = classify(item["target_path"])
        if item.get("node_id") is not None:
            roles.setdefault(item["node_id"], set()).add(item["role"])
    for item in materialized:
        node_id = item.get("node_id")
        item["self_authored"] = node_id is not None and item["role"] == "TEST" and bool(
            roles[node_id] - {"TEST"}
        )
    return materialized
