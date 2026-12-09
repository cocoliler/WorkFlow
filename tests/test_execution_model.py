import asyncio
import json
from threading import Event, Thread
from time import monotonic

import httpx
import pytest

from backend.execution.model import DeepSeekToolProvider, ToolCall
from backend.execution.runtime import ExecutionFailure


MESSAGES = [{"role": "user", "content": "Read the approved file"}]
TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]
USAGE = {"prompt_tokens": 230, "completion_tokens": 15, "total_tokens": 245}


def chunk(delta=None, *, finish=None, usage=None, no_choice=False):
    return json.dumps({
        "choices": [] if no_choice else [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        "usage": usage,
    })


def call(arguments, *, first=True, index=0, call_id="call_123"):
    return {"tool_calls": [{
        "index": index,
        **({"id": call_id, "type": "function"} if first else {}),
        "function": {**({"name": "read_file"} if first else {}), "arguments": arguments},
    }]}


def sse(*data, done=True):
    body = ": keep alive\r\n\r\n" + "".join(f"data: {entry}\r\n\r\n" for entry in data)
    if done:
        body += "data: [DONE]\r\n\r\n"
    return body.encode("utf-8")


def provider(wire, *, observe=lambda request: None, status=200):
    def respond(request):
        observe(request)
        return httpx.Response(status, headers={"content-type": "text/event-stream"}, content=wire)

    return DeepSeekToolProvider("fixture-key-42", "deepseek-flash", transport=httpx.MockTransport(respond))


def complete(model, *, deadline=None, cancelled=lambda: False):
    return model.complete(MESSAGES, TOOLS, max_tokens=64, deadline=deadline or monotonic() + 3, cancelled=cancelled)


@pytest.mark.parametrize(("hit", "miss", "expected"), [(100, 130, (100, 130)), (0, 230, (0, 230)),
                                                       (True, 229, (None, None)), (20, 20, (None, None))])
def test_optional_cache_usage_is_distinct_from_logical_tokens(hit, miss, expected):
    wire = sse(chunk({"content": "result"}, finish="stop"),
               chunk(usage={**USAGE, "prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": miss}, no_choice=True))
    reply = complete(provider(wire))
    assert (reply.cache_hit_tokens, reply.cache_miss_tokens) == expected
    assert (reply.input_tokens, reply.output_tokens, reply.total_tokens) == (230, 15, 245)


def test_tool_stream_round_trip_shape_and_fragment_assembly():
    wire = sse(
        chunk({"role": "assistant", "content": "读取", "reasoning_content": "PRIVATE"}),
        chunk(call('{"pa')),
        chunk(call('th":"report.py"}', first=False)),
        chunk(finish="tool_calls", usage=USAGE),
    )

    def observe(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["Authorization"] == "Bearer fixture-key-42"
        assert json.loads(request.content) == {
            "model": "deepseek-flash", "messages": MESSAGES, "tools": TOOLS, "tool_choice": "auto",
            "max_tokens": 64, "thinking": {"type": "disabled"}, "stream": True,
            "stream_options": {"include_usage": True},
        }

    reply = complete(provider(wire, observe=observe))
    assert reply.calls == (ToolCall("call_123", "read_file", {"path": "report.py"}),)
    assert reply.text == "读取"
    assert (reply.input_tokens, reply.output_tokens, reply.total_tokens, reply.finish_reason) == (230, 15, 245, "tool_calls")


def test_direct_structured_output_requests_json_without_tools():
    def observe(request):
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        assert "tools" not in body and "tool_choice" not in body

    wire = sse(chunk({"content": '{"title":"record"}'}), chunk(finish="stop", usage=USAGE))
    result = provider(wire, observe=observe).complete([{"role": "user", "content": "Return a JSON object"}],
                                                       [], max_tokens=64, deadline=monotonic() + 3, cancelled=lambda: False)
    assert json.loads(result.text) == {"title": "record"}


def test_usage_only_chunk_and_incomplete_tool_suppression():
    wire = sse(
        chunk(call('{"path":"report')),
        chunk(finish="length"),
        chunk(usage=USAGE, no_choice=True),
    )
    reply = complete(provider(wire))
    assert reply.total_tokens == 245
    assert reply.finish_reason == "length"
    assert reply.calls == ()
    assert reply.text == ""


@pytest.mark.parametrize(("wire", "code"), [
    (sse(chunk(call("{}")), chunk(finish="tool_calls", usage=USAGE), done=False), "MODEL_STREAM_INTERRUPTED"),
    (sse(chunk(call("{}")), chunk(finish="tool_calls")), "MODEL_USAGE_MISSING"),
    (sse(chunk(call('{"path":"a","path":"b"}')), chunk(finish="tool_calls", usage=USAGE)), "MODEL_INVALID_TOOL_CALL"),
    (sse(chunk(call('{"x":1e500}')), chunk(finish="tool_calls", usage=USAGE)), "MODEL_INVALID_TOOL_CALL"),
    (sse(chunk(call("{}")), chunk(call("{}", index=1)), chunk(finish="tool_calls", usage=USAGE)), "MODEL_INVALID_TOOL_CALL"),
    (sse(chunk(call("{}")), chunk(finish="stop", usage=USAGE)), "MODEL_INVALID_TOOL_CALL"),
    (sse(chunk(call('{"x":"fixture-key-42"}')), chunk(finish="tool_calls", usage=USAGE)), "MODEL_CREDENTIAL_ECHO"),
])
def test_protocol_rejects_malformed_or_credential_bearing_frames(wire, code):
    with pytest.raises(ExecutionFailure, match=code):
        complete(provider(wire))


def test_credential_bearing_request_is_blocked_before_transport():
    model = provider(b"", observe=lambda request: pytest.fail("invalid request reached transport"))
    with pytest.raises(ExecutionFailure, match="MODEL_INPUT_CREDENTIAL"):
        model.complete([{"role": "user", "content": "fixture-key-42"}], TOOLS, max_tokens=64,
                       deadline=monotonic() + 3, cancelled=lambda: False)


def test_redirect_is_not_followed():
    attempts = []

    def respond(request):
        attempts.append(str(request.url))
        return httpx.Response(307, headers={"location": "https://example.invalid/"})

    model = DeepSeekToolProvider("fixture-key-42", "deepseek-flash", transport=httpx.MockTransport(respond))
    with pytest.raises(ExecutionFailure, match="MODEL_HTTP_ERROR"):
        complete(model)
    assert attempts == ["https://api.deepseek.com/chat/completions"]


class StalledStream(httpx.AsyncByteStream):
    def __init__(self, started, closed):
        self.started = started
        self.closed = closed

    async def __aiter__(self):
        self.started.set()
        yield b"data: " + chunk(call("{}")).encode("utf-8") + b"\n\n"
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed.set()


def test_cancel_in_flight_interrupts_read_and_closes_transport():
    started, closed, canceled = Event(), Event(), Event()

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=StalledStream(started, closed))

    model = DeepSeekToolProvider("fixture-key-42", "deepseek-flash", transport=httpx.MockTransport(respond))

    def cancel():
        if started.wait(1):
            canceled.set()

    thread = Thread(target=cancel, daemon=True)
    thread.start()
    with pytest.raises(ExecutionFailure, match="EXECUTION_CANCELED"):
        complete(model, cancelled=canceled.is_set)
    thread.join(1)
    assert started.is_set() and closed.is_set()


def test_deadline_aborts_stalled_stream_with_safe_failure():
    started, closed = Event(), Event()

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=StalledStream(started, closed))

    model = DeepSeekToolProvider("fixture-key-42", "deepseek-flash", transport=httpx.MockTransport(respond))
    with pytest.raises(ExecutionFailure, match="NODE_DEADLINE_EXCEEDED"):
        complete(model, deadline=monotonic() + 0.25)
    assert started.is_set() and closed.is_set()


def test_utf8_character_and_boundaries_split_across_transport_chunks():
    event = chunk({"content": "完成"}, finish="stop", usage=USAGE)
    event = json.dumps(json.loads(event), ensure_ascii=False)
    wire = sse(event)

    class ByteStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for index in range(len(wire)):
                yield wire[index:index + 1]

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ByteStream())

    model = DeepSeekToolProvider("fixture-key-42", "deepseek-flash", transport=httpx.MockTransport(respond))
    reply = complete(model)
    assert reply.text == "完成"
    assert reply.calls == ()
    assert reply.total_tokens == 245


def test_stream_bytes_bounded_before_waiting_for_full_record():
    with pytest.raises(ExecutionFailure, match="MODEL_RESPONSE_TOO_LARGE"):
        complete(provider(b":" + b"x" * (1024 * 1024)))
