"""在组装目录内独立执行语法检查、单元测试与入口自检。

判定权在宿主：模型写没写对不看自述，只看真实退出码与输出尾部。
"""

from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic
from zipfile import ZipFile
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import browser_gate, canonical_vectors
from .delivery_process import _limited_process, registered_interpreter
from .runtime import ExecutionFailure


MAX_TAIL = 2000
_TEST_PATTERN = "*test*.py"
_ENTRY_NAMES = ("demo.py", "self_check.py", "main.py")


def is_browser_check(case_id):
    """Recognize legacy browser cases, named profiles and cold replay prefixes."""
    return "browser" in str(case_id).split(":")


@lru_cache(maxsize=1)
def runtime_fingerprint():
    node = shutil.which("node")
    node_version = None
    if node:
        try:
            completed = subprocess.run(
                [node, "--version"], capture_output=True, text=True, timeout=3,
                check=False, shell=False,
            )
            if completed.returncode == 0:
                node_version = completed.stdout.strip()[:64]
        except (OSError, subprocess.TimeoutExpired):
            node_version = None
    return {
        "python": sys.version,
        "python_executable": str(registered_interpreter()),
        "node": node,
        "node_version": node_version,
        "browser": browser_gate.runtime_fingerprint(),
    }


def _tail(data):
    return data.decode("utf-8", errors="replace").strip()[-MAX_TAIL:]


def entry_file(directory):
    """入口脚本：优先固定名，其次任意 *demo*.py。"""
    root = Path(directory)
    for name in _ENTRY_NAMES:
        if (root / name).is_file():
            return name
    return next((path.name for path in sorted(root.glob("*demo*.py")) if path.is_file()), None)


def _skipped(case_id, reason):
    return {"case_id": case_id, "status": "NOT_RUN", "exit_code": None, "duration_ms": 0,
            "stdout_tail": "", "stderr_tail": reason}


def _execute(directory, argv, timeout):
    started = monotonic()
    try:
        with _limited_process(directory, argv) as process:
            try:
                out, err = process.communicate(timeout=timeout)
                code = process.returncode
            except subprocess.TimeoutExpired:
                process.kill()
                out, err = process.communicate()
                code = None
    except ExecutionFailure as error:
        return {"status": "FAIL", "exit_code": None, "duration_ms": round((monotonic() - started) * 1000),
                "stdout_tail": "", "stderr_tail": error.code}
    except OSError:
        return {"status": "FAIL", "exit_code": None, "duration_ms": round((monotonic() - started) * 1000),
                "stdout_tail": "", "stderr_tail": "PROCESS_START_FAILED"}
    passed = code == 0
    return {"status": "PASS" if passed else "FAIL", "exit_code": code,
            "duration_ms": round((monotonic() - started) * 1000),
            "stdout_tail": _tail(out), "stderr_tail": _tail(err)}


def checks(directory):
    """固定的检查序列：语法 → 测试 → 入口。缺少测试或入口时明确记为未执行。"""
    root = Path(directory)
    python = str(registered_interpreter())
    plan = []
    python_files = any(
        path.is_file() and path.suffix.casefold() == ".py"
        for path in root.rglob("*")
        if "__pycache__" not in path.parts
    )
    if python_files:
        plan.append({"case_id": "compile", "argv": [python, "-m", "compileall", "-q", "."], "timeout": 30})
        if any(path.is_file() for path in root.glob(_TEST_PATTERN)):
            plan.append({"case_id": "unittest",
                         "argv": [python, "-m", "unittest", "discover", "-s", ".", "-p", _TEST_PATTERN],
                         "timeout": 120})
        else:
            plan.append(_skipped("unittest", "NO_TEST_FILES"))
        name = entry_file(root)
        if name is None:
            plan.append(_skipped("entry", "NO_ENTRY_FILE"))
        else:
            plan.append({"case_id": "entry", "argv": [python, name], "timeout": 60})
    node = shutil.which("node")
    javascript = sorted(
        path for path in root.rglob("*")
        if path.is_file() and path.suffix.casefold() in {".js", ".mjs", ".cjs"}
        and "node_modules" not in path.parts
    )
    javascript_tests = [
        path for path in javascript
        if ".test." in path.name.casefold() or ".spec." in path.name.casefold()
    ]
    if javascript:
        if node is None:
            plan.append(_skipped("node-syntax", "NODE_UNAVAILABLE"))
            plan.append(_skipped("node-test", "NODE_UNAVAILABLE"))
        else:
            plan.append({"case_id": "node-syntax", "node_check": javascript, "node": node, "timeout": 30})
            if javascript_tests:
                plan.append({
                    "case_id": "node-test",
                    "argv": [
                        node, "--test", "--test-isolation=none",
                        *[path.relative_to(root).as_posix() for path in javascript_tests],
                    ],
                    "timeout": 120,
                })
            else:
                plan.append(_skipped("node-test", "NO_NODE_TEST_FILES"))
    return plan


def run(directory, profile=None, canonical=None, browsers=None):
    """执行全部检查并返回逐项结果；不抛异常，失败交给调用方判定。"""
    plan = checks(directory)

    def run_plan(item):
        if "node_check" in item:
            outcome = _node_syntax(
                Path(directory), item["node"], item["node_check"], item["timeout"],
            )
        elif "argv" in item:
            outcome = _execute(directory, item["argv"], item["timeout"])
        else:
            outcome = {key: item[key] for key in ("status", "exit_code", "duration_ms", "stdout_tail", "stderr_tail")}
        if (canonical and item["case_id"] == "node-test"
                and outcome["status"] == "NOT_RUN"
                and outcome["stderr_tail"] == "NO_NODE_TEST_FILES"):
            return None
        return {"case_id": item["case_id"], **outcome}

    jobs = [(index, (lambda value=item: run_plan(value)))
            for index, item in enumerate(plan)]
    next_index = len(jobs)
    if canonical:
        jobs.append((
            next_index,
            lambda: canonical_vectors.run(directory, canonical),
        ))
        next_index += 1
    if browsers:
        jobs.append((
            next_index,
            lambda: browser_gate.run_bindings(directory, browsers),
        ))
    elif (Path(directory) / "index.html").is_file():
        jobs.append((
            next_index,
            lambda: [browser_gate.run(directory, profile)],
        ))
    collected = {}
    if jobs:
        with ThreadPoolExecutor(
            max_workers=min(4, len(jobs)), thread_name_prefix="host-verify",
        ) as pool:
            futures = {
                pool.submit(function): index
                for index, function in jobs
            }
            for future in as_completed(futures):
                collected[futures[future]] = future.result()
    results = []
    for index in sorted(collected):
        value = collected[index]
        if isinstance(value, list):
            results.extend(value)
        elif value is not None:
            results.append(value)
    return results


def _node_syntax(root, node, paths, timeout):
    """Run node --check for every source, stopping at the first invalid file."""
    combined_out, combined_err = [], []
    total_ms = 0
    for path in paths:
        outcome = _execute(
            root, [node, "--check", path.relative_to(root).as_posix()], timeout,
        )
        total_ms += outcome["duration_ms"]
        if outcome["stdout_tail"]:
            combined_out.append(outcome["stdout_tail"])
        if outcome["stderr_tail"]:
            combined_err.append(outcome["stderr_tail"])
        if outcome["status"] != "PASS":
            return {
                **outcome,
                "duration_ms": total_ms,
                "stdout_tail": "\n".join(combined_out)[-MAX_TAIL:],
                "stderr_tail": "\n".join(combined_err)[-MAX_TAIL:],
            }
    return {
        "status": "PASS",
        "exit_code": 0,
        "duration_ms": total_ms,
        "stdout_tail": "\n".join(combined_out)[-MAX_TAIL:],
        "stderr_tail": "\n".join(combined_err)[-MAX_TAIL:],
    }


def cleanup(directory):
    """移除解释器生成的缓存，避免进入交付压缩包。"""
    for cache in Path(directory).rglob("__pycache__"):
        for child in sorted(cache.iterdir(), reverse=True):
            child.unlink(missing_ok=True)
        cache.rmdir()


def extract(archive_path, directory):
    """把交付包解到干净目录；任何越界条目都拒绝。"""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    base = root.resolve()
    with ZipFile(archive_path) as archive:
        for name in archive.namelist():
            if not (root / name).resolve().is_relative_to(base):
                raise ExecutionFailure("ASSEMBLY_PATH_INVALID")
        archive.extractall(root)
    return root


def cold_run(archive_path, directory, profile=None, canonical=None, browsers=None):
    """交付包复验：在解包后的干净目录重跑同一组检查，含冻结的独立测试。"""
    root = extract(archive_path, directory)
    results = [{"case_id": "cold:" + item["case_id"],
                **{key: item[key] for key in ("status", "exit_code", "duration_ms", "stdout_tail", "stderr_tail")}}
               for item in run(root, profile, canonical, browsers)]
    if any(path.is_file() for path in (root / "verification").glob("test_*.py")):
        outcome = _execute(root, [str(registered_interpreter()), "-m", "unittest", "discover", "-s", "verification",
                                  "-p", "test_*.py"], 120)
        results.append({"case_id": "cold:agent", **outcome})
    return results
