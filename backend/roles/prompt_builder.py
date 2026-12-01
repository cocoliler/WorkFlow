"""Deterministic wire format for role prompts, separate from output validation."""

from functools import lru_cache
import json


PROMPT_VERSION = "role-prompt/v6"
SCHEMA_VERSION = "role-output/v2"


def policy_version(request):
    if request.initial_task is None:
        return "default"
    ref = request.initial_task.policy.ref
    return f"{ref.id}/v{ref.version}"


@lru_cache(maxsize=64)
def stable_system(prompt_version, schema_version, policy, role, kind, global_rules, instructions, spec_schema_index):
    header = f"Prompt {prompt_version} | Schema {schema_version} | Policy {policy} | {role}/{kind}"
    lines = (*global_rules, header, *instructions)

    def byte_length(value):
        # The system is a string inside the JSON messages envelope.
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8")) - 2

    schema_size = byte_length(instructions[-1])
    if spec_schema_index is not None:
        schema_size += byte_length(instructions[spec_schema_index])
    role_size = byte_length(instructions[0])
    sizes = (
        ("role_instruction", role_size),
        ("json_schema", schema_size),
        ("system_instructions", sum(map(byte_length, lines)) - schema_size - role_size),
    )
    return "\n".join(lines), sizes


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _ordered_object(data, first=(), nested=None):
    keys = (*[key for key in first if key in data], *sorted(data.keys() - set(first)))
    nested = nested or {}
    return "{" + ",".join(f"{_encode(key)}:{nested[key] if key in nested else _encode(data[key])}"
                          for key in keys) + "}"


def encode_task(request):
    data = request.model_dump(mode="json", exclude_none=True)
    data["allowed_roles"] = sorted(data["allowed_roles"])
    constraints = {}
    nested = {}
    if request.initial_task:
        task = request.initial_task
        constraints["initial_requirements"] = task.policy.plan(template=task.template).requirements
        initial = data["initial_task"]
        nested["initial_task"] = _ordered_object(initial, ("template", "policy", "evidence"), {
            "evidence": _ordered_object(initial["evidence"], ("required_constraints",)),
        })
    if request.working_review:
        constraints["draft_target_ids"] = sorted(request.working_review.target_ids)
        nested["working_review"] = _ordered_object(data["working_review"],
            ("draft_id", "revision", "product_name", "goals", "constraints"))
    if constraints:
        data["_task_constraints"] = constraints
    # Reorder existing snapshot fields only. Scoped evidence and drafted
    # decisions stay in their original arrays and are rebuilt per task.
    return _ordered_object(data, ("input_version", "user_input", "draft", "initial_outline",
                                  "initial_task", "working_review"), nested)


def retry_messages(messages, diagnostic):
    # Caller owns the immutable-by-convention base messages for this task.
    feedback = {"previous_validation_error": diagnostic}
    if diagnostic.startswith("invalid_json at "):
        feedback["format_instruction"] = (
            "重新生成一个完整的 JSON 对象。正文全部放进字符串字段，转义字符串内的双引号、反斜杠和换行。"
            "对象外不写 Markdown 代码围栏或说明，不使用尾随逗号。"
        )
    return [*messages, {"role": "user", "content": _encode(feedback)}]
