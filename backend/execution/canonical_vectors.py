"""Host-owned immutable canonical vectors that model-authored tests cannot edit."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess

from .compiler import digest
from .delivery_process import _limited_process
from .runtime import ExecutionFailure


SCHEMA_VERSION = "canonical-vectors/v1"
MAX_BINDINGS = 8
MAX_TARGET_PATH = 200

BUILTIN_PROFILES = {
    "snake-core-v1": {
        "schema_version": SCHEMA_VERSION,
        "profile_id": "snake-core-v1",
        "language": "javascript",
        "target_hint": "game-core.js",
        "cases": [
            {
                "id": "initial-state",
                "steps": [
                    {
                        "call": "createInitialState",
                        "save": "state",
                        "capture": "result",
                        "expect": {
                            "columns": 12,
                            "rows": 12,
                            "score": 0,
                            "status": "running",
                            "snake": [{"x": 3, "y": 6}, {"x": 2, "y": 6}, {"x": 1, "y": 6}],
                            "direction": {"x": 1, "y": 0, "name": "right"},
                            "food": {"x": 4, "y": 6},
                        },
                    },
                ],
            },
            {
                "id": "eat-grows-score-and-food",
                "steps": [
                    {"call": "createInitialState", "save": "state", "capture": "result"},
                    {
                        "call": "tick",
                        "args": ["$state"],
                        "save": "state",
                        "capture": "result.state",
                        "expect": {
                            "event": "ate",
                            "state": {"score": 1, "food": {"x": 0, "y": 0}},
                        },
                    },
                ],
            },
            {
                "id": "direct-reversal-rejected",
                "steps": [
                    {"call": "createInitialState", "save": "state", "capture": "result"},
                    {
                        "call": "turn",
                        "args": ["$state", "left"],
                        "capture": "result",
                        "expect": {"ok": False, "reason": "cannot_reverse"},
                    },
                ],
            },
            {
                "id": "queued-turn-applied-per-tick",
                "steps": [
                    {"call": "createInitialState", "save": "state", "capture": "result"},
                    {
                        "call": "turn", "args": ["$state", "up"],
                        "capture": "result", "expect": {"ok": True, "queued": True},
                    },
                    {
                        "call": "tick", "args": ["$state"],
                        "save": "state", "capture": "result.state",
                        "expect": {
                            "event": "moved",
                            "state": {
                                "direction": {"name": "up"},
                                "snake": [{"x": 3, "y": 5}, {"x": 3, "y": 6}, {"x": 2, "y": 6}],
                            },
                        },
                    },
                ],
            },
            {
                "id": "wall-boundary-collision",
                "steps": [
                    {"call": "createInitialState", "save": "state", "capture": "result"},
                    {
                        "set": "state.snake",
                        "value": [{"x": 11, "y": 6}, {"x": 10, "y": 6}, {"x": 9, "y": 6}],
                    },
                    {"set": "state.food", "value": {"x": 0, "y": 0}},
                    {
                        "call": "tick", "args": ["$state"],
                        "save": "state", "capture": "result.state",
                        "expect": {
                            "event": "collision",
                            "collision": "wall",
                            "state": {"status": "game_over", "collision": "wall"},
                        },
                    },
                ],
            },
            {
                "id": "self-collision",
                "steps": [
                    {"call": "createInitialState", "save": "state", "capture": "result"},
                    {
                        "set": "state.snake",
                        "value": [
                            {"x": 2, "y": 2}, {"x": 1, "y": 2}, {"x": 1, "y": 3},
                            {"x": 2, "y": 3}, {"x": 3, "y": 3},
                        ],
                    },
                    {"set": "state.direction", "value": {"x": 0, "y": 1, "name": "down"}},
                    {"set": "state.food", "value": {"x": 10, "y": 10}},
                    {
                        "call": "tick", "args": ["$state"],
                        "save": "state", "capture": "result.state",
                        "expect": {
                            "event": "collision",
                            "collision": "self",
                            "state": {"status": "game_over", "collision": "self"},
                        },
                    },
                ],
            },
            {
                "id": "reset-restores-initial",
                "steps": [
                    {"call": "createInitialState", "save": "state", "capture": "result"},
                    {"call": "tick", "args": ["$state"], "save": "state", "capture": "result.state"},
                    {"call": "turn", "args": ["$state", "up"], "capture": "result"},
                    {
                        "call": "resetState", "args": ["$state"],
                        "save": "state", "capture": "result",
                        "expect": {
                            "columns": 12, "rows": 12, "score": 0, "status": "running",
                            "snake": [{"x": 3, "y": 6}, {"x": 2, "y": 6}, {"x": 1, "y": 6}],
                            "food": {"x": 4, "y": 6},
                        },
                    },
                ],
            },
        ],
    },
}


def _profiles():
    return {
        profile_id: {
            **profile,
            "profile_hash": digest(profile),
        }
        for profile_id, profile in sorted(BUILTIN_PROFILES.items())
    }


def profiles():
    """Return the immutable built-in registry for APIs and diagnostics."""
    return {"schema_version": SCHEMA_VERSION, "profiles": list(_profiles().values())}


def validate_bindings(values):
    """Validate host-selected profiles and their model-artifact target paths."""
    if values in (None, []):
        return []
    if not isinstance(values, list) or len(values) > MAX_BINDINGS:
        raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
    result, pairs, seen_profiles = [], set(), set()
    for row in values:
        if not isinstance(row, dict) or set(row) - {"profile_id", "target_path"}:
            raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
        profile_id, target = row.get("profile_id"), row.get("target_path")
        if profile_id not in BUILTIN_PROFILES or not isinstance(target, str):
            raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
        if profile_id in seen_profiles:
            raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
        normalized = target.replace("\\", "/")
        if (not normalized or len(normalized) > MAX_TARGET_PATH
                or normalized.startswith("/") or ":" in normalized
                or any(part in {"", ".", ".."} for part in normalized.split("/"))
                or PurePosixPath(normalized).suffix.casefold() not in {".js", ".mjs", ".cjs"}
                or re.search(r"[\x00-\x1f\x7f]", normalized)):
            raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
        pair = (profile_id, normalized.casefold())
        if pair in pairs:
            raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
        pairs.add(pair)
        seen_profiles.add(profile_id)
        result.append({"profile_id": profile_id, "target_path": normalized})
    return result


def metadata(bindings):
    registry = _profiles()
    return [
        {
            "profile_id": binding["profile_id"],
            "profile_hash": registry[binding["profile_id"]]["profile_hash"],
            "target_path": binding["target_path"],
            "case_count": len(registry[binding["profile_id"]]["cases"]),
        }
        for binding in bindings
    ]


def run(workspace, bindings):
    """Execute every bound host profile inside the assembled workspace."""
    normalized = validate_bindings(bindings)
    if not normalized:
        return []
    node = shutil.which("node")
    if node is None:
        return [
            _result(binding, "NOT_RUN", error="NODE_UNAVAILABLE")
            for binding in normalized
        ]
    registry = _profiles()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "bindings": [
            {
                **binding,
                "profile": registry[binding["profile_id"]],
            }
            for binding in normalized
        ],
    }
    config_name = ".flowstudio-canonical-vectors.json"
    config_path = Path(workspace) / config_name
    try:
        config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        script = Path(__file__).with_name("canonical_vectors_runner.mjs")
        with _limited_process(
            workspace, [node, str(script), config_name],
            process_count=1, memory_limit=256 * 1024 * 1024,
        ) as process:
            out, err = process.communicate(timeout=30)
            code = process.returncode
    except (OSError, ExecutionFailure, subprocess.TimeoutExpired) as error:
        config_path.unlink(missing_ok=True)
        return [
            _result(
                binding, "FAIL",
                error=getattr(error, "code", "CANONICAL_VECTOR_TIMEOUT"
                              if isinstance(error, subprocess.TimeoutExpired)
                              else "CANONICAL_RUNNER_FAILED"),
            )
            for binding in normalized
        ]
    config_path.unlink(missing_ok=True)
    try:
        report = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeError):
        report = {"results": []}
    by_profile = {
        row.get("profile_id"): row
        for row in report.get("results", ())
        if isinstance(row, dict)
    }
    results = []
    for binding in normalized:
        row = by_profile.get(binding["profile_id"], {})
        results.append(_result(
            binding,
            "PASS" if code == 0 and row.get("status") == "PASS" else "FAIL",
            passed_cases=row.get("passed", 0),
            total_cases=row.get("total", len(registry[binding["profile_id"]]["cases"])),
            error=(row.get("error") or (err.decode("utf-8", errors="replace")[-1000:] if code else ""))[:1000],
        ))
    return results


def _result(binding, status, *, passed_cases=0, total_cases=0, error=""):
    return {
        "case_id": "canonical:" + binding["profile_id"],
        "status": status,
        "exit_code": 0 if status == "PASS" else 1 if status == "FAIL" else None,
        "duration_ms": 0,
        "stdout_tail": json.dumps({
            "profile_id": binding["profile_id"],
            "target_path": binding["target_path"],
            "passed": passed_cases,
            "total": total_cases,
        }, ensure_ascii=False, separators=(",", ":")),
        "stderr_tail": error,
    }


__all__ = [
    "BUILTIN_PROFILES",
    "MAX_BINDINGS",
    "SCHEMA_VERSION",
    "metadata",
    "profiles",
    "run",
    "validate_bindings",
]
