"""模型候选的严格结构校验及阻塞问题整理。"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable

from pydantic import TypeAdapter, ValidationError

from backend.planning.se_contracts import AssumptionImpact, RunFailureCode, TaskProposal
from backend.planning.se_contracts.base import BodyText
from backend.planning.se_contracts.constants import MAX_BLOCKING_QUESTIONS, MAX_BODY_BYTES

from .types import ProviderResponse


class ProposalError(Exception):
    """结构问题只保留本地语句和安全的 JSON Pointer。"""

    def __init__(self, code: RunFailureCode, detail: str, path: str = "") -> None:
        super().__init__(f"{path}: {detail}" if path else detail)
        self.code = code
        self.path = path


class _UnsafeJson(ValueError):
    """JSON 文本预检失败，错误信息中没有原始字段或值。"""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _UnsafeJson("JSON 对象包含重复键")
        result[key] = value
    return result


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise _UnsafeJson("JSON 不允许非有限数")
    return number


def _reject_constant(_: str) -> None:
    raise _UnsafeJson("JSON 不允许非有限数")


def _schema_fields(schema: dict) -> set[str]:
    """提取已知字段供定位使用，避免回显模型可自行命名的任意额外键。"""
    result = set(schema.get("properties", {}))
    for value in schema.values():
        if isinstance(value, dict):
            result.update(_schema_fields(value))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    result.update(_schema_fields(item))
    return result


_SCHEMA_FIELDS = _schema_fields(TaskProposal.model_json_schema()) | {"spec", "task"}
_MAX_REPORTED_ERRORS = 5
_MAX_QUESTION_CHARS = TypeAdapter(BodyText).json_schema()["maxLength"]
_FIELD_HINTS = {
    "inputs": "inputs 仅允许 kind/task_id/deliverable_id（kind=task）或 kind/requirement_id（kind=spec）",
    "deliverables": "deliverables 仅允许 id/text/target_path",
    "assumptions": "assumptions 仅允许 id/text/impact",
    "tasks": ("task 仅允许 task_id/name/description/category/stage/priority/assigned_role/dependencies/"
              "inputs/deliverables/acceptance_criteria/source_requirement_ids/rationale/assumptions/estimated_effort"),
}
_INPUT_KIND_HINT = "inputs 的 kind 只能是 task（配合 task_id、deliverable_id）或 spec（配合 requirement_id）"


def _structure_hints(errors):
    hints = []
    for item in errors:
        location = tuple(item["loc"])
        if item["type"] in {"union_tag_invalid", "union_tag_not_found"} and "inputs" in location:
            hint = _INPUT_KIND_HINT
        elif item["type"] == "extra_forbidden":
            base = location[:-1] if location else ()
            for container in ("inputs", "deliverables", "assumptions"):
                if container in base:
                    hint = _FIELD_HINTS[container]
                    break
            else:
                hint = _FIELD_HINTS["tasks"] if base[:1] == ("tasks",) and len(base) >= 2 else None
        else:
            continue
        if hint and hint not in hints:
            hints.append(hint)
    return "；".join(hints[:3])


def _pointer(location: tuple[str | int, ...]) -> str:
    # 复合输入类型的 spec/task 只是 Pydantic 判别分支，JSON Pointer 省略该段。
    segments = []
    for part in location:
        if part in {"spec", "task"}:
            continue
        segments.append(str(part) if isinstance(part, int) or part in _SCHEMA_FIELDS else "*")
    return "".join(f"/{part}" for part in segments)


def parse_response_object(response: ProviderResponse) -> dict:
    """对所有 PM 请求统一执行 JSON 截断、大小和键检查。"""
    if response.finish_reason == "length":
        raise ProposalError(RunFailureCode.MODEL_TRUNCATED, "模型回复在输出完成前被截断")
    content = response.content
    if content is None or not content.strip():
        raise ProposalError(RunFailureCode.MODEL_EMPTY, "模型返回空白回复")
    if len(content) > MAX_BODY_BYTES:
        raise ProposalError(RunFailureCode.MODEL_SCHEMA, "模型回复超出解析大小上限")

    issue = None
    try:
        if len(content.encode("utf-8")) > MAX_BODY_BYTES:
            raise _UnsafeJson("模型回复超出解析大小上限")
        data = json.loads(
            content, object_pairs_hook=_unique_object, parse_float=_finite_float, parse_constant=_reject_constant
        )
        if not isinstance(data, dict):
            raise _UnsafeJson("回复必须是一个 JSON 对象")
    except _UnsafeJson as error:
        issue = str(error)
    except json.JSONDecodeError as error:
        issue = f"JSON 文本无效（第 {error.lineno} 行，第 {error.colno} 列）"
    except (ValueError, RecursionError):
        issue = "JSON 编码、数字或嵌套层级无效"
    if issue:
        raise ProposalError(RunFailureCode.MODEL_SCHEMA, issue)
    return data


def parse_proposal(response: ProviderResponse) -> TaskProposal:
    data = parse_response_object(response)
    _check_estimate_literal(data)
    try:
        proposal = TaskProposal.model_validate_json(response.content, strict=True)
    except ValidationError as error:
        errors = error.errors(include_input=False, include_context=False, include_url=False)
        details = [(_pointer(item["loc"]), item["type"]) for item in errors[:_MAX_REPORTED_ERRORS]]
    else:
        _check_finite_estimates(proposal)
        return proposal
    path = details[0][0]
    locations = "、".join(f"{location or '/'} ({kind})" for location, kind in details)
    hint = _structure_hints(errors)
    detail = f"提案结构不符合契约，检查 {locations}" + (f"；{hint}" if hint else "")
    raise ProposalError(RunFailureCode.MODEL_SCHEMA, detail, path)


def _check_estimate_literal(data: dict) -> None:
    """Pydantic 的 Literal[True] 会接受数值 1，预检 JSON 字面值。"""
    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        return
    for index, task in enumerate(tasks):
        effort = task.get("estimated_effort") if isinstance(task, dict) else None
        if isinstance(effort, dict) and "is_estimate" in effort and effort["is_estimate"] is not True:
            raise ProposalError(
                RunFailureCode.MODEL_SCHEMA,
                "工时估算标记必须是 JSON true",
                f"/tasks/{index}/estimated_effort/is_estimate",
            )


def _check_finite_estimates(proposal: TaskProposal) -> None:
    """Pydantic 会把超大 JSON 整数转换为浮点无穷，校验转换结果。"""
    for index, task in enumerate(proposal.tasks):
        effort = task.estimated_effort
        if effort is not None:
            for field in ("min_hours", "max_hours"):
                if not math.isfinite(getattr(effort, field)):
                    raise ProposalError(
                        RunFailureCode.MODEL_SCHEMA,
                        "工时估算必须为有限数",
                        f"/tasks/{index}/estimated_effort/{field}",
                    )


def with_blocking_questions(proposal: TaskProposal, extra_questions: Iterable[str] = ()) -> TaskProposal:
    """保留原问题、模块问题与关键假设，并在上限内追加可追溯的确认问题。"""
    questions: list[str] = []
    for question in (*proposal.blocking_questions, *extra_questions):
        if not _add_question(questions, question):
            raise ProposalError(
                RunFailureCode.MODEL_SCHEMA,
                "阻塞问题已达契约上限，无法完整表达全部问题",
                "/blocking_questions",
            )
    for task in proposal.tasks:
        for assumption in task.assumptions:
            if assumption.impact is not AssumptionImpact.CRITICAL:
                continue
            reference = f"请确认任务 {task.task_id} 的关键假设 {assumption.id}？"
            question = f"{reference}\n{assumption.text}"
            if _contains_question(questions, reference) and _contains_question(questions, assumption.text):
                continue
            if _add_question(questions, question):
                continue
            # 组合问句放不下时先追加较长项，避免短项占走唯一的大空位。
            longer, shorter = sorted((reference, assumption.text), key=len, reverse=True)
            if not (_add_question(questions, longer) and _add_question(questions, shorter)):
                raise ProposalError(
                    RunFailureCode.MODEL_SCHEMA,
                    "阻塞问题已达契约上限，无法完整表达所有关键假设",
                    "/blocking_questions",
                )
    if questions == proposal.blocking_questions:
        return proposal
    return TaskProposal.model_validate(
        {"schema_version": proposal.schema_version, "tasks": proposal.tasks, "blocking_questions": questions},
        strict=True,
    )


def _contains_question(questions: list[str], question: str) -> bool:
    wrapped = f"\n{question}\n"
    return any(wrapped in f"\n{existing}\n" for existing in questions)


def _add_question(questions: list[str], question: str) -> bool:
    if _contains_question(questions, question):
        return True
    if len(question) > _MAX_QUESTION_CHARS:
        return False
    if len(questions) < MAX_BLOCKING_QUESTIONS:
        questions.append(question)
        return True
    # 已用足条数时保留原问题行，在仍有空间的条目中追加完整问题。
    for index in range(len(questions) - 1, -1, -1):
        combined = f"{questions[index]}\n{question}"
        if len(combined) <= _MAX_QUESTION_CHARS:
            questions[index] = combined
            return True
    return False
