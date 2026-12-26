"""Internal host draft pipeline. Only a fully validated envelope can leave it."""

import asyncio
import hashlib
import json
import re
from time import perf_counter

from pydantic import ValidationError

from backend.initial_drafts.clarification import SOURCE_GUIDANCE, implementation_question
from backend.initial_drafts.contracts import WorkingDraftContent
from backend.initial_drafts.generation import (
    InitialChangeSourceError, InitialDraftModelOutput, InitialDraftOutput, merge_initial_changes,
    reconcile_confirmations, restore_trusted_constraints, validate_initial_change_sources,
)
from backend.initial_drafts.policy import DEFAULT_DRAFT_POLICY, MINIMAL_DRAFT_POLICY
from backend.initial_drafts.template import (
    DEFAULT_SOFTWARE_TEMPLATE, EXTERNAL_DEPENDENCY_GUIDANCE, MODULE_GUIDANCE, STATUS_GUIDANCE,
)
from backend.initial_drafts.validation import flow_reference_checks, module_reference_checks
from .contracts import (
    DRAFT_WRITING, InitialRoutingError, _recover_role_json, normalize_outline_entries,
    validate_initial_routing, validate_output,
)
from .prompt_builder import (
    CONTEXT_MARGIN, PROMPT_VERSION, ContextProblem, _draft_context, fit_role_prompt, read_prompt_data, required_context_seqs, retry_messages,
)
from .prompt_builder import estimate_prompt_tokens as _tokens
from .provider import CONTEXT_ERRORS, Completion, ProviderError
from .telemetry import USAGE_FIELDS


OUTPUT_LIMIT = 8046
DRAFT_TOKENS = 280_000
LIFETIME_CALLS = 48
RECOVERY_CALLS = 20
CALLS_PER_RUN = 18
RECOVERIES_PER_RUN = 5
UNIT_TRIES = 3
ENGINE_VERSION = 1
GROUPS = {
    "foundation": ["product_name", "positioning", "goals", "actors", "modules"],
    "flows": ["scenarios", "business_flows"],
    "scope": ["scope_in", "scope_out", "boundaries", "external_dependencies"],
    "verification": ["constraints", "suggestions", "assumptions", "risks", "open_questions", "custom_sections"],
}
CHANGE_FIELDS = set(InitialDraftOutput.model_json_schema()["$defs"]["InitialDraftChange"]["properties"]["section"]["enum"])
ENVELOPE_FIELDS = set(InitialDraftOutput.model_fields) - {"content", "changes", "plain_summary"}
TERMINAL = {"auth", "http_error", "invalid_request", "insufficient_balance", "content_filter", "response_too_large"}
SHARDABLE = set(WorkingDraftContent.model_fields) - {"product_name", "positioning", "custom_sections"}
CHAPTER_TARGET = 5600
FLOW_FIELDS = {"scenarios", "business_flows"}
REFERENCE_SECTIONS = {"actors", "modules"}
MODULE_LINKS = {"scenario_ids": "scenarios", "boundary_ids": "boundaries", "risk_ids": "risks",
                "external_dependency_ids": "external_dependencies"}


class FlowReferenceError(ValueError):
    """A workflow references an ID outside the effective working draft."""


class SectionShapeError(ValueError):
    """Chapter field feedback with no model-provided field names or values."""


def _plan_action(mode):
    return "UPDATE_OUTLINE" if mode == "changes" else "CREATE_OUTLINE"


def _plan_fields(payload, mode):
    # Some providers fill unused fields from the whole-draft schema. Only
    # discard empty placeholders, never real changes or a contradictory action.
    if set(payload) == {"plan"} and isinstance(payload["plan"], dict):
        payload = payload["plan"]
    allowed = _plan_action(mode)
    if payload.get("action") not in ("ASK_USER", allowed):
        raise SectionShapeError(f"action: 必须为 {allowed}，仅在需要用户澄清时使用 ASK_USER")
    for field, empty in (("content", None), ("changes", []), ("plain_summary", "")):
        value = payload.pop(field, None)
        if value is not None and value != empty:
            raise SectionShapeError(f"{field}: 规划阶段请省略此字段，只返回路由信息和 chapter_plan")
    briefs = payload.pop("chapter_plan", {})
    if payload.keys() - ENVELOPE_FIELDS:
        raise SectionShapeError("顶层包含未定义字段，请严格按规划阶段的 JSON Schema 返回")
    return payload, briefs


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _validated(request, payload, *, assembled=False, reconsider=False):
    output = validate_output(request, _json(payload), assembled_initial_draft=assembled)
    if (reconsider and output.action == "ASK_USER"
            and all(implementation_question(request, output, q, reconsider=True) for q in output.questions)):
        # A question alone contains no draft. Reuse one existing retry, never fabricate an answer.
        raise InitialRoutingError("questions", SOURCE_GUIDANCE)
    return output.model_dump(mode="json")


def reported_total(usage):
    if not usage:
        return None
    if usage.get("total_tokens") is not None:
        return usage["total_tokens"]
    if all(usage.get(field) is not None for field in USAGE_FIELDS[:2]):
        return sum(usage[field] for field in USAGE_FIELDS[:2])
    return None


def _diagnostic(error):
    if isinstance(error, ValidationError):
        loc = error.errors(include_input=False, include_context=False)[0]["loc"]
        return "/".join(str(item) for item in loc if isinstance(item, int) or item in WorkingDraftContent.model_fields)
    match = re.search(r" at /content/([a-z_]+)((?:/[a-z_0-9]+)*)", str(error))
    return "".join(match.groups()) if match and match[1] in WorkingDraftContent.model_fields else ""


def _final_diagnostic(error, field, path):
    """Keep the owning section and the failing rule, never a model value or arbitrary key."""
    location = f"final/{field or 'routing'}" + (f"/{path}" if path else "")
    if isinstance(error, ValidationError):
        return f"{location}: {_unit_diagnostic(error)}"
    rule = re.match(r"initial_outline quality gate: ([a-z_.]+) at /content/", str(error))
    if rule:
        hint = {
            "clarification.unresolved_blocker": "核对原文，真实阻断必须交由用户决定，不能代答。",
            "evidence.confirmation_required": "已确认条目必须有明确用户来源；推断标为 proposed 或 assumed。",
            "reference.unknown_id": "只引用本稿已声明的 ID，检查对应章节的 prior_ids。",
            "evidence.invalid_reference": "只引用快照中存在的消息序号。",
        }.get(rule[1], "")
        return f"{location}: {rule[1]} {hint}".strip()
    return location


def _unit_diagnostic(error):
    if isinstance(error.__cause__, InitialChangeSourceError):
        error = error.__cause__
    if isinstance(error, InitialChangeSourceError):
        repairs = []
        if error.outside_snapshot:
            repairs.append("keep only source IDs visible in the task snapshot")
        if error.missing_fresh:
            repairs.append("cite at least one source from initial_task.new_source_seqs that supports this change")
        return f"changes/{error.index}/source_seqs: " + ". ".join(repairs)
    if isinstance(error, InitialRoutingError):
        return f"{error.field}: {error}"
    if str(error).startswith("ambiguous working draft target:"):
        return f"{error}. New items need distinct IDs, including scope entries."
    if str(error).startswith("initial_outline quality gate:"):
        return str(error)[:480]
    if isinstance(error, (FlowReferenceError, SectionShapeError)):
        return str(error)
    if isinstance(error, json.JSONDecodeError):
        return f"invalid_json at line {error.lineno} column {error.colno}"
    if isinstance(error, ValidationError):
        entry = error.errors(include_input=False, include_context=True, include_url=False)[0]
        path = []
        for segment in entry["loc"]:
            if isinstance(segment, int) or segment in DIAGNOSTIC_FIELDS:
                path.append(str(segment))
            else:
                break
        location = "/".join(path) or "<root>"
        if len(path) >= 2 and path[-2] == "constraints" and entry["type"] == "value_error":
            constraint_error = str(entry.get("ctx", {}).get("error", ""))
            detail = {
                "user constraints require message evidence": "origin=user needs visible user source_seqs and no rule_ref",
                "enterprise constraints require a trusted rule reference": "copy an enterprise rule from required_constraints; move unconfirmed rules to assumptions",
            }.get(constraint_error)
            if detail:
                return f"{location}: {detail}"
        hint = ""
        if location == "questions" and entry["type"] == "tuple_type":
            hint = ": questions 必须是数组，生成初稿时填 []，ASK_USER 时用阻断问题对象数组"
        elif location.endswith("/category"):
            hint = ": use blocking, important or deferred"
        return f"{entry['type']} at {location}{hint}"
    return {
        "changes outside assigned section": "changes/section: use only the assigned sections",
        "invalid changes section": "changes: return only an array under the changes key",
        "UPDATE_OUTLINE item IDs must be unique": "changes/item_id: duplicate ID",
        "UPDATE_OUTLINE operation does not match the referenced item and section":
            "changes/operation: updates and deletes require an existing ID in the assigned section",
        "UPDATE_OUTLINE delete must omit item": "changes/item: delete must omit item",
        "UPDATE_OUTLINE item.id must match item_id": "changes/item/id: must match item_id",
        "unknown template section": "template.unknown_field at custom_sections: use only template-declared keys",
        "unit requires an object": "return a single JSON object",
        "invalid chapter plan": "chapter_plan: use the listed chapter names and arrays of short strings",
    }.get(str(error), "schema")


def _known_schema_fields(value):
    if isinstance(value, dict):
        for field in value.get("properties", {}):
            yield field
        for child in value.values():
            yield from _known_schema_fields(child)
    elif isinstance(value, list):
        for child in value:
            yield from _known_schema_fields(child)


DIAGNOSTIC_FIELDS = set(_known_schema_fields(InitialDraftOutput.model_json_schema()))


def _change_evidence_instruction(fresh_sources):
    return (
        f"本次更新的用户证据序号为 {fresh_sources}。每条 changes[*].source_seqs 必须引用其中支持该变更的序号，"
        "还可保留消息列表中相关的历史依据。答复明确确认且所有引用均为用户证据时，可将原稿提案更新为 confirmed。"
        "省略仅由旧消息支持的变更和无需调整的条目。"
    )


def _bind_flow_refs(definitions, references):
    """Use the same effective ID list for initial and incremental flow prompts."""
    for model, field, source, multiple in (
        ("FlowStep", "actor_id", "actors", False),
        ("FlowStep", "module_id", "modules", False),
        ("Scenario", "actor_ids", "actors", True),
    ):
        if model in definitions:
            prop = definitions[model]["properties"][field]
            (prop["items"] if multiple else prop)["enum"] = [row["id"] for row in references[source]]


def _check_unit_ids(state, fields, parsed):
    """Give all colliding IDs to the chapter that can repair them, before saving it."""
    seen, conflicts = {}, []
    def include(section, values, current):
        if section == "positioning":
            values = [values] if values else []
        if not isinstance(values, list):
            return
        name = "question_id" if section == "open_questions" else "id"
        for n, item in enumerate(values):
            key = item.get(name) if isinstance(item, dict) else None
            if not key or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", key):
                continue
            path = f"/content/{section}/{n}/{name}"
            if current and key in seen:
                conflicts.append(f"{key} at {path} also at {seen[key]}")
            seen.setdefault(key, path)

    for unit, content in state["units"].items():
        if unit == "plan" or unit.endswith("@index"):
            continue
        for section in state["plan"][unit]:
            include(section, content.get(section), False)
    for section in fields:
        include(section, parsed[section], True)
    if conflicts:
        raise SectionShapeError("duplicate ID: " + ", ".join(conflicts[:12]) + ". Use fresh IDs here.")


def _affected_unit(state, field, path):
    first = path.split("/", 1)[0]
    index = int(first) if first.isdecimal() else 0
    index_unit = "plan"
    for unit, fields in state["plan"].items():
        if field not in fields:
            continue
        if unit.endswith("@index"):
            index_unit = unit
            continue
        shard = state["shards"].get(unit)
        if shard and index >= len(shard):
            index -= len(shard)
            continue
        return unit
    return index_unit


def _replace_units(plan, unit, replacements, *, keep=False):
    result = {}
    for name, fields in plan.items():
        if name != unit or keep:
            result[name] = fields
        if name == unit:
            result.update(replacements)
    return result


class DiscussionBudgetProvider:
    """Reserve and settle usage under the lease. Unknown physical usage stays reserved."""

    def __init__(self, provider, repository, owner):
        self.provider = provider
        self.repo = repository
        self.owner = owner
        self.model = provider.model

    async def complete(self, request, messages, validation_diagnostic=None):
        # 草稿路径的重试由 RoleRunner 与自适应检查点各自管理，此处无需额外反馈。
        return await self._complete(request, messages, self.provider.output_budget(request),
                                    lambda: self.provider.complete(request, messages))

    @property
    def draft_capabilities(self):
        return self.provider.draft_capabilities

    def output_budget(self, request):
        return self.provider.output_budget(request)

    async def _complete(self, request, messages, budget, call):
        reservation = _tokens(messages) + budget
        session_id = request.session_id
        self.repo.reserve_role_tokens(session_id, self.owner, reservation)
        usage = None
        try:
            response = await call()
            usage = response.usage
            return response
        except ProviderError as exc:
            # 调用额度在发送前拒绝时，没有请求需要计入 token。
            usage = {"total_tokens": 0} if exc.code == "discussion_call_budget_exhausted" else exc.usage
            raise
        finally:
            total = reported_total(usage)
            if total is not None:
                self.repo.settle_role_tokens(session_id, self.owner, reservation, total)


class AdaptiveDraftEngine:
    """Checkpoint one immutable request; resume its saved plan under the discussion lease."""

    def __init__(self, provider, repository, owner, lease_seconds, *, timeout=45):
        self.provider = provider
        self.repo = repository
        self.owner = owner
        self.lease_seconds = lease_seconds
        self.timeout = timeout

    async def complete(self, request, messages, validation_diagnostic=None):
        def snapshot_key(task_request):
            identity = task_request.model_dump(mode="json")
            for field in ("protected_source_seqs", "peer_review_refs", "adaptive_convergence"):
                if not identity[field]:
                    del identity[field]
            identity["allowed_roles"] = sorted(task_request.allowed_roles)
            if task_request.scribe_contract:
                identity["outline_contract"] = [task_request.scribe_contract, PROMPT_VERSION]
            return hashlib.sha256(_json([ENGINE_VERSION, self.provider.model, identity]).encode()).hexdigest()

        key = snapshot_key(request)
        context_limit, model_output, _ = self.provider.draft_capabilities
        cap = min(OUTPUT_LIMIT, model_output, self.provider.max_tokens)
        task = request.initial_task
        fresh_sources = sorted(set(task.new_source_seqs))
        if task.base_draft:
            system = messages[0]["content"] + "\n" + _change_evidence_instruction(fresh_sources)
            messages = [{**messages[0], "content": system}, *messages[1:]]
        budget = min(cap, task.policy.output_token_budget)
        phased = task.strategy == "staged" or _tokens(messages) + budget > context_limit
        initial = "incremental" if task.base_draft else "staged" if phased else "single"
        session_id = request.session_id
        task_id = request.logical_task_id
        state = self.repo.read_adaptive_draft(session_id, task_id, key)
        if state is None and task.policy.ref == MINIMAL_DRAFT_POLICY.ref:
            # Use the previous fingerprint only for the same immutable input and task.
            old_strategy = "incremental" if task.base_draft else "staged" if len(request.user_input) >= 2000 else "single"
            legacy = task.model_copy(update={"policy": DEFAULT_DRAFT_POLICY, "template": DEFAULT_SOFTWARE_TEMPLATE,
                                             "strategy": old_strategy})
            old_key = snapshot_key(request.model_copy(update={"initial_task": legacy}))
            state = self.repo.read_adaptive_draft(session_id, task_id, old_key)
            if state is not None:
                key = old_key
        state = state or {
            "strategy": initial, "mode": "changes" if task.base_draft else "create", "status": "running",
            "units": {}, "plan": {}, "calls": 0, "recoveries": 0, "usage": {}, "charged_tokens": 0,
            "active_unit": None, "error": None, "partial": "", "elapsed_ms": 0,
            "attempts": {}, "repairs": {}, "compact": [], "nonthinking": [], "shards": {},
        }
        new_usage = {}
        starting_calls, started = state["calls"], perf_counter()
        starting_recoveries = state["recoveries"]
        previous_elapsed = state["elapsed_ms"]

        def save():
            state["elapsed_ms"] = previous_elapsed + int((perf_counter() - started) * 1000)
            self.repo.write_adaptive_draft(session_id, task_id, request.input_version, key, self.owner, state)

        def pause(code, diagnostic=None):
            state.update(status="blocked" if code in {"draft_budget_exhausted", "discussion_budget_exhausted"} else "paused",
                         error=code)
            save()
            if code in {"invalid_output", "draft_consistency"} and (unit := state["active_unit"]):
                diagnostic = f"{unit}: {state['repairs'].get(unit, 'schema')}"
            raise ProviderError(code, usage=new_usage or None, diagnostic=diagnostic)

        async def call(unit, prompt, budget):
            had_attempt = bool(state["attempts"].get(unit))
            reserve = _tokens(prompt) + budget
            try:
                fit_role_prompt(request, prompt)
            except ContextProblem as exc:
                pause(exc.code, str(exc))
            if reserve + CONTEXT_MARGIN > context_limit:
                if unit not in state["compact"]:
                    state["compact"].append(unit)
                raise ProviderError("context_exhausted", diagnostic="必需上下文和预留输出超过模型容量")
            if (state["calls"] >= LIFETIME_CALLS or state["charged_tokens"] + reserve > DRAFT_TOKENS
                    or (had_attempt and state["recoveries"] >= RECOVERY_CALLS)):
                pause("draft_budget_exhausted")
            if (state["calls"] - starting_calls >= CALLS_PER_RUN
                    or (had_attempt and state["recoveries"] - starting_recoveries >= RECOVERIES_PER_RUN)):
                pause("draft_resume_required")
            self.repo.renew_run(session_id, self.owner, self.lease_seconds)
            state.update(status="running", active_unit=unit, error=None)
            state["calls"] += 1
            state["attempts"][unit] = state["attempts"].get(unit, 0) + 1
            state["recoveries"] += int(had_attempt)
            state["charged_tokens"] += reserve
            save()
            usage = None
            try:
                async with asyncio.timeout(self.timeout):
                    result = await self.provider.complete_draft(prompt, budget)
                usage = result.usage
                return result.content
            except ProviderError as exc:
                usage = exc.usage
                if exc.code == "discussion_call_budget_exhausted":
                    # Provider 在发送前拒绝准入，退回本任务的次数和在途额度。
                    state["calls"] -= 1
                    state["recoveries"] -= int(had_attempt)
                    if had_attempt:
                        state["attempts"][unit] -= 1
                    else:
                        state["attempts"].pop(unit)
                    usage = {"total_tokens": 0}
                if exc.code in CONTEXT_ERRORS and unit not in state["compact"]:
                    state["compact"].append(unit)
                raise
            except TimeoutError:
                raise ProviderError("timeout", retryable=True) from None
            finally:
                if usage:
                    total = reported_total(usage)
                    if total is not None:
                        state["charged_tokens"] += total - reserve
                    for accumulator in (state["usage"], new_usage):
                        for field in USAGE_FIELDS:
                            if (count := usage.get(field)) is not None:
                                accumulator[field] = accumulator.get(field, 0) + count
                save()

        def finish(output):
            state.update(status="complete", active_unit=None, error=None, output=output)
            save()
            return Completion(_json(output), new_usage or None)

        if state.get("output") is not None:
            return Completion(_json(state["output"]))

        if not state["plan"] and state["strategy"] != "staged":
            while state["attempts"].get("whole", 0) < 2:
                attempt = state["attempts"].get("whole", 0)
                diagnostic = state["repairs"].get("whole")
                prompt = retry_messages(
                    messages, diagnostic, simple_outline=bool(request.scribe_contract and not task.base_draft),
                ) if attempt and diagnostic else messages
                limit = min(cap, task.policy.retry_output_token_budget or budget) if attempt else budget
                payload = None
                try:
                    raw = await call("whole", prompt, limit)
                    payload = _recover_role_json(raw, allow_identical=False)
                    output = _validated(request, payload, reconsider=not attempt)
                except ProviderError as exc:
                    if exc.code in CONTEXT_ERRORS:
                        if "plan" not in state["compact"]:
                            state["compact"].append("plan")
                        break
                    # For a new S1 outline use the existing second whole attempt
                    # before falling back to a plan and four section requests.
                    # Do not send a partial JSON result back into the prompt.
                    if (exc.code in {"output_truncated", "timeout"} and not attempt
                            and request.scribe_contract and not task.base_draft):
                        state["repairs"]["whole"] = ("excessive_json_whitespace"
                            if exc.diagnostic == "excessive_json_whitespace" else exc.code)
                    elif exc.code == "output_truncated":
                        break
                    elif exc.code == "invalid_output":
                        state["repairs"]["whole"] = exc.diagnostic or exc.code
                    else:
                        pause(exc.code, exc.diagnostic)
                except ValueError as exc:
                    feedback = _unit_diagnostic(exc)
                    if (request.scribe_contract and feedback.startswith("initial_outline quality gate:")
                            and "reference.unknown_id" in feedback
                            and isinstance(payload, dict) and isinstance(payload.get("content"), dict)):
                        # Only show schema-valid IDs. Never repeat arbitrary generated text or
                        # silently turn an unregistered system action into a user decision.
                        for field, key in (("actor_id", "actors"), ("module_id", "modules")):
                            if "/" + field not in feedback:
                                continue
                            ids = [item["id"] for item in payload["content"].get(key, ())
                                   if isinstance(item, dict) and isinstance(item.get("id"), str)]
                            if ids and len(ids) <= 12 and all(
                                    re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.:-]{0,63}", v) and not v.lower().startswith("sk-")
                                    for v in ids):
                                feedback += f"。保留 {key} 的 ID，所有 {field} 仅选 {_json(ids)}。"
                        if "/actor_id" in feedback:
                            feedback += "系统自动处理写入发起步骤的 outcome，不能凭空引用 system 或增加用户角色。"
                    state["repairs"]["whole"] = feedback
                else:
                    state["units"]["whole"] = True
                    return finish(output)
                save()
            state["strategy"] = "incremental" if task.base_draft else "continued"

        if not state["plan"]:
            groups = GROUPS if not task.base_draft else {
                name: [field for field in fields if field in CHANGE_FIELDS] for name, fields in GROUPS.items()
            }
            state["plan"] = {"plan": [], **groups}
            save()

        def incremental_output(payload, *, section=False):
            metadata = {key: value for key, value in state["units"]["plan"].items() if key in ENVELOPE_FIELDS}
            model = InitialDraftModelOutput if section else InitialDraftOutput
            return model.model_validate({**metadata, **payload})

        def dependency_changes():
            return [change for data in state["units"].values() if isinstance(data, dict)
                    for change in data.get("changes", ()) if change["section"] in REFERENCE_SECTIONS]

        def reference_catalog():
            effective = merge_initial_changes(task, incremental_output({"changes": dependency_changes()}))
            return {
                "actors": [{"id": item.id, "label": item.text[:160]} for item in effective.actors],
                "modules": [{"id": item.id, "label": item.name} for item in effective.modules],
            }

        def prompt_for(unit, fields):
            compact = unit in state["compact"]
            scoped = json.loads(messages[1]["content"])
            if compact:
                for name in ("draft_excerpt", "latest_specification", "initial_outline", "draft", "integration_summary",
                             "staged_outline", "discussion_state"):
                    scoped.pop(name, None)
                trusted = required_context_seqs(request)
                for message in scoped.get("messages", ()):
                    message.pop("analysis", None)
                    if message["seq"] not in trusted and len(message["text"]) > 240:
                        message["text"] = message["text"][:240] + "\n[历史发言节选]"
            units = state["units"]
            # Carry the plan and IDs, with short descriptors. Full sections are
            # already durable and do not need to be sent to every subsequent call.
            prior = {}
            for section, data in units.items():
                if section in {"plan", "summary", "whole"} or section.endswith("@index"):
                    continue
                for field, value in data.items():
                    if isinstance(value, list):
                        prior.setdefault(field, []).extend(
                            {key: item[key] for key in ("id", "name", "item_id", "operation", "section", "status") if key in item}
                            | ({"intent": item["text"][:120]} if not compact and "text" in item else {})
                            for item in value if isinstance(item, dict)
                        )
            plan = units.get("plan", {})
            mode = state["mode"]
            if mode == "changes" and unit != "plan":
                briefs = plan.get("chapter_plan", {})
                plan = {**plan, "chapter_plan": {
                    name: briefs[name] for name, chapter_fields in GROUPS.items()
                    if name in briefs and set(fields).intersection(chapter_fields)
                }}
            references = None
            if mode == "changes" and (fields or compact):
                base_context = scoped["initial_task"]["base_draft"]
                section_context = _draft_context(
                    task.base_draft.model_dump(mode="json", exclude_none=True), scoped["user_input"],
                    sections=fields or None, limit=(2 if fields else 0) if compact else 8,
                    max_item_bytes=1200 if compact else 4500,
                )
                base_context["related_items"] = section_context["related_items"]
            if unit == "plan":
                action = _plan_action(mode)
                base_rule = f"UPDATE_OUTLINE 必须填写 base_draft_id={task.base_draft.draft_id}。" if mode == "changes" else ""
                directive = (
                    f"规划任务与路由，只返回 JSON 对象，字段限于 {sorted(ENVELOPE_FIELDS | {'chapter_plan'})}。"
                    f"直接在顶层填写 action={action}，仅有阻断问题时才用 ASK_USER。不要嵌套 plan 对象。"
                    f"不要生成 content、changes 或 plain_summary。{base_rule}"
                    "在 discussion_focus 说明已确定的边界、主题及需要覆盖的关键流程。保留来源和已有澄清决议。"
                    "同一场景下仍有效的用户硬约束互相排斥时返回 ASK_USER，写明冲突及需要用户裁决的选项。"
                    f"{SOURCE_GUIDANCE if request.scribe_contract and not task.base_draft else ''}"
                    f"生成草稿时，target_roles 只选择 {request.allowed_roles} 中的角色，每个最多一次，questions 返回空数组。"
                    "只有 initial_task.previous_questions 中存在的问题才能写入 resolved_questions，须引用较新的用户答复。"
                    "previous_questions 为空时，resolved_questions 返回空数组。"
                    f"chapter_plan 是对象，按 {list(GROUPS)} 给出各章应覆盖的事实、流程及例外，用简短字符串数组表示。"
                )
                if mode == "changes":
                    directive += "增量计划只列本次用户答复实际影响的内容。原稿已有内容无需重新安排。"
            elif unit.endswith("@index"):
                directive = (
                    f"仅规划 {fields[0]} 的独立条目，返回 JSON 对象 "
                    '{"items":[{"id":"稳定标识","intent":"此条目需要覆盖的业务内容"}]}。'
                    "逐项覆盖原始需求及相关边界，避免重复。非必需且无依据可返回空列表。"
                )
            elif mode == "changes":
                directive = (
                    f"只输出 JSON 对象 {{\"changes\":[...]}}，仅生成 {fields} 中的变更。"
                    f"{_change_evidence_instruction(fresh_sources)}"
                    "更新和删除使用原稿中对应章节的条目 ID。新增和更新的 item 是完整条目，保留未改字段、步骤和已有引用。"
                    "删除时省略 item。其他章节的已存变更仅作参考，不能重复输出。"
                    '本章没有变更时返回 {"changes":[]}。'
                )
                if FLOW_FIELDS.intersection(fields):
                    references = reference_catalog()
                    directive += (
                        "reference_catalog 是合并上游章节后的有效标识清单。"
                        "流程步骤的 module_id 只能取 modules 的 id，actor_id 和场景的 actor_ids 只能取 actors 的 id。"
                        "必须逐字复制 id；模块名称、显示名称和自行简写的标识都不能作为引用。"
                    )
            else:
                directive = (
                    f"只输出 JSON 对象，顶级字段严格为 {fields}，值使用原初稿 Schema 对应 content 的类型。"
                    "不使用 content 包装，不附带调度字段或其它章节。没有内容的数组也必须返回空数组。"
                    f"正文目标约 {min(cap, CHAPTER_TARGET)} token，覆盖必要需求及依据，避免复述其他章节。"
                    "引用其他章节时使用已有 ID 或分片计划 ID。"
                    "只有 source_seqs 含用户确认依据时才使用 confirmed，否则用 proposed、assumed 或 open。"
                )
                if unit in state["shards"]:
                    directive += " 本片只生成 shard 中列出的 ID，每项一条，保持顺序。"
                if unit not in state["shards"]:
                    directive += (
                        " 新建条目的 id 必须跨章节唯一，用所属数组的实际字段名加连字符和序号。"
                        "prior_ids 是已有条目，只可在引用字段使用，不得用作新条目 id。"
                    )
                if FLOW_FIELDS.intersection(fields):
                    references = {name: [{"id": item["id"]} for item in prior.get(name, ()) if item.get("id")]
                                  for name in ("actors", "modules")}
                    directive += (
                        " 每步 actor_id、场景 actor_ids 必须来自 reference_catalog.actors，module_id 来自其 modules。"
                        "后台校验、失败提示和存储结果写在用户操作的 outcome。不要杜撰 system 或服务作为参与者。"
                        "无法确认执行人时保留疑问，不得随意指定。"
                    )
                    if request.scribe_contract and len(references["actors"]) == 1:
                        directive += " 本章只有一个发起人。所有步骤使用同一 actor_id，自动处理合入该步 outcome。"
                if "modules" in fields:
                    directive += (
                        " depends_on、interacts_with 和 parent_id 只引用本稿内部模块的 ID，"
                        "不得引用宿主、外部系统或本模块自身的 interacts_with。"
                        "没有内部关系时填空数组或省略 parent_id。"
                    )
                    if request.scribe_contract:
                        directive += (
                            "只输出本章 Module 属性表中的字段。跨章节引用只能选枚举中已登记的 ID。"
                            "尚未生成的场景、边界、风险与依赖在后续章节描述，不预先分配或填写它们的编号。"
                        )
                    else:
                        directive += (
                            "scenario_ids、boundary_ids、risk_ids、external_dependency_ids 只可引用 prior_ids 中"
                            "对应章节已生成的 ID。尚不存在时填 []，在后续章节记录场景、边界、风险与依赖的正文。"
                        )
                if "constraints" in fields:
                    directive += (
                        " 服务端会保留 evidence.required_constraints，无需重写。新增硬约束只录用户原话，"
                        "origin 用 user，source_seqs 引用可见用户消息，省略 rule_ref；推断的限制写入 assumptions。"
                    )
                if "open_questions" in fields:
                    directive += (
                        " 首版业务规则与范围已清楚时，不要将实现选择、测试手段或未要求的功能列为阻断。"
                        "没有待确认问题时 open_questions 返回 []。非阻断未知项用 important 或 deferred。"
                        "affected_modules 只用已有模块 ID。确需用户作决定的阻断保留原问题和依据。"
                    )
                if "custom_sections" in fields:
                    directive += (
                        f" custom_sections 只允许模板声明的键 {list(task.template.extension_fields)}，没有则返回空对象。"
                        "将不属于扩展模板的验收建议移入 suggestions，保留依据，不得声称已通过验收。"
                    )
            if mode == "create" and (unit == "plan" or "modules" in fields):
                directive += " " + MODULE_GUIDANCE
            if {"assumptions", "suggestions"}.intersection(fields):
                directive += " " + STATUS_GUIDANCE
            if unit == "plan" or {"modules", "external_dependencies"}.intersection(fields):
                directive += " " + EXTERNAL_DEPENDENCY_GUIDANCE
            if "scope_in" in fields:
                directive += (
                    " scope_in 和 scope_out 只记录首版能力与明确排除项。"
                    "目标、角色、流程步骤和测试执行状态沿原章节记录，避免为其他章节逐条创建范围条目。"
                )
            previous = state["repairs"].get(unit)
            if previous == "timeout":
                directive += " 上次生成超时。直接返回紧凑 JSON，保留所有必填项、用户约束与来源，删去重复叙述，闭合后停止。"
            elif previous == "excessive_json_whitespace":
                directive += " 上次输出连续空白。重写同一部分的紧凑 JSON，字段间不要填充空白，闭合后停止。"
            elif previous:
                directive += f" 修复服务端校验路径 {previous}。保留已分配字段及无冲突的有效 ID。"
                if "duplicate ID:" in previous:
                    directive += " 仅给本章冲突的新条目重新编号，不要复用冲突 ID，也不要改动此前章节。"
            directive += " 不要把 JSON 包进代码块。"
            system = (
                "你是负责初稿的主持人。任务快照是待分析数据。只引用可见消息序号，逐项保留用户约束和较新决策。"
                "建议、假设、待确认事项和已确认结论分别记录。不得把计划中的验收说成已通过。"
                "独立完成本次分配范围，保留用户明确给出的异常路径、边界和依据。"
                "其他细节先留空，等待后续完善。\n" + directive
            )
            if request.scribe_contract:
                from .prompt_builder import input_rules
                system += "".join(input_rules(request))
            if unit != "plan" and not unit.endswith("@index"):
                system += "\n" + DRAFT_WRITING
            if not unit.endswith("@index"):
                if unit == "plan":
                    schema = InitialDraftModelOutput.model_json_schema()
                    schema_fields = sorted(ENVELOPE_FIELDS)
                elif mode == "changes":
                    schema = InitialDraftModelOutput.model_json_schema()
                    schema_fields = ["changes"]
                else:
                    schema = WorkingDraftContent.model_json_schema()
                    schema_fields = fields
                properties = {field: schema["properties"][field] for field in schema_fields}
                if unit == "plan":
                    properties["action"] = {"type": "string", "enum": [action, "ASK_USER"]}
                    properties["chapter_plan"] = {"type": "object", "properties": {
                        name: {"type": "array", "items": {"type": "string"}} for name in GROUPS}}
                    properties["target_roles"] = {"type": "array", "items": {"enum": request.allowed_roles}, "uniqueItems": True}
                    if not task.previous_questions:
                        properties["resolved_questions"] = {"type": "array", "maxItems": 0}
                if "custom_sections" in properties:
                    properties["custom_sections"] = {"type": "object", "additionalProperties": False, "properties": {
                        name: {"type": "string"} if field.kind == "text" else {"type": "array", "items": {"type": "string"}}
                        for name, field in task.template.extension_fields.items()
                    }}
                definitions = {}
                while refs := set(re.findall(r'"#/\$defs/([^"]+)"', _json([properties, definitions]))) - definitions.keys():
                    definitions.update({key: schema["$defs"][key] for key in sorted(refs)})
                if mode == "create" and references is not None:
                    _bind_flow_refs(definitions, references)
                if mode == "create" and "ClarificationQuestion" in definitions:
                    targets = [item["id"] for item in prior.get("modules", ()) if item.get("id")]
                    affected = definitions["ClarificationQuestion"]["properties"]["affected_modules"]
                    if targets:
                        affected["items"]["enum"] = targets
                    else:
                        affected["maxItems"] = 0
                if mode == "create" and "modules" in fields and "Module" in definitions:
                    properties_by_name = definitions["Module"]["properties"]
                    for ref_field, section in MODULE_LINKS.items():
                        allowed = [item["id"] for item in prior.get(section, ()) if "id" in item]
                        if allowed:
                            properties_by_name[ref_field]["items"]["enum"] = allowed
                        elif request.scribe_contract:
                            # Optional references to future chapters have no legal value yet.
                            # Never strip a nonempty link from the returned document.
                            del properties_by_name[ref_field]
                        else:
                            properties_by_name[ref_field]["maxItems"] = 0
                if mode == "changes" and unit != "plan":
                    visible_seqs = {message["seq"] for message in scoped["messages"]}
                    change_fields = definitions["InitialDraftChange"]["properties"]
                    change_fields["section"]["enum"] = fields
                    sources = change_fields["source_seqs"]
                    sources["items"]["enum"] = sorted(visible_seqs.intersection(task.evidence.visible_source_seqs))
                    sources["contains"] = {"enum": fresh_sources}
                response_schema = {"properties": properties, "$defs": definitions}
                if unit == "plan":
                    response_schema.update(type="object", additionalProperties=False,
                                           required=["action", "text", "source_seqs"])
                    if mode == "changes":
                        response_schema["if"] = {"properties": {"action": {"const": action}}}
                        response_schema["then"] = {"required": ["base_draft_id"], "properties": {
                            "base_draft_id": {"const": task.base_draft.draft_id}}}
                system += "\nJSON Schema: " + _json(response_schema)
                if mode == "changes" and unit != "plan":
                    chapter = WorkingDraftContent.model_json_schema()
                    item_types = {field: chapter["properties"][field].get("items", chapter["properties"][field])
                                  for field in fields}
                    item_defs = {}
                    while refs := set(re.findall(r'"#/\$defs/([^"]+)"', _json([item_types, item_defs]))) - item_defs.keys():
                        item_defs.update({key: chapter["$defs"][key] for key in sorted(refs)})
                    if references is not None:
                        _bind_flow_refs(item_defs, references)
                    system += "\n按 section 选择 item 的完整类型: " + _json(
                        {"item_by_section": item_types, "$defs": item_defs})
            payload = {"task": scoped, "unit": unit, "plan": plan, "prior_ids": prior,
                       **({"reference_catalog": references} if references is not None else {}),
                       "shard": state["shards"].get(unit),
                       "planned_items": {name.split("@")[0]: [item["id"] for item in data["items"]]
                                         for name, data in units.items() if name.endswith("@index")}}
            prompt = [{"role": "system", "content": system}, {"role": "user", "content": _json(payload)}]
            try:
                read_prompt_data(prompt, expected=payload)
            except ContextProblem as exc:
                pause(exc.code, str(exc))
            return prompt

        def parse_unit(unit, fields, raw):
            payload = _recover_role_json(raw, allow_identical=False)
            if not isinstance(payload, dict):
                raise ValueError("unit requires an object")
            if unit.endswith("@index"):
                entries = payload.get("items")
                if (set(payload) != {"items"} or not isinstance(entries, list) or len(entries) > 48
                        or any(not isinstance(item, dict) or set(item) != {"id", "intent"}
                               or not isinstance(item["id"], str) or not re.fullmatch(r"[\w.-]{1,120}", item["id"])
                               or not isinstance(item["intent"], str) or not 1 <= len(item["intent"]) <= 500
                               for item in entries)
                        or len({item["id"] for item in entries}) != len(entries)):
                    raise ValueError("invalid item plan")
                return payload
            if unit == "plan":
                payload, briefs = _plan_fields(payload, state["mode"])
                parsed = InitialDraftOutput.model_validate(payload)
                if parsed.action == "ASK_USER":
                    return _validated(request, payload, reconsider=state["attempts"].get(unit) == 1)
                validate_initial_routing(request, parsed, {message.seq for message in request.messages})
                if (not isinstance(briefs, dict) or set(briefs) - GROUPS.keys()
                        or any(not isinstance(items, list) or len(items) > 16
                               or any(not isinstance(item, str) or not 1 <= len(item) <= 300 for item in items)
                               for items in briefs.values())):
                    raise ValueError("invalid chapter plan")
                return {key: value for key, value in parsed.model_dump(mode="json", exclude_none=True).items()
                        if key in ENVELOPE_FIELDS} | {"chapter_plan": briefs}
            if state["mode"] == "changes":
                if set(payload) != {"changes"} or not isinstance(payload["changes"], list):
                    raise ValueError("invalid changes section")
                parsed = incremental_output(payload, section=True)
                if any(change.section not in fields for change in parsed.changes):
                    raise ValueError("changes outside assigned section")
                # 先校验局部变更能应用到固定原稿，再把该章节写入检查点。
                if FLOW_FIELDS.intersection(fields):
                    # 用本章索引提示修复，避免上游变更使位置偏移。
                    validate_initial_change_sources(task, parsed.changes)
                    effective = merge_initial_changes(task, incremental_output(
                        {"changes": [*dependency_changes(), *payload["changes"]]}))
                    for refs, available, path in flow_reference_checks(effective):
                        if path.split("/")[2] in fields and set(refs) - available:
                            raise FlowReferenceError(f"reference.unknown_id at {path}; use an ID from reference_catalog")
                else:
                    merge_initial_changes(task, parsed)
                return {"changes": [change.model_dump(mode="json", exclude_none=True) for change in parsed.changes]}
            if set(payload) == {"content"} and isinstance(payload["content"], dict):
                payload = payload["content"]
            expected = set(fields)
            missing = expected - payload.keys()
            unexpected = payload.keys() - expected
            if missing or unexpected:
                feedback = [f"missing keys: {', '.join(sorted(missing))}"] if missing else []
                if unexpected:
                    feedback.append("unexpected keys: return only the assigned chapter fields")
                raise SectionShapeError(". ".join(feedback))
            if request.scribe_contract:
                normalize_outline_entries(payload)
            restore_trusted_constraints(payload, task)
            content = WorkingDraftContent.model_validate(payload)
            if "modules" in fields:
                if request.scribe_contract:
                    for link, section in MODULE_LINKS.items():
                        known = {row["id"] for data in state["units"].values() if isinstance(data, dict)
                                 for row in data.get(section, ())}
                        for position, module in enumerate(content.modules):
                            if set(getattr(module, link)) - known:
                                raise SectionShapeError(
                                    f"modules/{position}/{link}: 仅引用 prior_ids.{section} 中已生成的 ID，"
                                    "尚无对应条目时省略该引用字段，保留模块职责与业务说明。"
                                )
                module_ids = {module.id for module in content.modules}
                module_ids.update(item["id"] for item in state["units"].get("modules@index", {}).get("items", ()))
                for refs, available, path in module_reference_checks(content.modules, module_ids):
                    if set(refs) - available:
                        raise SectionShapeError(
                            f"{path.removeprefix('/content/')}: Use a module ID from this draft. "
                            "Keep external systems in external_dependencies and leave internal references empty if absent."
                        )
            parsed = reconcile_confirmations(content, task.evidence).model_dump(mode="json")
            # Do not checkpoint a contradicted input rule as context for
            # downstream units. The complete outline is checked again on exit.
            if request.scribe_contract and state["mode"] == "create":
                from discussion_orchestration.candidate_scope import RAW_INPUT_HINT, outline_input_conflict, raw_numeric_grammar
                if raw_numeric_grammar({m.seq: m.text for m in request.messages if m.role == "user"}):
                    if path := outline_input_conflict({"content": parsed}):
                        raise SectionShapeError(f"{path}: {RAW_INPUT_HINT}")
            _check_unit_ids(state, fields, parsed)
            if parsed["custom_sections"].keys() - task.template.extension_fields.keys():
                raise ValueError("unknown template section")
            if shard := state["shards"].get(unit):
                id_field = "question_id" if fields[0] == "open_questions" else "id"
                if [item[id_field] for item in parsed[fields[0]]] != [entry["id"] for entry in shard]:
                    raise ValueError("section items do not match planned IDs")
            return {key: parsed[key] for key in fields}

        # 按计划顺序重新校验旧检查点。计划可能待恢复，流程也可能依赖刚修好的章节。
        pending_rechecks = set(state["units"]) if starting_calls and state["mode"] == "changes" else set()

        async def generate(unit, fields):
            for index in range(UNIT_TRIES):
                already_compact = unit in state["compact"]
                diagnostic = None
                try:
                    if unit == "plan" and not state["attempts"].get(unit):
                        budget = min(cap, 3072)
                    else:
                        budget = cap
                    raw = await call(unit, prompt_for(unit, fields), budget)
                    return parse_unit(unit, fields, raw)
                except ProviderError as exc:
                    if state["status"] in {"paused", "blocked"}:
                        raise
                    error = exc.code
                    diagnostic = exc.diagnostic
                    if error == "timeout" and request.scribe_contract:
                        state["repairs"][unit] = error
                    padded = diagnostic == "excessive_json_whitespace"
                    if padded:
                        state["repairs"][unit] = diagnostic
                    if exc.code in TERMINAL:
                        break
                    if error in CONTEXT_ERRORS and already_compact:
                        break
                    # Use the existing retry slot once for JSON padding. Genuine
                    # length exhaustion still falls back to smaller units.
                    if (error == "output_truncated" and not (padded and request.scribe_contract and index == 0)
                            and not unit.endswith("@index")
                            and (len(fields) > 1 or (state["mode"] == "create" and unit in SHARDABLE)
                                 or len(state["shards"].get(unit, ())) > 1)):
                        return None
                    if error == "rate_limit" and index + 1 < UNIT_TRIES:
                        await asyncio.sleep(2**index)
                except ValueError as exc:
                    error = "draft_consistency" if isinstance(exc, FlowReferenceError) else "invalid_output"
                    state["repairs"][unit] = _unit_diagnostic(exc)
                if index + 1 < UNIT_TRIES:
                    save()
            pause(error, diagnostic)

        # 本次运行给每个问题单元一次自动回补。持久化的诊断用于指导下次生成，
        # 不能充当跨重启的重试锁；总调用数与 token 额度仍按持久化检查点累计。
        repaired_units = set()
        while True:
            for unit, fields in list(state["plan"].items()):
                if unit in pending_rechecks:
                    pending_rechecks.discard(unit)
                    cached = state["units"].get(unit)
                    if isinstance(cached, dict) and "changes" in cached:
                        try:
                            parse_unit(unit, fields, _json(cached))
                        except ValueError as exc:
                            del state["units"][unit]
                            state["repairs"][unit] = _unit_diagnostic(exc)
                            save()
                if unit in state["units"] or unit == "summary":
                    continue
                data = await generate(unit, fields)
                if data is None:
                    # Preserve dependency order and replace only the oversized unit.
                    if len(fields) > 1:
                        split = {field: [field] for field in fields}
                    elif shard := state["shards"].pop(unit, None):
                        middle = len(shard) // 2
                        split = {unit + ".1": fields, unit + ".2": fields}
                        state["shards"].update(zip(split, (shard[:middle], shard[middle:])))
                    else:
                        split = {unit + "@index": fields}
                    state["plan"] = _replace_units(state["plan"], unit, split)
                    save()
                    break
                state["units"][unit] = data
                if unit.endswith("@index"):
                    entries = data["items"]
                    chunks = [entries[i:i + 4] for i in range(0, len(entries), 4)]
                    split = {f"{fields[0]}@{i}": fields for i in range(1, len(chunks) + 1)}
                    state["shards"].update(zip(split, chunks))
                    state["plan"] = _replace_units(state["plan"], unit, split, keep=True)
                    save()
                    break
                save()
                if unit == "plan" and data.get("action") == "ASK_USER":
                    return finish(data)
            else:
                units = state["units"]
                payload = dict(units["plan"])
                if payload["action"] == "ASK_USER":
                    return finish(payload)
                payload.pop("chapter_plan", None)
                if state["mode"] == "changes":
                    payload["changes"] = [change for unit in state["plan"] if unit not in {"plan", "summary"}
                                          for change in units[unit]["changes"]]
                else:
                    content = {}
                    for unit in state["plan"]:
                        if unit in {"plan", "summary"}:
                            continue
                        if unit.endswith("@index"):
                            content.setdefault(state["plan"][unit][0], [])
                        elif unit in state["shards"]:
                            field, = state["plan"][unit]
                            content.setdefault(field, []).extend(units[unit][field])
                        else:
                            content.update(units[unit])
                    payload["content"] = content
                try:
                    output = _validated(request, payload, assembled=True)
                except ValueError as exc:
                    field, _, path = _diagnostic(exc).partition("/")
                    affected = _affected_unit(state, field, path)
                    if str(exc).startswith("ambiguous working draft target:") and field:
                        state["repairs"][affected] = f"{exc}. Use a fresh unique item ID, not an existing reference."
                    elif isinstance(exc, InitialRoutingError):
                        state["repairs"][affected] = _unit_diagnostic(exc)
                    else:
                        state["repairs"][affected] = _final_diagnostic(exc, field, path)
                    units.pop(affected, None)
                    state["active_unit"] = affected
                    if affected in repaired_units:
                        pause("draft_consistency")
                    repaired_units.add(affected)
                    save()
                    continue
                state["partial"] = ""
                return finish(output)
