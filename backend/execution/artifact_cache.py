"""Cross-run content-addressed artifact cache for unchanged execution nodes.

Re-running an identical project/task/inputs used to call the model again even
when every relevant input was byte-identical.  This cache keys node outputs by
a deterministic fingerprint of what the node actually depends on (frozen plan
versions, node objective/acceptance criteria, deliverables, task context,
engineering contract, static check configuration, input artifact digests and
the model binding) and stores verified output artifacts on disk:

    <root>/artifact-cache/<fp[:2]>/<fp>/index.json
    <root>/artifact-cache/<fp[:2]>/<fp>/artifacts/<sha256>

Lookup always re-verifies each file's size and SHA-256 before reuse; any
missing/corrupted entry is treated as a miss so cache reuse can never inject
unverified bytes into a run.  Callers decide policy (e.g. never reuse the cache
for a node that is being reworked after a failure); this module only provides
deterministic keys and integrity-checked storage.
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile

from . import frontend_assets

SCHEMA = "artifact-cache/v1"
MAX_ENTRIES = 256


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def fingerprint(*, project_id, node, source, requirements, input_artifacts, check, model_ref, profile):
    """确定节点产物的内容指纹；只包含影响输出的稳定字段，不含随机 ID/路径/预算。"""
    node = node if isinstance(node, dict) else {}
    source = source if isinstance(source, dict) else {}
    requirements = requirements if isinstance(requirements, dict) else {}
    refs = sorted(str(ref) for ref in (node.get("requirement_refs") or ()))
    deliverables = [
        {"id": port.get("id"), "description": port.get("description", ""), "target_path": port.get("target_path")}
        for port in sorted(node.get("output_ports") or (), key=lambda item: str((item or {}).get("id")))
        if isinstance(port, dict)
    ]
    inputs = sorted(
        (
            {"port": item.get("input_port"), "node_id": item.get("node_id"),
             "deliverable_id": item.get("deliverable_id"), "sha256": item.get("sha256")}
            for item in (input_artifacts or ()) if isinstance(item, dict)
        ),
        key=lambda row: (str(row.get("port") or ""), str(row.get("node_id") or ""),
                         str(row.get("deliverable_id") or ""), str(row.get("sha256") or "")),
    )
    payload = {
        "schema": SCHEMA,
        "project_id": project_id,
        "node_id": node.get("node_id"),
        "source_task_id": node.get("source_task_id"),
        "objective": node.get("objective"),
        "acceptance_criteria": list(node.get("acceptance_criteria") or ()),
        "requirement_refs": refs,
        "requirements": {ref: requirements.get(ref) for ref in refs if ref in requirements},
        "deliverables": deliverables,
        "task_context": node.get("task_context") or {},
        "check": check or {},
        "inputs": inputs,
        "versions": {key: source.get(key) for key in ("spec_revision_id", "plan_revision_id", "package_hash",
                                                       "origin_mode", "engineering_workflow_hash")},
        "model_ref": model_ref,
        "profile": profile,
        "frontend_assets_version": getattr(frontend_assets, "VERSION", "1"),
    }
    return sha256(_canonical(payload).encode("utf-8")).hexdigest()


class ArtifactCache:
    """文件系统内容寻址缓存；索引与正文均做完整性校验。"""

    def __init__(self, root):
        self.root = Path(root) / "artifact-cache"

    def _directory(self, key):
        if not isinstance(key, str) or len(key) < 16 or any(ch not in "0123456789abcdef" for ch in key):
            raise ValueError("invalid cache fingerprint")
        return self.root / key[:2] / key

    def lookup(self, key):
        """返回已验证的产物列表；缺失、损坏或索引不合法时返回 None。"""
        try:
            directory = self._directory(key)
            index_path = directory / "index.json"
            if not index_path.is_file():
                return None
            document = json.loads(index_path.read_text(encoding="utf-8"))
            if (not isinstance(document, dict) or document.get("schema") != SCHEMA
                    or document.get("fingerprint") != key or not isinstance(document.get("artifacts"), list)):
                return None
            results = []
            for item in document["artifacts"]:
                if not isinstance(item, dict):
                    return None
                digest = item.get("sha256")
                size = item.get("size_bytes")
                deliverable = item.get("deliverable_id")
                if (not isinstance(digest, str) or len(digest) != 64 or type(size) is not int or size < 0
                        or not isinstance(deliverable, str) or not deliverable):
                    return None
                path = directory / "artifacts" / digest
                if not path.is_file():
                    return None
                data = path.read_bytes()
                if len(data) != size or sha256(data).hexdigest() != digest:
                    return None
                results.append({"deliverable_id": deliverable, "sha256": digest, "size_bytes": size,
                                "path": str(path)})
            return results or None
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None

    def store(self, key, entries):
        """写入/刷新缓存条目；每个 entry 需含 deliverable_id/sha256/size_bytes/content(bytes)。"""
        directory = self._directory(key)
        artifacts_dir = directory / "artifacts"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        records = []
        for entry in entries:
            data = entry["content"]
            digest = sha256(data).hexdigest()
            if digest != entry["sha256"] or len(data) != entry["size_bytes"]:
                raise ValueError("cache entry content does not match digest")
            target = artifacts_dir / digest
            if not target.is_file():
                self._atomic_write(target, data)
            records.append({"deliverable_id": entry["deliverable_id"], "sha256": digest,
                            "size_bytes": entry["size_bytes"]})
        document = {"schema": SCHEMA, "fingerprint": key,
                    "artifacts": sorted(records, key=lambda row: row["deliverable_id"])}
        self._atomic_write(directory / "index.json", _canonical(document).encode("utf-8"))
        self._prune()
        return directory

    def count(self):
        try:
            if not self.root.is_dir():
                return 0
            return sum(1 for path in self.root.glob("*/*/index.json") if path.is_file())
        except OSError:
            return 0

    def _prune(self, limit=MAX_ENTRIES):
        try:
            if not self.root.is_dir():
                return
            indexes = [path for path in self.root.glob("*/*/index.json") if path.is_file()]
            if len(indexes) <= limit:
                return
            indexes.sort(key=lambda path: path.stat().st_mtime)
            for path in indexes[: len(indexes) - limit]:
                shutil.rmtree(path.parent, ignore_errors=True)
                parent = path.parent.parent
                try:
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass
        except OSError:
            pass

    @staticmethod
    def _atomic_write(target, data):
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with open(handle, "wb") as stream:
                stream.write(data)
            os_replace(temp_name, target)
        finally:
            try:
                if Path(temp_name).exists():
                    Path(temp_name).unlink()
            except OSError:
                pass


def os_replace(source, target):
    import os

    os.replace(source, target)
