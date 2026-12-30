"""Host-owned deterministic browser verification for assembled web entries."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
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
            )):
        raise ExecutionFailure("VERIFICATION_PROFILE_INVALID")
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

_SNAKE_INIT = r"""
(() => {
  window.__snakeTurns = [];
  window.__audioEvents = [];
  let coreValue;
  Object.defineProperty(window, "SnakeCore", {
    configurable: true,
    get() { return coreValue; },
    set(api) {
      const originalTurn = api.turn;
      coreValue = Object.freeze({
        ...api,
        turn(state, input) {
          const result = originalTurn(state, input);
          window.__snakeTurns.push({
            input: typeof input === "string" ? input.toLowerCase() : input?.name,
            ok: result.ok,
            reason: result.reason || null,
          });
          return result;
        },
      });
    },
  });
  function StubAudioContext() {
    this.currentTime = 0;
    this.destination = {};
    this.state = "running";
    this.createOscillator = () => ({
      type: "sine",
      frequency: {
        setValueAtTime() {},
        exponentialRampToValueAtTime() {},
      },
      connect() {},
      start() { window.__audioEvents.push("start"); },
      stop() {},
    });
    this.createGain = () => ({
      gain: {
        setValueAtTime() {},
        exponentialRampToValueAtTime() {},
      },
      connect() {},
    });
    this.resume = () => Promise.resolve();
  }
  window.AudioContext = StubAudioContext;
  window.webkitAudioContext = StubAudioContext;
})()
""".strip()

_SNAKE_WEB_PROFILE = {
    "profile_id": "snake-web-v1",
    "timeout_ms": 15_000,
    "console_errors": True,
    "external_requests": True,
    "responsive": True,
    "viewport": {"width": 1280, "height": 900},
    "init_scripts": [_SNAKE_INIT],
    "steps": [
        {
            "action": "waitFor",
            "expression": (
                "document.readyState === 'complete' && window.SnakeCore && "
                "['#game-canvas','#game-overlay','#overlay-action','#score-value',"
                "'#best-value','#length-value','#speed-value','#pause-button',"
                "'#restart-button','#sound-toggle'].every(s => document.querySelector(s))"
            ),
        },
        {
            "action": "expect",
            "expression": (
                "(() => { const e=document.querySelector('#game-overlay'); "
                "return !e.hidden && getComputedStyle(e).display !== 'none'; })()"
            ),
            "expect": True,
        },
        {"action": "click", "selector": "#overlay-action"},
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#status-label').textContent === '游戏进行中' && "
                "document.querySelector('#game-overlay').hidden && "
                "getComputedStyle(document.querySelector('#game-overlay')).display === 'none'"
            ),
        },
        {"action": "key", "key": "ArrowLeft", "code": "ArrowLeft"},
        {
            "action": "expect",
            "expression": (
                "(() => { const r=window.__snakeTurns.at(-1); "
                "return !!r && r.input==='left' && r.ok===false && r.reason==='cannot_reverse'; })()"
            ),
            "expect": True,
        },
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#score-value').textContent !== '00' && "
                "Number(document.querySelector('#length-value').textContent) >= 4 && "
                "window.__audioEvents.length > 0"
            ),
        },
        {
            "action": "expect",
            "expression": (
                "(() => { const text=document.querySelector('#game-canvas').getAttribute('aria-label'); "
                "return text.includes('当前得分 1') && text.includes('蛇身长度 4'); })()"
            ),
            "expect": True,
        },
        {"action": "click", "selector": "#pause-button"},
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#status-label').textContent === '游戏已暂停' && "
                "!document.querySelector('#game-overlay').hidden && "
                "getComputedStyle(document.querySelector('#game-overlay')).display !== 'none'"
            ),
        },
        {"action": "click", "selector": "#overlay-action"},
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#status-label').textContent === '游戏进行中' && "
                "document.querySelector('#game-overlay').hidden"
            ),
        },
        {"action": "click", "selector": "#restart-button"},
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#status-label').textContent === '游戏进行中' && "
                "document.querySelector('#score-value').textContent !== '00'"
            ),
        },
        {"action": "evaluate", "expression": "window.__snakeTurns = []"},
        {"action": "swipe", "selector": "#game-canvas", "dx": 23, "dy": 16},
        {"action": "swipe", "selector": "#game-canvas", "dx": 24, "dy": 16},
        {"action": "swipe", "selector": "#game-canvas", "dx": 17, "dy": 24},
        {
            "action": "expect",
            "expression": (
                "window.__snakeTurns.map(row => row.input + ':' + String(row.ok)).join(',')"
            ),
            "expect": "right:true,down:true",
        },
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#status-label').textContent === '本局结束' && "
                "document.querySelector('#best-value').textContent !== '00' && "
                "localStorage.getItem('snake-club-best') === '1'"
            ),
            "timeout_ms": 8_000,
        },
        {
            "action": "expect",
            "expression": (
                "document.querySelector('#overlay-action-label').textContent === '再来一局' && "
                "document.querySelector('#overlay-kicker').textContent === 'GAME OVER'"
            ),
            "expect": True,
        },
        {"action": "reload"},
        {
            "action": "waitFor",
            "expression": (
                "document.readyState === 'complete' && "
                "document.querySelector('#best-value').textContent === '01' && "
                "document.querySelector('#status-label').textContent === '等待开始'"
            ),
        },
        {"action": "click", "selector": "#sound-toggle"},
        {
            "action": "expect",
            "expression": (
                "document.querySelector('#sound-toggle').getAttribute('aria-pressed') === 'false' && "
                "document.querySelector('#sound-label').textContent === '音效 关' && "
                "localStorage.getItem('snake-club-sound') === '0'"
            ),
            "expect": True,
        },
        {"action": "reload"},
        {
            "action": "waitFor",
            "expression": (
                "document.readyState === 'complete' && "
                "document.querySelector('#sound-toggle').getAttribute('aria-pressed') === 'false' && "
                "document.querySelector('#sound-label').textContent === '音效 关'"
            ),
        },
        {"action": "evaluate", "expression": "window.__audioEvents = []"},
        {"action": "click", "selector": "#restart-button"},
        {
            "action": "waitFor",
            "expression": (
                "document.querySelector('#status-label').textContent === '游戏进行中' && "
                "document.querySelector('#score-value').textContent !== '00' && "
                "window.__audioEvents.length === 0"
            ),
        },
    ],
}

BUILTIN_PROFILES = {
    _SNAKE_WEB_PROFILE["profile_id"]: _SNAKE_WEB_PROFILE,
}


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


def validate_bindings(values):
    if values in (None, []):
        return []
    if not isinstance(values, list) or len(values) > 4:
        raise ExecutionFailure("BROWSER_PROFILE_BINDING_INVALID")
    result, seen = [], set()
    for row in values:
        if not isinstance(row, dict) or set(row) - {"profile_id", "entry_path"}:
            raise ExecutionFailure("BROWSER_PROFILE_BINDING_INVALID")
        profile_id = row.get("profile_id")
        entry = str(row.get("entry_path", "index.html")).replace("\\", "/")
        if (profile_id not in BUILTIN_PROFILES or profile_id in seen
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
    result = None
    attempts = 0
    try:
        for attempts in range(1, 3):
            try:
                with _limited_process(
                    workspace, [node, str(script), browser, profile_name, entry_path],
                    process_count=24, memory_limit=768 * 1024 * 1024,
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
            stdout = out.decode("utf-8", errors="replace").strip()[-2000:]
            stderr = err.decode("utf-8", errors="replace").strip()[-2000:]
            result = {
                "case_id": "browser",
                "status": "PASS" if code == 0 else "FAIL",
                "exit_code": code,
                "duration_ms": round((monotonic() - started) * 1000),
                "stdout_tail": stdout,
                "stderr_tail": stderr,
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
    }


def _failure(code, duration_ms):
    return {
        "case_id": "browser", "status": "FAIL", "exit_code": None,
        "duration_ms": duration_ms, "stdout_tail": "", "stderr_tail": code,
    }


__all__ = [
    "BUILTIN_PROFILES",
    "executable",
    "metadata",
    "profiles",
    "run",
    "run_bindings",
    "runtime_fingerprint",
    "validate_bindings",
    "validate_profile",
]
