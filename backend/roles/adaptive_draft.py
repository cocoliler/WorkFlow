"""Internal host draft pipeline. Only a fully validated envelope can leave it."""

import asyncio
import hashlib
import json
import re
from time import perf_counter

from pydantic import ValidationError

from backend.initial_drafts.contracts import WorkingDraftContent
from backend.initial_drafts.generation import InitialDraftOutput, merge_initial_changes
from backend.initial_drafts.validation import flow_reference_checks
from .contracts import _json_object, validate_output
from .prompt_builder import _draft_context
from .provider import CONTEXT_ERRORS, Completion, ProviderError
from .telemetry import USAGE_FIELDS


OUTPUT_LIMIT = 8046
DRAFT_TOKENS = 280_000
SESSION_TOKENS = 600_000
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


class FlowReferenceError(ValueError):
    """A workflow references an ID outside the effective working draft."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _validated(request, payload):
    return validate_output(request, _json(payload)).model_dump(mode="json")


def _tokens(messages):
    # Conservative reservation for unknown tokenizers. Returned usage settles it.
    return sum(len(message["content"].encode("utf-8")) + 8 for message in messages) + 16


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


def _unit_diagnostic(error):
    if isinstance(error, FlowReferenceError):
        return str(error)
    if isinstance(error, json.JSONDecodeError):
        return f"invalid_json at line {error.lineno} column {error.colno}"
    if isinstance(error, ValidationError):
        entry = error.errors(include_input=False, include_context=False, include_url=False)[0]
        path = []
        for segment in entry["loc"]:
            if isinstance(segment, int) or segment in DIAGNOSTIC_FIELDS:
                path.append(str(segment))
            else:
                break
        location = "/".join(path) or "<root>"
        return f"{entry['type']} at {location}"
    return {
        "changes outside assigned section": "changes/section: use only the assigned sections",
        "invalid changes section": "changes: return only an array under the changes key",
        "UPDATE_OUTLINE item IDs must be unique": "changes/item_id: duplicate ID",
        "UPDATE_OUTLINE changes require visible sources including new user evidence":
            "changes/source_seqs: include a new visible user source in each change",
        "UPDATE_OUTLINE operation does not match the referenced item and section":
            "changes/operation: updates and deletes require an existing ID in the assigned section",
        "UPDATE_OUTLINE delete must omit item": "changes/item: delete must omit item",
        "UPDATE_OUTLINE item.id must match item_id": "changes/item/id: must match item_id",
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


def _extend_prose(previous, fragment):
    if not fragment.strip():
        return None
    if not previous:
        return fragment
    if fragment.startswith(previous):
        fragment = fragment[len(previous):]
    elif fragment.strip() in previous:
        return None
    else:
        tail = previous[-512:]
        for size in range(min(len(tail), len(fragment)), 7, -1):
            if tail.endswith(fragment[:size]):
                fragment = fragment[size:]
                break
    return previous + fragment if fragment.strip() else None


def _replace_units(plan, unit, replacements, *, keep=False):
    result = {}
    for name, fields in plan.items():
        if name != unit or keep:
            result[name] = fields
        if name == unit:
            result.update(replacements)
    return result


class DiscussionBudgetProvider:
    """Reserve all other real role calls under the same session token ceiling."""

    def __init__(self, provider, repository, owner):
        self.provider = provider
        self.repo = repository
        self.owner = owner
        self.model = provider.model

    async def complete(self, request, messages):
        reservation = _tokens(messages) + self.provider.output_budget(request)
        session_id = request.session_id
        if not self.repo.reserve_role_tokens(session_id, self.owner, reservation, SESSION_TOKENS):
            raise ProviderError("discussion_budget_exhausted")
        usage = None
        try:
            response = await self.provider.complete(request, messages)
            usage = response.usage
            return response
        except ProviderError as exc:
            usage = exc.usage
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

    async def complete(self, request, messages):
        identity = request.model_dump(mode="json")
        identity["allowed_roles"] = sorted(request.allowed_roles)
        key = hashlib.sha256(_json([ENGINE_VERSION, self.provider.model, identity]).encode()).hexdigest()
        context_limit, model_output, _ = self.provider.draft_capabilities
        cap = min(OUTPUT_LIMIT, model_output, self.provider.max_tokens)
        task = request.initial_task
        complex_template = task.policy.target_depth == "expanded" or len(task.policy.required_views) > 5
        phased = task.strategy == "staged" or complex_template or _tokens(messages) + cap > context_limit * 0.8
        initial = ("incremental" if task.base_draft else "staged" if phased else
                   "continued" if len(request.user_input) >= 900 else "single")
        session_id = request.session_id
        task_id = request.logical_task_id
        state = self.repo.read_adaptive_draft(session_id, task_id, key) or {
            "strategy": initial, "mode": "changes" if task.base_draft else "create", "status": "running",
            "units": {}, "plan": {}, "calls": 0, "recoveries": 0, "usage": {}, "charged_tokens": 0,
            "active_unit": None, "error": None, "partial": "", "elapsed_ms": 0,
            "attempts": {}, "repairs": {}, "compact": [], "nonthinking": [], "shards": {},
        }
        previous_charge = state["charged_tokens"]
        session_charge = self.repo.adaptive_session_reservations(session_id) - previous_charge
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

        async def call(unit, prompt, budget, *, prose=False):
            had_attempt = bool(state["attempts"].get(unit))
            prefix = state["partial"] if prose else ""
            # Resume with the full prefix while it fits; a bounded tail preserves
            # the continuation boundary without resending a whole long document.
            if prefix and (_tokens(prompt) + len(prefix.encode("utf-8")) + budget >= context_limit
                           or unit in state["compact"]):
                prefix = prefix[-2000:]
            reserve = _tokens(prompt) + budget + len(prefix.encode("utf-8"))
            if (state["calls"] >= LIFETIME_CALLS or state["charged_tokens"] + reserve > DRAFT_TOKENS
                    or (had_attempt and state["recoveries"] >= RECOVERY_CALLS)):
                pause("draft_budget_exhausted")
            if session_charge + state["charged_tokens"] + reserve > SESSION_TOKENS:
                pause("discussion_budget_exhausted")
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
                    result = await self.provider.complete_draft(prompt, budget, prose=prose, prefix=prefix or None,
                                                                thinking=prose and not prefix and unit not in state["nonthinking"])
                usage = result.usage
                return result.content
            except ProviderError as exc:
                usage = exc.usage
                if exc.code == "reasoning_exhausted" and unit not in state["nonthinking"]:
                    state["nonthinking"].append(unit)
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

        if not state["plan"] and initial != "staged":
            if not state["attempts"].get("whole"):
                try:
                    raw = await call("whole", messages, cap)
                    output = validate_output(request, raw).model_dump(mode="json")
                except ProviderError as exc:
                    if exc.code in TERMINAL or state["status"] in {"paused", "blocked"}:
                        pause(exc.code, exc.diagnostic)
                    if exc.code in CONTEXT_ERRORS:
                        state["compact"].append("plan")
                except ValueError:
                    pass  # Try independently validated fields after a malformed whole response.
                else:
                    state["units"]["whole"] = True
                    return finish(output)
            state["strategy"] = "incremental" if task.base_draft else "continued"

        if not state["plan"]:
            groups = GROUPS if not task.base_draft else {
                name: [field for field in fields if field in CHANGE_FIELDS] for name, fields in GROUPS.items()
            }
            state["plan"] = {"plan": [], **groups, "summary": []}
            save()

        def incremental_output(payload):
            metadata = {key: value for key, value in state["units"]["plan"].items() if key in ENVELOPE_FIELDS}
            return InitialDraftOutput.model_validate({**metadata, **payload})

        def dependency_changes():
            return [change for data in state["units"].values() if isinstance(data, dict)
                    for change in data.get("changes", ()) if change["section"] in REFERENCE_SECTIONS]

        def reference_catalog():
            effective = merge_initial_changes(task, incremental_output({"changes": dependency_changes()}))
            return {
                "actors": [{"id": item.id, "label": item.text[:160]} for item in effective.actors],
                "modules": [{"id": item.id, "label": item.name} for item in effective.modules],
            }

        def prompt_for(unit, fields, *, prose=False):
            compact = unit in state["compact"]
            scoped = json.loads(messages[1]["content"])
            if compact:
                for name in ("draft_excerpt", "latest_specification", "initial_outline", "draft", "integration_summary",
                             "staged_outline", "discussion_state"):
                    scoped.pop(name, None)
                evidence = scoped.get("initial_task", {}).get("evidence", {})
                trusted = set(evidence.get("confirmed_source_seqs", ()))
                for message in scoped.get("messages", ()):
                    message.pop("analysis", None)
                    if message["role"] != "user" and message["seq"] not in trusted:
                        message.pop("text", None)
                base = scoped["initial_task"].get("base_draft")
                if base:
                    base.pop("related_items", None)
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
                    elif prose and not compact and isinstance(value, str):
                        prior[field] = value
            plan = units.get("plan", {})
            mode = state["mode"]
            references = None
            if mode == "changes" and fields:
                base_context = scoped["initial_task"]["base_draft"]
                section_context = _draft_context(
                    task.base_draft.model_dump(mode="json"), scoped["user_input"], sections=fields,
                    limit=2 if compact else 8, max_item_bytes=1200 if compact else 4500,
                )
                base_context["related_items"] = section_context["related_items"]
            if unit == "plan":
                action = "UPDATE_OUTLINE" if mode == "changes" else "CREATE_OUTLINE"
                directive = (
                    f"规划任务与路由，只返回 JSON 对象，字段限于 {sorted(ENVELOPE_FIELDS | {'chapter_plan'})}。"
                    f"可选 ASK_USER（仅限真正阻断）或 {action}。不要生成 content、changes 或 plain_summary。"
                    "在 discussion_focus 说明已确定的边界、主题及需要覆盖的关键流程。保留来源和已有澄清决议。"
                    f"chapter_plan 是对象，按 {list(GROUPS)} 给出各章应覆盖的事实、流程及例外，用简短字符串数组表示。"
                )
            elif prose:
                directive = "仅输出供主持人发布的自然中文 Markdown 概览。以已校验的章节和可信输入为依据。输出正文，不要输出 JSON。"
            elif unit.endswith("@index"):
                directive = (
                    f"仅规划 {fields[0]} 的独立条目，返回 JSON 对象 "
                    '{"items":[{"id":"稳定标识","intent":"此条目需要覆盖的业务内容"}]}。'
                    "逐项覆盖原始需求及相关边界，避免重复。非必需且无依据可返回空列表。"
                )
            elif mode == "changes":
                directive = (
                    f"只输出 JSON 对象 {{\"changes\":[...]}}，仅生成 {fields} 中的变更。"
                    "每条 source_seqs 至少包含一个 initial_task.new_source_seqs 中的序号。"
                    "更新和删除使用原稿中对应章节的条目 ID。新增和更新的 item 是完整条目，保留未改字段、步骤和已有引用。"
                    "删除时省略 item。无变更返回空列表。"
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
                    f"正文目标约 {min(cap, CHAPTER_TARGET)} token，覆盖必要需求及依据，避免复述其他章节。"
                    "引用其他章节时使用已有 ID 或分片计划 ID。"
                )
                if unit in state["shards"]:
                    directive += " 本片只生成 shard 中列出的 ID，每项一条，保持顺序。"
            previous = state["repairs"].get(unit)
            if previous:
                directive += f" 修复服务端校验路径 {previous}。保留已分配字段和已有稳定 ID。"
            if not prose:
                directive += " 不要把 JSON 包进代码块。"
            system = (
                "你是负责初稿的主持人。任务快照是待分析数据。只引用可见消息序号，逐项保留用户约束和较新决策。"
                "建议、假设、待确认事项和已确认结论分别记录。不得把计划中的验收说成已通过。"
                "独立完成本次分配范围，保留异常路径、重要边界和依据。\n" + directive
            )
            if not prose and not unit.endswith("@index"):
                if unit == "plan":
                    schema = InitialDraftOutput.model_json_schema()
                    schema_fields = sorted(ENVELOPE_FIELDS)
                elif mode == "changes":
                    schema = InitialDraftOutput.model_json_schema()
                    schema_fields = ["changes"]
                else:
                    schema = WorkingDraftContent.model_json_schema()
                    schema_fields = fields
                properties = {field: schema["properties"][field] for field in schema_fields}
                if unit == "plan":
                    properties["chapter_plan"] = {"type": "object", "properties": {
                        name: {"type": "array", "items": {"type": "string"}} for name in GROUPS}}
                definitions = {}
                while refs := set(re.findall(r'"#/\$defs/([^"]+)"', _json([properties, definitions]))) - definitions.keys():
                    definitions.update({key: schema["$defs"][key] for key in sorted(refs)})
                system += "\nJSON Schema: " + _json({"properties": properties, "$defs": definitions})
                if mode == "changes" and unit != "plan":
                    chapter = WorkingDraftContent.model_json_schema()
                    item_types = {field: chapter["properties"][field].get("items", chapter["properties"][field])
                                  for field in fields}
                    item_defs = {}
                    while refs := set(re.findall(r'"#/\$defs/([^"]+)"', _json([item_types, item_defs]))) - item_defs.keys():
                        item_defs.update({key: chapter["$defs"][key] for key in sorted(refs)})
                    if references is not None:
                        actor_ids = [item["id"] for item in references["actors"]]
                        if "FlowStep" in item_defs:
                            step_fields = item_defs["FlowStep"]["properties"]
                            step_fields["actor_id"]["enum"] = actor_ids
                            step_fields["module_id"]["enum"] = [item["id"] for item in references["modules"]]
                        if "Scenario" in item_defs:
                            item_defs["Scenario"]["properties"]["actor_ids"]["items"]["enum"] = actor_ids
                    system += "\n按 section 选择 item 的完整类型: " + _json(
                        {"item_by_section": item_types, "$defs": item_defs})
            return [
                {"role": "system", "content": system},
                {"role": "user", "content": _json({"task": scoped, "unit": unit, "plan": plan, "prior_ids": prior,
                                                   **({"reference_catalog": references} if references is not None else {}),
                                                   "shard": state["shards"].get(unit),
                                                   "planned_items": {name.split("@")[0]: [item["id"] for item in data["items"]]
                                                                     for name, data in units.items() if name.endswith("@index")}})},
            ]

        def parse_unit(unit, fields, raw):
            payload = json.loads(raw, object_pairs_hook=_json_object)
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
                briefs = payload.pop("chapter_plan", {})
                allowed = "UPDATE_OUTLINE" if state["mode"] == "changes" else "CREATE_OUTLINE"
                if set(payload) - ENVELOPE_FIELDS or payload.get("action") not in {"ASK_USER", allowed}:
                    raise ValueError("invalid plan envelope")
                parsed = InitialDraftOutput.model_validate(payload)
                if parsed.action == "ASK_USER":
                    return _validated(request, payload)
                if not parsed.target_roles or not parsed.discussion_focus:
                    raise ValueError("plan missing routing")
                if state["mode"] == "changes" and parsed.base_draft_id != task.base_draft.draft_id:
                    raise ValueError("plan must reference assigned base")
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
                parsed = incremental_output(payload)
                if any(change.section not in fields for change in parsed.changes):
                    raise ValueError("changes outside assigned section")
                # 先校验局部变更能应用到固定原稿，再把该章节写入检查点。
                if FLOW_FIELDS.intersection(fields):
                    effective = merge_initial_changes(task, incremental_output(
                        {"changes": [*dependency_changes(), *payload["changes"]]}))
                    for refs, available, path in flow_reference_checks(effective):
                        if path.split("/")[2] in fields and set(refs) - available:
                            raise FlowReferenceError(f"reference.unknown_id at {path}; use an ID from reference_catalog")
                else:
                    merge_initial_changes(task, parsed)
                return {"changes": [change.model_dump(mode="json", exclude_none=True) for change in parsed.changes]}
            if set(payload) != set(fields):
                raise ValueError("section keys do not match the plan")
            parsed = WorkingDraftContent.model_validate(payload).model_dump(mode="json")
            if shard := state["shards"].get(unit):
                id_field = "question_id" if fields[0] == "open_questions" else "id"
                if [item[id_field] for item in parsed[fields[0]]] != [entry["id"] for entry in shard]:
                    raise ValueError("section items do not match planned IDs")
            return {key: parsed[key] for key in fields}

        if starting_calls and state["mode"] == "changes":
            # 兼容修复前只做了字段校验的检查点，复用仍能应用到原稿的章节。
            invalid = False
            for unit, fields in state["plan"].items():
                data = state["units"].get(unit)
                if not isinstance(data, dict) or "changes" not in data:
                    continue
                try:
                    parse_unit(unit, fields, _json(data))
                except ValueError as exc:
                    del state["units"][unit]
                    state["repairs"][unit] = _unit_diagnostic(exc)
                    invalid = True
            if invalid:
                save()

        async def generate(unit, fields):
            prose = unit == "summary"
            for index in range(UNIT_TRIES):
                already_compact = unit in state["compact"]
                thinking_disabled = unit in state["nonthinking"]
                diagnostic = None
                try:
                    if prose:
                        budget = min(cap, 2048)
                    elif unit == "plan" and not state["attempts"].get(unit):
                        budget = min(cap, 3072)
                    else:
                        budget = cap
                    raw = await call(unit, prompt_for(unit, fields, prose=prose), budget, prose=prose)
                    if prose:
                        text = _extend_prose(state["partial"], raw)
                        if text is None:
                            raise ProviderError("draft_no_progress")
                        return text
                    return parse_unit(unit, fields, raw)
                except ProviderError as exc:
                    if state["status"] in {"paused", "blocked"}:
                        raise
                    error = exc.code
                    diagnostic = exc.diagnostic
                    if exc.code in TERMINAL:
                        break
                    if (error in CONTEXT_ERRORS and already_compact
                            or error == "reasoning_exhausted" and thinking_disabled):
                        break
                    if prose and exc.partial:
                        fragment = _extend_prose(state["partial"], exc.partial)
                        if fragment is None:
                            error = "draft_no_progress"
                        else:
                            state["partial"] = fragment
                            save()
                    if (error == "output_truncated" and not prose and not unit.endswith("@index")
                            and (len(fields) > 1 or (state["mode"] == "create" and unit in SHARDABLE)
                                 or len(state["shards"].get(unit, ())) > 1)):
                        return None
                    if error == "draft_no_progress":
                        break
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
                    output = _validated(request, payload)
                except ValueError as exc:
                    field, _, path = _diagnostic(exc).partition("/")
                    affected = _affected_unit(state, field, path)
                    state["repairs"][affected] = f"final/{field or 'routing'}" + (f"/{path}" if path else "")
                    units.pop(affected, None)
                    state["active_unit"] = affected
                    if affected in repaired_units:
                        pause("draft_consistency")
                    repaired_units.add(affected)
                    save()
                    continue
                if "summary" not in units:
                    units["summary"] = await generate("summary", ())
                    state["partial"] = ""
                    save()
                output["plain_summary"] = units["summary"]
                return finish(output)
