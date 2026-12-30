"""Fail-closed filesystem registry for immutable template packs."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat

from pydantic import ValidationError

from .contracts import (
    SCHEMA_VERSION, TemplatePackManifest, TemplatePackReference,
    TemplatePackSelection,
)
from .renderer import TemplateRenderError, validate_binding_values


MAX_MANIFEST_BYTES = 64 * 1024
MAX_PACK_BYTES = 2 * 1024 * 1024
MAX_PACK_FILES = 128
MAX_PACK_COUNT = 256


class TemplateRegistryError(ValueError):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reparse(info):
    return bool(
        getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400,
        )
    )


def _safe_relative(value, *, field):
    if not isinstance(value, str) or not value or len(value) > 200:
        raise TemplateRegistryError("TEMPLATE_PATH_INVALID", field)
    normalized = value.replace("\\", "/")
    if (normalized.startswith("/") or ":" in normalized
            or any(part in {"", ".", ".."} for part in normalized.split("/"))
            or any(ord(char) < 32 or ord(char) == 127 for char in normalized)):
        raise TemplateRegistryError("TEMPLATE_PATH_INVALID", field)
    return normalized


def _path_chain(root, relative):
    current = root
    yield current
    for part in PurePosixPath(relative).parts:
        current = current / part
        yield current


def _checked_path(root, relative=None, *, expect=None, max_bytes=None):
    target = root if relative is None else root.joinpath(*PurePosixPath(relative).parts)
    for candidate in _path_chain(root, relative) if relative is not None else (root,):
        try:
            info = candidate.lstat()
        except OSError:
            raise TemplateRegistryError("TEMPLATE_ASSET_MISSING", str(candidate.name)) from None
        if candidate.is_symlink() or _reparse(info):
            raise TemplateRegistryError("TEMPLATE_LINK_DENIED", str(candidate.name))
        if candidate == target:
            if expect == "file" and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise TemplateRegistryError("TEMPLATE_ASSET_INVALID", str(candidate.name))
            if expect == "directory" and not stat.S_ISDIR(info.st_mode):
                raise TemplateRegistryError("TEMPLATE_ASSET_INVALID", str(candidate.name))
            if max_bytes is not None and info.st_size > max_bytes:
                raise TemplateRegistryError("TEMPLATE_SIZE_INVALID", str(candidate.name))
    return target


def _read(root, relative, *, max_bytes):
    path = _checked_path(root, relative, expect="file", max_bytes=max_bytes)
    try:
        return path.read_bytes()
    except OSError:
        raise TemplateRegistryError("TEMPLATE_ASSET_UNAVAILABLE", relative) from None


@dataclass(frozen=True)
class LoadedPack:
    root: Path
    directory: Path
    manifest: TemplatePackManifest
    manifest_hash: str
    assets: tuple[dict, ...]

    def reference(self):
        return {
            "template_id": self.manifest.template_id,
            "version": self.manifest.version,
            "manifest_hash": self.manifest_hash,
        }

    def summary(self):
        return {
            **self.reference(),
            "kind": list(self.manifest.kind),
            "description": self.manifest.description,
            "schema_version": self.manifest.schema_version,
            "compatibility": self.manifest.compatibility.model_dump(mode="json"),
            "variables": {
                name: definition.model_dump(mode="json")
                for name, definition in sorted(self.manifest.variables.items())
            },
            "workflow": self.manifest.workflow.model_dump(mode="json"),
            "files": [
                item.model_dump(mode="json") for item in self.manifest.files
            ],
            "documents": [
                item.model_dump(mode="json") for item in self.manifest.documents
            ],
        }

    def detail(self):
        return {
            **self.summary(),
            "manifest": self.manifest.model_dump(mode="json"),
            "assets": [dict(item) for item in self.assets],
        }


def _load_pack(root, directory):
    manifest_data = _read(root, (directory / "template.json").relative_to(root).as_posix(),
                           max_bytes=MAX_MANIFEST_BYTES)
    try:
        decoded = json.loads(
            manifest_data.decode("utf-8"), object_pairs_hook=_object_pairs,
        )
        manifest = TemplatePackManifest.model_validate(decoded)
    except (UnicodeError, ValueError, ValidationError, json.JSONDecodeError):
        raise TemplateRegistryError("TEMPLATE_SCHEMA_INVALID") from None

    records = [{
        "path": "template.json",
        "sha256": sha256(manifest_data).hexdigest(),
        "size_bytes": len(manifest_data),
    }]
    total = len(manifest_data)
    count = 1
    assets_by_path = {
        "template.json": {
            "sha256": records[0]["sha256"], "size_bytes": len(manifest_data),
        },
    }
    for current, directories, filenames in os.walk(directory, followlinks=False):
        current_path = Path(current)
        for name in [*directories, *filenames]:
            candidate = current_path / name
            info = candidate.lstat()
            if candidate.is_symlink() or _reparse(info):
                raise TemplateRegistryError("TEMPLATE_LINK_DENIED", name)
        for name in sorted(filenames):
            candidate = current_path / name
            relative = candidate.relative_to(directory).as_posix()
            if relative == "template.json":
                continue
            relative = _safe_relative(relative, field="asset")
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise TemplateRegistryError("TEMPLATE_ASSET_INVALID", relative)
            count += 1
            total += info.st_size
            if count > MAX_PACK_FILES or total > MAX_PACK_BYTES:
                raise TemplateRegistryError("TEMPLATE_SIZE_INVALID", manifest.template_id)
            data = _read(root, (directory / relative).relative_to(root).as_posix(),
                         max_bytes=MAX_PACK_BYTES)
            assets_by_path[relative] = {
                "sha256": sha256(data).hexdigest(), "size_bytes": len(data),
            }
            records.append({"path": relative, **assets_by_path[relative]})

    referenced = set()
    for item in manifest.files:
        _safe_relative(item.path, field="file.path")
        if item.source is not None:
            source = _safe_relative(item.source, field="file.source")
            referenced.add(source)
            actual = assets_by_path.get(source)
            if actual is None or actual["sha256"] != item.sha256:
                raise TemplateRegistryError("TEMPLATE_ASSET_DIGEST_MISMATCH", source)
    for item in manifest.documents:
        _safe_relative(item.path, field="document.path")
        source = _safe_relative(item.template, field="document.template")
        referenced.add(source)
        if source not in assets_by_path:
            raise TemplateRegistryError("TEMPLATE_ASSET_MISSING", source)
    undeclared = sorted(set(assets_by_path) - {"template.json"} - referenced)
    if undeclared:
        raise TemplateRegistryError(
            "TEMPLATE_ASSET_UNDECLARED", undeclared[0],
        )

    records.sort(key=lambda row: row["path"])
    manifest_hash = "sha256:" + sha256(_dump({
        "schema_version": "template-pack-digest/v1",
        "template_id": manifest.template_id,
        "version": manifest.version,
        "files": records,
    }).encode("utf-8")).hexdigest()
    assets = tuple(
        {"path": path, **assets_by_path[path]}
        for path in sorted(referenced)
    )
    return LoadedPack(root, directory, manifest, manifest_hash, assets)


class TemplateRegistry:
    """Scan trusted roots once and reverify selected packs before freezing them."""

    def __init__(self, roots):
        self.roots = tuple(Path(root).absolute() for root in roots)
        self._packs = {}
        count = 0
        for root in self.roots:
            _checked_path(root, expect="directory")
            for current, directories, filenames in os.walk(root, followlinks=False):
                current_path = Path(current)
                for name in [*directories, *filenames]:
                    candidate = current_path / name
                    info = candidate.lstat()
                    if candidate.is_symlink() or _reparse(info):
                        raise TemplateRegistryError("TEMPLATE_LINK_DENIED", name)
                if "template.json" not in filenames:
                    continue
                count += 1
                if count > MAX_PACK_COUNT:
                    raise TemplateRegistryError("TEMPLATE_LIMIT_EXCEEDED")
                loaded = _load_pack(root, current_path)
                key = (loaded.manifest.template_id, loaded.manifest.version)
                if key in self._packs:
                    raise TemplateRegistryError(
                        "TEMPLATE_DUPLICATE_VERSION",
                        f"{key[0]}@{key[1]}",
                    )
                self._packs[key] = loaded
                directories[:] = []

    def _resolve(self, template_id, version):
        registered = self._packs.get((template_id, version))
        if registered is None:
            raise TemplateRegistryError(
                "TEMPLATE_NOT_FOUND", f"{template_id}@{version}",
            )
        current = _load_pack(registered.root, registered.directory)
        if (current.manifest.template_id != template_id
                or current.manifest.version != version
                or current.manifest_hash != registered.manifest_hash):
            raise TemplateRegistryError(
                "TEMPLATE_INTEGRITY_CHANGED", f"{template_id}@{version}",
            )
        return registered

    def list(self):
        return {
            "schema_version": "template-registry/v1",
            "packs": [
                pack.summary()
                for _, pack in sorted(self._packs.items())
            ],
        }

    def get(self, template_id, version):
        return self._resolve(template_id, version).detail()

    def freeze(self, references):
        normalized = []
        seen = set()
        for value in references or ():
            try:
                reference = (
                    value if isinstance(value, TemplatePackReference)
                    else TemplatePackReference.model_validate(value)
                )
            except ValidationError:
                raise TemplateRegistryError("TEMPLATE_REFERENCE_INVALID") from None
            key = (reference.template_id, reference.version)
            if key in seen:
                raise TemplateRegistryError("TEMPLATE_REFERENCE_DUPLICATE")
            seen.add(key)
            normalized.append(self._resolve(*key).reference())
        return normalized

    def bind(self, selections):
        """Resolve selections, validate binding slots and return frozen metadata."""
        normalized = []
        seen = set()
        for value in selections or ():
            try:
                selection = (
                    value if isinstance(value, TemplatePackSelection)
                    else TemplatePackSelection.model_validate(value)
                )
            except ValidationError:
                raise TemplateRegistryError("TEMPLATE_REFERENCE_INVALID") from None
            key = (selection.template_id, selection.version)
            if key in seen:
                raise TemplateRegistryError("TEMPLATE_REFERENCE_DUPLICATE")
            seen.add(key)
            pack = self._resolve(*key)
            if pack.manifest.schema_version == "template-pack/v1" and selection.variables:
                raise TemplateRegistryError("TEMPLATE_VALUE_INVALID")
            try:
                variables = (
                    validate_binding_values(
                        pack.manifest.variables, selection.variables,
                    )
                    if pack.manifest.schema_version == "template-pack/v2" else {}
                )
            except TemplateRenderError:
                raise TemplateRegistryError("TEMPLATE_VALUE_INVALID") from None
            reference = pack.reference()
            assets = {item["path"]: item for item in pack.assets}
            files = []
            for item in pack.manifest.files:
                source = item.source
                asset = assets.get(source) if source else None
                files.append({
                    "path": item.path.replace("\\", "/"),
                    "role": item.role,
                    "required": item.required,
                    **(
                        {
                            "source": source,
                            "sha256": asset["sha256"],
                            "size_bytes": asset["size_bytes"],
                            "template_ref": (
                                f"{reference['template_id']}@{reference['version']}"
                            ),
                        }
                        if asset is not None else {}
                    ),
                })
            documents = []
            for item in pack.manifest.documents:
                asset = assets[item.template]
                documents.append({
                    "path": item.path.replace("\\", "/"),
                    "source": item.template,
                    "role": item.role,
                    "sha256": asset["sha256"],
                    "size_bytes": asset["size_bytes"],
                    "template_ref": (
                        f"{reference['template_id']}@{reference['version']}"
                    ),
                })
            normalized.append({
                **reference,
                "schema_version": pack.manifest.schema_version,
                "variables": variables,
                "values_digest": "sha256:" + sha256(
                    _dump(variables).encode("utf-8"),
                ).hexdigest(),
                "variable_definitions": {
                    name: definition.model_dump(mode="json")
                    for name, definition in sorted(
                        pack.manifest.variables.items(),
                    )
                },
                "kind": list(pack.manifest.kind),
                "compatibility": pack.manifest.compatibility.model_dump(
                    mode="json",
                ),
                "workflow": pack.manifest.workflow.model_dump(mode="json"),
                "files": files,
                "documents": documents,
            })
        return normalized

    def read_asset(self, template_id, version, source):
        pack = self._resolve(template_id, version)
        relative = _safe_relative(source, field="asset")
        if relative not in {item["path"] for item in pack.assets}:
            raise TemplateRegistryError("TEMPLATE_ASSET_MISSING", relative)
        return _read(
            pack.root,
            (pack.directory / relative).relative_to(pack.root).as_posix(),
            max_bytes=MAX_PACK_BYTES,
        )


__all__ = [
    "LoadedPack",
    "MAX_MANIFEST_BYTES",
    "MAX_PACK_BYTES",
    "MAX_PACK_COUNT",
    "MAX_PACK_FILES",
    "TemplateRegistry",
    "TemplateRegistryError",
]
