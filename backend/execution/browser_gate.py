"""Host-owned deterministic browser verification for assembled web entries."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
from time import monotonic, sleep

from .delivery_process import _limited_process
from .runtime import ExecutionFailure


MAX_STEPS = 32
MAX_PROFILE_BYTES = 32_768
MAX_TIMEOUT_MS = 30_000
_STARTUP_RETRY_MARKERS = (
    "browser did not expose a debugging endpoint",
    "browser did not create a page target",
    "cdp connect failed",
)
_ACTIONS = {
    "click", "evaluate", "expect", "input", "key", "pointer",
    "reload", "swipe", "viewport", "waitFor",
}


def executable():
    override = os.getenv("FLOWSTUDIO_BROWSER_EXECUTABLE", "").strip()
    candidates = [Path(override)] if override else []
    if os.name == "nt":
        for base in (os.getenv("PROGRAMFILES(X86)", ""), os.getenv("PROGRAMFILES", ""),
                     os.getenv("LOCALAPPDATA", "")):
            if base:
                candidates.extend((
                    Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                    Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe",
                ))
    else:
        candidates.extend((
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ))
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
    return next((str(path) for path in candidates if path.is_file()), None)


def runtime_fingerprint():
    executable_path = executable()
    node_path = shutil.which("node")
    result = {"browser": None, "node": node_path}
    if executable_path:
        try:
            info = Path(executable_path).stat()
            result["browser"] = {
                "path": executable_path,
                "size": info.st_size,
                "mtime_ns": info.st_mtime_ns,
            }
        except OSError:
            result["browser"] = {"path": executable_path}
    if node_path:
        try:
            stat_info = Path(node_path).stat()
            result["node_runtime"] = {
                "size": stat_info.st_size,
                "mtime_ns": stat_info.st_mtime_ns,
            }
        except OSError:
            result["node_runtime"] = None
    return result


def _bounded(value, limit, *, text=False):
    if text:
        return isinstance(value, str) and bool(value.strip()) and len(value) <= limit
    return type(value) is int and 0 < value <= limit


def validate_profile(profile):
    """Freeze the host-provided interaction steps into a bounded JSON document."""
    profile = {} if profile is None else profile
    if not isinstance(profile, dict):
        raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
    result = {
        "profile_id": profile.get("profile_id", "static-web/v1"),
        "timeout_ms": profile.get("timeout_ms", 15_000),
        "console_errors": profile.get("console_errors", True),
        "external_requests": profile.get("external_requests", True),
        "responsive": profile.get("responsive", True),
        "viewport": profile.get("viewport") or {"width": 1280, "height": 720},
        "init_scripts": profile.get("init_scripts", []),
        "steps": profile.get("steps", []),
        "baseline_checks": profile.get("baseline_checks", {}),
        "affected_paths": profile.get("affected_paths", []),
    }
    baseline_checks = result["baseline_checks"]
    baseline_keys = {
        "accessible_names", "hidden_elements", "focus_visible",
        "reduced_motion", "duplicate_ids",
    }
    if (not isinstance(result["profile_id"], str) or len(result["profile_id"]) > 64
            or not _bounded(result["timeout_ms"], MAX_TIMEOUT_MS)
            or any(type(result[key]) is not bool for key in (
                "console_errors", "external_requests", "responsive",
            ))
            or not isinstance(result["viewport"], dict)
            or not _bounded(result["viewport"].get("width"), 4096)
            or not _bounded(result["viewport"].get("height"), 4096)
            or not isinstance(result["steps"], list)
            or len(result["steps"]) > MAX_STEPS
            or not isinstance(result["init_scripts"], list)
            or len(result["init_scripts"]) > 4
            or any(
                not _bounded(script, 4000, text=True)
                for script in result["init_scripts"]
            )
            or not isinstance(baseline_checks, dict)
            or any(key not in baseline_keys for key in baseline_checks)
            or any(type(value) is not bool for value in baseline_checks.values())
            or not isinstance(result["affected_paths"], list)
            or len(result["affected_paths"]) > 16):
        raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
    normalized_paths = []
    for value in result["affected_paths"]:
        if (
            not _bounded(value, 200, text=True)
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
            or value.startswith(("/", "\\"))
            or ":" in value
            or "\\" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if value not in normalized_paths:
            normalized_paths.append(value)
    result["affected_paths"] = normalized_paths
    for step in result["steps"]:
        if (not isinstance(step, dict) or step.get("action") not in _ACTIONS
                or any(key not in _ALLOWED_STEP_KEYS[step["action"]] for key in step)):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        action = step["action"]
        if action in {"evaluate", "expect", "waitFor"} and not _bounded(step.get("expression"), 1000, text=True):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action in {"click", "input"} and not _bounded(step.get("selector"), 500, text=True):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action == "input" and not isinstance(step.get("value"), str):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action == "key" and not _bounded(step.get("key"), 32, text=True):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if "code" in step and not _bounded(step.get("code"), 32, text=True):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action == "viewport" and (
            not _bounded(step.get("width"), 4096) or not _bounded(step.get("height"), 4096)
        ):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action == "pointer" and any(
            type(step.get(key)) is not int or not 0 <= step[key] <= 4096
            for key in ("x1", "y1", "x2", "y2")
        ):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action == "swipe" and (
            not _bounded(step.get("selector"), 500, text=True)
            or any(
                type(step.get(key)) is not int or not -512 <= step[key] <= 512
                for key in ("dx", "dy")
            )
            or (step["dx"] == 0 and step["dy"] == 0)
        ):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action in {"waitFor", "reload"} and "timeout_ms" in step and not _bounded(
            step["timeout_ms"], MAX_TIMEOUT_MS,
        ):
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
        if action == "expect" and "expect" not in step:
            raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
    try:
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ExecutionFailure("VERIFICATION_PROFILE_INVALID") from None
    if len(encoded.encode("utf-8")) > MAX_PROFILE_BYTES:
        raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
    return result


_ALLOWED_STEP_KEYS = {
    "click": {"action", "selector"},
    "evaluate": {"action", "expression", "expect"},
    "expect": {"action", "expression", "expect"},
    "input": {"action", "selector", "value"},
    "key": {"action", "key", "code"},
    "pointer": {"action", "x1", "y1", "x2", "y2"},
    "reload": {"action", "timeout_ms"},
    "swipe": {"action", "selector", "dx", "dy"},
    "viewport": {"action", "width", "height"},
    "waitFor": {"action", "expression", "timeout_ms"},
}

BUILTIN_PROFILES = {}


def _profiles():
    from .compiler import digest

    return {
        profile_id: {
            **profile,
            "profile_hash": digest(profile),
        }
        for profile_id, profile in sorted(BUILTIN_PROFILES.items())
    }


def profiles():
    """Return host-owned browser profiles that bindings may select."""
    return {"schema_version": "browser-profiles/v1", "profiles": list(_profiles().values())}


def validate_bindings(values, known_profiles=None):
    if values in (None, []):
        return []
    if not isinstance(values, list) or len(values) > 4:
        raise ExecutionFailure("BROWSER_PROFILE_BINDING_INVALID")
    result, seen = [], set()
    known = set(BUILTIN_PROFILES if known_profiles is None else known_profiles)
    for row in values:
        if not isinstance(row, dict) or set(row) - {"profile_id", "entry_path"}:
            raise ExecutionFailure("BROWSER_PROFILE_BINDING_INVALID")
        profile_id = row.get("profile_id")
        entry = str(row.get("entry_path", "index.html")).replace("\\", "/")
        if (profile_id not in known or profile_id in seen
                or not entry or len(entry) > 200 or entry.startswith("/")
                or ":" in entry or any(part in {"", ".", ".."} for part in entry.split("/"))
                or not entry.casefold().endswith((".html", ".htm"))):
            raise ExecutionFailure("BROWSER_PROFILE_BINDING_INVALID")
        seen.add(profile_id)
        result.append({"profile_id": profile_id, "entry_path": entry})
    return result


def metadata(bindings):
    registry = _profiles()
    return [
        {
            "profile_id": binding["profile_id"],
            "profile_hash": registry[binding["profile_id"]]["profile_hash"],
            "entry_path": binding["entry_path"],
        }
        for binding in bindings
    ]


def run_bindings(workspace, bindings):
    results = []
    registry = BUILTIN_PROFILES
    for binding in validate_bindings(bindings):
        result = run(
            workspace, registry[binding["profile_id"]],
            entry_path=binding["entry_path"],
        )
        results.append({
            **result,
            "case_id": "browser:" + binding["profile_id"],
        })
    return results


def run_template_profiles(workspace, profiles):
    """Run frozen Profile Pack definitions without consulting a mutable registry."""
    results = []
    for row in profiles:
        result = run(
            workspace, row["profile"], entry_path=row["entry_path"],
        )
        results.append({
            **result,
            "case_id": row.get("case_id") or (
                "browser:" + row["profile_id"] + "@" + row["version"]
            ),
        })
    return results


def run(workspace, profile=None, *, entry_path="index.html"):
    """Run one local headless Chromium gate, retrying only startup failures."""
    normalized = validate_profile(profile)
    browser, node = executable(), shutil.which("node")
    if browser is None:
        return _skipped("BROWSER_UNAVAILABLE")
    if node is None:
        return _skipped("NODE_UNAVAILABLE")
    script = Path(__file__).with_name("browser_gate.mjs")
    profile_name = ".flowstudio-browser-profile.json"
    profile_path = Path(workspace) / profile_name
    try:
        profile_path.write_text(json.dumps(normalized, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return _failure("BROWSER_PROFILE_WRITE_FAILED", 0)
    started = monotonic()
    host_tmp = Path(tempfile.gettempdir()).resolve()
    result = None
    attempts = 0
    try:
        for attempts in range(1, 3):
            try:
                with _limited_process(
                    workspace, [node, str(script), browser, profile_name, entry_path],
                    process_count=24, memory_limit=768 * 1024 * 1024,
                    temp_dir=host_tmp,
                ) as process:
                    try:
                        out, err = process.communicate(timeout=60)
                        code = process.returncode
                    except subprocess.TimeoutExpired:
                        if os.name == "nt":
                            process.kill()
                        else:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        out, err = process.communicate()
                        code = None
            except ExecutionFailure as error:
                result = _failure(
                    error.code, round((monotonic() - started) * 1000),
                )
                break
            except OSError:
                result = _failure(
                    "BROWSER_PROCESS_FAILED", round((monotonic() - started) * 1000),
                )
                break
            stdout_text = out.decode("utf-8", errors="replace").strip()
            stdout = stdout_text[-2000:]
            stderr = err.decode("utf-8", errors="replace").strip()[-2000:]
            evidence = {}
            try:
                parsed = json.loads(stdout_text[-32000:]) if stdout_text else None
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                evidence = parsed
                failure = evidence.get("failure")
                if (
                    isinstance(failure, dict)
                    and failure.get("code") == "duplicate-id"
                    and not evidence.get("affected_paths")
                ):
                    evidence["affected_paths"] = [entry_path]
                if normalized["affected_paths"]:
                    evidence["affected_paths"] = sorted(set([
                        *evidence.get("affected_paths", []),
                        *normalized["affected_paths"],
                    ]))
            result = {
                "case_id": "browser",
                "status": (
                    "PASS"
                    if code == 0 and evidence.get("status", "PASS") == "PASS"
                    else "FAIL"
                ),
                "exit_code": code,
                "duration_ms": round((monotonic() - started) * 1000),
                "stdout_tail": stdout,
                "stderr_tail": stderr,
                "evidence": evidence,
            }
            if code == 0 or not any(marker in stderr for marker in _STARTUP_RETRY_MARKERS):
                break
            if attempts < 2:
                sleep(0.15)
    finally:
        profile_path.unlink(missing_ok=True)
    result["attempts"] = attempts
    return result


def _skipped(reason):
    return {
        "case_id": "browser", "status": "NOT_RUN", "exit_code": None,
        "duration_ms": 0, "stdout_tail": "", "stderr_tail": reason,
        "evidence": {},
    }


def _failure(code, duration_ms):
    return {
        "case_id": "browser", "status": "FAIL", "exit_code": None,
        "duration_ms": duration_ms, "stdout_tail": "", "stderr_tail": code,
        "evidence": {"failure": {"code": code.lower().replace("_", "-")}},
    }


__all__ = [
    "BUILTIN_PROFILES",
    "executable",
    "metadata",
    "profiles",
    "run",
    "run_bindings",
    "run_template_profiles",
    "runtime_fingerprint",
    "validate_bindings",
    "validate_profile",
]
