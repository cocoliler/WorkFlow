"""受控 Python 工具的实时事件与输出过滤回归。"""
from contextlib import contextmanager
from io import BytesIO
import json
from threading import Event
from time import monotonic, sleep
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from backend.execution import delivery_build, delivery_process
from backend.execution.delivery_profile import BUILD_TOOL, CHECK_TOOL
from backend.execution.runtime import ExecutionFailure, _io_path
from test_execution_control import events, launch, project, wait_status
from test_native_delivery import SOURCE, provider, workflow
from test_native_execution import wait_run


CASES = [{"id": "basic", "steps": [{"request": {"action": "list"}, "expected": []}]}]


def instrument(bundle, code):
    """仅为测试扩展 zipapp 入口，保留原始注册流程和 CPython 子进程。"""
    with ZipFile(BytesIO(bundle)) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    marker = b'if __name__ == "__main__":'
    entries["__main__.py"] = entries["__main__.py"].replace(marker, code.encode() + b"\n\n" + marker)
    return delivery_build._archive(entries)


def capture_processes(monkeypatch):
    started = []
    launch_process = delivery_process._limited_process

    @contextmanager
    def observe(workspace, argv):
        with launch_process(workspace, argv) as process:
            started.append((workspace, argv, process))
            yield process

    monkeypatch.setattr(delivery_process, "_limited_process", observe)
    return started


def test_smoke_output_is_committed_while_the_real_child_is_still_running(project, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_PYTHON_DELIVERY", "1")
    processes = capture_processes(monkeypatch)
    make_app = delivery_build._app
    monkeypatch.setattr(delivery_build, "_app", lambda sources: instrument(make_app(sources), """
from time import sleep

real_request = Request

def Request(url, *args, **kwargs):
    # GET 已执行。POST 发起前等待测试读取独立的 SSE 历史响应。
    workspace = Path(sys.argv[0]).parent
    gate = workspace / "release-smoke"
    if url.endswith("/api/action") and not gate.is_file():
        (workspace / "smoke-get-finished").touch()
        deadline = monotonic() + 6
        while not gate.is_file() and monotonic() < deadline:
            sleep(.01)
    return real_request(url, *args, **kwargs)
"""))

    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client, delivery="目标平台：Web；交付形式：可部署 Web 应用；运行环境：离线。")
        spec = client.get(base + "/spec-revisions").json()[0]
        path = launch(client, base, plan, workflow(spec), mode="DEEPSEEK",
                      check={"kind": "python", "required_names": ["handle"]})
        [approval] = wait_status(client, path, "WAITING_USER")["approvals"]
        response = client.post(path + "/approvals/" + approval["id"], json={
            "subject_hash": approval["subject_hash"], "decision": "approve",
        })
        assert response.status_code == 200, response.text
        deadline = monotonic() + 4
        while monotonic() < deadline:
            smoke = next(((root, process) for root, argv, process in processes if "--smoke" in argv), None)
            if smoke and _io_path(smoke[0] / "smoke-get-finished").is_file():
                break
            sleep(.02)
        else:
            pytest.fail("registered smoke process did not finish its GET requests")

        root, child = smoke
        try:
            assert child.poll() is None
            deadline = monotonic() + 1.5
            while True:
                rows = events(client, path)
                [started] = [row for row in rows if row["type"] == "tool.started"
                             and row["payload"]["tool"] == BUILD_TOOL]
                activity = [row for row in rows if row["activity_id"] == started["activity_id"]]
                output = [row for row in activity if row["type"] == "tool.output.delta"]
                if any(row["payload"].get("stage") == "http-health" for row in output) or monotonic() >= deadline:
                    break
                sleep(.02)
            assert child.poll() is None
            assert client.get(path).json()["status"] == "RUNNING"
            assert all(row["type"] != "tool.completed" for row in activity)
            health, = [row for row in output if row["payload"]["stage"] == "http-health"]
            assert health["seq"] > started["seq"]
            assert health["payload"]["text"] == "GET /health 返回 200"
        finally:
            _io_path(root / "release-smoke").touch()

        assert wait_run(client, path)["status"] == "SUCCEEDED"
        activity = [row for row in events(client, path) if row["activity_id"] == started["activity_id"]]
        assert [row["payload"]["stage"] for row in activity if row["type"] == "tool.output.delta"] == [
            "http-ready", "http-health", "http-home", "http-step", "http-step", "state-written",
        ]
        assert activity[-1]["type"] == "tool.completed"
        replay = client.get(path + "/events", params={"follow": "false", "after_seq": health["seq"] - 1})
        replay_ids = [json.loads(line[6:])["event_id"] for line in replay.text.splitlines() if line.startswith("data: ")]
        assert replay_ids.count(health["event_id"]) == 1


def test_progress_frames_allow_only_safe_registered_fields_and_preserve_json(tmp_path):
    app = instrument(delivery_build._app({"logic.py": SOURCE.encode()}), """
# 模拟 stderr 分多次写入，混入敏感文本、另一工具的帧、越界计数和不完整帧。
for fragment in (
    b"Bearer example-sens", b"itive-guard", b"-text--987654321\\n",
    b"flowstudio-progress/1 case-pass 1 1 token-example-sensitive-guard-text--987654321\\n",
    b"flowstudio-progress/1 case-pass 2 1\\n",
    b"flowstudio-progress/1 case-pass 01 1\\n",
    b"flowstudio-progress/1 http-health\\n",
):
    sys.stderr.buffer.write(fragment)
    sys.stderr.buffer.flush()

def append_incomplete():
    sys.stderr.buffer.write(b"flowstudio-progress/1 case-fail 1 1")
    sys.stderr.buffer.flush()

from atexit import register
register(append_incomplete)
""")
    stream = []
    report, exit_code = delivery_build._run(
        tmp_path, CHECK_TOOL, app, CASES, lambda *event: stream.append(event), lambda: False,
        "example-sensitive-guard-text--987654321",
    )
    assert report == {"checks": [{"case_id": "basic", "steps": 1, "status": "PASS"}]}
    assert exit_code == 0
    assert [kind for kind, _, _ in stream] == [
        "tool.started", "tool.output.delta", "tool.output.delta", "tool.completed",
    ]
    assert len({activity for _, _, activity in stream}) == 1
    assert [payload["stage"] for kind, payload, _ in stream if kind == "tool.output.delta"] == [
        "suite-ready", "case-pass",
    ]
    captured = json.dumps(stream)
    assert all(fragment not in captured for fragment in ("Bearer", "example-sens", "itive-guard", "-text--987"))


@pytest.mark.parametrize("output, count", [
    (b"x" * 9000, 0),
    (b"flowstudio-progress/1 suite-ready 1\n" * 25, 24),
])
def test_progress_pipe_bounds_bytes_and_frame_count(tmp_path, output, count):
    app = instrument(delivery_build._app({"logic.py": SOURCE.encode()}), f"""
sys.stderr.buffer.write({output!r})
sys.stderr.buffer.flush()
""")
    stream = []
    with pytest.raises(ExecutionFailure, match="PROCESS_OUTPUT_LIMIT"):
        delivery_build._run(tmp_path, CHECK_TOOL, app, CASES, lambda *event: stream.append(event), lambda: False, "")
    assert [event[0] for event in stream] == ["tool.started", *(["tool.output.delta"] * count), "tool.completed"]


@pytest.mark.parametrize("chunks, code", [
    ([b"invalid-json-tail"], "PYTHON_VERIFICATION_PROCESS_FAILED"),
    ([b"offline-guard-", b"final-report-92375"], "CREDENTIAL_MATERIAL_DETECTED"),
])
def test_live_updates_do_not_bypass_final_report_validation(tmp_path, chunks, code):
    app = instrument(delivery_build._app({"logic.py": SOURCE.encode()}), f"""
from atexit import register

@register
def append_stdout():
    for chunk in {chunks!r}:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
""")
    stream = []
    with pytest.raises(ExecutionFailure, match=code):
        delivery_build._run(tmp_path, CHECK_TOOL, app, CASES, lambda *event: stream.append(event), lambda: False,
                            "offline-guard-final-report-92375")
    assert [event[0] for event in stream] == [
        "tool.started", "tool.output.delta", "tool.output.delta", "tool.completed",
    ]
    assert all(chunk.decode() not in json.dumps(stream) for chunk in chunks)


@pytest.mark.parametrize("cancel, code", [(True, "EXECUTION_CANCELED"), (False, "PROCESS_TIMEOUT")])
def test_live_tool_keeps_its_cancel_and_timeout_cleanup(tmp_path, monkeypatch, cancel, code):
    processes = capture_processes(monkeypatch)
    monkeypatch.setattr(delivery_process, "RUN_TIMEOUT", 2)
    app = instrument(delivery_build._app({"logic.py": SOURCE.encode()}), """
from time import sleep

real_action = action

def action(path, request):
    sleep(4)
    return real_action(path, request)
""")
    canceled = Event()
    stream = []

    def emit(kind, payload, activity):
        stream.append(kind)
        if kind == "tool.output.delta":
            assert processes[0][2].poll() is None
            if cancel:
                canceled.set()

    with pytest.raises(ExecutionFailure, match=code):
        delivery_build._run(tmp_path, CHECK_TOOL, app, CASES, emit, canceled.is_set, "")
    assert stream == ["tool.started", "tool.output.delta", "tool.completed"]
    assert processes[0][2].poll() is not None
