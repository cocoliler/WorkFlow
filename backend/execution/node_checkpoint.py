"""Durable per-node candidate checkpoints for retry and deadline recovery."""

from __future__ import annotations

import base64
from hashlib import sha256
import json
import os
from pathlib import Path

from .runtime import ExecutionFailure


SCHEMA_VERSION = "node-checkpoint/v2"
LEGACY_SCHEMA_VERSION = "node-checkpoint/v1"
MAX_STATE_BYTES = 256 * 1024


class NodeCheckpoint:
    """A bounded, content-verified checkpoint owned by one logical node contract."""

    def __init__(self, root, key):
        if not isinstance(key, str) or len(key) != 64 or any(
            character not in "0123456789abcdef" for character in key
        ):
            raise ExecutionFailure("CHECKPOINT_KEY_INVALID")
        self.root = Path(root).resolve() / "node-checkpoints" / key
        self.objects = self.root.parent / "objects"
        self.key = key

    @property
    def path(self):
        return self.root / "state.json"

    def load(self):
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            raise ExecutionFailure("CHECKPOINT_UNAVAILABLE") from None
        if len(data) > MAX_STATE_BYTES:
            raise ExecutionFailure("CHECKPOINT_INVALID")
        try:
            state = json.loads(data)
        except (ValueError, RecursionError):
            raise ExecutionFailure("CHECKPOINT_INVALID") from None
        version = state.get("schema_version") if isinstance(state, dict) else None
        if (not isinstance(state, dict)
                or version not in {LEGACY_SCHEMA_VERSION, SCHEMA_VERSION}
                or state.get("checkpoint_key") != self.key
                or not isinstance(state.get("candidates"), dict)
                or not isinstance(state.get("bundles"), dict)
                or not isinstance(state.get("streams"), dict)):
            raise ExecutionFailure("CHECKPOINT_INVALID")
        if version == LEGACY_SCHEMA_VERSION:
            return state
        return self._hydrate(state)

    def raw(self):
        try:
            state = json.loads(self.path.read_bytes())
        except (OSError, ValueError, RecursionError):
            return None
        return state if isinstance(state, dict) else None

    def _object_path(self, digest):
        if (not isinstance(digest, str) or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)):
            raise ExecutionFailure("CHECKPOINT_INVALID")
        return self.objects / digest[:2] / digest

    def _write_object(self, data):
        digest = sha256(data).hexdigest()
        path = self._object_path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                if self._read_object(digest, len(data)) == data:
                    return {"sha256": digest, "size_bytes": len(data)}
            except ExecutionFailure:
                pass
        temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
        try:
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise ExecutionFailure("CHECKPOINT_UNAVAILABLE") from None
        return {"sha256": digest, "size_bytes": len(data)}

    def _read_object(self, digest, size_bytes):
        if type(size_bytes) is not int or not 0 < size_bytes <= 1024 * 1024:
            raise ExecutionFailure("CHECKPOINT_INVALID")
        path = self._object_path(digest)
        try:
            data = path.read_bytes()
        except OSError:
            raise ExecutionFailure("CHECKPOINT_UNAVAILABLE") from None
        if len(data) != size_bytes or sha256(data).hexdigest() != digest:
            raise ExecutionFailure("CHECKPOINT_INVALID")
        return data

    def _hydrate(self, state):
        candidates = {}
        for deliverable, row in state["candidates"].items():
            if not isinstance(row, dict) or not isinstance(row.get("artifact"), dict):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            reference = row.get("object")
            if not isinstance(reference, dict):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            data = self._read_object(reference.get("sha256"), reference.get("size_bytes"))
            artifact = row["artifact"]
            if (sha256(data).hexdigest() != artifact.get("sha256")
                    or len(data) != artifact.get("size_bytes")):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            candidates[deliverable] = {
                "artifact": artifact,
                "revision": row.get("revision"),
                "data": encode_bytes(data),
            }
        bundles = {}
        for deliverable, reference in state["bundles"].items():
            if not isinstance(reference, dict):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            data = self._read_object(reference.get("sha256"), reference.get("size_bytes"))
            try:
                files = json.loads(data)
            except (ValueError, UnicodeError, RecursionError):
                raise ExecutionFailure("CHECKPOINT_INVALID") from None
            if not isinstance(files, dict):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            bundles[deliverable] = files
        streams = {}
        for deliverable, reference in state["streams"].items():
            if not isinstance(reference, dict):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            data = self._read_object(reference.get("sha256"), reference.get("size_bytes"))
            try:
                streams[deliverable] = data.decode("utf-8")
            except UnicodeError:
                raise ExecutionFailure("CHECKPOINT_INVALID") from None
        return {
            "schema_version": SCHEMA_VERSION,
            "checkpoint_key": self.key,
            "candidates": candidates,
            "bundles": bundles,
            "streams": streams,
        }
        return state

    def save(self, state):
        candidates, bundles, streams = {}, {}, {}
        for deliverable, row in state.get("candidates", {}).items():
            if not isinstance(row, dict) or not isinstance(row.get("artifact"), dict):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            artifact = row["artifact"]
            data = decode_bytes(
                row.get("data"), artifact.get("size_bytes"), artifact.get("sha256"),
            )
            candidates[deliverable] = {
                "artifact": artifact,
                "revision": row.get("revision"),
                "object": self._write_object(data),
            }
        for deliverable, files in state.get("bundles", {}).items():
            try:
                data = json.dumps(
                    files, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")
            except (TypeError, ValueError, UnicodeError, RecursionError):
                raise ExecutionFailure("CHECKPOINT_INVALID") from None
            bundles[deliverable] = self._write_object(data)
        for deliverable, content in state.get("streams", {}).items():
            if not isinstance(content, str):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            streams[deliverable] = self._write_object(content.encode("utf-8"))
        payload = {
            "schema_version": SCHEMA_VERSION,
            "checkpoint_key": self.key,
            "candidates": candidates,
            "bundles": bundles,
            "streams": streams,
        }
        try:
            data = json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise ExecutionFailure("CHECKPOINT_INVALID") from None
        if len(data) > MAX_STATE_BYTES:
            raise ExecutionFailure("CHECKPOINT_LIMIT_EXCEEDED")
        try:
            root = self.root.resolve()
            cache_root = self.root.parents[1].resolve()
            if not root.is_relative_to(cache_root):
                raise ExecutionFailure("CHECKPOINT_INVALID")
            root.mkdir(parents=True, exist_ok=True)
            temporary = root / f"state.{os.getpid()}.tmp"
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except ExecutionFailure:
            raise
        except OSError:
            raise ExecutionFailure("CHECKPOINT_UNAVAILABLE") from None


def encode_bytes(data):
    return base64.b64encode(data).decode("ascii")


def decode_bytes(value, expected_size, expected_sha256):
    if (not isinstance(value, str) or type(expected_size) is not int
            or not 0 < expected_size <= 1024 * 1024
            or not isinstance(expected_sha256, str) or len(expected_sha256) != 64):
        raise ExecutionFailure("CHECKPOINT_INVALID")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ExecutionFailure("CHECKPOINT_INVALID") from None
    if len(data) != expected_size or sha256(data).hexdigest() != expected_sha256:
        raise ExecutionFailure("CHECKPOINT_INVALID")
    return data


def cleanup(root):
    """Remove node checkpoints once the whole run has reached final success."""
    target = Path(root).resolve() / "node-checkpoints"
    try:
        if target.exists():
            # The directory contains only host-derived checkpoint files.
            for child in sorted(target.rglob("*"), reverse=True):
                if child.is_file():
                    child.unlink(missing_ok=True)
                elif child.is_dir():
                    child.rmdir()
            target.rmdir()
    except OSError:
        # Checkpoint cleanup cannot change an already verified run result.
        pass


__all__ = [
    "MAX_STATE_BYTES",
    "NodeCheckpoint",
    "SCHEMA_VERSION",
    "cleanup",
    "decode_bytes",
    "encode_bytes",
]
