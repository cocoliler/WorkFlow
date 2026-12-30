"""Immutable, host-owned executable verification Profile Packs."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from typing import Literal

from pydantic import Field, JsonValue, ValidationError, model_validator

from backend.platform.contracts import Contract
from .browser_gate import validate_profile
from .runtime import ExecutionFailure


SCHEMA_VERSION = "verification-profile-pack/v1"
MAX_PROFILE_BYTES = 64 * 1024
MAX_PROFILE_PACKS = 128
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*){0,3}$")
_VERSION = re.compile(
    r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$",
)


class ProfilePackError(ValueError):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


class VerificationProfileReference(Contract):
    profile_id: str = Field(min_length=1, max_length=120, pattern=_ID.pattern)
    version: str = Field(min_length=5, max_length=64, pattern=_VERSION.pattern)


class VerificationProfilePack(Contract):
    schema_version: Literal["verification-profile-pack/v1"]
    profile_id: str = Field(min_length=1, max_length=120, pattern=_ID.pattern)
    version: str = Field(min_length=5, max_length=64, pattern=_VERSION.pattern)
    description: str = Field(min_length=1, max_length=500)
    runner: Literal["browser", "canonical", "command"] = "browser"
    target_extensions: list[str] = Field(min_length=1, max_length=8)
    browser: dict[str, JsonValue] | None = None
    canonical: dict[str, JsonValue] | None = None
    command: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def validate_runner(self):
        if self.runner == "browser" and self.browser is None:
            raise ValueError("browser runner requires browser definition")
        if self.runner == "canonical" and self.canonical is None:
            raise ValueError("canonical runner requires canonical definition")
        if self.runner == "command" and self.command is None:
            raise ValueError("command runner requires command definition")
        if self.runner == "browser" and self.canonical is not None:
            raise ValueError("browser runner cannot contain canonical definition")
        if self.runner == "canonical" and self.browser is not None:
            raise ValueError("canonical runner cannot contain browser definition")
        if self.runner != "command" and self.command is not None:
            raise ValueError("only command runner may contain command definition")
        if self.runner == "command" and (
            self.browser is not None or self.canonical is not None
        ):
            raise ValueError("command runner cannot contain another runner definition")
        return self


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _reparse(info):
    return bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _load(path):
    try:
        siblings = list(path.parent.iterdir())
        if any(item != path for item in siblings):
            raise ProfilePackError("PROFILE_PACK_INVALID")
        info = path.lstat()
        if (path.is_symlink() or _reparse(info) or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or info.st_size > MAX_PROFILE_BYTES):
            raise ProfilePackError("PROFILE_PACK_INVALID")
        data = path.read_bytes()
        value = json.loads(data.decode("utf-8"))
        manifest = VerificationProfilePack.model_validate(value)
    except ProfilePackError:
        raise
    except (OSError, UnicodeError, ValueError, ValidationError, json.JSONDecodeError):
        raise ProfilePackError("PROFILE_PACK_INVALID") from None
    for suffix in manifest.target_extensions:
        if (not suffix.startswith(".") or Path("x" + suffix).suffix != suffix
                or len(suffix) > 16):
            raise ProfilePackError("PROFILE_PACK_INVALID")
    if manifest.runner == "browser" and not isinstance(
        manifest.browser.get("steps", []), list,
    ):
        raise ProfilePackError("PROFILE_PACK_INVALID")
    if manifest.runner == "command":
        command = manifest.command
        if (
            command.get("operation") not in {"node-test", "python-unittest"}
            or type(command.get("timeout_ms")) is not int
            or not 1000 <= command["timeout_ms"] <= 120_000
            or not isinstance(command.get("patterns"), list)
            or not command["patterns"]
            or len(command["patterns"]) > 16
            or any(
                not isinstance(pattern, str)
                or not pattern
                or len(pattern) > 200
                or pattern.startswith("/")
                or ":" in pattern
                or any(part == ".." for part in pattern.replace("\\", "/").split("/"))
                for pattern in command["patterns"]
            )
        ):
            raise ProfilePackError("PROFILE_PACK_INVALID")
    manifest_hash = "sha256:" + sha256(data).hexdigest()
    return manifest, manifest_hash


class VerificationProfileRegistry:
    def __init__(self, roots):
        self.roots = tuple(Path(root).absolute() for root in roots)
        self._packs = {}
        count = 0
        for root in self.roots:
            try:
                info = root.lstat()
                if (root.is_symlink() or _reparse(info) or not stat.S_ISDIR(info.st_mode)):
                    raise ProfilePackError("PROFILE_PACK_LINK_DENIED")
            except OSError:
                raise ProfilePackError("PROFILE_PACK_UNAVAILABLE") from None
            for current, directories, files in os.walk(root, followlinks=False):
                current_path = Path(current)
                for name in [*directories, *files]:
                    candidate = current_path / name
                    try:
                        info = candidate.lstat()
                    except OSError:
                        raise ProfilePackError("PROFILE_PACK_UNAVAILABLE") from None
                    if candidate.is_symlink() or _reparse(info):
                        raise ProfilePackError("PROFILE_PACK_LINK_DENIED")
                if "profile.json" not in files:
                    continue
                count += 1
                if count > MAX_PROFILE_PACKS:
                    raise ProfilePackError("PROFILE_PACK_LIMIT_EXCEEDED")
                manifest, digest = _load(current_path / "profile.json")
                key = (manifest.profile_id, manifest.version)
                if key in self._packs:
                    raise ProfilePackError("PROFILE_PACK_DUPLICATE_VERSION")
                self._packs[key] = (current_path, manifest, digest)
                directories[:] = []

    def _resolve(self, profile_id, version):
        row = self._packs.get((profile_id, version))
        if row is None:
            raise ProfilePackError("PROFILE_PACK_NOT_FOUND")
        directory, manifest, expected = row
        current, digest = _load(directory / "profile.json")
        if (
            current.profile_id != profile_id or current.version != version
            or digest != expected
        ):
            raise ProfilePackError("PROFILE_PACK_INTEGRITY_CHANGED")
        return manifest, digest

    def list(self):
        return {
            "schema_version": "verification-profile-registry/v1",
            "profiles": [
                {
                    "profile_id": manifest.profile_id,
                    "version": manifest.version,
                    "manifest_hash": digest,
                    "description": manifest.description,
                    "runner": manifest.runner,
                    "target_extensions": manifest.target_extensions,
                    **({"browser": manifest.browser} if manifest.browser else {}),
                    **({"canonical": manifest.canonical} if manifest.canonical else {}),
                }
                for _, manifest, digest in sorted(self._packs.values(), key=lambda row: (
                    row[1].profile_id, row[1].version,
                ))
            ],
        }

    def latest(self, profile_id, runner=None):
        rows = [
            (version, manifest)
            for (identity, version), (_, manifest, _digest_value)
            in self._packs.items()
            if identity == profile_id and (
                runner is None or manifest.runner == runner
            )
        ]
        if not rows:
            raise ProfilePackError("PROFILE_PACK_NOT_FOUND")
        rows.sort(
            key=lambda row: (
                tuple(int(part) for part in row[0].split("-", 1)[0].split(".")[:3]),
                row[0],
            ),
            reverse=True,
        )
        version, _ = rows[0]
        return self.bind([{"profile_id": profile_id, "version": version}])[0]

    def bind(self, references):
        result = []
        seen = set()
        for value in references or ():
            if isinstance(value, str):
                try:
                    profile_id, version = value.rsplit("@", 1)
                    value = {"profile_id": profile_id, "version": version}
                except ValueError:
                    raise ProfilePackError("PROFILE_REFERENCE_INVALID") from None
            try:
                reference = (
                    value if isinstance(value, VerificationProfileReference)
                    else VerificationProfileReference.model_validate(value)
                )
            except ValidationError:
                raise ProfilePackError("PROFILE_REFERENCE_INVALID") from None
            key = (reference.profile_id, reference.version)
            if key in seen:
                raise ProfilePackError("PROFILE_REFERENCE_DUPLICATE")
            seen.add(key)
            manifest, digest = self._resolve(*key)
            if manifest.runner == "browser":
                try:
                    profile = validate_profile({
                        **manifest.browser,
                        "profile_id": manifest.profile_id,
                    })
                except ExecutionFailure:
                    raise ProfilePackError("PROFILE_PACK_INVALID") from None
            elif manifest.runner == "canonical":
                profile = dict(manifest.canonical)
            else:
                profile = dict(manifest.command)
            result.append({
                "profile_id": manifest.profile_id,
                "version": manifest.version,
                "manifest_hash": digest,
                "runner": manifest.runner,
                "target_extensions": manifest.target_extensions,
                "profile": profile,
            })
        return result


__all__ = [
    "ProfilePackError",
    "SCHEMA_VERSION",
    "VerificationProfilePack",
    "VerificationProfileReference",
    "VerificationProfileRegistry",
]
