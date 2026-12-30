"""向 DeepSeek 官方接口请求工具调用，完整验证流后交给执行器。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
import json
import logging
import math
import re
from time import monotonic

import httpx

from .runtime import ExecutionFailure


logger = logging.getLogger("flowstudio.execution.model")
_URL = "https://api.deepseek.com/chat/completions"
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CALL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}")
# 每个 SSE 分块约 200-400 字节（含 id/model/choices 等字段），单块通常只承载一个
# token。8192 输出预算的原始流可达 2-3MB，1MB 上限会在正常生成中途误判超限。
_MAX_STREAM_BYTES = 8 * 1024 * 1024
_MAX_INCOMPLETE_EVENT_BYTES = 1024 * 1024
_MAX_TOOL_CALLS = 16
_MAX_TOOL_ARGUMENT_CHARS = 65536
_NO_ACTION = {"length", "content_filter", "insufficient_system_resource", "aborted"}
_FINISH_REASONS = _NO_ACTION | {"stop", "tool_calls"}


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ModelReply:
    text: str
    calls: tuple[ToolCall, ...]
    input_tokens: int
    output_tokens: int
    total_tokens: int
    finish_reason: str
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None


def _unique_object(items):
    value = {}
    for key, entry in items:
        if key in value:
            raise ValueError("duplicate JSON member")
        value[key] = entry
    return value


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _invalid(reason, **detail):
    """记录具体违规点（只记结构与长度，不记模型正文），便于判断是谁的格式问题。"""
    logger.warning("model_invalid_tool_call reason=%s detail=%s", reason,
                   json.dumps(detail, ensure_ascii=False, default=str)[:600])
    return ExecutionFailure("MODEL_INVALID_TOOL_CALL")


def _bad_response(reason, **detail):
    logger.warning("model_invalid_response reason=%s detail=%s", reason,
                   json.dumps(detail, ensure_ascii=False, default=str)[:600])
    return ExecutionFailure("MODEL_INVALID_RESPONSE")


def _read_object(text, error_code):
    try:
        value = json.loads(text, object_pairs_hook=_unique_object,
                           parse_float=_finite_number, parse_constant=_finite_number)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError) as error:
        if error_code == "MODEL_INVALID_TOOL_CALL":
            logger.warning("model_invalid_tool_arguments chars=%s head=%r tail=%r error=%s",
                           len(text), text[:1], text[-1:], str(error)[:120])
    raise ExecutionFailure(error_code) from None


def _json_text(value, error_code):
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")
        return text
    except (TypeError, ValueError, RecursionError):
        raise ExecutionFailure(error_code) from None


async def _sse_data(response: httpx.Response) -> AsyncIterator[bytes]:
    """按字节限制整个 SSE 响应，避免半行和超长事件绕过限制。"""
    buffer = bytearray()
    data = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > _MAX_STREAM_BYTES:
            raise ExecutionFailure("MODEL_RESPONSE_TOO_LARGE")
        buffer.extend(chunk)
        last_line = buffer.rfind(b"\n")
        if last_line < 0:
            continue
        lines = bytes(buffer[:last_line]).split(b"\n")
        del buffer[:last_line + 1]
        for line in lines:
            line = line.removesuffix(b"\r")
            if not line:
                if data:
                    yield b"\n".join(data)
                    data.clear()
            elif line.startswith(b"data:"):
                value = line[5:]
                data.append(value[1:] if value.startswith(b" ") else value)
    if buffer or data:
        # A truncated tail over 1 MiB is primarily a size violation; keeping
        # the generic interruption code would hide the budget diagnosis.
        if size > _MAX_INCOMPLETE_EVENT_BYTES:
            raise ExecutionFailure("MODEL_RESPONSE_TOO_LARGE")
        raise ExecutionFailure("MODEL_STREAM_INTERRUPTED")


@dataclass
class _PendingCall:
    id: str | None = None
    name: str | None = None
    fragments: list[str] = field(default_factory=list)
    length: int = 0

    def consume(self, delta, index=None):
        identity = delta.get("id")
        kind = delta.get("type")
        function = delta.get("function")
        if ((identity is not None and (not isinstance(identity, str) or not _CALL_ID.fullmatch(identity)))
                or kind not in (None, "function") or not isinstance(function, dict)):
            raise _invalid("call envelope", index=index, id_type=type(identity).__name__,
                           kind=kind, function_type=type(function).__name__)
        name = function.get("name")
        segment = function.get("arguments")
        if ((name is not None and (not isinstance(name, str) or not _NAME.fullmatch(name)))
                or (segment is not None and not isinstance(segment, str))):
            raise _invalid("call name or arguments type", index=index,
                           name=name if isinstance(name, str) else type(name).__name__,
                           segment_type=type(segment).__name__)
        if self.id is None:
            # DeepSeek 在该调用首块提供身份及函数名，后续只补齐参数。
            if identity is None or name is None or kind != "function":
                raise _invalid("first fragment lacks identity", index=index, has_id=identity is not None,
                               has_name=name is not None, kind=kind)
            self.id, self.name = identity, name
        elif identity not in (None, self.id) or name not in (None, self.name):
            raise _invalid("call identity changed", index=index, expected_id=self.id,
                           received_id=identity, expected_name=self.name, received_name=name)
        if segment:
            self.length += len(segment)
            if self.length > _MAX_TOOL_ARGUMENT_CHARS:
                raise _invalid("arguments too long", index=index, name=self.name, chars=self.length)
            self.fragments.append(segment)

    def build(self):
        arguments = _read_object("".join(self.fragments), "MODEL_INVALID_TOOL_CALL")
        return ToolCall(self.id, self.name, arguments)


def _usage(value):
    if isinstance(value, dict):
        inputs = value.get("prompt_tokens")
        outputs = value.get("completion_tokens")
        total = value.get("total_tokens")
        if all(type(count) is int and count >= 0 for count in (inputs, outputs, total)) and total == inputs + outputs:
            hit, miss = value.get("prompt_cache_hit_tokens"), value.get("prompt_cache_miss_tokens")
            if (type(hit) is not int or type(miss) is not int or min(hit, miss) < 0 or hit + miss != inputs):
                hit = miss = None
            return (inputs, outputs, total, hit, miss)
    raise ExecutionFailure("MODEL_USAGE_INVALID")


class _Stream:
    def __init__(self):
        self.calls: dict[int, _PendingCall] = {}
        self.text: list[str] = []
        self.finish = None
        self.usage = None

    def consume(self, chunk):
        choices = chunk.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            raise _bad_response("choices shape", choices_type=type(choices).__name__,
                                count=len(choices) if isinstance(choices, list) else None)
        if chunk.get("usage") is not None:
            usage = _usage(chunk["usage"])
            if self.usage is not None and self.usage != usage:
                raise ExecutionFailure("MODEL_USAGE_INVALID")
            self.usage = usage
        if not choices:
            return
        choice = choices[0]
        if (self.finish is not None or not isinstance(choice, dict)
                or type(choice.get("index")) is not int or choice["index"] != 0):
            raise _bad_response("choice shape", finished=self.finish,
                                choice_type=type(choice).__name__,
                                index=choice.get("index") if isinstance(choice, dict) else None)
        delta = choice.get("delta")
        finish = choice.get("finish_reason")
        if not isinstance(delta, dict) or (finish is not None and (
            not isinstance(finish, str) or finish not in _FINISH_REASONS
        )):
            raise _bad_response("delta shape", delta_type=type(delta).__name__, finish=finish)
        self.finish = finish
        content = delta.get("content")
        calls = delta.get("tool_calls")
        if content is not None:
            if not isinstance(content, str):
                raise _bad_response("content type", content_type=type(content).__name__)
            self.text.append(content)
        if calls is not None:
            self._assemble_calls(calls)

    def _assemble_calls(self, calls):
        if not isinstance(calls, list) or len(calls) > _MAX_TOOL_CALLS:
            raise _invalid("call list shape", call_type=type(calls).__name__,
                           count=len(calls) if isinstance(calls, list) else None)
        for call in calls:
            index = call.get("index") if isinstance(call, dict) else None
            if type(index) is not int or not 0 <= index < _MAX_TOOL_CALLS:
                raise _invalid("call index", index=index if type(index) is int else type(index).__name__,
                               keys=sorted(call) if isinstance(call, dict) else type(call).__name__)
            self.calls.setdefault(index, _PendingCall()).consume(call, index)

    def result(self, key):
        if self.finish is None:
            raise ExecutionFailure("MODEL_STREAM_INTERRUPTED")
        if self.usage is None:
            raise ExecutionFailure("MODEL_USAGE_MISSING")
        if self.finish in _NO_ACTION:
            # 理由和用量可记账，部分参数及文本不能驱动工具。
            return ModelReply("", (), *self.usage[:3], self.finish, *self.usage[3:])
        if ((self.finish == "tool_calls") != bool(self.calls)
                or set(self.calls) != set(range(len(self.calls)))):
            raise _invalid("finish and call set disagree", finish=self.finish, indexes=sorted(self.calls))
        calls = tuple(self.calls[index].build() for index in range(len(self.calls)))
        if len({call.id for call in calls}) != len(calls):
            raise _invalid("duplicate call ids", count=len(calls))
        text = "".join(self.text)
        echoed = _json_text([text, *[call.arguments for call in calls]], "MODEL_INVALID_RESPONSE")
        if key in echoed or json.dumps(key)[1:-1] in echoed or any(key in call.id or key in call.name for call in calls):
            raise ExecutionFailure("MODEL_CREDENTIAL_ECHO")
        return ModelReply(text, calls, *self.usage[:3], self.finish, *self.usage[3:])


def _http_failure(status):
    if status in (401, 403):
        return "MODEL_AUTH"
    if status == 402:
        return "MODEL_INSUFFICIENT_BALANCE"
    if status == 429:
        return "MODEL_RATE_LIMIT"
    if status == 408:
        return "MODEL_TIMEOUT"
    if status >= 500:
        return "MODEL_UNAVAILABLE"
    return "MODEL_HTTP_ERROR"


class DeepSeekToolProvider:
    """执行工作线程的同步入口，HTTP 协程可在流式等待期间被取消。"""

    def __init__(self, api_key: str, model: str, *, transport=None):
        if not isinstance(api_key, str) or not api_key or not all(33 <= ord(c) <= 126 for c in api_key):
            raise ValueError("DeepSeek 凭据缺失或格式无效")
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            raise ValueError("DeepSeek 模型名缺失或格式无效")
        self.model = model
        self._key = api_key
        self._transport = transport

    def complete(self, messages, tools, *, max_tokens: int, deadline: float,
                 cancelled: Callable[[], bool]) -> ModelReply:
        if cancelled():
            raise ExecutionFailure("EXECUTION_CANCELED")
        if not math.isfinite(deadline) or deadline <= monotonic():
            raise ExecutionFailure("NODE_DEADLINE_EXCEEDED")
        if type(max_tokens) is not int or not 1 <= max_tokens <= 393216:
            raise ExecutionFailure("MODEL_TOKEN_BUDGET_INVALID")
        payload = {"model": self.model, "messages": list(messages),
                   **({"tools": list(tools), "tool_choice": "auto"} if tools else {"response_format": {"type": "json_object"}}),
                   "max_tokens": max_tokens, "thinking": {"type": "disabled"}, "stream": True,
                   "stream_options": {"include_usage": True}}
        serialized = _json_text(payload, "MODEL_INPUT_INVALID")
        if self._key in serialized or json.dumps(self._key)[1:-1] in serialized:
            raise ExecutionFailure("MODEL_INPUT_CREDENTIAL")
        return asyncio.run(self._complete(payload, deadline, cancelled))

    async def _complete(self, payload, deadline, cancelled):
        try:
            async with asyncio.timeout(max(0, deadline - monotonic())):
                request = asyncio.create_task(self._send(payload))
                try:
                    while True:
                        done, _ = await asyncio.wait({request}, timeout=0.05)
                        if cancelled():
                            raise ExecutionFailure("EXECUTION_CANCELED")
                        if done:
                            if monotonic() >= deadline:
                                raise ExecutionFailure("NODE_DEADLINE_EXCEEDED")
                            return request.result()
                finally:
                    if not request.done():
                        request.cancel()
                    await asyncio.gather(request, return_exceptions=True)
        except TimeoutError:
            raise ExecutionFailure("NODE_DEADLINE_EXCEEDED") from None
        except httpx.TimeoutException:
            raise ExecutionFailure("MODEL_TIMEOUT") from None
        except httpx.RequestError:
            raise ExecutionFailure("MODEL_STREAM_INTERRUPTED") from None

    async def _send(self, payload):
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "text/event-stream",
                   "Accept-Encoding": "identity"}
        # 整体等待受节点时限和取消管控，模型推理开始前可以有安静间隔。
        timeout = httpx.Timeout(10.0, read=None)
        async with httpx.AsyncClient(transport=self._transport, trust_env=False, follow_redirects=False,
                                     timeout=timeout) as client:
            async with client.stream("POST", _URL, json=payload, headers=headers) as response:
                if not response.is_success:
                    raise ExecutionFailure(_http_failure(response.status_code))
                if (response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream"
                        or response.headers.get("content-encoding", "identity").lower() != "identity"):
                    raise ExecutionFailure("MODEL_INVALID_RESPONSE")
                parsed = _Stream()
                async for data in _sse_data(response):
                    if data == b"[DONE]":
                        return parsed.result(self._key)
                    parsed.consume(_read_object(data, "MODEL_INVALID_RESPONSE"))
        raise ExecutionFailure("MODEL_STREAM_INTERRUPTED")
