"""讨论角色的单次 DeepSeek JSON 请求。重试、总超时和角色输出校验由运行器负责。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx

from .telemetry import USAGE_FIELDS
from .prompt_builder import CONTEXT_MARGIN, candidate_output_estimate, estimate_prompt_tokens


_CHAT_URL = "https://api.deepseek.com/chat/completions"
MAX_RESPONSE_BYTES = 1024 * 1024
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}")
# 识别 JSON 字符串，检查模型以转义形式回显凭据的情形。
_JSON_STRING = re.compile(r'"(?:[^"\\]++|\\[\s\S])*+"?')
Usage = dict[str, int | None]
CONTEXT_ERRORS = {"context_exhausted", "request_too_large"}


@dataclass(frozen=True)
class Completion:
    """角色消息正文，以及服务端实际报告的 token 数。"""

    content: str
    usage: Usage | None = None


class ProviderError(Exception):
    """向运行器暴露可记录的错误分类、重试标记和已知用量。"""

    def __init__(self, code: str, retryable: bool = False, usage: Usage | None = None, *, partial: str = "",
                 diagnostic: str | None = None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.usage = usage
        self.partial = partial
        self.diagnostic = diagnostic


def _reported_usage(value: object) -> Usage | None:
    """只提取非负整数，保留缺项，避免把未知用量计为零。"""
    if not isinstance(value, dict):
        return None
    counts = {}
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        count = value.get(field)
        counts[field] = count if type(count) is int and count >= 0 else None
    details = value.get("completion_tokens_details")
    for field in USAGE_FIELDS[3:]:
        if field in value or (field == "reasoning_tokens" and isinstance(details, dict) and field in details):
            count = value[field] if field in value else details[field]
            counts[field] = count if type(count) is int and count >= 0 else None
    return counts


def _http_error(status: int) -> ProviderError:
    diagnostic = f"HTTP {status}"
    if status in (401, 403):
        return ProviderError("auth", diagnostic=diagnostic)
    if status == 402:
        return ProviderError("insufficient_balance", diagnostic=diagnostic)
    if status in (400, 422):
        return ProviderError("invalid_request", diagnostic=diagnostic)
    if status == 413:
        return ProviderError("request_too_large", diagnostic=diagnostic)
    if status == 408:
        return ProviderError("timeout", retryable=True, diagnostic=diagnostic)
    if status == 429:
        return ProviderError("rate_limit", retryable=True, diagnostic=diagnostic)
    if 500 <= status < 600:
        return ProviderError("server", retryable=True, diagnostic=diagnostic)
    return ProviderError("http_error", diagnostic=diagnostic)


async def _response_bytes(response: httpx.Response) -> bytearray:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ProviderError("invalid_response")
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
            raise ProviderError("response_too_large")
        data.extend(chunk)
    return data


def _response_object(data):
    try:
        value = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


async def _reported_error(response):
    if "application/json" not in response.headers.get("content-type", "").lower():
        return None
    try:
        async with asyncio.timeout(0.25):
            envelope = _response_object(await _response_bytes(response))
    except (ProviderError, httpx.RequestError, TimeoutError):
        return None
    return envelope


def _echoes_key(text: str, key: str) -> bool:
    if key in text:
        return True
    if "\\" in text:
        for match in _JSON_STRING.finditer(text):
            try:
                value = json.loads(match.group())
            except ValueError:
                continue
            if key in value:
                return True
    return False


class DeepSeekProvider:
    """使用服务端提供的模型名与密钥，向固定官方地址发送一次请求。"""

    def __init__(
        self, *, api_key: str, model: str, max_tokens: int = 2048,
        candidate_max_tokens: int | None = None, transport: httpx.AsyncBaseTransport | None = None,
    ):
        if not isinstance(api_key, str) or not api_key or not all(33 <= ord(c) <= 126 for c in api_key):
            raise ValueError("DeepSeek API 凭据缺失或格式无效")
        if not isinstance(model, str) or not _MODEL_NAME.fullmatch(model):
            raise ValueError("DeepSeek 模型名缺失或格式无效")
        if type(max_tokens) is not int or not 1 <= max_tokens <= 393216:
            raise ValueError("max_tokens 超出 DeepSeek 接口范围")
        if candidate_max_tokens is not None and (type(candidate_max_tokens) is not int
                                                 or not max_tokens <= candidate_max_tokens <= 393216):
            raise ValueError("候选稿输出上限无效")
        self.candidate_max_tokens = candidate_max_tokens or max_tokens
        self.model = model
        self.max_tokens = max_tokens
        self._api_key = api_key
        self._transport = transport

    def output_budget(self, request: object) -> int:
        initial_task = getattr(request, "initial_task", None)
        directed = getattr(request, "directed", None)
        budget = self.max_tokens
        if getattr(request, "kind", None) == "draft" and self.candidate_max_tokens > budget:
            budget = min(self.candidate_max_tokens, max(budget, candidate_output_estimate(request)))
        kind = getattr(request, "kind", None)
        if not directed and getattr(request, "scribe_contract", False):
            # Small turns should finish within the call deadline, even with
            # providers that generate padding until they reach max_tokens.
            if kind in {"statement", "challenge", "response"}:
                budget = min(budget, 2048 + 384 * len(request.issues))
            elif (kind == "draft" and not request.draft and request.working_review
                  and not request.previous_requirement_ids and not request.revision_focus):
                # The short first-write contract has no ID maps or patches.
                # Keep the full envelope for repairs, large briefs and rewrites.
                from .scribe_wire import narrow_mode
                if narrow_mode(request) == "initial":
                    user_bytes = sum(len(m.text.encode()) for m in request.messages if m.role == "user")
                    budget = min(budget, max(4096, candidate_output_estimate(request),
                                             2 * user_bytes, 192 * len(request.working_review.entries)))
        if kind == "review" and getattr(request, "scribe_contract", False):
            # Budget a short ballot, with room for each independent issue and large drafts.
            # Bound runaway JSON output below the whole-spec allowance for small reviews.
            requirements = len(request.draft.source_map)
            budget = min(budget, 2048 + 192 * len(request.issues) + 128 * max(0, requirements - 6))
        if initial_task:
            budget = min(budget, initial_task.policy.output_token_budget)
        if getattr(request, "kind", None) == "host_decision":
            budget = min(budget, 768)
        if directed:
            budget = min(budget, 768 if directed.kind == "ask_agent" else 2048)
        return min(budget, self.draft_capabilities[1])

    async def complete(self, request: object, messages: Sequence[Mapping[str, str]]) -> Completion:
        """提交角色提示词并增量读取响应；请求上下文只供上层构建提示词使用。"""
        payload = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": self.output_budget(request),
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "stream": False,
        }
        return await self._send(payload)

    @property
    def draft_capabilities(self):
        if self.model in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"}:
            return 1048576, 393216, True
        if self.model in {"deepseek-chat", "deepseek-reasoner"}:
            return 131072, 8192, True
        return 32768, self.max_tokens, False

    async def complete_draft(self, messages, budget, *, prose=False, prefix=None, thinking=False):
        _, output_limit, native_prefix = self.draft_capabilities
        messages = list(messages)
        if prefix:
            if native_prefix:
                messages.append({"role": "assistant", "content": prefix, "prefix": True})
            else:
                messages.extend((
                    {"role": "assistant", "content": prefix},
                    {"role": "user", "content": "从上条消息最后一个字符之后续写，只输出尚未生成的正文。"},
                ))
        payload = {
            "model": self.model, "messages": messages, "max_tokens": min(budget, output_limit, self.max_tokens),
            "thinking": {"type": "enabled" if thinking else "disabled"}, "stream": prose,
        }
        if prose:
            payload["stream_options"] = {"include_usage": True}
        else:
            payload["response_format"] = {"type": "json_object"}
        url = "https://api.deepseek.com/beta/chat/completions" if prefix and native_prefix else _CHAT_URL
        return await self._send(payload, url=url, adaptive=True, prose=prose)

    async def _send(self, payload, *, url=_CHAT_URL, adaptive=False, prose=False):
        from .model_observation import may_send_model_call, observe_exchange

        if estimate_prompt_tokens(payload["messages"]) + payload["max_tokens"] + CONTEXT_MARGIN > self.draft_capabilities[0]:
            raise ProviderError("context_exhausted", diagnostic="请求及预留输出超过模型容量")
        if not may_send_model_call():
            raise ProviderError("discussion_call_budget_exhausted", usage={"total_tokens": 0},
                                diagnostic="会话模型调用额度已耗尽")
        return await observe_exchange(
            lambda: self._send_response(payload, url=url, adaptive=adaptive, prose=prose),
            model=self.model, output_budget=payload["max_tokens"],
        )

    async def _send_response(self, payload, *, url, adaptive, prose):
        headers = {"Authorization": f"Bearer {self._api_key}", "Accept-Encoding": "identity"}
        try:
            async with httpx.AsyncClient(
                transport=self._transport, trust_env=False, follow_redirects=False, timeout=None,
            ) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as response:
                    if not response.is_success:
                        failure = _http_error(response.status_code)
                        envelope = await _reported_error(response) or {}
                        failure.usage = _reported_usage(envelope.get("usage"))
                        details = envelope.get("error")
                        if response.status_code in (400, 413, 422) and isinstance(details, dict):
                            message = str(details.get("message", "")).lower()
                            if (details.get("code") == "context_length_exceeded"
                                    or "context length" in message or "context window" in message):
                                failure = ProviderError("context_exhausted", usage=failure.usage,
                                                        diagnostic=failure.diagnostic)
                        raise failure
                    if prose:
                        return await self._read_prose(response)
                    data = await _response_bytes(response)
        except httpx.TimeoutException:
            error = ProviderError("timeout", retryable=True)
        except httpx.RequestError:
            error = ProviderError("stream_interrupted" if adaptive else "network", retryable=True)
        else:
            return self._parse_response(data, adaptive=adaptive)
        # 在捕获块外抛出，防止 HTTP 异常链将请求数据带入错误记录。
        raise error

    async def _read_prose(self, response) -> Completion:
        chunks = []
        usage = finish = None
        thinking = done = False
        size = 0
        buffer = ""
        try:
            async with asyncio.timeout(40):
                async for chunk in response.aiter_text():
                    size += len(chunk.encode("utf-8"))
                    if size > MAX_RESPONSE_BYTES:
                        raise ProviderError("response_too_large", usage=usage)
                    buffer += chunk
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            done = True
                            break
                        event = _response_object(payload.encode("utf-8"))
                        if event is None:
                            raise ProviderError("invalid_response", usage=usage)
                        usage = _reported_usage(event.get("usage")) or usage
                        choices = event.get("choices", [])
                        if not isinstance(choices, list) or any(not isinstance(item, dict) for item in choices):
                            raise ProviderError("invalid_response", usage=usage)
                        for choice in choices:
                            finish = choice.get("finish_reason") or finish
                            delta = choice.get("delta") or {}
                            if not isinstance(delta, dict):
                                raise ProviderError("invalid_response", usage=usage)
                            if isinstance(delta.get("content"), str):
                                chunks.append(delta["content"])
                            thinking |= bool(delta.get("reasoning_content"))
                    if done:
                        break
        except (httpx.RequestError, TimeoutError):
            done = False
        content = "".join(chunks)
        if _echoes_key(content, self._api_key):
            raise ProviderError("invalid_response", usage=usage)
        if finish == "content_filter":
            raise ProviderError("content_filter", usage=usage)
        if thinking and not content.strip():
            raise ProviderError("reasoning_exhausted", usage=usage)
        if finish == "length":
            raise ProviderError("output_truncated", usage=usage, partial=content)
        if not done or finish != "stop" or not content.strip():
            raise ProviderError("stream_interrupted", usage=usage, partial=content)
        return Completion(content, usage)

    def _parse_response(self, data: bytearray, *, adaptive=False) -> Completion:
        envelope = _response_object(data)
        if envelope is None:
            raise ProviderError("invalid_response")
        usage = _reported_usage(envelope.get("usage"))
        choices = envelope.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ProviderError("invalid_response", usage=usage)
        choice = choices[0]
        finish = choice.get("finish_reason")
        if finish in ("insufficient_system_resource", "aborted"):
            raise ProviderError("server", retryable=True, usage=usage)
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if (adaptive and finish in {"length", "stop"} and isinstance(message, dict)
                and message.get("reasoning_content") and not (isinstance(content, str) and content.strip())):
            raise ProviderError("reasoning_exhausted", usage=usage)
        padding = len(content) - len(content.rstrip()) if isinstance(content, str) else 0
        # A long run of whitespace can consume the output window even for
        # a small chapter. Keep length as a hard failure, without replaying it.
        if adaptive and finish == "length" and padding >= 512:
            raise ProviderError("output_truncated", usage=usage, diagnostic="excessive_json_whitespace")
        if finish in ("length", "stop") and padding >= 8000:
            raise ProviderError("invalid_output", usage=usage, diagnostic="excessive_json_whitespace")
        if finish == "length":
            # Short roles can use up the entire window before the legacy
            # invalid-output threshold above. Preserve both code and reason.
            reason = "excessive_json_whitespace" if padding >= 512 else None
            raise ProviderError("output_truncated", usage=usage, diagnostic=reason)
        if finish == "content_filter":
            raise ProviderError("content_filter", usage=usage)
        if finish != "stop" or not isinstance(content, str) or _echoes_key(content, self._api_key):
            raise ProviderError("invalid_response", usage=usage)
        return Completion(content, usage)
