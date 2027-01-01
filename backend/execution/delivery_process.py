"""启动登记的本地验证程序，隔离环境并限制退出时间和进程资源。"""
from contextlib import contextmanager
import os
from pathlib import Path
from queue import Empty, Queue
import re
import signal
import subprocess
import sys
from threading import Thread
from time import monotonic

from .runtime import ExecutionFailure, _io_path
from .web_entry import PROGRESS_PREFIX


MAX_OUTPUT = 64 * 1024
MAX_PROGRESS_BYTES = 8 * 1024
MAX_PROGRESS_FRAMES = 24
RUN_TIMEOUT = 15
MEMORY_LIMIT = 192 * 1024 * 1024
_PROGRESS_PREFIX = PROGRESS_PREFIX.encode("ascii")
_PROGRESS_STAGES = {
    "--check": {
        b"suite-ready": ("已载入 {0} 个冻结测试用例", (16,)),
        b"case-pass": ("测试用例 {0}/{1} 通过", (16, 16)),
        b"case-fail": ("测试用例 {0}/{1} 失败", (16, 16)),
    },
    "--http-check": {
        b"suite-ready": ("已载入 {0} 个冻结测试用例（真实 HTTP 模式）", (16,)),
        b"case-pass": ("HTTP 接口用例 {0}/{1} 通过", (16, 16)),
        b"case-fail": ("HTTP 接口用例 {0}/{1} 失败", (16, 16)),
    },
    "--smoke": {
        b"http-ready": ("已启动本机 HTTP 测试服务", ()),
        b"http-health": ("GET /health 返回 200", ()),
        b"http-home": ("GET / 返回 200，操作表单可用", ()),
        b"http-step": ("POST /api/action 第 {0}/{1} 步通过", (8, 8)),
        b"state-written": ("已验证本地状态写入", ()),
    },
}


def _environment(workspace, temp_dir=None):
    temporary = str(temp_dir or workspace)
    result = {"PYTHONIOENCODING": "utf-8", "TEMP": temporary, "TMP": temporary, "TMPDIR": temporary}
    if os.name == "nt":
        result["SystemRoot"] = os.environ["SystemRoot"]
    return result


@contextmanager
def _limited_process(
    workspace, argv, *, process_count=1, memory_limit=MEMORY_LIMIT,
    temp_dir=None,
):
    flags = 0x00000004 if os.name == "nt" else 0  # CREATE_SUSPENDED：先安装作业限制，再启动。
    with subprocess.Popen(argv, cwd=_io_path(workspace), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=_environment(workspace, temp_dir), shell=False, creationflags=flags,
                          start_new_session=(os.name != "nt")) as process:
        close_job = None
        try:
            if os.name == "nt":
                close_job = _attach_job(process, process_count=process_count, memory_limit=memory_limit)
            yield process
        finally:
            if close_job is not None:
                close_job()
            if process.poll() is None:
                if os.name == "nt":
                    process.kill()
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                raise ExecutionFailure("PROCESS_EXIT_UNCONFIRMED") from None


def _attach_job(process, *, process_count=1, memory_limit=MEMORY_LIMIT):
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
    limits.basic.process_count = process_count
    limits.process_memory = memory_limit
    limits.job_memory = memory_limit * 2
    if not (kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(process._handle)) and resume(int(process._handle)) == 0):
        kernel.CloseHandle(job)
        raise ExecutionFailure("PROCESS_ISOLATION_UNAVAILABLE")
    return lambda: kernel.CloseHandle(job)


def registered_interpreter():
    return (Path(sys.base_prefix) / "python.exe" if os.name == "nt" else Path(sys.executable)).resolve(strict=True)


def _progress_frame(line, stages):
    # 仅解析完整记录，发送端的任意字符、路径和分段文本都不进入事件账本。
    if not line.endswith(b"\n"):
        return None
    prefix, _, data = line[:-1].removesuffix(b"\r").partition(b" ")
    stage, *counts = data.split(b" ")
    rule = stages.get(stage)
    if prefix != _PROGRESS_PREFIX or rule is None:
        return None
    message, limits = rule
    if len(counts) != len(limits) or any(not re.fullmatch(rb"[1-9][0-9]?", raw) for raw in counts):
        return None
    numbers = [int(raw) for raw in counts]
    if any(value > limit for value, limit in zip(numbers, limits)) or len(numbers) == 2 and numbers[0] > numbers[1]:
        return None
    return {"stage": stage.decode("ascii"), "text": message.format(*numbers)}


def _read_progress(stream, stages, messages):
    remaining, frames = MAX_PROGRESS_BYTES, 0
    # readline 在换行前限制读取长度，也会合并多次写入的同一帧。
    while line := stream.readline(remaining + 1):
        remaining -= len(line)
        if remaining < 0:
            raise ExecutionFailure("PROCESS_OUTPUT_LIMIT")
        frame = _progress_frame(line, stages)
        if frame is not None:
            frames += 1
            if frames > MAX_PROGRESS_FRAMES:
                raise ExecutionFailure("PROCESS_OUTPUT_LIMIT")
            messages.put(("progress", frame))


def _read_output(stream):
    output = stream.read(MAX_OUTPUT + 1)
    if len(output) > MAX_OUTPUT:
        raise ExecutionFailure("PROCESS_OUTPUT_LIMIT")
    return output


def _collect(messages, kind, read):
    try:
        value = read()
    except ExecutionFailure as error:
        messages.put(("error", error.code))
    except OSError:
        messages.put(("error", "PYTHON_VERIFICATION_PROCESS_FAILED"))
    else:
        messages.put((kind, value))


def _await_output(process, messages, started, cancelled, on_progress):
    output, progress_done = None, False
    while output is None or not progress_done or process.poll() is None:
        if cancelled():
            raise ExecutionFailure("EXECUTION_CANCELED")
        if monotonic() - started > RUN_TIMEOUT:
            raise ExecutionFailure("PROCESS_TIMEOUT")
        try:
            kind, value = messages.get(timeout=.03)
        except Empty:
            continue
        if kind == "error":
            raise ExecutionFailure(value)
        if kind == "output":
            output = value
        elif kind == "progress-end":
            progress_done = True
        elif on_progress is not None:
            on_progress(value)
    return process.returncode, output, round((monotonic() - started) * 1000)


def run(workspace: Path, mode, *, cancelled, on_progress=None):
    """实时发布白名单进度，退出后返回独立的报告字节和退出状态。"""
    if mode not in _PROGRESS_STAGES:
        raise ExecutionFailure("TOOL_CALL_DENIED")
    if cancelled():
        raise ExecutionFailure("EXECUTION_CANCELED")
    # Windows venv 的 python.exe 是转发器，会创建第二个进程。直接使用同一解释器的安装版。
    argv = [str(registered_interpreter()), "-I", "-S", "-B", str(_io_path(workspace / "app.pyz")), mode,
            str(_io_path(workspace / "verification-cases.json"))]
    if on_progress is not None:
        argv.append("--workflow-progress")
    started = monotonic()
    try:
        with _limited_process(workspace, argv) as process:
            # 独立排空两个管道，执行线程顺序提交进度，避免退出后仍有写账本的线程。
            messages = Queue()
            stdout = Thread(target=_collect, args=(messages, "output", lambda: _read_output(process.stdout)), daemon=True)
            stderr = Thread(target=_collect, args=(messages, "progress-end",
                            lambda: _read_progress(process.stderr, _PROGRESS_STAGES[mode], messages)), daemon=True)
            stdout.start()
            stderr.start()
            try:
                return _await_output(process, messages, started, cancelled, on_progress)
            finally:
                if process.poll() is None:
                    process.kill()
                stdout.join(timeout=1)
                stderr.join(timeout=1)
    except OSError:
        raise ExecutionFailure("PROCESS_START_FAILED") from None
