"""启动登记的本地验证程序，隔离环境并限制退出时间和进程资源。"""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from time import monotonic

from .runtime import ExecutionFailure, _io_path


MAX_OUTPUT = 64 * 1024
RUN_TIMEOUT = 8
MEMORY_LIMIT = 192 * 1024 * 1024


def _environment(workspace):
    result = {"PYTHONIOENCODING": "utf-8", "TEMP": str(workspace), "TMP": str(workspace), "TMPDIR": str(workspace)}
    if os.name == "nt":
        result["SystemRoot"] = os.environ["SystemRoot"]
    return result


@contextmanager
def _limited_process(workspace, argv):
    flags = 0x00000004 if os.name == "nt" else 0  # CREATE_SUSPENDED：先安装作业限制，再启动。
    with subprocess.Popen(argv, cwd=_io_path(workspace), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, env=_environment(workspace), shell=False, creationflags=flags,
                          start_new_session=(os.name != "nt")) as process:
        close_job = None
        try:
            if os.name == "nt":
                close_job = _attach_job(process)
            yield process
        finally:
            if close_job is not None:
                close_job()
            if process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                raise ExecutionFailure("PROCESS_EXIT_UNCONFIRMED") from None


def _attach_job(process):
    """Windows 作业对象限制进程数量、内存与退出时清理。它不提供文件或网络沙箱。"""
    import ctypes as c
    from ctypes import wintypes as w

    class Limits(c.Structure):
        _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                    ("min_working", c.c_size_t), ("max_working", c.c_size_t), ("process_count", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Extended(c.Structure):
        _fields_ = [("basic", Limits), ("io", c.c_uint64 * 6), ("process_memory", c.c_size_t),
                    ("job_memory", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, w.INT, c.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    resume = c.WinDLL("ntdll").NtResumeProcess
    resume.argtypes = [w.HANDLE]
    resume.restype = c.c_long
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ExecutionFailure("PROCESS_ISOLATION_UNAVAILABLE")
    limits = Extended()
    limits.basic.flags = 0x00000008 | 0x00000100 | 0x00002000
    limits.basic.process_count = 1
    limits.process_memory = MEMORY_LIMIT
    if not (kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(process._handle)) and resume(int(process._handle)) == 0):
        kernel.CloseHandle(job)
        raise ExecutionFailure("PROCESS_ISOLATION_UNAVAILABLE")
    return lambda: kernel.CloseHandle(job)


def registered_interpreter():
    return (Path(sys.base_prefix) / "python.exe" if os.name == "nt" else Path(sys.executable)).resolve(strict=True)


def run(workspace: Path, mode, *, cancelled):
    if mode not in {"--check", "--smoke"}:
        raise ExecutionFailure("TOOL_CALL_DENIED")
    # Windows venv 的 python.exe 是转发器，会创建第二个进程。直接使用同一解释器的安装版。
    argv = [str(registered_interpreter()), "-I", "-S", "-B", str(_io_path(workspace / "app.pyz")), mode]
    argv.append(str(_io_path(workspace / "verification-cases.json")))
    started = monotonic()
    output = []
    try:
        with _limited_process(workspace, argv) as process:
            collector = Thread(target=lambda: output.append(process.stdout.read(MAX_OUTPUT + 1)), daemon=True)
            collector.start()
            try:
                while process.poll() is None:
                    if cancelled():
                        raise ExecutionFailure("EXECUTION_CANCELED")
                    collector.join(timeout=.03)
                    if output and len(output[0]) > MAX_OUTPUT:
                        raise ExecutionFailure("PROCESS_OUTPUT_LIMIT")
                    if monotonic() - started > RUN_TIMEOUT:
                        raise ExecutionFailure("PROCESS_TIMEOUT")
                collector.join(timeout=1)
                if collector.is_alive() or not output or len(output[0]) > MAX_OUTPUT:
                    raise ExecutionFailure("PROCESS_OUTPUT_LIMIT")
                return process.returncode, output[0], round((monotonic() - started) * 1000)
            finally:
                if collector.is_alive() and process.poll() is None:
                    process.kill()
                    collector.join(timeout=1)
    except OSError:
        raise ExecutionFailure("PROCESS_START_FAILED") from None
