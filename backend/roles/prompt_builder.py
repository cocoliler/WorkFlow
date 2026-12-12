"""Deterministic wire format for role prompts, separate from output validation."""

from functools import lru_cache
import json
import re


PROMPT_VERSION = "role-prompt/v13"
SCHEMA_VERSION = "role-output/v2"
CONTEXT_MARGIN = 128


class ContextProblem(ValueError):
    def __init__(self, code, diagnostic):
        super().__init__(diagnostic)
        self.code = code


def estimate_prompt_tokens(messages):
    """无专用 tokenizer 时按 UTF-8 字节及消息封装保守预留。"""
    return sum(len(message["content"].encode("utf-8")) + 8 for message in messages) + 16


def required_context_seqs(request):
    required = set(request.protected_source_seqs)
    required.update(message.seq for message in request.messages if message.role == "user")
    required.update(seq for issue in request.issues for seq in issue.source_seqs)
    if request.focus_reference_seq:
        required.add(request.focus_reference_seq)
    if request.draft:
        required.update(seq for group in request.draft.source_map.values() for seq in group)
    if request.initial_task:
        evidence = request.initial_task.evidence
        required.update(evidence.confirmed_source_seqs)
        required.update(seq for item in (*evidence.required_constraints, *evidence.pending_questions)
                        for seq in item.source_seqs)
    if request.working_review:
        review = request.working_review
        required.update(seq for entry in (*review.constraints, *review.goals, *review.entries, *review.assumptions)
                        for seq in entry.content.get("source_seqs", ()))
        required.update(seq for suggestion in review.suggestions for seq in suggestion.source_seqs)
        required.update(review.suggestion_message_seqs.values())
    return required


def fit_role_prompt(request, messages, limit=None, reserved_output=0):
    """核对实际序列化请求的快照与证据，只有可选历史允许从请求中移除。"""
    data = json.loads(messages[1]["content"])
    envelope = data if request.initial_task and "task" in data else None
    if envelope is not None:
        data = envelope["task"]
    expected = {message.seq: message for message in request.messages}
    rows = data.get("messages", ())
    included = {row["seq"]: row for row in rows}
    required = required_context_seqs(request)
    if len(included) != len(rows) or not included.keys() <= expected.keys():
        raise ContextProblem("context_evidence_missing", "请求含重复或超出任务快照的消息")
    for field in ("session_id", "logical_task_id", "input_version", "topic_id", "role"):
        if data.get(field) != getattr(request, field):
            raise ContextProblem("context_evidence_missing", f"请求快照字段不一致：{field}")
    for seq in sorted(required):
        source, row = expected.get(seq), included.get(seq)
        if not source or not row or row.get("text") != source.text:
            raise ContextProblem("context_evidence_missing", f"必需原文缺失：消息 #{seq}")
    for seq, row in included.items():
        source = expected[seq]
        if (not row.get("text")
                or any(row.get(field) != getattr(source, field) for field in ("session_id", "input_version", "role"))):
            raise ContextProblem("context_evidence_missing", f"请求消息范围不一致：#{seq}")
    if data.get("issues", []) != [issue.model_dump(mode="json", exclude_none=True) for issue in request.issues]:
        raise ContextProblem("context_evidence_missing", "请求缺少指定问题或处理依据")
    if request.draft:
        frozen = data.get("draft", {})
        if (frozen.get("id"), frozen.get("revision"), frozen.get("content")) != (
                request.draft.id, request.draft.revision, request.draft.content):
            raise ContextProblem("context_evidence_missing", "请求缺少当前候选稿正文或版本")
    if request.working_review:
        view = data.get("working_review", {})
        expected_view = request.working_review.model_dump(mode="json", exclude_none=True)
        for field in ("draft_id", "revision", "goals", "constraints", "entries"):
            if view.get(field) != expected_view[field]:
                raise ContextProblem("context_evidence_missing", f"请求缺少工作稿数据：{field}")
    if request.initial_task:
        initial = data.get("initial_task", {})
        if initial.get("evidence") != request.initial_task.evidence.model_dump(mode="json", exclude_none=True):
            raise ContextProblem("context_evidence_missing", "请求缺少初稿约束或澄清依据")

    estimated = estimate_prompt_tokens(messages)
    if limit and estimated + reserved_output + CONTEXT_MARGIN > limit:
        for row in rows:
            if estimated + reserved_output + CONTEXT_MARGIN <= limit:
                break
            if row["seq"] in required:
                continue
            included.pop(row["seq"])
            data["messages"] = list(included.values())
            messages = [messages[0], {**messages[1], "content": _encode(envelope or data)}, *messages[2:]]
            estimated = estimate_prompt_tokens(messages)
        if estimated + reserved_output + CONTEXT_MARGIN > limit:
            raise ContextProblem("context_exhausted", "必需上下文和预留输出超过模型容量")
    visible = request.model_copy(update={"messages": [message for message in request.messages if message.seq in included]})
    return messages, visible, {
        "input_version": request.input_version,
        "draft_revision": (request.draft.revision if request.draft else
                           request.working_review.revision if request.working_review else None),
        "cutoff_seq": max(expected, default=0),
        "required_refs": sorted(required),
        "included_refs": sorted(included),
        "estimated_input_tokens": estimated,
        "reserved_output_tokens": reserved_output,
    }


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


def _draft_context(base, new_text, *, sections=None, limit=8, max_item_bytes=None):
    content = base["content"]
    new_text = new_text.casefold()
    focus = set(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]{2}", new_text))
    entries = [
        (section, item) for section, value in content.items()
        for item in (value if isinstance(value, list) else [value]) if isinstance(item, dict) and "id" in item
    ]
    def score(entry):
        _, item = entry
        text = item.get("text", "")
        return (item["id"].casefold() in new_text, sum(word in text.casefold() for word in focus))

    return {
        "draft_id": base["draft_id"], "product_name": content["product_name"],
        "index": [{"section": section, "id": item["id"], "hint": item.get("text", "")[:80]}
                  for section, item in entries],
        "related_items": [{"section": section, "item": item} for section, item in sorted(
            (entry for entry in entries if (sections is None or entry[0] in sections)
             and (max_item_bytes is None or len(_encode(entry[1]).encode("utf-8")) <= max_item_bytes)),
            key=score, reverse=True,
        )[:limit]],
    }


def encode_task(request, *, review_targets=None):
    data = request.model_dump(mode="json", exclude_none=True)
    for field in ("protected_source_seqs", "peer_review_refs", "adaptive_convergence", "focused_collaboration"):
        if not data[field]:
            del data[field]
    if request.draft and request.draft.design_context:
        design = data["draft"]["design_context"]
        design.pop("review_target_ids", None)
        design.pop("ambiguous_ids", None)
        if "module_details" in design:
            design["module_details"] = design["module_details"][:6]
    data["allowed_roles"] = sorted(data["allowed_roles"])
    constraints = {}
    if review_targets is not None:
        constraints["review_target_ids"] = review_targets
        frozen = data["draft"]
        frozen.pop("analysis", None)
        protected = required_context_seqs(request)
        design = frozen.get("design_context", {})
        protected.update(seq for field in ("module_details", "design_decisions")
                         for item in design.get(field, ()) for seq in item.get("source_seqs", ()))
        for message in data["messages"]:
            if message["role"] == "user" or message["seq"] in protected:
                continue
            message.pop("analysis", None)
            text = message["text"]
            if len(text) > 320:
                message["text"] = text[:240] + "\n[历史发言节选，保留消息编号]\n" + text[-80:]
    nested = {}
    if request.initial_task:
        task = request.initial_task
        constraints["initial_requirements"] = task.policy.plan(template=task.template).requirements
        initial = data["initial_task"]
        if base := initial.get("base_draft"):
            new_seqs = set(task.new_source_seqs)
            protected = required_context_seqs(request)
            new_text = "\n".join(message.text for message in request.messages if message.seq in new_seqs)
            initial["base_draft"] = _draft_context(base, new_text)
            data["user_input"] = new_text
            for message in data["messages"]:
                if message["seq"] not in new_seqs and message["seq"] not in protected:
                    message["text"] = message["text"][:240]
                    message.pop("analysis", None)
        elif task.template.ref.version >= 2:
            # The messages already carry every user entry and its citation ID.
            data.pop("user_input", None)
            for field in ("draft_excerpt", "discussion_state", "initial_outline", "latest_specification"):
                data.pop(field, None)
            initial["template"] = {
                "ref": initial["template"]["ref"],
                "required_fields": [field.id for field in task.template.fields if field.required],
            }
        nested["initial_task"] = _ordered_object(initial, ("template", "policy", "evidence"), {
            "evidence": _ordered_object(initial["evidence"], ("required_constraints",)),
        })
    elif request.kind in {"statement", "challenge", "response", "integration", "scoring", "stance"}:
        user_messages = [message.text for message in request.messages if message.role == "user"]
        if len(request.user_input) > 320 and request.user_input == "\n".join(user_messages):
            data["user_input"] = request.user_input[:320] + "\n[完整用户输入见 messages]"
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


def compact_integration_messages(request, messages):
    """Shorten optional narrative while keeping the working draft and cited evidence."""
    task = json.loads(messages[1]["content"])
    protected = required_context_seqs(request)
    changed = False
    for message in task["messages"]:
        text = message["text"]
        if message["role"] == "user" or message["seq"] in protected or len(text) <= 1000:
            continue
        message["text"] = text[:600] + "\n\n[历史发言节选，保留消息编号]\n\n" + text[-300:]
        changed = True
    if changed:
        return [messages[0], {**messages[1], "content": _encode(task)}, *messages[2:]]
    return None


def retry_messages(messages, diagnostic, *, simple_outline=False):
    # Caller owns the immutable-by-convention base messages for this task.
    feedback = {"previous_validation_error": diagnostic}
    if diagnostic == "output_truncated" and simple_outline:
        feedback["format_instruction"] = (
            "前一次初稿超过输出上限。重新生成一个完整且可解析的 JSON 对象，用简短字段值覆盖必填视图。"
            "优先保留用户明确要求、硬约束、核心模块、主流程和来源引用。"
            "省略重复摘要、可选的 discussion_targets 和缺少依据的扩展内容，确保写完对象的闭合符号。"
        )
    elif diagnostic == "output_truncated":
        feedback["format_instruction"] = (
            "重新返回一个完整且可解析的 JSON 对象。压缩叙述，保留所有必填字段、问题编号、"
            "所需证据及验证条件。省略可选摘要和重复说明。"
        )
    elif re.fullmatch(r"literal_error at objections/\d+/severity", diagnostic):
        feedback["format_instruction"] = (
            "重新返回完整 JSON 对象并修正诊断所指异议的 severity。"
            "只用 minor（轻微）、major（实质）、blocking（必须先解决才能成稿）。"
            "routine 和 tradeoff 不用 blocking。保留异议原意、来源和关闭条件。"
        )
    elif diagnostic.startswith("a value objection needs ") or re.fullmatch(
        r"(?:objections/\d+/user_question is reserved for value objections|missing at objections/\d+/verification)",
        diagnostic,
    ):
        feedback["format_instruction"] = (
            "修复 objections 内部的条件字段。每条都填 verification，写可观察的关闭条件。"
            "只有必须由用户裁决的 value 异议才同时填写 user_question 和 user_decision_scope；"
            "其他类型省略这两个字段，将验证方法填入该条的 verification。"
            "保留有依据的风险；质疑任务确实无实质异议时，填写 no_new_issues=true 和 objections=[]。"
        )
    elif diagnostic.startswith("invalid_json at "):
        feedback["format_instruction"] = (
            "重新生成一个完整的 JSON 对象。正文全部放进字符串字段，转义字符串内的双引号、反斜杠和换行。"
            "对象外不写 Markdown 代码围栏、说明或第二个 JSON 对象，不使用尾随逗号。"
        )
        if simple_outline:
            feedback["format_instruction"] += (
                "用简短的自然中文填写初稿，省略重复摘要与可选的 discussion_targets，"
                "保留必填内容、用户约束、主要流程及必要的来源引用。"
            )
    elif diagnostic.startswith("extra_forbidden at "):
        feedback["format_instruction"] = (
            "诊断中的路径指向包含非法键的对象。按当前任务 JSON Schema 核对该对象及其子对象，"
            "删除未声明的键，将有依据的有效内容放入契约允许的字段。保留合法的父字段与必填字段，"
            "并返回完整 JSON 对象。不要把未知字段移到另一层。"
        )
    return [*messages, {"role": "user", "content": _encode(feedback)}]
