"""Durable per-node candidate checkpoints for retry and deadline recovery."""

from __future__ import annotations

import base64
from hashlib import sha256
import json
import os
from pathlib import Path

from .runtime import ExecutionFailure


SCHEMA_VERSION = "node-checkpoint/v1"
MAX_STATE_BYTES = 2 * 1024 * 1024


class NodeCheckpoint:
    """A bounded, content-verified checkpoint owned by one logical node contract."""

    def __init__(self, root, key):
        if not isinstance(key, str) or len(key) != 64 or any(
            character not in "0123456789abcdef" for character in key
        ):
            raise ExecutionFailure("CHECKPOINT_KEY_INVALID")
        self.root = Path(root).resolve() / "node-checkpoints" / key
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
        if (not isinstance(state, dict) or state.get("schema_version") != SCHEMA_VERSION
                or state.get("checkpoint_key") != self.key
                or not isinstance(state.get("candidates"), dict)
                or not isinstance(state.get("bundles"), dict)
                or not isinstance(state.get("streams"), dict)):
            raise ExecutionFailure("CHECKPOINT_INVALID")
        return state

    def save(self, state):
        payload = {
            "schema_version": SCHEMA_VERSION,
            "checkpoint_key": self.key,
            "candidates": state.get("candidates", {}),
            "bundles": state.get("bundles", {}),
            "streams": state.get("streams", {}),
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
