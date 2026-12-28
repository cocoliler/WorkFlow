"""在一次讨论会话内执行角色任务；轮次、状态迁移和持久化由协调服务管理。"""

import asyncio
from contextlib import nullcontext
import hashlib
import json
import math
from datetime import datetime, timezone
from time import perf_counter
from typing import Callable, Literal, Protocol

from pydantic import BaseModel, ValidationError

from .contracts import ReviewOutput, RoleRequest, RoleRuleError, build_messages, output_model, validate_output
from .prompt_builder import ContextProblem, candidate_output_estimate, compact_integration_messages, fit_role_prompt, retry_messages, review_evidence_prompt
from .provider import CONTEXT_ERRORS, Completion, ProviderError
from .telemetry import PromptMeter


class Provider(Protocol):
    async def complete(self, request: RoleRequest, messages: list[dict]) -> Completion: ...


def _validation_diagnostic(request: RoleRequest, error: ValidationError) -> str:
    first = error.errors(include_input=False, include_context=False)[0]
    location = first["loc"]
    model = ReviewOutput if request.role == "reviewer" and location[:1] == ("findings",) else output_model(request)
    schema = model.model_json_schema()

    def known_path(node, remaining):
        if not remaining:
            return ()
        if ref := node.get("$ref"):
            return known_path(schema.get("$defs", {}).get(ref.rsplit("/", 1)[-1], {}), remaining)
        if variants := node.get("anyOf", node.get("oneOf")):
            return max((known_path(variant, remaining) for variant in variants), key=len)
        segment, *tail = remaining
        if type(segment) is int and "items" in node:
            return (str(segment), *known_path(node["items"], tail))
        if segment in node.get("properties", {}):
            return (segment, *known_path(node["properties"][segment], tail))
        return ()

    # Expose declared fields and array positions. Unknown keys and model text stay out of diagnostics.
    path = "/".join(known_path(schema, location))
    if path:
        return f"{first['type']} at {path}"
    if first["type"] == "extra_forbidden":
        return "extra_forbidden at <root>: omit fields not declared for this task"
    return first["type"]


def _truncation_hint(kind, diagnostic):
    # Only pass known server codes. Draft and review have their own retry contracts.
    if kind in {"statement", "challenge", "response", "integration"} and diagnostic == "excessive_json_whitespace":
        return diagnostic
    return "output_truncated"


class Attempt(BaseModel):
    attempt_no: int
    status: Literal["succeeded", "failed", "cancelled"]
    elapsed_seconds: float
    usage: dict[str, int | None] | None
    error: str | None
    diagnostic: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    prompt_metrics: dict | None = None


class RoleResult(BaseModel):
    logical_task_id: str
    session_id: str
    role: str
    input_version: int
    snapshot_ref: str
    mode: Literal["simulation", "real"]
    model: str | None = None
    output: dict | None = None
    error: str | None = None
    attempts: list[Attempt]


class RoleRunner:
    """一个会话共享一个实例，所有调用从同一个事件循环发起。"""

    MAX_ATTEMPTS = 2

    def __init__(self, session_id: str, provider: Provider, *, mode: Literal["simulation", "real"],
                 call_limit: int = 32, timeout_seconds: float = 45, prompt_meter: PromptMeter | None = None):
        if type(call_limit) is not int or call_limit < 1:
            raise ValueError("call_limit must be a positive integer")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        if mode not in ("simulation", "real"):
            raise ValueError("unknown provider mode")
        self.session_id = session_id
        self.provider = provider
        self.mode = mode
        self.call_limit = call_limit
        self.timeout_seconds = timeout_seconds
        self.calls_used = 0
        self._prompt_meter = prompt_meter or PromptMeter()
        self._completed: dict[str, RoleResult] = {}
        self._active: set[str] = set()

    def extend_budget(self, extra_calls: int) -> None:
        """编排端收到用户授权后增加额度，保留所有历史消耗。"""
        if type(extra_calls) is not int or extra_calls < 1:
            raise ValueError("extra_calls must be a positive integer")
        self.call_limit += extra_calls

    async def run(self, request: RoleRequest, *, validation_diagnostic: str | None = None,
                  may_start: Callable[[], bool] | None = None, adaptive_draft=None, observation=None,
                  max_attempts: int = MAX_ATTEMPTS) -> RoleResult:
        if request.session_id != self.session_id:
            raise ValueError("request belongs to a different discussion")
        request = request.model_copy(deep=True)
        snapshot = json.dumps(request.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        system_sizes = {}
        messages = build_messages(request, system_sizes=system_sizes)
        digest = hashlib.sha256(json.dumps(
            [snapshot, request.scribe_contract, request.user_roots, messages, validation_diagnostic],
            sort_keys=True, ensure_ascii=False,
        ).encode()).hexdigest()
        task_id = request.logical_task_id
        simple_outline = request.kind == "initial_outline"
        if request.kind == "draft":
            # One retry owner. Legacy candidate checkpoints and partial text
            # must never feed a new write or trigger a second retry loop.
            adaptive_draft = None
            max_attempts = min(max_attempts, 1 if validation_diagnostic else self.MAX_ATTEMPTS)
        s1_review = request.kind == "review" and request.scribe_contract
        compact_timeout = request.scribe_contract and request.kind in {
            "statement", "challenge", "response", "integration", "draft", "review",
        }
        if s1_review:
            max_attempts = min(max_attempts, 1 if validation_diagnostic else self.MAX_ATTEMPTS)
        retry_truncation = request.kind != "review" or s1_review
        result = RoleResult(logical_task_id=task_id, session_id=self.session_id, role=request.role,
                            input_version=request.input_version, snapshot_ref=digest,
                            mode=self.mode, model=getattr(self.provider, "model", None), attempts=[])
        previous = self._completed.get(task_id)
        if previous is not None and previous.snapshot_ref != digest:
            result.error = "task_snapshot_conflict"
            return result
        if task_id in self._active:
            result.error = "task_in_progress"
            return result
        if previous is not None:
            if previous.error != "call_limit" or self.calls_used >= self.call_limit:
                return previous.model_copy(deep=True)
            result = previous.model_copy(deep=True)
            if previous.attempts and previous.attempts[-1].error == "invalid_output":
                validation_diagnostic = previous.attempts[-1].diagnostic
            elif previous.attempts and previous.attempts[-1].error == "output_truncated" and retry_truncation:
                validation_diagnostic = _truncation_hint(request.kind, previous.attempts[-1].diagnostic)
            elif previous.attempts and previous.attempts[-1].error == "timeout" and compact_timeout:
                validation_diagnostic = "timeout"

        allow_compaction = not adaptive_draft
        if allow_compaction and validation_diagnostic in CONTEXT_ERRORS:
            messages = compact_integration_messages(request, messages) or messages
            allow_compaction = False
            validation_diagnostic = None
        self._active.add(task_id)
        try:
            for number in range(len(result.attempts) + 1, max_attempts + 1):
                if may_start is not None and not may_start():
                    result.error = "directed_inactive"
                    break
                # 在第一次 await 之前预留；并行角色和传输重试共享会话额度。
                if self.calls_used >= self.call_limit:
                    result.error = "call_limit"
                    break
                started_at = datetime.now(timezone.utc)
                start = perf_counter()
                usage = None
                error = None
                diagnostic = None
                retryable = False
                prompt_metrics = None
                try:
                    async with asyncio.timeout(None if adaptive_draft else self.timeout_seconds):
                        prompt = messages
                        if validation_diagnostic and not adaptive_draft:
                            # 反馈仅包含服务端校验诊断，原任务快照和冻结稿保持一致。
                            prompt = retry_messages(
                                messages, validation_diagnostic, simple_outline=simple_outline, kind=request.kind,
                            )
                        if not adaptive_draft:
                            prompt = review_evidence_prompt(request, prompt)
                        provider_request = request
                        task = request.initial_task
                        if validation_diagnostic == "output_truncated" and task and task.policy.retry_output_token_budget:
                            retry_policy = task.policy.model_copy(update={"output_token_budget": task.policy.retry_output_token_budget})
                            provider_request = request.model_copy(update={"initial_task": task.model_copy(update={"policy": retry_policy})})
                        capability = getattr(self.provider, "draft_capabilities", None)
                        output_budget = getattr(self.provider, "output_budget", None)
                        budget = output_budget(provider_request) if output_budget else 0
                        if budget and (needed := candidate_output_estimate(request)) > budget:
                            raise ContextProblem("context_exhausted",
                                                 f"完整候选稿预计需要 {needed} token，单次输出上限为 {budget}。已保留原稿。")
                        prompt, visible_request, context = fit_role_prompt(
                            request, prompt, capability[0] if capability and not adaptive_draft else None, budget)
                        prompt_metrics = self._prompt_meter.measure(request, result.model, prompt, system_sizes)
                        prompt_metrics["context"] = context
                        self.calls_used += 1
                        with observation(number) if observation else nullcontext():
                            if adaptive_draft:
                                response = await adaptive_draft.complete(
                                    request, prompt, validation_diagnostic=validation_diagnostic)
                            else:
                                response = await self.provider.complete(
                                    provider_request.model_copy(update={"messages": visible_request.messages}), prompt)
                    usage = response.usage
                    try:
                        if not response.content.strip():
                            raise RoleRuleError("empty_json_output")
                        output = validate_output(
                            visible_request, response.content,
                            last_review_attempt=number == max_attempts and not adaptive_draft,
                            live_review=self.mode == "real" and not adaptive_draft,
                            allow_missing_agenda_outline=request.kind == "agenda" and number == self.MAX_ATTEMPTS,
                            assembled_initial_draft=bool(adaptive_draft and request.initial_task),
                        )
                        result.output = output.model_dump(mode="json")
                    except ValidationError as exc:
                        error = "invalid_output"
                        diagnostic = _validation_diagnostic(request, exc)
                    except RoleRuleError as exc:
                        error, diagnostic = "invalid_output", str(exc)
                    except json.JSONDecodeError as exc:
                        error, diagnostic = "invalid_output", f"invalid_json at line {exc.lineno} column {exc.colno}: {exc.msg}"
                    except ValueError:
                        error = "invalid_output"
                        diagnostic = "contract_rule"
                except TimeoutError:
                    error, retryable = "timeout", True
                except ProviderError as exc:
                    error, retryable, usage = exc.code, exc.retryable, exc.usage
                    diagnostic = exc.diagnostic
                except ContextProblem as exc:
                    error, diagnostic = exc.code, str(exc)
                except asyncio.CancelledError:
                    error = "cancelled"
                    raise
                except Exception:
                    # 第三方 Provider 意外出错时不泄露请求内容，也保留已消耗的调用。
                    error = "internal_error"
                finally:
                    status = "succeeded" if error is None else "failed"
                    if error == "cancelled":
                        status = "cancelled"
                    result.attempts.append(Attempt(
                        attempt_no=number, status=status, elapsed_seconds=perf_counter() - start,
                        usage=usage, error=error, diagnostic=diagnostic,
                        started_at=started_at, finished_at=datetime.now(timezone.utc),
                        prompt_metrics=prompt_metrics,
                    ))
                    result.error = error
                if error == "invalid_output":
                    validation_diagnostic = diagnostic
                    retryable = self.calls_used < self.call_limit
                elif error == "timeout" and compact_timeout:
                    validation_diagnostic = "timeout"
                elif error == "output_truncated" and retry_truncation:
                    validation_diagnostic = _truncation_hint(request.kind, diagnostic)
                    retryable = self.calls_used < self.call_limit
                elif error in CONTEXT_ERRORS and allow_compaction:
                    compact = compact_integration_messages(request, messages)
                    if compact:
                        messages = compact
                        retryable = self.calls_used < self.call_limit
                    allow_compaction = False
                if adaptive_draft or not retryable:
                    break
            return result
        finally:
            self._active.remove(task_id)
            # An explicit task cancellation is terminal. Only an interrupted
            # draft provider may restart the same write without a partial result.
            interrupted = (request.kind == "draft" and result.error == "cancelled"
                           and not asyncio.current_task().cancelling())
            if not interrupted and (result.error or result.output is not None):
                self._completed[task_id] = result.model_copy(deep=True)
