"""节点内委派、隔离预算和受控产物接收。"""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
import re
from threading import Event, Lock
from time import monotonic

from backend.platform.contracts import new_id
from .runtime import ExecutionFailure, _check_deadline


_CHILDREN = 2
_CHILD_MODEL_CALLS = 3
_CHILD_IMPLEMENTATION_CALLS = 5
_CHILD_TOOL_CALLS = 12
_CHILD_SECONDS = 120
CHILD_MIN_TOKENS = 3_500
CHILD_MAX_TOKENS = 48_000
CHILD_IMPLEMENTATION_TOKENS = 24_000
# 子会话同样每轮重发累计上下文；额度按自己的调用轮次给足，否则读两份输入就撞上限。
CHILD_TOKENS_PER_CALL = 9_000
OBJECTIVE_MAX_BYTES = 4_000
MESSAGE_MAX_BYTES = 512
_MAX_INBOX = 3
_ACTIVE = {"QUEUED", "RUNNING"}
_PROFILES = {"implementation", "review"}
_CREDENTIAL = re.compile(
    r"(?i)\bsk-[a-z0-9_-]{16,}|\bbearer\s+[a-z0-9_.-]{20,}|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"
)
_ARTIFACT_FIELDS = ("id", "deliverable_id", "sha256", "size_bytes")


def _child_tokens(profile, outputs, requested, inputs=0):
    """子会话预算按自己的调用轮次与读取范围给足，沿用额度时只退还实际未用部分。

    固定 3.5k–7k 只够读几次文件：写一个 16KB 产物要几千输出 token，预算一小输出
    上限就被压到一千多，必然截断，重试又把剩余额度烧光。评审子代理要读完授予的
    输入再给结论，每份输入都会在后续每轮进入上下文，同样必须计入额度。
    """
    if profile != "implementation":
        needed = _CHILD_MODEL_CALLS * CHILD_TOKENS_PER_CALL + CHILD_TOKENS_PER_CALL * max(1, int(inputs))
    else:
        needed = max(_CHILD_IMPLEMENTATION_CALLS * CHILD_TOKENS_PER_CALL,
                     CHILD_IMPLEMENTATION_TOKENS * max(1, len(outputs)))
    return min(max(requested, needed), CHILD_MAX_TOKENS)


class Budget:
    """每个会话独占可变余额，父线程只合并已终止子会话的未用余额。"""

    def __init__(self, limits, deadline=None):
        self.limits = dict(limits)
        self.token_budget_mode = limits.get("token_budget_mode", "hard")
        if self.token_budget_mode not in {"off", "soft", "hard"}:
            raise ExecutionFailure("BUDGET_POLICY_INVALID")
        self.tokens = limits["total_tokens"]
        self.model_calls = limits["model_calls"]
        self.tool_calls = limits["tool_calls"]
        self.output_tokens = limits["output_tokens"]
        self.max_repairs = limits["max_repairs"]
        expires = monotonic() + limits["duration_seconds"]
        self.deadline = min(deadline, expires) if deadline is not None else expires
        self._turn = 0
        self._reserved = set()
        self._overdrawn = Event()
        self._soft_reported = False
        self._token_notice_lock = Lock()
        # 在线自适应：按真实用量校准 token 估算，并按观测到的调用耗时调整输出上限。
        self.model_name = None
        self.latency_ms = None
        self.calibration = 1.0
        self.calibration_samples = 0

    def observe_model_call(self, duration_ms, estimated_tokens=None, actual_input_tokens=None, output_tokens=None):
        """记录每次真实模型调用：EWMA 延迟与 token 估算校准系数。"""
        if isinstance(duration_ms, (int, float)) and duration_ms >= 0:
            current = float(duration_ms)
            self.latency_ms = round(current, 2) if self.latency_ms is None else round(
                self.latency_ms * 0.7 + current * 0.3, 2)
        if (isinstance(estimated_tokens, (int, float)) and estimated_tokens > 0
                and isinstance(actual_input_tokens, int) and actual_input_tokens > 0):
            from .token_meter import update_calibration

            self.calibration, self.calibration_samples = update_calibration(
                self.calibration, self.calibration_samples, estimated_tokens, actual_input_tokens)
        return self

    def time_pressure(self, now=None):
        """按观测平均调用耗时预估剩余调用能否在期限内完成；<=1 表示时间充裕。"""
        if not self.latency_ms or self.model_calls <= 0:
            return 1.0
        current = monotonic() if now is None else now
        remaining_ms = (self.deadline - current) * 1000
        if remaining_ms <= 0:
            return 10.0
        return round(max(0.0, (self.latency_ms * self.model_calls) / remaining_ms), 4)

    def adaptive_output_cap(self, cap, now=None):
        """时间吃紧时按压力比例收缩单次输出上限，减少超时/截断，最低保留可写额度。"""
        if not isinstance(cap, int) or cap <= 0 or cap <= 256:
            return cap
        pressure = self.time_pressure(now)
        if pressure <= 1.0:
            return cap
        return max(256, min(cap, int(cap / pressure)))

    @property
    def consumed(self):
        return {
            "total_tokens": self.limits["total_tokens"] - self.tokens,
            "model_calls": self.limits["model_calls"] - self.model_calls,
            "tool_calls": self.limits["tool_calls"] - self.tool_calls,
        }

    def ensure_solvent(self):
        if self.token_budget_mode == "hard" and (
            self._overdrawn.is_set()
            or any(child._overdrawn.is_set() for child in self._reserved)
        ):
            raise ExecutionFailure("TOKEN_BUDGET_EXCEEDED")

    def take_model(self):
        self.ensure_solvent()
        if self.model_calls < 1:
            raise ExecutionFailure("MODEL_CALL_BUDGET_EXCEEDED")
        self.model_calls -= 1
        self._turn += 1
        return self._turn

    def take_tools(self, count):
        self.ensure_solvent()
        if type(count) is not int or not 0 <= count <= self.tool_calls:
            raise ExecutionFailure("TOOL_BUDGET_EXCEEDED")
        self.tool_calls -= count

    def charge_tokens(self, amount):
        if type(amount) is not int or amount < 0:
            raise ExecutionFailure("MODEL_USAGE_INVALID")
        if self.token_budget_mode == "hard" and amount > self.tokens:
            self.tokens = 0
            self._overdrawn.set()
            raise ExecutionFailure("TOKEN_BUDGET_EXCEEDED")
        self.tokens -= amount

    def soft_limit_notice(self, reservation):
        """Return one bounded notice when a soft reservation crosses the node target."""
        if self.token_budget_mode != "soft":
            return None
        with self._token_notice_lock:
            if self._soft_reported or self.tokens >= reservation:
                return None
            self._soft_reported = True
        return {
            "mode": "soft",
            "reason": "RESERVATION_EXCEEDS_NODE_TOKEN_TARGET",
            "node_limit_tokens": self.limits["total_tokens"],
            "remaining_tokens": self.tokens,
            "reservation_tokens": reservation,
        }

    def reserve(self, tokens, *, implementation=False):
        self.ensure_solvent()
        _check_deadline(self.deadline)
        calls = _CHILD_IMPLEMENTATION_CALLS if implementation else _CHILD_MODEL_CALLS
        if (type(tokens) is not int or not CHILD_MIN_TOKENS <= tokens <= CHILD_MAX_TOKENS
                or (
                    self.token_budget_mode == "hard"
                    and self.tokens - tokens < 2500
                )
                or self.model_calls <= calls
                or self.tool_calls - _CHILD_TOOL_CALLS < 2):
            raise ExecutionFailure("DELEGATION_BUDGET_EXCEEDED")
        child = Budget({
            "total_tokens": tokens, "model_calls": calls, "tool_calls": _CHILD_TOOL_CALLS,
            "output_tokens": self.output_tokens, "max_repairs": min(self.max_repairs, 1),
            "duration_seconds": _CHILD_SECONDS,
            "token_budget_mode": self.token_budget_mode,
        }, deadline=self.deadline)
        self.tokens -= tokens
        self.model_calls -= child.model_calls
        self.tool_calls -= child.tool_calls
        self._reserved.add(child)
        return child

    def release(self, child):
        if child in self._reserved:
            self._reserved.remove(child)
            # 子额度不足是真实超支，父节点即使还有额度也不得继续发布。
            if child._overdrawn.is_set():
                self._overdrawn.set()
            self.tokens += child.tokens
            self.model_calls += child.model_calls
            self.tool_calls += child.tool_calls


@dataclass
class ChildJob:
    id: str
    profile: str
    objective: str
    requirement_ids: tuple[str, ...]
    input_ids: tuple[str, ...]
    deliverable_ids: tuple[str, ...]
    budget: Budget
    bases: dict[str, str | None] = field(repr=False)
    cancel_event: Event = field(default_factory=Event, repr=False)
    status: str = "QUEUED"
    error_code: str | None = None
    artifacts: list[dict] = field(default_factory=list, repr=False)
    future: Future | None = field(default=None, repr=False)
    _lock: Lock = field(default_factory=Lock, repr=False)
    _inbox: list[str] = field(default_factory=list, repr=False)
    _sent: int = 0
    joined: bool = False

    def take_messages(self):
        """只在子模型回合边界读取本会话收到的补充要求。"""
        with self._lock:
            messages, self._inbox = self._inbox, []
        return messages


def _scope(values, allowed):
    if (not isinstance(values, list) or len(values) > len(allowed)
            or any(not isinstance(value, str) or value not in allowed for value in values)
            or len(set(values)) != len(values)):
        raise ExecutionFailure("DELEGATION_SCOPE_DENIED")
    return tuple(sorted(values))


def _public_artifact(artifact):
    return {key: artifact[key] for key in _ARTIFACT_FIELDS}


class DelegationManager:
    """单节点最多两个独立子会话。父会话控制命令，子线程只运行授权回调。"""

    def __init__(self, *, budget: Budget, allowed_requirements: set, allowed_inputs: set, output_ids: set,
                 candidate_sha: Callable, run_child: Callable, read_result: Callable, adopt: Callable,
                 record: Callable, cancelled: Callable[[], bool], secret=""):
        self.budget = budget
        self.allowed_requirements = frozenset(allowed_requirements)
        self.allowed_inputs = frozenset(allowed_inputs)
        self.output_ids = frozenset(output_ids)
        self.candidate_sha = candidate_sha
        self.run_child = run_child
        self.read_result = read_result
        self.adopt = adopt
        self.record = record
        self.cancelled = cancelled
        self.secret = secret
        self._jobs = {}
        self._closed = False
        self._pool = ThreadPoolExecutor(max_workers=_CHILDREN, thread_name_prefix="native-child")

    @property
    def has_children(self):
        return bool(self._jobs)

    def _private(self, text):
        return bool((self.secret and self.secret in text) or _CREDENTIAL.search(text))

    def _text(self, value, max_bytes):
        if not isinstance(value, str) or not value.strip():
            raise ExecutionFailure("DELEGATION_TEXT_INVALID")
        try:
            data = value.encode("utf-8")
        except UnicodeError:
            raise ExecutionFailure("DELEGATION_TEXT_INVALID") from None
        if len(data) > max_bytes:
            raise ExecutionFailure("DELEGATION_TEXT_INVALID")
        if self._private(value):
            raise ExecutionFailure("CREDENTIAL_MATERIAL_DETECTED")
        return value.strip()

    def _state(self, job):
        with job._lock:
            status = job.status
            return {
                "child_id": job.id, "profile": job.profile, "status": status,
                **({"budget_consumed": job.budget.consumed} if status not in _ACTIVE else {}),
                **({"code": job.error_code} if job.error_code else {}),
            }

    def _record(self, job, event_type, payload):
        self.record(job, event_type, {"profile": job.profile, **payload}, None)

    def _guard(self):
        if self.cancelled():
            raise ExecutionFailure("EXECUTION_CANCELED")
        _check_deadline(self.budget.deadline)

    def _job(self, child_id):
        if not isinstance(child_id, str) or child_id not in self._jobs:
            raise ExecutionFailure("DELEGATION_CHILD_NOT_FOUND")
        return self._jobs[child_id]

    def _collect_finished(self):
        for job in self._jobs.values():
            if job.future is not None and job.future.done():
                self.budget.release(job.budget)

    def spawn_agent(self, profile, objective, requirement_ids, input_ids, deliverable_ids, budget_tokens):
        self._guard()
        if self._closed:
            raise ExecutionFailure("DELEGATION_CLOSED")
        if not isinstance(profile, str) or profile not in _PROFILES:
            raise ExecutionFailure("DELEGATION_PROFILE_DENIED")
        objective = self._text(objective, OBJECTIVE_MAX_BYTES)
        requirements = _scope(requirement_ids, self.allowed_requirements)
        inputs = _scope(input_ids, self.allowed_inputs)
        outputs = _scope(deliverable_ids, self.output_ids if profile == "implementation" else frozenset())
        if profile == "implementation" and not outputs:
            raise ExecutionFailure("DELEGATION_SCOPE_DENIED")
        for existing in self._jobs.values():
            if set(outputs).intersection(existing.bases) and existing.status in _ACTIVE:
                raise ExecutionFailure("DELEGATION_OUTPUT_CONFLICT")
        deliverables = outputs if profile == "implementation" else ("review_report",)
        request = (profile, objective.casefold(), set(requirements), set(inputs), set(deliverables))
        if any(request == (job.profile, job.objective.casefold(), set(job.requirement_ids), set(job.input_ids),
                           set(job.deliverable_ids)) for job in self._jobs.values()):
            raise ExecutionFailure("DELEGATION_DUPLICATE")
        if len(self._jobs) >= _CHILDREN:
            raise ExecutionFailure("DELEGATION_LIMIT_REACHED")

        self._collect_finished()
        bases = {name: self.candidate_sha(name) for name in outputs}
        allocation = self.budget.reserve(_child_tokens(profile, outputs, budget_tokens, len(inputs)),
                                         implementation=profile == "implementation")
        job = ChildJob(new_id(), profile, objective, requirements, inputs, deliverables, allocation, bases)
        try:
            self._record(job, "agent.spawned", {
                "status": "QUEUED", "budget": dict(allocation.limits),
                "scope": {"requirement_ids": list(requirements), "input_ids": list(inputs),
                          "deliverable_ids": list(deliverables)},
            })
        except Exception:
            self.budget.release(allocation)
            raise
        self._jobs[job.id] = job
        try:
            job.future = self._pool.submit(self._run, job)
        except RuntimeError:
            self._finish(job, "FAILED", code="DELEGATION_START_FAILED")
            self.budget.release(allocation)
            raise ExecutionFailure("DELEGATION_START_FAILED") from None
        return {**self._state(job), "budget": dict(allocation.limits)}

    def _is_cancelled(self, job):
        return job.cancel_event.is_set() or self.cancelled()

    def _run(self, job):
        try:
            with job._lock:
                if self._is_cancelled(job):
                    raise ExecutionFailure("EXECUTION_CANCELED")
                self._record(job, "agent.started", {"status": "RUNNING"})
                job.status = "RUNNING"
            artifacts = self.run_child(job)
            if (not isinstance(artifacts, list) or len(artifacts) != len(job.deliverable_ids)
                    or {artifact["deliverable_id"] for artifact in artifacts} != set(job.deliverable_ids)):
                raise ExecutionFailure("DELEGATION_RESULT_INVALID")
            for artifact in artifacts:
                _public_artifact(artifact)
        except ExecutionFailure as error:
            code = error.code
            if code == "EXECUTION_CANCELED":
                self._finish(job, "CANCELED", code=code)
            else:
                self._finish(job, "FAILED", code=code)
        except Exception:
            self._finish(job, "FAILED", code="DELEGATION_CHILD_ERROR")
        else:
            self._finish(job, "SUCCEEDED", artifacts=artifacts)

    def _finish(self, job, status, *, code=None, artifacts=None):
        with job._lock:
            if self._is_cancelled(job):
                status, code, artifacts = "CANCELED", "EXECUTION_CANCELED", None
            event_type = {"SUCCEEDED": "agent.completed", "FAILED": "agent.failed", "CANCELED": "agent.canceled"}[status]
            payload = {"status": status, "budget_consumed": job.budget.consumed,
                       **({"code": code} if code else {}),
                       **({"artifacts": [_public_artifact(item) for item in artifacts]} if artifacts else {})}
            self._record(job, event_type, payload)
            job.status = status
            job.artifacts = artifacts or []
            job.error_code = code

    def wait_agent(self, child_id):
        job = self._job(child_id)
        if job.future is not None:
            while not job.future.done():
                self._guard()
                wait((job.future,), timeout=0.05)
            self._guard()
            try:
                job.future.result()
            except Exception:
                raise ExecutionFailure("DELEGATION_SESSION_ERROR") from None
        self._collect_finished()
        self.budget.ensure_solvent()
        result = self._state(job)
        if result["status"] == "SUCCEEDED":
            result["artifacts"] = [_public_artifact(item) for item in job.artifacts]
            if job.profile == "review":
                report = self.read_result(job, job.artifacts[0])
                if not isinstance(report, str):
                    raise ExecutionFailure("DELEGATION_RESULT_INVALID")
                if self._private(report):
                    raise ExecutionFailure("CREDENTIAL_MATERIAL_DETECTED")
                result["review_report"] = report.encode("utf-8")[:1600].decode("utf-8", errors="ignore")
        if not job.joined:
            self._record(job, "agent.joined", {"status": result["status"]})
            job.joined = True
        return result

    def list_agents(self):
        self._collect_finished()
        return [self._state(job) for job in self._jobs.values()]

    def send_message(self, child_id, message):
        self._guard()
        job = self._job(child_id)
        message = self._text(message, MESSAGE_MAX_BYTES)
        with job._lock:
            if job.status not in _ACTIVE or job.cancel_event.is_set():
                raise ExecutionFailure("DELEGATION_CHILD_NOT_ACTIVE")
            if job._sent >= _MAX_INBOX:
                raise ExecutionFailure("DELEGATION_INBOX_LIMIT")
            job._sent += 1
            job._inbox.append(message)
            self._record(job, "agent.input.queued", {"status": job.status, "count": job._sent})
        return {"child_id": job.id, "accepted": True}

    def _request_cancel(self, job):
        with job._lock:
            if job.status in _ACTIVE and not job.cancel_event.is_set():
                # 持锁登记请求，避免子会话先提交取消终态。
                job.cancel_event.set()
                self._record(job, "agent.cancel_requested", {"status": job.status})

    def cancel_agent(self, child_id):
        job = self._job(child_id)
        self._request_cancel(job)
        self._collect_finished()
        return self._state(job)

    def read_child_artifact(self, artifact_id):
        """只返回当前父会话已收取的、重新核验过的子会话产物。"""
        self._guard()
        self.budget.ensure_solvent()
        for job in self._jobs.values():
            if job.status != "SUCCEEDED" or not job.joined:
                continue
            for artifact in job.artifacts:
                if artifact["id"] == artifact_id:
                    return {"content": self.read_result(job, artifact), "sha256": artifact["sha256"]}
        raise ExecutionFailure("TOOL_CALL_DENIED")

    def adopt_agent_output(self, child_id, deliverable_id, expected_sha256):
        self._guard()
        self.budget.ensure_solvent()
        job = self._job(child_id)
        if not isinstance(deliverable_id, str) or deliverable_id not in job.bases:
            raise ExecutionFailure("DELEGATION_SCOPE_DENIED")
        if job.status != "SUCCEEDED" or job.future is None or not job.future.done():
            raise ExecutionFailure("DELEGATION_CHILD_NOT_READY")
        actual = self.candidate_sha(deliverable_id)
        if actual != expected_sha256 or actual != job.bases[deliverable_id]:
            raise ExecutionFailure("CANDIDATE_CONFLICT")
        artifact = next(entry for entry in job.artifacts if entry["deliverable_id"] == deliverable_id)
        content = self.read_result(job, artifact)
        self._guard()
        adopted = self.adopt(deliverable_id, expected_sha256, content)
        self._record(job, "agent.output.adopted", {
            "artifact_id": artifact["id"], "deliverable_id": deliverable_id, "sha256": artifact["sha256"],
        })
        return adopted

    def close(self):
        if self._closed:
            return
        self._closed = True
        session_error = False
        for job in self._jobs.values():
            try:
                self._request_cancel(job)
            except Exception:
                session_error = True
        self._pool.shutdown(wait=True)
        self._collect_finished()
        for job in self._jobs.values():
            if job.future is not None and job.future.exception() is not None:
                session_error = True
        if session_error:
            raise ExecutionFailure("DELEGATION_SESSION_ERROR")
        self.budget.ensure_solvent()
