"""在组装目录内独立执行语法检查、单元测试与入口自检。

判定权在宿主：模型写没写对不看自述，只看真实退出码与输出尾部。
"""

from pathlib import Path
import subprocess
from time import monotonic
from zipfile import ZipFile

from .delivery_process import _limited_process, registered_interpreter
from .runtime import ExecutionFailure


MAX_TAIL = 2000
_TEST_PATTERN = "*test*.py"
_ENTRY_NAMES = ("demo.py", "self_check.py", "main.py")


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
    plan = [{"case_id": "compile", "argv": [python, "-m", "compileall", "-q", "."], "timeout": 30}]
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
    return plan


def run(directory):
    """执行全部检查并返回逐项结果；不抛异常，失败交给调用方判定。"""
    results = []
    for item in checks(directory):
        if "argv" in item:
            outcome = _execute(directory, item["argv"], item["timeout"])
        else:
            outcome = {key: item[key] for key in ("status", "exit_code", "duration_ms", "stdout_tail", "stderr_tail")}
        results.append({"case_id": item["case_id"], **outcome})
    return results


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


def cold_run(archive_path, directory):
    """交付包复验：在解包后的干净目录重跑同一组检查，含冻结的独立测试。"""
    root = extract(archive_path, directory)
    results = [{"case_id": "cold:" + item["case_id"],
                **{key: item[key] for key in ("status", "exit_code", "duration_ms", "stdout_tail", "stderr_tail")}}
               for item in run(root)]
    python = str(registered_interpreter())
    # 子目录里的测试（如 tests/test_*.py）不会被根目录的 *test*.py 发现；冷复验也要覆盖。
    directories = sorted({
        path.parent.relative_to(root) for path in root.rglob("*test*.py")
        if path.is_file() and path.relative_to(root).parts[0] != "verification"
    }, key=lambda value: (len(value.parts), str(value)))
    for relative in directories:
        if str(relative) == ".":
            continue
        outcome = _execute(root, [python, "-m", "unittest", "discover", "-s", str(relative), "-p", "*test*.py"], 120)
        results.append({"case_id": f"cold:unittest:{relative.as_posix()}", **outcome})
    if any(path.is_file() for path in (root / "verification").glob("test_*.py")):
        outcome = _execute(root, [python, "-m", "unittest", "discover", "-s", "verification",
                                  "-p", "test_*.py"], 120)
        results.append({"case_id": "cold:agent", **outcome})
    return results
