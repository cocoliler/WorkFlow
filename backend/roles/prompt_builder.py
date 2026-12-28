"""Deterministic wire format for role prompts, separate from output validation."""

from functools import lru_cache
import json
import re

from backend.initial_drafts.collaboration import draft_entry_source_seqs


PROMPT_VERSION = "role-prompt/v88"
SCHEMA_VERSION = "role-output/v3"
CONTEXT_MARGIN = 128

SCORE_EVIDENCE_RULES = (
    "支持方案的依据写入顶层 source_seqs。逐项核对，符合约束时 constraint_source_seqs 填 []。"
    "只有违反用户硬约束才从 _task_constraints.user_source_seqs 填入冲突原话编号，"
    "并在 rationale 指明哪个方案违反哪条规则。此字段非空会直接排除该方案。"
)
DRAFT_SUGGESTION_LINK_RULES = (
    "独立补充用 advisory。重大风险或必须由用户决定的事项先写顶层 objections，"
    "处理建议直接写在该异议的 proposed_resolution，省略重复的 draft_suggestions。"
    "如需保留单独的关联建议，把它的 target_id 原样写进对应 objections[].draft_refs。"
    "major 建议需要同目标的 major 或 blocking 异议，blocking 建议需要同目标的 blocking 异议。"
    "requires_user_confirmation=true 需要同目标的 divergence=value 异议。异议填写 description、"
    "verification 和 source_seqs。value 异议还要填写 user_question、user_decision_scope，"
    "并从 allowed_roles 中选择 owner_role。"
)


CANDIDATE_SCOPE_RULES = (
    "requirement_scopes 是以本稿需求 ID 为键的对象，每项仅含 module_ids、constraint_ids 和可选的 scope。"
    "scope=modules 须有非空 module_ids，已列模块时可省略 scope。scope=global 须用空 module_ids，"
    "跨多个模块的行为仍列出所有相关模块，不能同时标为 global。归属不明时省略该条映射。"
    "module_ids 和 constraint_ids 分别从 _task_constraints.allowed_module_ids 和 allowed_constraint_ids "
    "逐字选取且不重复，无关联约束时 constraint_ids 填 []。"
)


CANDIDATE_EVIDENCE_RULES = (
    "confirmed_assumptions 仅记录用户明确确认的事实，以当前有效的用户原话为准。"
    "角色提案、主持人的暂定默认及待验证事项在 supplemental_text 标注状态和验证条件，"
    "不要写成已经确认的事实或强制验收口径。用户不要求某行为时，不能自行改成禁止该行为。"
    "同一操作在不同前置状态下有不同结果时，分别写明触发条件和可观察结果，"
    "避免在全局与模块间定义互斥的行为。输入语法、是否预处理、触发时机与错误时的状态分别保留。"
    "保留公式、异常与例外条件。区分操作当下与用户后续操作。"
    "development_constraints 和 technical_constraints 只列有项目来源的约束。不要抄写本指令。"
)

class ContextProblem(ValueError):
    def __init__(self, code, diagnostic):
        super().__init__(diagnostic)
        self.code = code


def scored_tradeoff_ids(request):
    """评分覆盖范围由本轮已分派的权衡问题决定。"""
    return sorted({issue.issue_id for issue in request.issues if issue.kind == "tradeoff"})


def user_source_seqs(request):
    """可充当用户硬约束出处的消息编号。"""
    return sorted(message.seq for message in request.messages if message.role == "user")


def estimate_prompt_tokens(messages):
    """无专用 tokenizer 时按 UTF-8 字节及消息封装保守预留。"""
    return sum(len(message["content"].encode("utf-8")) + 8 for message in messages) + 16


def candidate_output_estimate(request):
    """Plan a single JSON response, including lineage and acceptance, without counting history twice."""
    if request.kind != "draft" or request.revision_focus:
        return 0
    working = request.working_review
    modules = sum(item.section == "modules" for item in working.entries) if working else 0
    count = max(len(request.previous_requirement_ids), len(request.draft.source_map) if request.draft else 0)
    # Allow global fields plus per-item criteria, source map and scope. These
    # are estimates, never instructions to produce a fixed number of items.
    estimate = 1024 + max(256 * count, 1024 * modules)
    if request.draft:
        baseline = {"content": request.draft.content, "source_map": request.draft.source_map}
        for key in ("requirement_scopes", "design_decisions"):
            baseline[key] = (request.draft.design_context or {}).get(key, [])
        estimate = max(estimate, len(_encode(baseline).encode("utf-8")) + 512)
    return estimate


def required_context_seqs(request):
    required = set(request.protected_source_seqs)
    required.update(message.seq for message in request.messages if message.role == "user")
    required.update(seq for issue in request.issues for seq in issue.source_seqs)
    if request.kind == "draft":
        required.update(seq for issue in request.issues for seq in issue.closure_source_seqs or ())
    if request.focus_reference_seq:
        required.add(request.focus_reference_seq)
    if request.draft:
        required.update(seq for group in request.draft.source_map.values() for seq in group)
        design = request.draft.design_context or {}
        required.update(seq for field in ("module_details", "design_decisions", "flow_index")
                        for item in design.get(field, ()) for seq in draft_entry_source_seqs(item))
    if request.initial_task:
        evidence = request.initial_task.evidence
        required.update(evidence.confirmed_source_seqs)
        required.update(request.initial_task.new_source_seqs)
        required.update(seq for question in request.initial_task.previous_questions for seq in question.source_seqs)
        required.update(seq for item in (*evidence.required_constraints, *evidence.pending_questions)
                        for seq in item.source_seqs)
    if request.working_review:
        review = request.working_review
        required.update(seq for entry in (*review.constraints, *review.goals, *review.entries, *review.assumptions)
                        for seq in entry.source_seqs)
        required.update(seq for suggestion in review.suggestions for seq in suggestion.source_seqs)
        required.update(review.suggestion_message_seqs.values())
    return required


def read_prompt_data(messages, *, expected=None, index=1):
    """回读最终发出的 JSON。分片可直接核对该单元构造的必要上下文。"""
    try:
        user = messages[index]
        data = json.loads(user["content"]) if user["role"] == "user" else None
    except (IndexError, KeyError, TypeError, ValueError):
        data = None
    if not isinstance(data, dict) or (expected is not None and data != expected):
        raise ContextProblem("context_evidence_missing", "实际请求缺少必要的任务或分片数据")
    return data


def _wire_draft(draft):
    # The public target list travels separately. The local index can contain
    # generated aliases and ambiguity markers, but no module may be dropped.
    context = draft.get("design_context")
    if context:
        for key in ("review_target_ids", "ambiguous_ids"):
            context.pop(key, None)
    return draft


def show_citations(request):
    return request.adaptive_convergence and request.kind in {
        "statement", "challenge", "response", "integration", "scoring", "stance", "draft", "review",
    }


def fit_role_prompt(request, messages, limit=None, reserved_output=0):
    """核对实际序列化请求的快照与证据，只有可选历史允许从请求中移除。"""
    data = read_prompt_data(messages)
    envelope = data if request.initial_task and "task" in data else None
    if envelope is not None:
        data = envelope["task"]
    if not isinstance(data, dict):
        raise ContextProblem("context_evidence_missing", "请求缺少任务快照")

    expected = {message.seq: message for message in request.messages}
    rows = data.get("messages")
    if not isinstance(rows, list) or any(not isinstance(row, dict) or type(row.get("seq")) is not int for row in rows):
        raise ContextProblem("context_evidence_missing", "请求缺少有效的消息记录")
    included = {row["seq"]: row for row in rows}
    required = required_context_seqs(request)
    if len(included) != len(rows) or not included.keys() <= expected.keys():
        raise ContextProblem("context_evidence_missing", "请求含重复或超出任务快照的消息")
    fields = request.model_dump(mode="json", exclude_none=True)
    fields["allowed_roles"] = sorted(request.allowed_roles)
    if not request.peer_review_refs:
        del fields["peer_review_refs"]
    for field in (
        "session_id", "logical_task_id", "input_version", "topic_id", "topic", "role", "kind", "round",
        "allowed_roles", "focus", "focus_reference_seq", "directed", "peer_review_refs", "issues",
        "initial_outline", "working_review", "host_feedback", "revision_focus", "previous_requirement_ids",
        "candidate_options", "consensus", "agenda_only",
    ):
        if data.get(field) != fields.get(field):
            raise ContextProblem("context_evidence_missing", f"请求快照字段不一致：{field}")
    if not request.initial_task:
        if data.get("draft_excerpt") != fields["draft_excerpt"]:
            raise ContextProblem("context_evidence_missing", "请求缺少指定分析对象正文")
        user_input = [request.user_input]
        if request.kind in {"statement", "challenge", "response", "integration", "scoring", "stance", "draft", "review"}:
            texts = [message.text for message in request.messages if message.role == "user"]
            if len(request.user_input) > 320 and request.user_input == "\n".join(texts):
                user_input.append(request.user_input[:320] + "\n[完整用户输入见 messages]")
        if data.get("user_input") not in user_input:
            raise ContextProblem("context_evidence_missing", "请求缺少当前用户输入")
    for seq in sorted(required):
        source, row = expected.get(seq), included.get(seq)
        if not source or not row or row.get("text") != source.text:
            raise ContextProblem("context_evidence_missing", f"必需原文缺失：消息 #{seq}")
    for seq, row in included.items():
        source = expected[seq]
        if (not row.get("text")
                or any(row.get(field) != getattr(source, field) for field in ("session_id", "input_version", "role"))):
            raise ContextProblem("context_evidence_missing", f"请求消息范围不一致：#{seq}")
    if request.draft:
        frozen = data.get("draft")
        if not isinstance(frozen, dict) or any(frozen.get(field) != value
                for field, value in _wire_draft(fields["draft"]).items() if field != "analysis"):
            raise ContextProblem("context_evidence_missing", "请求缺少当前候选稿正文、设计依据或版本")
    constraints = data.get("_task_constraints", {})
    if not isinstance(constraints, dict):
        raise ContextProblem("context_evidence_missing", "请求缺少任务限制")
    if show_citations(request) and constraints.get("citable_seqs") != list(included):
        raise ContextProblem("context_evidence_missing", "可引用消息范围与实际请求不一致")
    if request.working_review and request.kind == "integration" and request.adaptive_convergence:
        if constraints.get("suggestion_ids") != [s.suggestion_id for s in request.working_review.suggestions]:
            raise ContextProblem("context_evidence_missing", "整合建议编号与当前工作稿不符")
    if request.kind == "scoring" and constraints.get("scored_tradeoff_ids") != scored_tradeoff_ids(request):
        raise ContextProblem("context_evidence_missing", "请求缺少本轮评分问题范围")
    if request.kind in {"stance", "scoring"} and constraints.get("user_source_seqs") != user_source_seqs(request):
        raise ContextProblem("context_evidence_missing", "请求缺少本轮用户依据范围")
    if request.role == "reviewer" and request.draft:
        from .contracts import review_target_ids

        if constraints.get("review_target_ids") != sorted(key for key in review_target_ids(request.draft) if not key.startswith("@")):
            raise ContextProblem("context_evidence_missing", "请求缺少冻结稿评审目标")
        if request.scribe_contract:
            from .repair_plan import quote_catalog
            from .review_evidence import user_catalog
            if constraints.get("user_refs") != user_catalog(request.messages):
                raise ContextProblem("context_evidence_missing", "评审用户原文编号与任务快照不一致")
            if constraints.get("quote_refs") != quote_catalog(request.draft, constraints["review_target_ids"]):
                raise ContextProblem("context_evidence_missing", "评审引用与本版条文不一致")
    if request.working_review and constraints.get("draft_target_ids") != sorted(request.working_review.target_ids):
        raise ContextProblem("context_evidence_missing", "请求缺少工作稿目标")
    if request.initial_task:
        task = request.initial_task
        initial = data.get("initial_task")
        if not isinstance(initial, dict) or any(initial.get(field) != value
                for field, value in fields["initial_task"].items() if field not in {"template", "base_draft"}):
            raise ContextProblem("context_evidence_missing", "请求缺少初稿约束、澄清依据或任务身份")
        template = fields["initial_task"]["template"]
        if task.base_draft is None and task.template.ref.version >= 2:
            template = {"ref": template["ref"], "required_fields": [field.id for field in task.template.fields if field.required]}
        if (initial.get("template") != template
                or constraints.get("initial_requirements") != list(task.policy.plan(template=task.template).requirements)):
            raise ContextProblem("context_evidence_missing", "请求缺少初稿模板或必填项")
        if task.base_draft is None and task.template.ref.version < 2 and data.get("user_input") != request.user_input:
            raise ContextProblem("context_evidence_missing", "请求缺少当前用户输入")
        if task.base_draft:
            base = initial.get("base_draft")
            new_text = _initial_update_text(request)
            expected_base = _draft_context(fields["initial_task"]["base_draft"], new_text, limit=0)
            required_items = expected_base.pop("related_items")
            if (not isinstance(base, dict) or data.get("user_input") != new_text
                    or any(base.get(field) != value for field, value in expected_base.items())):
                raise ContextProblem("context_evidence_missing", "请求缺少工作稿基线或版本")
            # 分段另行按所分配章节核对正文，该处只核对整稿请求的显式目标。
            if envelope is None:
                related = base.get("related_items")
                if not isinstance(related, list) or any(item not in related for item in required_items):
                    raise ContextProblem("context_evidence_missing", "请求缺少用户指定的原稿条目正文")

    estimated = estimate_prompt_tokens(messages)
    if limit and estimated + reserved_output + CONTEXT_MARGIN > limit:
        for row in rows:
            if estimated + reserved_output + CONTEXT_MARGIN <= limit:
                break
            if row["seq"] in required:
                continue
            included.pop(row["seq"])
            if show_citations(request):
                constraints["citable_seqs"] = list(included)
            data["messages"] = list(included.values())
            messages = [messages[0], {**messages[1], "content": _encode(envelope or data)}, *messages[2:]]
            estimated = estimate_prompt_tokens(messages)
        read_prompt_data(messages, expected=envelope or data)
        if estimated + reserved_output + CONTEXT_MARGIN > limit:
            raise ContextProblem("context_exhausted", f"必需上下文与预留输出共需约 {estimated + reserved_output + CONTEXT_MARGIN} token，模型容量为 {limit}")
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
def stable_system(prompt_version, schema_version, policy, role, kind, global_rules, instructions):
    header = f"Prompt {prompt_version} | Schema {schema_version} | Policy {policy} | {role}/{kind}"
    lines = (*global_rules, header, *instructions)

    def byte_length(value):
        # The system is a string inside the JSON messages envelope.
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8")) - 2

    schema_size = byte_length(instructions[-1])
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


def _initial_update_text(request):
    new_seqs = set(request.initial_task.new_source_seqs)
    return "\n".join(message.text for message in request.messages if message.seq in new_seqs)


def _draft_context(base, new_text, *, sections=None, limit=8, max_item_bytes=None):
    content = base["content"]
    new_text = new_text.casefold()
    focus = set(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]{2}", new_text))
    entries = [
        (section, item) for section, value in content.items()
        for item in (value if isinstance(value, list) else [value]) if isinstance(item, dict) and "id" in item
    ]
    scoped = [(section, item) for section, item in entries if sections is None or section in sections]
    explicit = [item for _, item in scoped if re.search(
        rf"(?<![a-z0-9_.:-]){re.escape(item['id'].casefold())}(?![a-z0-9_-]|[.:][a-z0-9])", new_text)]
    # 显式修改对象及直接依赖需要正文。仅推测相关的条目受数量和长度限制。
    required_ids = {item["id"] for item in explicit}
    for item in explicit:
        required_ids.update(ref for field in ("depends_on", "interacts_with", "scenario_ids", "risk_ids", "actor_ids", "module_ids")
                            for ref in item.get(field, ()))
        required_ids.add(item.get("parent_id"))
        required_ids.update(step[key] for step in item.get("steps", ()) for key in ("module_id", "actor_id") if key in step)
    required = [(section, item) for section, item in entries if item["id"] in required_ids]
    optional = [(section, item) for section, item in scoped if limit and item["id"] not in required_ids
                and (max_item_bytes is None or len(_encode(item).encode("utf-8")) <= max_item_bytes)]
    optional.sort(key=lambda entry: sum(word in entry[1].get("text", "").casefold() for word in focus), reverse=True)

    return {
        "draft_id": base["draft_id"], "input_version": base["input_version"],
        "revision": base["revision"], "product_name": content["product_name"],
        "index": [{"section": section, "id": item["id"], "hint": item.get("text", "")[:80]}
                  for section, item in entries],
        "related_items": [{"section": section, "item": item} for section, item in
                          (*required, *optional[:max(0, limit - len(required))])],
    }


def input_rules(request, *, bind_format=False):
    """Only fixed, server-owned instructions may be added to the system prefix."""
    if request.scribe_contract:
        from discussion_orchestration.candidate_scope import (
            RAW_INPUT_HINT, RELOAD_HINT, SQLITE_HINT, STORED_VALUE_HINT, raw_numeric_grammar,
            separate_reload, specified_reload, sqlite_only, unchanged_storage, upstream_inputs, UPSTREAM_HINT,
            saved_on_reload, UNSAVED_HINT,
        )
        users = {m.seq: m.text for m in request.messages if m.role == "user"}
        rules = []
        if raw_numeric_grammar(users):
            if request.kind == "draft" and not request.draft:
                binding = (
                    '如有 _task_constraints.input_format_source，在对应输入需求中写 "text":"@input_format"。'
                    "这个标识只使用一次，只能单独作为需求 text。程序将按本条用户来源还原原句，不必改写。"
                    if bind_format else "如有 _task_constraints.input_format_source，将该用户原句直接写在输入操作的需求 text，"
                )
                rules.append(
                    binding +
                    "保留范围、符号、位数、前导零和空格处理。不要单独拆一条需求。"
                    "前导零是数字，计入位数；空格保留在原串中就无法匹配数字格式，二者绝不能并列为合法。"
                    "以 input_acceptance_sources 的原文为验收依据，禁止添加讨论中假设的额外输入值。"
                    "不写正则和控件实现建议。已回应的阻断仍须按条文复核。"
                )
            else:
                rules.append(RAW_INPUT_HINT)
                if request.kind == "challenge":
                    rules.append("用户明确允许前导零时，前导零占一位半角数字。若位数和数值范围都满足，"
                                 "按十进制整数处理。不得以惯例推翻明文约定或要求用户再确认已给出的规则。")
                if request.kind == "integration":
                    rules.append("只汇总新增决定。不要把前导零与空格并列为可接受字符。"
                                 "已明确的输入规则在共识中引用用户原句，不自行改写。")
                if request.kind == "initial_outline":
                    rules.append(
                        "数字规则只在一个业务模块中按 _task_constraints.input_format_source 原句写一次（如有）。"
                        "其余位置引用该模块，不重述格式。验收只用用户给出的例子。前导零计入位数。"
                        "格式已由用户确定，不再询问是否去空格。按原始字符进行校验，匹配失败沿用用户的异常处理。"
                        "不生成 plain_summary，不为解释规则而增加段落。输出单行紧凑 JSON。"
                    )
        if separate_reload(users):
            rules.append(RELOAD_HINT)
            if request.kind in {"initial_outline", "integration", "draft"}:
                rules.append("分开写成功时的结果和用户随后刷新时的结果。初稿或讨论如把刷新写成成功触发的动作，"
                             "以用户原话为准，不能纳入共识和验收。")
        if saved_on_reload(users) and request.kind in {"initial_outline", "integration", "draft", "review"}:
            rules.append(UNSAVED_HINT)
            if request.kind == "draft":
                rules.append("未保存就刷新的验收直接沿用用户原句。拒写时的提示、所见编辑和恢复读取后的结果另列验收。")
        if unchanged_storage(users):
            rules.append(STORED_VALUE_HINT)
            if specified_reload(users):
                rules.append("按用户给出的顺序解读验收。恢复读取是测试环境重新可读的前提，刷新是随后触发的操作。"
                             "观察刷新后的显示结果。不得把恢复读取设计为自动动作或要求用户再保存，不就此追问。")
                if request.kind in {"initial_outline", "draft"}:
                    rules.append("涉及刷新时，目标和验收使用相同的主语和时点。保留当前编辑只描述写入失败当下，"
                                 "刷新后只按原文说明显示哪个版本，勿承诺仍保留未保存的编辑。"
                                 "一次失败操作与后续恢复步骤放在同一需求内，保留完整验收示例；不要把恢复步骤移到另一种异常下。")
            if request.kind in {"initial_outline", "integration", "draft"}:
                rules.append("直接按用户给出的验收顺序推演。已保存值和后来编辑的内容可以不同。"
                             "写入被拒绝当下保留编辑，原存储值未变时重新读取仍得到之前保存的内容。"
                             "不要开设两者是否相等的议题。")
            if request.kind == "initial_outline":
                rules.append("已给出异常提示及存储保护时，据此建立失败流程。留待讨论的页面呈现细节不构成用户阻断。")
        if request.kind in {"initial_outline", "draft", "integration"} and any(
                re.search(r"重启后|重新启动后", text) for text in users.values()):
            rules.append("用户已写明重启后可观察结果时，在对应验收中沿用原句，保留记录对象、状态与时间范围。"
                         "有效数据仍在不表示保留所有历史记录。仅在用户要求时才约定历史、轮询或自动推送。")
        if request.kind == "draft" and request.working_review:
            rules.append("交付标签由系统填充。特别是 technical_constraints 中的运行环境请写作普通句子，"
                         "例如‘程序在指定环境中运行’，用原文的具体环境替换示例，省略‘运行环境：’前缀。"
                         "用户明确要求逐项验收时按其粒度成稿。每项验收写操作后返回的具体字段值或错误码。")
            if not request.draft:
                rules.append("首稿的需求编号由系统分配，requirements 数组各项省略 id 和编号字段。")
        if upstream_inputs(users):
            rules.append(UPSTREAM_HINT)
        if sqlite_only(users):
            if request.kind in {"statement", "response"} and request.role == "architect":
                rules.append(SQLITE_HINT)
            elif request.kind in {"statement", "response"}:
                rules.append("只核对本角色相关的用户可见结果。并发要求按参与人、成功或失败、操作后状态描述。"
                             "不设计数据库的事务、锁和隔离级别。不得补设用户没有要求的资格或期限。"
                             "使用单行紧凑 JSON，闭合后立即停止。")
            else:
                rules.append("遵循用户的 SQLite 环境。保留验收中的并发结果，勿自行引入锁语法、数据库隔离级别或刷新机制。")
        return tuple(rules)
    return ()


def encode_task(request, *, review_targets=None):
    data = request.model_dump(mode="json", exclude_none=True)
    for field in ("protected_source_seqs", "peer_review_refs", "adaptive_convergence", "focused_collaboration"):
        if not data[field]:
            del data[field]
    if request.draft:
        _wire_draft(data["draft"])
    data["allowed_roles"] = sorted(data["allowed_roles"])
    constraints = {}
    if show_citations(request):
        constraints["citable_seqs"] = [message.seq for message in request.messages]
        if request.kind == "integration" and request.working_review:
            constraints["suggestion_ids"] = [s.suggestion_id for s in request.working_review.suggestions]
    if request.kind == "scoring":
        constraints["scored_tradeoff_ids"] = scored_tradeoff_ids(request)
    if request.kind in {"stance", "scoring"}:
        constraints["user_source_seqs"] = user_source_seqs(request)
    if request.kind in {"draft", "review", "response", "integration"} and len(request.issues) > 1:
        from .contracts import related_obligations
        related = related_obligations(request.issues)
        if related:
            constraints["related_obligations"] = related
    if review_targets is not None:
        constraints["review_target_ids"] = review_targets
        if request.scribe_contract:
            from .repair_plan import quote_catalog
            from .review_evidence import user_catalog
            constraints["quote_refs"] = quote_catalog(request.draft, review_targets)
            constraints["user_refs"] = user_catalog(request.messages)
        if request.issues:
            constraints["reassessment_ids"] = [issue.issue_id for issue in request.issues]
        unproven = [issue.issue_id for issue in request.issues if issue.closure_source_seqs == []]
        if unproven:
            constraints["must_remain_open"] = unproven
        frozen = data["draft"]
        frozen.pop("analysis", None)
    if request.kind == "draft":
        from .repair_plan import repair_plan, retained_criteria
        if not request.draft:
            constraints["acceptance_guidance"] = (
                "按用户列出的独立需求逐项成稿，不另拆每项的异常分支。每条需求内至少写一句完整的可观察验收："
                "具体输入或操作后，显示/返回具体字段、数值或提示原文。重启后也写出重新查询的具体值。"
                "不要只写动作、能力或抽象结论。每项 source_seqs 同时引用用户原始目标和相关补充说明。"
                "验收中用具体结果描述变化，保留用户的对象原词，不扩展无依据的功能。"
            )
        if request.scribe_contract and not request.draft:
            from discussion_orchestration.candidate_scope import explicit_input_format
            source = explicit_input_format({m.seq: m.text for m in request.messages if m.role == "user"})
            if source:
                constraints["input_format_source"] = source
                examples = [line.strip() for msg in request.messages if msg.role == "user"
                            for line in re.findall(r"(?:^|[。；;\n])验收[：:]([^。；;\n]{1,180})(?=[。；;\n]|$)", msg.text)]
                if examples:
                    constraints["input_acceptance_sources"] = examples[:4]
        if plan := repair_plan(request):
            constraints["repair_plan"] = plan
        if retain := retained_criteria(request):
            constraints["retain_criteria"] = retain
    if request.kind == "draft" and request.working_review:
        working = request.working_review
        constraints["allowed_module_ids"] = [e.target_id for e in working.entries if e.section == "modules"]
        constraints["allowed_constraint_ids"] = [e.target_id for e in working.constraints]
    if review_targets is not None or request.kind == "draft":
        protected = required_context_seqs(request)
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
        if request.scribe_contract and not task.base_draft:
            from discussion_orchestration.candidate_scope import explicit_input_format
            if source := explicit_input_format({m.seq: m.text for m in request.messages if m.role == "user"}):
                constraints["input_format_source"] = source
        initial = data["initial_task"]
        if base := initial.get("base_draft"):
            new_seqs = set(task.new_source_seqs)
            protected = required_context_seqs(request)
            new_text = _initial_update_text(request)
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
    elif request.kind in {"statement", "challenge", "response", "integration", "scoring", "stance", "draft", "review"}:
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


def review_evidence_prompt(request, messages):
    """Extend the provider prompt without changing saved review checkpoint keys."""
    if request.kind != "review":
        return messages
    hint = (
        "保留历史阻断前，请核对本版目标的完整正文、验收及相关顶层条目。"
        "开放阻断的 current_quote 必须指向本版实际存在且仍有问题的一整条原句。"
        "已消失的旧句、拼接句和仅复述历史结论均不能作为阻断依据。"
        "如冲突只剩在项目目标等其他条目，按证据复核旧目标，指出本版仍有冲突的真实目标。"
    )
    if any(issue.unchanged_criteria for issue in request.issues):
        hint += (
            "未修改条目的关闭依据也可在 description 使用简写“原验收[序号] 输入：具体场景 核对结果：具体结果”。"
            "序号从 1 起，只能选该问题 unchanged_criteria 中的条文，系统按编号还原原文。"
            "保留来源编号。依据不足时保持 open，开放建议不阻断 PASS。"
        )
    from discussion_orchestration.review_validation import split_current_quote
    from .repair_plan import quote_entries, requested_criterion, resolve_quote
    shared = {}
    removed_quotes = []
    for issue in request.issues:
        _, old_quote = split_current_quote(issue.description)
        if (request.draft and issue.severity == "blocking" and old_quote
                and not resolve_quote(list(quote_entries(request.draft, issue.target_item)), old_quote)):
            removed_quotes.append({"issue_id": issue.issue_id, "target_item": issue.target_item})
        if issue.severity == "blocking" and issue.closure_source_seqs and (clause := requested_criterion(issue.verification)):
            key = (issue.target_item, tuple(issue.successor_ids or ()), clause)
            shared.setdefault(key, []).append(issue)
    groups = []
    for issues in shared.values():
        if len(issues) > 1 and (sources := set.intersection(*(set(i.closure_source_seqs) for i in issues))):
            groups.append({"issue_ids": [i.issue_id for i in issues], "source_seqs": sorted(sources)})
    if groups:
        hint += (
            "以下各组的目标、整改验收和可用来源相同。每组先共用一次反例核对，"
            "再按各自原关闭条件逐个返回状态，禁止把另一个问题的通过直接当成本项通过。"
            + _encode(groups)
        )
    if removed_quotes:
        hint += (
            "以下问题的上版引文已不在本版目标中。用原反例分别检查本版需求正文、验收、项目目标和关联模块。"
            "若现行文字已经排除该反例且有关闭依据，关闭该编号并说明对应结果；若反例仍成立，指出本版实际造成冲突的条文。"
            + _encode(removed_quotes)
        )
    return [{**messages[0], "content": messages[0]["content"] + "\n" + hint}, *messages[1:]]


def retry_messages(messages, diagnostic, *, simple_outline=False, kind=None):
    from discussion_orchestration.candidate_scope import (
        RAW_INPUT_HINT, RELOAD_HINT, SQLITE_HINT, STORED_VALUE_HINT, UNSAVED_HINT, UPSTREAM_HINT,
    )

    # Caller owns the immutable-by-convention base messages for this task.
    feedback = {"previous_validation_error": diagnostic}
    duplicate_key = diagnostic == "output contains a duplicate JSON key"
    invalid_json = diagnostic.startswith("invalid_json at ")
    empty_json = diagnostic == "empty_json_output"
    invalid_format = invalid_json or duplicate_key or empty_json
    stance_refs = re.match(r"stances/\d+/(?:source_seqs|constraint_source_seqs) ", diagnostic)
    stance_conflict = diagnostic == "a supported option cannot declare a hard constraint conflict"
    scoring_coverage = diagnostic == "covered_issue_ids outside the scored tradeoffs"
    scoring_dimensions = diagnostic.startswith("missing at scorecard/options/")
    if messages and "Schema review/decision-v1 " in messages[0]["content"]:
        feedback["format_instruction"] = (
            "仅重交完整决定 JSON，省略重复说明。checks 只列新缺陷，current_quote 用本目标的 Q- 编号，"
            "阻断用 user_quote 的 U 编号、description 对象（scenario、expected、actual）和 closure_condition。旧问题逐条写 reassessments，保留证据，不续写、不补空白。"
        )
        if "closure_source_seqs" in diagnostic or "reassessments/" in diagnostic:
            feedback["format_instruction"] += (
                "复核项只含 issue_id、status、description、source_seqs，开放阻断另填本目标 current_quote。"
                "must_remain_open 与 closure_source_seqs 是只读输入，不得作为输出字段。"
            )
        if diagnostic.startswith(("REVISE requires", "NEEDS_INPUT requires", "PASS cannot")):
            feedback["format_instruction"] += (
                "请从冻结稿和原始需求重新判断，不沿用上次结论。先列有证据的阻断，再按开放项选结论。"
                "没有开放阻断必须 PASS，不能为维持退修结论而补造缺陷。当前没有代码或实测记录是正常现象。"
            )
        if "未修改条目的误报复核" in diagnostic:
            feedback["format_instruction"] += (
                "复核未修改目标上的旧问题时，若判为误报并关闭，description 必须逐字写出该目标的原验收条文"
                "（见 issues[].unchanged_criteria），并写“反例：具体输入与核对结果”（不少于四字），引用原始来源；"
                "只做转述或不写反例时保持 open。保留其余复核项与结论。"
            )
        if "仍有关键问题未关闭" in diagnostic:
            feedback["format_instruction"] += (
                "仍有阻断问题未关闭时不能 PASS。逐条为已解决的阻断给出关闭依据，未解决的保持 open 并返回 REVISE。"
            )
        if diagnostic in {"output_truncated", "timeout", "excessive_json_whitespace"}:
            feedback["format_instruction"] += (
                "本次不写可选建议。每个新阻断只写一个最短可复现反例和一句关闭条件，同因不展开。"
                "不省略独立阻断或历史复核；没有新增缺陷直接写 checks=[]。"
            )
    elif kind == "challenge" and diagnostic == RAW_INPUT_HINT:
        feedback["format_instruction"] = (
            "按用户明文规则核算原串的字符数和十进制值。前导零计入位数，不能仅因前导零就判无效。"
            "重查异议和验证结果，勿重复询问已确定的规则。保留其他有依据的问题。返回完整单行 JSON。"
        )
    elif kind in {"statement", "response", "integration"} and diagnostic in {
        RAW_INPUT_HINT, RELOAD_HINT, SQLITE_HINT, STORED_VALUE_HINT, UNSAVED_HINT, UPSTREAM_HINT,
    }:
        feedback["format_instruction"] = (
            "按用户原话重新核对。只返回一个简短的 JSON 对象，text 直接给纠正后的纯文字方案和可验证结果。"
            "保留引用和必要回应，不重复错误做法，不写代码，不补空白。"
        )
        if diagnostic == RELOAD_HINT and kind == "integration":
            feedback["format_instruction"] += (
                "逐项核对 text、agreements、plain_summary。在原处改正触发关系，保留用户随后刷新时看到的结果。"
                "不能保留错误的共识条目再补一句相反的说明。"
            )
        if diagnostic == SQLITE_HINT:
            feedback["format_instruction"] += (
                "优先用一句话描述用户可见结果与验证步骤。省略具体锁和隔离级别。单行 JSON，闭合即停止。"
            )
    elif diagnostic.startswith("initial_outline quality gate:"):
        feedback["format_instruction"] = (
            "按诊断修正完整初稿，保留用户原有范围。核对每一步的 actor_id、module_id 是否已在对应数组声明，"
            "每个 confirmed 条目均需单独引用用户消息序号；推断用 proposed 或 assumed。"
            "用户未决的实质阻断走 ASK_USER，其余问题放 content.open_questions。"
        )
    elif diagnostic == "excessive_json_whitespace" and kind in {"statement", "challenge", "response", "integration"}:
        feedback["format_instruction"] = (
            "上次输出被空白耗尽。按原任务重新生成单行 JSON。先写 text 和 source_seqs，随后补齐原契约要求的字段。"
            "每个结论和验证各用一个短句，保留必要异议、回应和依据。字段之间用逗号紧接下一个键，不填充空白。"
            "省略可选摘要。闭合最外层花括号即停止。"
        )
    elif diagnostic == "excessive_json_whitespace":
        feedback["format_instruction"] = "只生成紧凑的 JSON 对象，闭合最外层花括号后立即停止，不要填充空白。"
    elif diagnostic == "review must account for all previous issues":
        feedback["format_instruction"] = (
            "核对 _task_constraints.reassessment_ids，包括建议项。每个编号都要在 reassessments 逐项复核，"
            "不可遗漏或移入 new_findings。缺乏实证保留 open；开放阻断不得 PASS。"
        )
    elif kind == "draft" and "与有效约束或批准来源不一致" in diagnostic:
        feedback["format_instruction"] = (
            "只保留 working_review.constraints 确认的交付标签和原值。对照用户依据，"
            "把补充细节另写为普通句子，不得改变主值、增加交付目标或遗漏限制。返回完整候选稿。"
        )
    elif kind == "draft" and diagnostic.startswith("首稿缺少对应验收"):
        feedback["format_instruction"] = (
            "逐条核对 issues。对成立的阻断，在一项需求的 acceptance_criteria 逐字写入‘验收条文：’后的完整字符串，"
            "在同一需求的 source_map 引用该回应。若与用户要求冲突，在 disagreements 写‘问题编号：具体理由’。"
            "不新增独立需求，返回完整 JSON。"
        )
    elif (kind == "draft" and messages and "Schema scribe/patch/v2 " in messages[0]["content"]
          and ("不得删除未被当前阻断" in diagnostic or diagnostic.startswith(("整改漏项 ", "scribe/patch type at <root>"))
               or "顶层必须是单个 JSON 对象" in diagnostic)):
        feedback["format_instruction"] = (
            "仅返回一个含 text、requirements 的 JSON 对象。只需追加时，每项填 id、source_seqs 和 append_issue_ids，"
            "逐项核对该需求下的 repair_plan 编号及回应来源，由程序逐字保留原条文并追加选中条文。"
            "若使用完整 acceptance_criteria 则省略 append_issue_ids，逐字保留未被点名条文，不得合并。"
        )
    elif "顶层必须是单个 JSON 对象" in diagnostic or (kind == "review" and diagnostic.endswith("model_type")):
        feedback["format_instruction"] = (
            "仅返回本次 Schema 定义的单个对象，首字符为 {，末字符为 }。不要套数组、字符串或 CLI 消息外壳。"
        )
    elif kind == "draft" and "不得删除未被当前阻断" in diagnostic:
        feedback["format_instruction"] = (
            "按诊断恢复被删改的原验收条文，逐字保留并置于原位置，在其后追加 repair_plan 的新条文。"
            "只有当前阻断以‘当前稿原文「…」’点名的条文才可替换；语义重叠也两条并存，不得合并、拆分或改写。"
            "保留原来源与其余字段，返回完整 JSON。"
        )
    elif kind == "draft" and diagnostic == "dict_type at repair_criterion_ids":
        feedback["format_instruction"] = (
            "repair_criterion_ids 必须是 JSON 对象，键为既有需求 ID，值为问题 ID 数组。"
            "没有需要追加的整改条文时省略整个字段，勿填数组。"
        )
    elif kind == "draft" and diagnostic.startswith("repair_criterion_ids"):
        feedback["format_instruction"] = (
            "保留候选稿已写入的正文和验收，修正 repair_criterion_ids。"
            "该字段可省略；使用时只复制 _task_constraints.repair_plan 对应需求下有 acceptance_criterion 的编号，"
            "不要从 issues 或历史消息自行分配编号。若省略，则逐条保留对应验收及来源。"
        )
    elif kind == "draft" and diagnostic.startswith("整改漏项 "):
        plan = read_prompt_data(messages).get("_task_constraints", {}).get("repair_plan", {})
        required = {
            target: {key: edit for key, edit in edits.items() if f"{key}→{target}" in diagnostic}
            for target, edits in plan.items()
        }
        feedback["missing_repairs"] = {target: edits for target, edits in required.items() if edits}
        feedback["format_instruction"] = (
            "先逐条处理 missing_repairs。新旧文义冲突时改写被 reviewed_criteria 点名的旧句，保留其余条件。"
            "既有需求可用顶层 repair_criterion_ids 按需求选择缺失的问题 ID，由程序还原准确条文及来源。"
            "按 _task_constraints.repair_plan 核对其他条目。顶层验收用已分条的数组；"
            "需求或模块每个问题各用一个完整原文字符串，连同标点、反引号与数值。"
            "相似但不同的条文不可合并。原有验收条文逐字保留并追加新条文，不得删除或改写未被当前阻断点名的原条文。"
            "核对来源后返回完整 JSON。"
        )
    elif kind == "review" and "未修改条目的误报复核" in diagnostic:
        feedback["format_instruction"] = (
            "复核未修改目标上的旧问题时，若判为误报并关闭，description 必须逐字写出该目标的原验收条文"
            "（见 issues[].unchanged_criteria），并写“反例：具体输入与核对结果”（不少于四字），引用原始来源；"
            "只做转述或不写反例时保持 open。保留其余复核项、证据和结论，返回完整 JSON。"
        )
    elif kind == "review" and "仍有关键问题未关闭" in diagnostic:
        feedback["format_instruction"] = (
            "仍有阻断问题未关闭时不能 PASS。逐条为已解决的阻断给出关闭依据，未解决的保持 open 并返回 REVISE。"
            "保留其余复核项、证据和结论，返回完整 JSON。"
        )
    elif kind == "review" and diagnostic in {"REVISE requires an open finding",
                                             "NEEDS_INPUT requires an open blocking finding"}:
        feedback["format_instruction"] = (
            "重新核对整份评审。退修不能只有摘要。具体缺陷写进 new_findings，历史项写入 reassessments。"
            "新增阻断同时写 target_item 和 current_quote。复审仍开放的阻断沿用原 issue_id，填写 current_quote。"
            "current_quote 复制 quote_refs 中该目标的完整 Q- 编号。"
            "没有可证实的阻断时按实际评审结论填写，不得为匹配结论编造问题。"
        )
    elif kind == "draft" and RAW_INPUT_HINT in diagnostic:
        feedback["format_instruction"] = (
            "同时核对正文、背景、补充说明和共识。删除讨论中引入的无依据样例。前导零占一位数字，空格与数字不同，保留后格式校验失败。"
            "直接使用 input_format_source 及用户验收原文，不要补写正则、实现或自创测试值。"
            "保留 module_ids、source_seqs 和其余规则，按原结构返回完整 JSON。"
        )
    elif kind == "draft" and diagnostic.startswith("输入格式限定丢失"):
        feedback["format_instruction"] = (
            "把 _task_constraints.input_format_source 的用户原句写入已有输入需求的 text，"
            "保留 module_ids、source_seqs、原有验收与异常结果。不要编造额外输入样例。返回完整 JSON。"
        )
    elif kind == "draft" and diagnostic in {RELOAD_HINT, UNSAVED_HINT}:
        feedback["format_instruction"] = (
            "重新生成完整候选稿，逐处纠正错误结果。全局和明细验收均按用户原句写明每一步操作和结果。"
            "不将保存成功改写为系统执行刷新。不要在原有矛盾后追加相反结论。其余依据与结构保留。"
        )
    elif kind == "draft" and ("缺少可观察验收" in diagnostic or diagnostic.startswith("scribe/initial oneOf")):
        feedback["format_instruction"] = (
            "保留原来的需求与引用，仅修正指出的字段。验收写明具体对象、触发动作与可直接观察的结果。"
            "逐条保留 module_ids 和 source_seqs，模块需求用非空 module_ids，只有全局需求使用 scope=global。"
            "顶层 acceptance_criteria 必填，逐条需求内的同名数组不能代替它。按首稿原有结构返回完整 JSON。"
        )
    elif kind == "draft" and "delivery-stack" in diagnostic:
        feedback["format_instruction"] = (
            "重新返回完整 JSON。技术栈标签只能来自已确认的 delivery-stack 约束。"
            "运行环境中列出的技术与版本按原文写在普通说明中，不要使用技术栈标签或推断新选型。"
        )
    elif kind == "draft" and diagnostic.startswith("仅有一个独立操作 "):
        feedback["format_instruction"] = (
            "重新返回完整候选稿。content.requirements 数组长度必须为 1。"
            "这一项的 text 描述操作本身，acceptance_criteria 逐条列出初始界面、每次操作结果、"
            "重复操作、重开状态和否定约束，带齐原数值与反例。合并所有相关的来源、模块和约束引用。"
            "允许一项引用多个模块。不要照着模块个数生成需求，也不要删减原条件。"
        )
    elif kind == "draft" and diagnostic.startswith("invalid DesignSpecContent at ['acceptance_criteria',") and "maxLength" in diagnostic:
        feedback["format_instruction"] = (
            "仅精简 content.acceptance_criteria 超长项，按诊断的 limit 拆为独立可读的短句，保留触发条件、数值、否定与例外。"
            "目标需求或模块内的完整整改条文及依据保持原样，返回完整候选稿。"
        )
    elif kind == "draft" and (diagnostic == "dict_type at module_updates" or diagnostic.startswith("module_updates ")):
        feedback["format_instruction"] = (
            "返回完整候选稿。顶层 module_updates 是以已有模块 ID 为键的对象，无改动填 {}。"
            "每项包含 depends_on、interacts_with、acceptance_criteria 和 source_seqs。"
            "依赖和协作只能引用其他已知模块，没有则填 []。保留整改验收原文及来源。"
        )
    elif diagnostic == "output_truncated" and kind == "review":
        feedback["format_instruction"] = (
            "上次评审被截断。只返回一份紧凑完整的 JSON 评审结果，不续写、不复述全文、不复制字段表。"
            "逐一复核既有问题，保留每项依据及必要的新发现。阻断项 current_quote 优先填写对应目标的 Q- 编号。"
            "同一原因只报告一次，闭合对象后立即停止。"
        )
    elif diagnostic in {"output_truncated", "timeout"} and kind == "draft":
        reason = "超时" if diagnostic == "timeout" else "截断"
        feedback["format_instruction"] = (
            f"上次输出{reason}。按原任务重新返回单个完整 JSON 对象，不续写或分页。"
            "text 只写一句摘要。不使用 Markdown，最后一个花括号闭合后停止，不填充空白。"
            "只压缩重复说明，不得遗漏需求 ID、否定约束、决定、来源、优先级与验收。"
            "有 revision_focus 时仅返回指定条目的修订。"
        )
    elif diagnostic == "timeout" and kind in {"statement", "response", "challenge", "integration"}:
        feedback["format_instruction"] = (
            "上次超时。按原任务仅返回一个完整 JSON 对象，不填充空白。用短句说明结论、证据和可验证的处理，"
            "保留逐项回应、必要字段和来源，不重复输入。"
        )
    elif diagnostic in {"output_truncated", "timeout"} and simple_outline:
        reason = "超时" if diagnostic == "timeout" else "超过输出上限"
        feedback["format_instruction"] = (
            f"前一次初稿{reason}。重新生成一个完整且可解析的 JSON 对象，用简短字段值覆盖必填视图。"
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
    elif re.match(r"draft_suggestions/\d+/(?:requires_user_confirmation|severity) requires a linked ", diagnostic):
        feedback["format_instruction"] = (
            "针对诊断所指建议核对关联，同时检查所有建议的严重度和用户确认条件，然后返回完整 JSON 对象。"
            + DRAFT_SUGGESTION_LINK_RULES
            + "按 output_example 的结构表达待裁决异议，替换实际目标、来源和正文。"
            "保留实质异议、严重度、证据和完整处理建议。"
        )
        feedback["output_example"] = {
            "text": "保存规则待裁决", "source_seqs": [1], "basis": "evidence",
            "disposition": "needs_clarification",
            "objections": [{"description": "保存期限影响用户数据管理", "owner_role": "product",
                            "source_seqs": [1], "severity": "major", "divergence": "value",
                            "draft_refs": ["example"], "verification": "用户确认保存期限",
                            "user_decision_scope": "business_policy", "user_question": "应保存多久？",
                            "proposed_resolution": "按确认的时限自动清理"}],
        }
    elif scoring_coverage:
        feedback["format_instruction"] = (
            "重新检查每个方案的 covered_issue_ids。原样复制 _task_constraints.scored_tradeoff_ids 中"
            "确实由该方案解决的 ID。无覆盖填 []。"
            "保留五维评分和约束依据，返回完整评分对象。"
        )
    elif stance_refs or stance_conflict:
        feedback["format_instruction"] = (
            "重新返回完整 JSON 对象，核对诊断所指方案。source_seqs 引用实际考量的可见消息。"
            "确实违反明确硬约束时，用 oppose 或 conditional，并在 constraint_source_seqs 引用"
            "_task_constraints.user_source_seqs 中实际表达该约束的消息。保留每个选项的依据和理由。"
        )
    elif ("outside the task snapshot" in diagnostic
          and "citable_seqs" in read_prompt_data(messages).get("_task_constraints", {})):
        feedback["format_instruction"] = (
            "返回完整 JSON。逐条核对 source_seqs，只能引用 _task_constraints.citable_seqs 中"
            "实际支持结论的消息。不要推算连续编号，也不要照抄历史消息正文中的旧引用。"
        )
    elif diagnostic.startswith("a value objection needs ") or re.fullmatch(
        r"(?:objections/\d+/user_question is reserved for value objections|missing at objections/\d+/verification|literal_error at objections/\d+/user_decision_scope)",
        diagnostic,
    ):
        feedback["format_instruction"] = (
            "修复 objections 内部的条件字段。每条都填 verification，写可观察的关闭条件。"
            "只有必须由用户裁决的 value 异议才同时填写 user_question 和 user_decision_scope；"
            "其他类型省略这两个字段，将验证方法填入该条的 verification。"
            "保留有依据的风险；质疑任务确实无实质异议时，填写 no_new_issues=true 和 objections=[]。"
        )
    elif invalid_json:
        feedback["format_instruction"] = (
            "重新生成一个完整的 JSON 对象。正文全部放进字符串字段，转义字符串内的双引号、反斜杠和换行。"
            "对象外不写 Markdown 代码围栏、说明或第二个 JSON 对象，不使用尾随逗号。"
        )
        if "Invalid control character" in diagnostic:
            feedback["format_instruction"] += (
                r"请把字符串中的实际换行、回车和制表符写成 \n、\r、\t，或用单行文字表达。"
                r"去掉不属于正文的控制字符，例如 \u0000。保留正文及已有引用。"
            )
        if simple_outline:
            feedback["format_instruction"] += (
                "用简短的自然中文填写初稿，省略重复摘要与可选的 discussion_targets，"
                "保留必填内容、用户约束、主要流程及必要的来源引用。"
            )
    elif duplicate_key:
        feedback["format_instruction"] = (
            "重新返回完整 JSON 对象。每个对象内的字段键必须唯一。"
            "依据当前消息和契约解决冲突值，保留实际证据，多个独立条目放在同一数组。"
        )
    elif empty_json:
        feedback["format_instruction"] = "首次没有返回正文。按当前任务生成一个完整 JSON 对象，保留必填字段及实际引用。"
    elif diagnostic.startswith("extra_forbidden at "):
        feedback["format_instruction"] = (
            "诊断中的路径指向包含非法键的对象。按当前任务 JSON Schema 核对该对象及其子对象，"
            "删除未声明的键，将有依据的有效内容放入契约允许的字段。保留合法的父字段与必填字段，"
            "并返回完整 JSON 对象。不要把未知字段移到另一层。"
        )
    if kind == "draft" and diagnostic.endswith(" at requirement_scopes"):
        feedback["format_instruction"] = CANDIDATE_SCOPE_RULES + "保留已确认的关联，返回完整候选稿。"
    if kind == "draft" and (diagnostic.startswith("extra_forbidden at <root>")
                            or diagnostic == "invalid DesignSpecContent at []: additionalProperties"):
        from .contracts import SPEC_SCHEMA, ScribeOutput
        feedback["format_instruction"] = (
            "按以下两层字段分别重建完整候选稿，删除未声明的键，保留有效依据。"
            "顶层仅允许：" + "、".join(ScribeOutput.model_fields)
            + "。content 内仅允许：" + "、".join(SPEC_SCHEMA["properties"]) + "。"
        )
    if kind == "draft" and re.fullmatch(r"extra_forbidden at design_decisions/\d+", diagnostic):
        from .contracts import ScribeDecision
        feedback["format_instruction"] += (
            "每条设计决策仅允许以下字段：" + "、".join(ScribeDecision.model_fields)
            + "。constraint_ids 仅用于 requirement_scopes 中的需求范围，不能写入设计决策。"
        )
    if re.fullmatch(r"extra_forbidden at objections/\d+", diagnostic):
        from .contracts import ObjectionInput
        feedback["format_instruction"] += "每条异议仅允许以下字段：" + "、".join(ObjectionInput.model_fields) + "。"
    if kind == "integration":
        limits = read_prompt_data(messages).get("_task_constraints", {})
        if "citable_seqs" in limits:
            feedback["format_instruction"] = feedback.get("format_instruction", "") + (
                "按 output_example 的顶层键返回完整对象。各项使用真实内容，每个键仅出现一次。"
                "顶层 source_seqs 和每条 objections[].source_seqs 必须非空，按实际依据从 citable_seqs 中选取。"
                "新增实质异议保留在 objections，逐条写明 verification。divergence 仅用 fact、value、tradeoff、routine。"
            )
            example = dict(text="本轮结论", source_seqs=limits["citable_seqs"][:1], agreements=[], alternatives=[],
                           disagreements=[], assumptions=[], risks=[], objections=[])
            if "suggestion_ids" in limits:
                feedback["format_instruction"] += (
                    "draft_decisions 仅针对 _task_constraints.suggestion_ids 中的本版建议，"
                    "使用 suggestion_id、decision、reason 三个键，未决或无建议时填空数组。"
                )
                example["draft_decisions"] = []
            feedback["output_example"] = example
    elif kind == "challenge" and invalid_format:
        feedback["format_instruction"] += (
            "检查每个对象的键唯一，键值对及数组项间有逗号。按 output_example 的结构返回，"
            "替换所有示例内容和序号，保留实质异议、实际引用和关闭条件。"
            "已核对且确实没有新增异议时，才填写 no_new_issues=true 和 objections=[]。"
        )
        feedback["output_example"] = {
            "text": "本轮主要风险",
            "source_seqs": [1],
            "no_new_issues": False,
            "objections": [{
                "description": "有依据且影响推进的风险",
                "source_seqs": [1],
                "verification": "可观察的关闭条件",
                "divergence": "fact",
                "severity": "major",
            }],
        }
    elif kind == "stance" and (invalid_format or stance_refs or stance_conflict):
        task = read_prompt_data(messages)
        feedback["format_instruction"] += (
            "按 output_example 给每个候选项写一条，按任务证据重写示例内容。"
            "有明确约束冲突时，从 _task_constraints.user_source_seqs 引用原话。"
        )
        feedback["output_example"] = {
            "text": "比较适用条件", "basis": "assumption", "source_seqs": [],
            "stances": [{"option_id": option["option_id"], "position": "conditional",
                         "reason": "相关条件", "source_seqs": []} for option in task["candidate_options"]],
        }
    elif kind == "scoring" and (invalid_format or scoring_coverage or scoring_dimensions
                                or diagnostic.startswith("too_short at scorecard/options")):
        task = read_prompt_data(messages)
        scores = dict(user_value=3, feasibility=3, cost=3, differentiation=3, risk=3)
        feedback["format_instruction"] = feedback.get("format_instruction", "补齐五个评分维度。") + (
            "按 output_example 的字段格式返回，scorecard.options 必须包含 2–8 个不同备选方案，"
            "重写方案、分值和依据。" + SCORE_EVIDENCE_RULES
        )
        feedback["output_example"] = {
            "text": "方案比较", "source_seqs": [], "action": "SCORE", "topic_id": task["topic_id"],
            "scorecard": {"options": [{"option_id": key, "title": f"方案 {key}", "scores": scores,
                                       "covered_issue_ids": [], "constraint_source_seqs": []} for key in ("A", "B")]},
        }
    if kind == "review" and ("current_quote" in diagnostic or "当前稿原文不属于本版目标" in diagnostic):
        feedback["format_instruction"] = feedback.get("format_instruction", "") + (
            "重新判断报错所指问题，保留其他有效复核结论。"
            "先将原反例代入当前稿。如果当前稿已经解决问题且有可用关闭证据，返回该编号 closed 并说明结果。"
            "只有反例仍成立时才返回 open，引用当前目标一条完整原文；如果剩余冲突在其他目标，单独指向真正有问题的条目。"
        )
    return [*messages, {"role": "user", "content": _encode(feedback)}]
