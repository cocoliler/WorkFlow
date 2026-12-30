"""Host-owned delivery policies for one-click WorkFlow delivery."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import PurePosixPath

from .runtime import ExecutionFailure


SCHEMA_VERSION = "delivery-policy/v1"
_STATIC_WEB = {
    "schema_version": SCHEMA_VERSION,
    "profile_id": "static-web/v1",
    "description": "静态 Web 目录、浏览器门禁、自动 Release 与只读本机预览。",
    "runner": "static-web",
    "auto_release": True,
    "preview": {
        "profile_id": "static-http/v1",
        "protocol": "http",
        "bind_host": "127.0.0.1",
        "port_policy": "ephemeral",
    },
    "verification_profile_refs": [
        "verification/browser-baseline@1.1.0",
        "verification/node-test@1.0.0",
    ],
    "reserved_paths": ["acceptance-report.json"],
}
BUILTIN_POLICIES = {"static-web/v1": _STATIC_WEB}


def _digest(value):
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + sha256(encoded).hexdigest()


def definitions():
    return [
        {
            **deepcopy(definition),
            "definition_hash": _digest(definition),
        }
        for _, definition in sorted(BUILTIN_POLICIES.items())
    ]


def resolve(references, ir, *, entry_path=None):
    """Freeze one delivery policy against the compiled artifact tree."""
    normalized = []
    for reference in references or ():
        if not isinstance(reference, str) or reference not in BUILTIN_POLICIES:
            raise ExecutionFailure("DELIVERY_POLICY_INVALID")
        if reference not in normalized:
            normalized.append(reference)
    if len(normalized) != 1:
        raise ExecutionFailure(
            "DELIVERY_POLICY_INVALID" if len(normalized) > 1
            else "DELIVERY_POLICY_REQUIRED"
        )
    profile_id = normalized[0]
    definition = BUILTIN_POLICIES[profile_id]
    targets = {
        str(port.get("target_path") or "").replace("\\", "/").casefold(): (
            str(port.get("target_path") or "").replace("\\", "/")
        )
        for node in ir.get("nodes", ())
        for port in node.get("output_ports", ())
        if port.get("target_path")
    }
    if entry_path is None:
        entry_path = targets.get("index.html") or (
            next(
                (path for key, path in sorted(targets.items())
                 if key.endswith((".html", ".htm"))),
                None,
            )
        )
    if not isinstance(entry_path, str):
        raise ExecutionFailure("DELIVERY_ENTRY_MISSING")
    normalized_entry = entry_path.replace("\\", "/")
    if normalized_entry.casefold() not in targets:
        raise ExecutionFailure("DELIVERY_ENTRY_MISSING")
    if not normalized_entry.casefold().endswith((".html", ".htm")):
        raise ExecutionFailure("DELIVERY_ENTRY_INVALID")
    reserved = {
        path.casefold() for path in definition.get("reserved_paths", ())
    }
    if any(path in reserved for path in targets):
        raise ExecutionFailure("DELIVERY_PATH_RESERVED")
    parent = PurePosixPath(normalized_entry).parent.as_posix()
    return {
        **deepcopy(definition),
        "definition_hash": _digest(definition),
        "entry_path": normalized_entry,
        "runnable_root": "." if parent in {"", "."} else parent,
    }


__all__ = ["BUILTIN_POLICIES", "SCHEMA_VERSION", "definitions", "resolve"]
