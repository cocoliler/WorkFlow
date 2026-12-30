"""Content-addressed snapshots for frozen template assets."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import stat

from backend.platform.contracts import new_id


class TemplateAssetError(ValueError):
    pass


def _digest(value):
    if (not isinstance(value, str) or len(value) != 64):
        raise TemplateAssetError("invalid template object digest")
    try:
        if len(bytes.fromhex(value)) != 32:
            raise TemplateAssetError("invalid template object digest")
    except ValueError:
        raise TemplateAssetError("invalid template object digest") from None
    return value


def object_path(root, digest_value):
    digest_value = _digest(digest_value)
    return (
        Path(root) / "template-objects" / digest_value[:2] / digest_value
    )


def read_object(root, digest_value, expected_size):
    path = object_path(root, digest_value)
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or type(expected_size) is not int or expected_size < 0
                or info.st_size != expected_size):
            raise TemplateAssetError("template object metadata changed")
        data = path.read_bytes()
    except OSError:
        raise TemplateAssetError("template object unavailable") from None
    if len(data) != expected_size or sha256(data).hexdigest() != digest_value:
        raise TemplateAssetError("template object digest changed")
    return data


def write_object(root, data):
    digest_value = sha256(data).hexdigest()
    path = object_path(root, digest_value)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if read_object(root, digest_value, len(data)) == data:
                return digest_value
        except TemplateAssetError:
            pass
    temporary = path.with_name(path.name + "." + new_id() + ".tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise TemplateAssetError("template object write failed") from None
    return digest_value


def snapshot_bindings(registry, root, bindings):
    """Copy every declared source asset into CAS before a binding is published."""
    for binding in bindings:
        for item in [*binding["files"], *binding["documents"]]:
            if "source" not in item:
                continue
            try:
                data = registry.read_asset(
                    binding["template_id"], binding["version"], item["source"],
                )
            except Exception as error:
                code = getattr(error, "code", "")
                if code in {"TEMPLATE_NOT_FOUND", "TEMPLATE_ASSET_MISSING"}:
                    raise TemplateAssetError(
                        "template source asset unavailable",
                    ) from None
                raise TemplateAssetError("template source asset invalid") from None
            if sha256(data).hexdigest() != item["sha256"]:
                raise TemplateAssetError("template source asset changed")
            write_object(root, data)
    return bindings


def verify_binding_snapshot(root, bindings):
    """Verify all bytes required to replay a frozen v2 binding."""
    for binding in bindings:
        for item in [*binding.get("files", ()), *binding.get("documents", ())]:
            if "source" not in item:
                continue
            read_object(root, item["sha256"], item["size_bytes"])


def gc(root, referenced):
    referenced = {_digest(value) for value in referenced}
    objects_root = Path(root) / "template-objects"
    deleted = deleted_bytes = 0
    if not objects_root.exists():
        return {"objects_deleted": 0, "bytes_deleted": 0, "objects_kept": 0}
    for path in sorted(objects_root.glob("*/*")):
        if not path.is_file() or path.name in referenced:
            continue
        try:
            size = path.stat().st_size
            path.unlink()
            deleted += 1
            deleted_bytes += size
        except OSError:
            continue
    for directory in sorted(objects_root.glob("*"), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            pass
    try:
        objects_root.rmdir()
    except OSError:
        pass
    return {
        "objects_deleted": deleted,
        "bytes_deleted": deleted_bytes,
        "objects_kept": len(referenced),
    }


__all__ = [
    "TemplateAssetError",
    "gc",
    "object_path",
    "read_object",
    "snapshot_bindings",
    "verify_binding_snapshot",
    "write_object",
]
