import asyncio
import json
import re
from collections import Counter
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from backend.discussions.agent_execution import AgentExecution
from backend.discussions.repository import LeaseLost
from backend.discussions.observation_store import provider_context
from backend.discussions.routes import build_service
from backend.roles import adaptive_draft as adaptive
from backend.roles.contracts import build_messages, validate_output
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.runner import RoleRunner
from backend.roles.simulation import SimulationProvider
from discussion_orchestration import Agenda, AgendaItem


IDEA = "名称：预约系统。用户：行政人员。目标：预约不冲突。约束：首版只覆盖总部。"


class DraftModel:
    model = "deepseek-flash"
    max_tokens = 8046
    draft_capabilities = (1048576, 393216, True)

    def __init__(self, request, fault=None, long=False):
        self.request = request
        self.fault = fault
        self.calls = []
        self.count = Counter()
        self.long = long

    async def complete_draft(self, messages, budget, *, prose=False, prefix=None, thinking=False):
        data = json.loads(messages[1]["content"])
        unit = data.get("unit", "whole")
        if unit != "plan" and not unit.endswith("@index"):
            system = messages[0]["content"]
            assert system.count("允许继续推进不等于确认假设") == 1
            assert "交付建议：" in system and "交付假设：" in system
        self.count[unit] += 1
        self.calls.append((unit, budget, prose, prefix, thinking))
        assert budget <= 8046
        seed = json.loads((await SimulationProvider().complete(self.request, build_messages(self.request))).content)
        if self.fault:
            override = self.fault(unit, self.count[unit], prefix, thinking, seed, data)
            if override is not None:
                return override
        if unit == "whole":
            return Completion(json.dumps(seed), {
                "prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200,
            })
        if unit == "plan":
            seed.pop("content", None)
            seed.pop("changes", None)
            seed.pop("plain_summary", None)
            return Completion(json.dumps(seed), {"prompt_tokens": 120, "completion_tokens": 100, "total_tokens": 220})
        fields = adaptive.GROUPS.get(unit, [unit])
        if seed["action"] == "UPDATE_OUTLINE":
            return Completion(json.dumps({"changes": [change for change in json.loads(
                (await SimulationProvider().complete(self.request, build_messages(self.request))).content)["changes"]
                if change["section"] in fields]}), {"prompt_tokens": 120, "completion_tokens": 50, "total_tokens": 170})
        content = {field: seed["content"].get(field, {} if field == "custom_sections" else []) for field in fields}
        if self.long:
            if "suggestions" in content and not content["suggestions"]:
                content["suggestions"] = [{"id": "coverage-note", "text": "附加验收建议", "status": "proposed"}]
            field = next(field for field, value in content.items() if field != "constraints" and isinstance(value, list) and value)
            item = content[field][0]
            item["text"] += ("本章节记录独立的业务事实、约束和验收检查项。" * 217)
        raw = json.dumps(content, ensure_ascii=False)
        count = len(re.findall(r"[\u3400-\u9fff]|[A-Za-z0-9]+", raw))
        assert count < budget
        return Completion(raw, {"prompt_tokens": 120, "completion_tokens": count, "total_tokens": count + 120})


@pytest.fixture
def draft_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "real")
    monkeypatch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
    monkeypatch.setenv("DISCUSSION_INITIAL_CONSTRAINTS", "[]")
    database = tmp_path / "draft.sqlite3"

    def create(*, long=False, idea=IDEA):
        service = build_service(database)
        service.agent_mode = "real"
        _, public = service.create(str(uuid4()), idea + (("\n" + "\n".join(f"FR-{i} 登记并查阅业务记录 {i}" for i in range(16))) if long else ""))
        session, _ = service._load(public["id"])
        job, = AgentExecution()._jobs(session)
        generation = service.repo.claim_run(session.session_id, "real", "first", 120)
        assert generation is not None
        return service, job, "first", generation, database

    return create


def run(model, service, request, owner):
    engine = adaptive.AdaptiveDraftEngine(model, service.repo, owner, 120)
    return asyncio.run(engine.complete(request, build_messages(request)))


def progress(service, request):
    return service.repo.adaptive_draft_progress(request.session_id, request.input_version)


def test_draft_prompt_preserves_literal_identifiers_and_negative_constraints(draft_setup):
    evidence = "API 字段 open 和 seq7 必须保留原文。计数不得共享。"
    _, job, *_ = draft_setup(idea=IDEA + "\n" + evidence)
    system, task = build_messages(job.request)
    assert "用户指定的技术名、接口名和原文" in system["content"]
    assert evidence in json.loads(task["content"])["messages"][0]["text"]


@pytest.mark.parametrize("error, keeps_reservation", [
    ("discussion_call_budget_exhausted", False),
    ("stream_interrupted", True),
])
def test_role_budget_refunds_only_requests_rejected_before_sending(draft_setup, error, keeps_reservation):
    service, job, owner, _, _ = draft_setup()
    request = job.request
    messages = build_messages(request)

    class RejectedRoleProvider:
        model = "deepseek-flash"

        def output_budget(self, request):
            return 800

        async def complete(self, request, messages):
            raise ProviderError(error)

    provider = adaptive.DiscussionBudgetProvider(RejectedRoleProvider(), service.repo, owner)
    with pytest.raises(ProviderError, match=error):
        asyncio.run(provider.complete(request, messages))
    assert bool(service.repo.adaptive_session_reservations(request.session_id)) == keeps_reservation


def test_simple_keeps_one_call_and_replay_has_no_additional_cost(draft_setup):
    service, job, owner, _, _ = draft_setup()
    request = job.request
    model = DraftModel(request)
    first = run(model, service, request, owner)
    replayed = run(model, service, request, owner)
    assert validate_output(request, first.content).action == "CREATE_OUTLINE"
    assert replayed.content == first.content and replayed.usage is None
    assert model.count == {"whole": 1}
    assert progress(service, request)["completed"] == ["whole"]


def test_staged_foundation_accepts_exact_content_wrapper_and_repairs_wrong_keys(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)

    def fault(unit, count, prefix, thinking, seed, data):
        if unit != "foundation":
            return None
        content = {key: seed["content"][key] for key in adaptive.GROUPS["foundation"]}
        if count == 1:
            content["invented_field"] = content.pop("goals")
            return Completion(json.dumps(content))
        assert "goals" in model.last_prompt and "unexpected" in model.last_prompt
        assert "invented_field" not in model.last_prompt
        return Completion(json.dumps({"content": content}))

    class WrappedDraftModel(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            self.last_prompt = messages[0]["content"]
            return await super().complete_draft(messages, budget, **options)

    model = WrappedDraftModel(job.request, fault=fault)
    assert validate_output(job.request, run(model, service, job.request, owner).content).action == "CREATE_OUTLINE"
    assert model.count["foundation"] == 2


def test_over_16000_tokens_at_8046_limit_and_programmatic_merge(draft_setup, capsys):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request
    model = DraftModel(request, long=True)
    model.draft_capabilities = (1048576, 8046, True)
    output = run(model, service, request, owner)
    payload = validate_output(request, output.content)
    final_body = json.dumps(payload.content.model_dump(mode="json"), ensure_ascii=False)
    count = len(re.findall(r"[\u3400-\u9fff]|[A-Za-z0-9]+", final_body))
    assert count > 16_000
    assert max(call[1] for call in model.calls) == 8046
    assert model.count == {"plan": 1, "foundation": 1, "flows": 1, "scope": 1, "verification": 1}
    stats = progress(service, request)
    assert stats["status"] == "complete" and stats["recoveries"] == 0
    with capsys.disabled():
        print(json.dumps({"assembled_fixture_tokens": count, "completion_rate": 1.0, **stats}, ensure_ascii=False))
    assert AgentExecution()._apply(service, job, payload.model_dump(mode="json"), owner)
    accepted, _ = service._load(request.session_id)
    assert accepted.initial_draft.quality_gate_result["can_publish"]


def test_timeouts_and_json_truncation_resume_unfinished_sections_after_restart(draft_setup):
    service, job, owner, generation, database = draft_setup()
    request = job.request

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit in {"whole", "flows"}:
            raise ProviderError("output_truncated", partial='{"unsafe":')
        if unit == "business_flows":
            raise ProviderError("stream_interrupted")

    first = DraftModel(request, faults)
    with pytest.raises(ProviderError, match="stream_interrupted"):
        run(first, service, request, owner)
    saved = progress(service, request)
    assert saved["status"] == "paused"
    assert saved["completed"] == ["plan", "foundation", "scenarios"]
    pending, _ = service._load(request.session_id)
    assert pending.initial_draft is None and pending.current_draft is None
    assert all(item.kind == "initial_outline" for item in AgentExecution()._jobs(pending))
    service.repo.release_run(request.session_id, owner, generation, finished=False)
    restarted = build_service(database)
    assert restarted.repo.claim_run(request.session_id, "real", "second", 120) == generation
    with pytest.raises(LeaseLost):
        restarted.repo.renew_run(request.session_id, owner, 120)
    next_model = DraftModel(request)
    output = run(next_model, restarted, request, "second")
    assert validate_output(request, output.content).action == "CREATE_OUTLINE"
    assert next_model.count == {"business_flows": 1, "scope": 1, "verification": 1}
    assert progress(restarted, request)["calls"] == sum(first.count.values()) + sum(next_model.count.values())


SUPPLIED = "现有登录系统已提供可信员工 ID，会议室和固定时段由现有系统提供。无须开发登录或时段管理。"
SYNC = {
    "question_id": "q_fixed_schedule_source", "category": "blocking",
    "question": "“指定会议室已发布的固定时段”的来源与更新机制是什么？",
    "reason": "需要确定数据获取模块的依赖关系。", "suggested_options": ["推送", "实时调用已有接口", "轮询"],
    "source_seqs": [],
}


def test_existing_source_keeps_sync_question_without_blocking_or_answering(draft_setup):
    service, job, owner, _, _ = draft_setup(idea=IDEA + SUPPLIED)
    request = job.request.model_copy(update={"scribe_contract": 1})

    def add_question(unit, count, prefix, thinking, seed, data):
        if unit == "whole":
            seed["content"]["open_questions"] = [SYNC]
            return Completion(json.dumps(seed))

    model = DraftModel(request, add_question)
    result = validate_output(request, run(model, service, request, owner).content)
    assert result.action == "CREATE_OUTLINE"
    question, = result.content.open_questions
    assert question.model_dump(mode="json") == {**SYNC, "affected_modules": [], "category": "deferred"}
    assert model.count == {"whole": 1}


@pytest.mark.parametrize("supply,question,contract,tries", [
    (SUPPLIED, SYNC["question"], 1, 2),
    (SUPPLIED, SYNC["question"], 0, 1),
    ("固定时段的数据源尚不确定。", SYNC["question"], 1, 1),
    ("会议室由现有系统提供。", SYNC["question"], 1, 1),
    ("固定时段由现有系统提供吗？", SYNC["question"], 1, 1),
    (SUPPLIED + "固定时段改由人工登记。", SYNC["question"], 1, 1),
    (SUPPLIED, "固定时段的更新机制以及取消权限如何确定？", 1, 1),
    (SUPPLIED, "固定时段的更新机制是否必须实时同步？", 1, 1),
    (SUPPLIED, "固定时段由哪个部门审批？", 1, 1),
])
def test_sync_clarification_reconsidered_only_once_on_explicit_evidence(
    draft_setup, supply, question, contract, tries,
):
    service, job, owner, _, _ = draft_setup(idea=IDEA + supply)
    request = job.request.model_copy(update={"scribe_contract": contract})

    def ask(unit, count, prefix, thinking, seed, data):
        return Completion(json.dumps({
            "action": "ASK_USER", "text": "请确认。", "questions": [{**SYNC, "question": question}],
            "source_seqs": [1],
        }))

    model = DraftModel(request, ask)
    result = validate_output(request, run(model, service, request, owner).content)
    assert result.action == "ASK_USER" and result.questions[0].question == question
    assert model.count == {"whole": tries}


def test_mixed_clarification_not_rewritten_or_retried(draft_setup):
    service, job, owner, _, _ = draft_setup(idea=IDEA + SUPPLIED)
    request = job.request.model_copy(update={"scribe_contract": 1})
    permission = {**SYNC, "question_id": "cancel", "question": "管理员是否可取消他人预约？"}

    def ask(unit, count, prefix, thinking, seed, data):
        return Completion(json.dumps({
            "action": "ASK_USER", "text": "请确认。", "questions": [SYNC, permission], "source_seqs": [1],
        }))

    model = DraftModel(request, ask)
    result = validate_output(request, run(model, service, request, owner).content)
    assert result.action == "ASK_USER"
    assert [q.question_id for q in result.questions] == [SYNC["question_id"], "cancel"]
    assert model.count == {"whole": 1}


def test_malformed_whole_gets_one_diagnostic_retry(draft_setup):
    service, job, owner, _, _ = draft_setup()

    def bad_json(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole" and attempt == 1:
            return Completion('{"action":')

    model = DraftModel(job.request, bad_json)
    output = run(model, service, job.request, owner)
    assert validate_output(job.request, output.content).action == "CREATE_OUTLINE"
    assert model.count == {"whole": 2}
    assert [entry[1] for entry in model.calls] == [3500, 6144]


def test_working_outline_recovers_unambiguous_json_format_without_extra_calls(draft_setup):
    service, job, owner, _, _ = draft_setup()
    summary = "先核对预约范围。\n再保留不可冲突的约束。"

    def malformed(unit, count, prefix, thinking, seed, data):
        if unit == "whole" and count == 1:
            seed.pop("plain_summary", None)
            raw = json.dumps(seed, ensure_ascii=False)
            body = json.dumps(summary, ensure_ascii=False).replace(r"\n", "\n")
            return Completion(raw[:-1] + ' "plain_summary": ' + body + "}")

    model = DraftModel(job.request, malformed)
    output = run(model, service, job.request, owner)
    validated = validate_output(job.request, output.content)
    assert validated.plain_summary == summary
    assert model.count == {"whole": 1}


@pytest.mark.parametrize("staged", [False, True])
def test_outline_separates_runtime_capabilities_from_external_service_handoffs(draft_setup, staged):
    service, job, owner, _, _ = draft_setup(long=staged)
    prompts = {}

    class InspectOutline(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            data = json.loads(messages[1]["content"])
            prompts[data.get("unit", "whole")] = messages[0]["content"]
            return await super().complete_draft(messages, budget, **options)

    assert validate_output(job.request, run(InspectOutline(job.request), service, job.request, owner).content).action == "CREATE_OUTLINE"
    units = ["plan", "foundation", "scope"] if staged else ["whole"]
    for unit in units:
        assert "独立运行或维护" in prompts[unit]
        assert "浏览器内建存储" in prompts[unit]
        assert "宿主和外部系统属于 external_dependencies" not in prompts[unit]


def test_verification_restores_trusted_constraints_and_guides_unknown_section_repair(draft_setup):
    service, job, owner, _, _ = draft_setup()
    request = job.request
    trusted, = request.initial_task.evidence.required_constraints
    criteria = "添加温度计后，列表应显示一条记录。"
    prompts = []

    class VerificationModel(DraftModel):
        async def complete_draft(self, messages, budget):
            if json.loads(messages[1]["content"]).get("unit") == "verification":
                prompts.append(messages[0]["content"])
            return await super().complete_draft(messages, budget)

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated")
        if unit != "verification":
            return None
        content = {field: seed["content"].get(field, {} if field == "custom_sections" else [])
                   for field in adaptive.GROUPS["verification"]}
        # 模型错误地补写了已知约束。服务端应保留可信快照的原文和来源。
        content["constraints"] = [{"id": trusted.id, "text": "模型自拟文案", "origin": "enterprise"}]
        if attempt == 1:
            content["custom_sections"] = {"acceptance_gate": [criteria]}
        else:
            content["suggestions"] = [{"id": "acceptance-suggestion", "text": criteria, "status": "proposed", "source_seqs": [1]}]
        return Completion(json.dumps(content, ensure_ascii=False))

    model = VerificationModel(request, faults)
    output = validate_output(request, run(model, service, request, owner).content)
    assert output.content.constraints == (trusted,)
    assert not output.content.custom_sections
    assert output.content.suggestions[0].text == criteria
    assert model.count["verification"] == 2
    schema = json.loads(prompts[0].split("\nJSON Schema: ")[1])
    assert schema["properties"]["custom_sections"]["additionalProperties"] is False
    assert "template.unknown_field at custom_sections" in prompts[1] and "移入" in prompts[1]


def test_resume_old_fingerprint_and_skip_unfinished_summary(draft_setup, monkeypatch):
    from backend.initial_drafts.policy import DEFAULT_DRAFT_POLICY
    from backend.initial_drafts.template import DEFAULT_SOFTWARE_TEMPLATE

    background = "\n普通背景材料用于给用户提供说明。" * 160
    service, job, owner, _, _ = draft_setup(idea=IDEA + background)
    request = job.request
    assert request.initial_task.strategy == "single"
    old_task = request.initial_task.model_copy(update={"strategy": "staged", "policy": DEFAULT_DRAFT_POLICY,
                                                      "template": DEFAULT_SOFTWARE_TEMPLATE})
    legacy = request.model_copy(update={"initial_task": old_task})
    monkeypatch.setattr(adaptive, "CALLS_PER_RUN", 4)
    with pytest.raises(ProviderError, match="draft_resume_required"):
        run(DraftModel(legacy), service, legacy, owner)
    with service.repo.connect() as conn:
        key, = conn.execute("SELECT snapshot_key FROM adaptive_drafts WHERE task_id=?",
                            (request.logical_task_id,)).fetchone()
    state = service.repo.read_adaptive_draft(request.session_id, request.logical_task_id, key)
    state["plan"]["summary"] = []
    state["partial"] = "旧版尚未完成的概览"
    service.repo.write_adaptive_draft(request.session_id, request.logical_task_id, request.input_version, key, owner, state)
    model = DraftModel(request)
    validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"verification": 1}


def test_consistency_failure_recomputes_only_offending_chapter(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "flows" and attempt == 1:
            seed["content"]["business_flows"][0]["steps"][0]["actor_id"] = "nonexistent"
            return Completion(json.dumps({field: seed["content"][field] for field in adaptive.GROUPS[unit]}))

    class Capture(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            context = json.loads(messages[1]["content"])
            if context.get("unit") == "flows":
                refs = context["reference_catalog"]
                defs = json.loads(messages[0]["content"].split("JSON Schema: ")[-1])["$defs"]
                step = defs["FlowStep"]["properties"]
                assert step["actor_id"]["enum"] == [r["id"] for r in refs["actors"]]
                assert step["module_id"]["enum"] == [r["id"] for r in refs["modules"]]
                assert "nonexistent" not in step["actor_id"]["enum"]
                assert defs["Scenario"]["properties"]["actor_ids"]["items"]["enum"] == step["actor_id"]["enum"]
            return await super().complete_draft(messages, budget, **options)

    model = Capture(request, faults)
    validate_output(request, run(model, service, request, owner).content)
    assert model.count["flows"] == 2
    assert model.count["foundation"] == 1


def test_foundation_repairs_external_host_reference_before_generating_flows(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)

    class ExternalHostDraft(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            response = await super().complete_draft(messages, budget, **options)
            if self.calls[-1][0] != "foundation":
                return response
            if self.count["foundation"] == 1:
                content = json.loads(response.content)
                content["modules"][0]["interacts_with"] = ["external-host"]
                return Completion(json.dumps(content))
            assert not self.count["flows"]
            assert "modules/0/interacts_with" in messages[0]["content"]
            assert "Use a module ID from this draft" in messages[0]["content"]
            return response

    model = ExternalHostDraft(job.request)
    validate_output(job.request, run(model, service, job.request, owner).content)
    assert model.count["foundation"] == 2 and model.count["flows"] == 1


def test_staged_flow_without_user_evidence_stays_a_proposal(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)

    def flow_without_confirmation(unit, count, prefix, thinking, seed, data):
        if unit == "flows":
            draft = seed["content"]
            draft["business_flows"][0].update(status="confirmed", source_seqs=[])
            draft["business_flows"][0]["steps"][0].update(status="confirmed", source_seqs=[1])
            return Completion(json.dumps({key: draft[key] for key in adaptive.GROUPS["flows"]}))

    model = DraftModel(job.request, fault=flow_without_confirmation)
    draft = validate_output(job.request, run(model, service, job.request, owner).content)
    flow = draft.content.business_flows[0]
    assert flow.status == "proposed" and flow.steps[0].status == "confirmed"
    assert model.count["flows"] == 1


@pytest.mark.parametrize("legacy_checkpoint", [False, True])
def test_resume_after_repeated_consistency_failure_repairs_only_bad_unit(draft_setup, legacy_checkpoint):
    service, job, owner, generation, database = draft_setup(long=True)
    request = job.request
    bad_section = {}

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "flows":
            seed["content"]["business_flows"][0]["steps"][0]["actor_id"] = "nonexistent"
            bad_section.update({field: seed["content"][field] for field in adaptive.GROUPS[unit]})
            return Completion(json.dumps(bad_section))

    broken = DraftModel(request, faults)
    with pytest.raises(ProviderError, match="draft_consistency"):
        run(broken, service, request, owner)
    assert broken.count["flows"] == 2
    assert service._load(request.session_id)[0].initial_draft is None
    assert "flows" not in progress(service, request)["completed"]
    if legacy_checkpoint:
        # 上一版在丢弃错误章节之前暂停，数据库里仍把它记作已完成。
        with service.repo.connect() as conn:
            row = conn.execute("SELECT snapshot_key FROM adaptive_drafts WHERE session_id=?",
                               (request.session_id,)).fetchone()
        key = row["snapshot_key"]
        state = service.repo.read_adaptive_draft(request.session_id, request.logical_task_id, key)
        state["units"]["flows"] = bad_section
        state["repairs"]["flows"] = "final/business_flows"
        service.repo.write_adaptive_draft(request.session_id, request.logical_task_id, request.input_version,
                                          key, owner, state)

    service.repo.release_run(request.session_id, owner, generation, finished=False)
    restarted = build_service(database)
    assert restarted.repo.claim_run(request.session_id, "real", "next", 120) == generation
    healthy = DraftModel(request)
    output = run(healthy, restarted, request, "next")
    assert validate_output(request, output.content).action == "CREATE_OUTLINE"
    assert healthy.count == {"flows": 1}


def test_budget_exhaustion_preserves_completed_units_and_blocks_review(draft_setup, monkeypatch):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request
    monkeypatch.setattr(adaptive, "LIFETIME_CALLS", 2)
    model = DraftModel(request)
    for _ in range(2):
        with pytest.raises(ProviderError, match="draft_budget_exhausted"):
            run(model, service, request, owner)
    assert model.count == {"plan": 1, "foundation": 1}
    saved = progress(service, request)
    assert saved["status"] == "blocked" and saved["completed"] == ["plan", "foundation"]
    session, _ = service._load(request.session_id)
    assert session.initial_draft is None and session.current_draft is None


def test_oversized_list_is_sharded_by_stable_item_id(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit in {"verification", "risks", "risks@1"}:
            raise ProviderError("output_truncated", usage={"prompt_tokens": 120, "completion_tokens": 8046})
        if unit == "risks@index":
            return Completion(json.dumps({"items": [{"id": f"risk-{index}", "intent": f"事件 {index}"}
                                                     for index in range(5)]}))
        if unit.startswith("risks@"):
            return Completion(json.dumps({"risks": [{"id": item["id"], "text": item["intent"], "status": "proposed"}
                                                    for item in data["shard"]]}))

    model = DraftModel(request, faults)
    output = validate_output(request, run(model, service, request, owner).content)
    assert [item.id for item in output.content.risks] == [f"risk-{index}" for index in range(5)]
    assert model.count["foundation"] == 1
    assert all(model.count[unit] == 1 for unit in ("risks@index", "risks@1.1", "risks@1.2", "risks@2"))


def test_context_recovery_preserves_trusted_messages_and_shared_constraints(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit != "foundation":
            return
        if attempt == 1:
            raise ProviderError("context_exhausted")
        snapshot = data["task"]
        assert snapshot["messages"][0]["text"] == request.messages[0].text
        assert snapshot["initial_task"]["evidence"]["required_constraints"]
        assert "draft_excerpt" not in snapshot

    model = DraftModel(request, faults)
    validate_output(request, run(model, service, request, owner).content)
    assert model.count["foundation"] == 2


def test_recovery_quantum_can_continue_without_resetting_lifetime_budget(draft_setup, monkeypatch):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request
    monkeypatch.setattr(adaptive, "CALLS_PER_RUN", 4)
    model = DraftModel(request)
    with pytest.raises(ProviderError, match="draft_resume_required"):
        run(model, service, request, owner)
    assert progress(service, request)["status"] == "paused"
    validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"plan": 1, "foundation": 1, "flows": 1, "scope": 1, "verification": 1}
    assert progress(service, request)["calls"] == 5


@pytest.fixture
def incremental_setup(draft_setup):
    service, job, owner, generation, database = draft_setup()
    initial = validate_output(job.request, run(DraftModel(job.request), service, job.request, owner).content)
    assert AgentExecution()._apply(service, job, initial.model_dump(mode="json"), owner)
    service.repo.release_run(job.request.session_id, owner, generation, finished=True)
    sid = job.request.session_id
    previous, meta = service._load(sid)
    code, _ = service.post_message(
        sid, text="新增范围：允许管理员导出预约记录。", reply_to_seq=None, substantive=True,
        input_version=previous.input_version, expected_state_version=meta["state_version"],
        idempotency_key=None, request_hash="", scope="",
    )
    assert code == 200
    current, _ = service._load(sid)
    next_job, = AgentExecution()._jobs(current)
    request = next_job.request
    base = request.initial_task.base_draft
    assert base
    generation = service.repo.claim_run(sid, "real", "second", 120)
    assert generation is not None
    return service, next_job, generation, database


def test_incremental_update_keeps_mixed_evidence_proposed(incremental_setup):
    from backend.initial_drafts.generation import InitialDraftOutput, merge_initial_changes

    task = incremental_setup[1].request.initial_task
    base = task.base_draft
    module = base.content.modules[0].model_copy(update={"source_seqs": (1,)})
    content = base.content.model_copy(update={"modules": (module, *base.content.modules[1:])})
    # A prior agent citation remains visible, but is not a user confirmation.
    refs = set(task.evidence.confirmed_source_seqs) - set(module.source_seqs)
    task = task.model_copy(update={"base_draft": base.model_copy(update={"content": content}),
                                   "evidence": task.evidence.model_copy(update={"confirmed_source_seqs": tuple(refs)})})
    update = InitialDraftOutput(action="UPDATE_OUTLINE", text="修改模块", base_draft_id=base.draft_id,
                                source_seqs=task.new_source_seqs, changes=[dict(
                                    operation="update", section="modules", item_id=module.id,
                                    source_seqs=task.new_source_seqs, item={**module.model_dump(), "status": "confirmed"})])
    result = merge_initial_changes(task, update).modules[0]
    assert result.status == "proposed"
    assert set(result.source_seqs) == set(module.source_seqs) | set(task.new_source_seqs)


@pytest.mark.parametrize("stale_change", ["none", "response", "checkpoint", "flow_shape", "flow_reference"])
def test_incremental_fallback_merges_only_section_changes(incremental_setup, monkeypatch, stale_change):
    service, next_job, _, _ = incremental_setup
    request = next_job.request
    base = request.initial_task.base_draft
    sid = request.session_id

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated", usage={"total_tokens": 8046})
        if unit == "scope" and attempt == 1 and stale_change == "response":
            change, = seed["changes"]
            return Completion(json.dumps({"changes": [{**change, "source_seqs": [1]}]}))
        if unit == "foundation" and stale_change == "flow_reference":
            return Completion(json.dumps({"changes": [{
                "operation": "add", "section": "modules", "item_id": "module-export",
                "source_seqs": list(request.initial_task.new_source_seqs),
                "item": {"id": "module-export", "name": "Export", "text": "Export records", "status": "proposed"},
            }]}))
        if unit == "flows" and stale_change in {"flow_shape", "flow_reference"}:
            item = next(entry["item"] for entry in data["task"]["initial_task"]["base_draft"]["related_items"]
                        if entry["section"] == "business_flows")
            steps = item["steps"]
            assert steps[0]["module_id"] and steps[0]["actor_id"]
            if stale_change == "flow_shape" and attempt == 1:
                del steps[0]["outcome"]
            if stale_change == "flow_reference":
                assert {item["id"] for item in data["reference_catalog"]["modules"]} == {
                    "module-export", *(module.id for module in base.content.modules)}
                assert steps[0]["actor_id"] in {item["id"] for item in data["reference_catalog"]["actors"]}
                steps[0]["module_id"] = "export-alias" if attempt == 1 else "module-export"
            return Completion(json.dumps({"changes": [{
                "operation": "update", "section": "business_flows", "item_id": item["id"],
                "source_seqs": list(request.initial_task.new_source_seqs), "item": item,
            }]}))

    model = DraftModel(request, faults)
    if stale_change == "checkpoint":
        monkeypatch.setattr(adaptive, "CALLS_PER_RUN", 5)
        with pytest.raises(ProviderError, match="draft_resume_required"):
            run(model, service, request, "second")
        with service.repo.connect() as conn:
            row = conn.execute("SELECT snapshot_key FROM adaptive_drafts WHERE task_id=?",
                               (request.logical_task_id,)).fetchone()
        key = row["snapshot_key"]
        state = service.repo.read_adaptive_draft(sid, request.logical_task_id, key)
        state["units"]["scope"]["changes"][0]["source_seqs"] = [1]
        service.repo.write_adaptive_draft(sid, request.logical_task_id, request.input_version, key, "second", state)
        model = DraftModel(request, faults)
    changed = validate_output(request, run(model, service, request, "second").content)
    assert model.count.get("plan", 0) == (0 if stale_change == "checkpoint" else 1)
    assert model.count["scope"] == (2 if stale_change == "response" else 1)
    assert changed.action == "UPDATE_OUTLINE"
    expected_sections = {"scope_in"}
    if stale_change == "flow_reference":
        expected_sections.add("modules")
        assert model.count["foundation"] == 1
    if stale_change in {"flow_shape", "flow_reference"}:
        expected_sections.add("business_flows")
        assert model.count["flows"] == 2
        with service.repo.connect() as conn:
            checkpoint, = conn.execute("SELECT state FROM adaptive_drafts WHERE task_id=?",
                                       (request.logical_task_id,)).fetchone()
        diagnostic = json.loads(checkpoint)["repairs"]["flows"]
        if stale_change == "flow_shape":
            assert diagnostic == "missing at business_flows/0/steps/0/outcome"
        else:
            assert diagnostic.startswith("reference.unknown_id at /content/business_flows/0/steps/0/module_id")
    assert {change.section for change in changed.changes} == expected_sections
    assert AgentExecution()._apply(service, next_job, changed.model_dump(mode="json"), "second")
    published, _ = service._load(sid)
    assert published.initial_draft.content["content"]["constraints"] == [rule.model_dump(mode="json") for rule in base.content.constraints]
    assert progress(service, request)["strategy"] == "incremental"


def test_incremental_verification_prompt_is_scoped_to_its_chapter(incremental_setup):
    service, job, _, _ = incremental_setup
    request = job.request

    class ScopedModel(DraftModel):
        async def complete_draft(self, messages, budget, **kwargs):
            data = json.loads(messages[1]["content"])
            if data.get("unit") == "verification":
                schema_line = next(line for line in messages[0]["content"].splitlines()
                                   if line.startswith("JSON Schema: "))
                schema = json.loads(schema_line.removeprefix("JSON Schema: "))
                section = schema["$defs"]["InitialDraftChange"]["properties"]["section"]
                assert set(section["enum"]) == set(adaptive.GROUPS["verification"]) & adaptive.CHANGE_FIELDS
                assert data["plan"]["chapter_plan"] == {"verification": ["复核读取失败时保留数据。"]}
            return await super().complete_draft(messages, budget, **kwargs)

    def model_output(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated")
        if unit == "plan":
            return Completion(json.dumps({
                key: value for key, value in seed.items() if key in adaptive.ENVELOPE_FIELDS
            } | {"chapter_plan": {
                "flows": ["更新本地读取失败流程。"],
                "verification": ["复核读取失败时保留数据。"],
            }}))
        if unit == "verification" and attempt == 1:
            # 即使上游返回误配章节，服务端仍要拒绝并只重试当前章节。
            return Completion(json.dumps({"changes": seed["changes"]}))

    model = ScopedModel(request, model_output)
    result = validate_output(request, run(model, service, request, "second").content)
    assert [change.section for change in result.changes] == ["scope_in"]
    assert model.count["verification"] == 2
    assert model.count["foundation"] == model.count["flows"] == model.count["scope"] == 1


@pytest.mark.parametrize("bad_source", ["prior-answer", "outside-snapshot"])
def test_second_clarification_repairs_only_scope_with_actionable_source_feedback(incremental_setup, bad_source):
    service, job, generation, _ = incremental_setup
    sid = job.request.session_id
    previous_seq, = job.request.initial_task.new_source_seqs
    output = validate_output(job.request, run(DraftModel(job.request), service, job.request, "second").content)
    assert AgentExecution()._apply(service, job, output.model_dump(mode="json"), "second")
    service.repo.release_run(sid, "second", generation, finished=True)
    previous, meta = service._load(sid)
    latest_text = "新增范围：允许管理员导出预约记录，包含取消状态和变更时间。"
    code, _ = service.post_message(
        sid, text=latest_text, reply_to_seq=None, substantive=True, input_version=previous.input_version,
        expected_state_version=meta["state_version"], idempotency_key=None, request_hash="", scope="",
    )
    assert code == 200
    current, _ = service._load(sid)
    update, = AgentExecution()._jobs(current)
    request = update.request
    assert request.input_version == 3
    fresh_seq, = request.initial_task.new_source_seqs
    assert fresh_seq > previous_seq > 1
    assert service.repo.claim_run(sid, "real", "third", 120) is not None
    prompts = {}

    class ClarificationModel(DraftModel):
        async def complete_draft(self, messages, budget):
            data = json.loads(messages[1]["content"])
            unit = data.get("unit", "whole")
            prompts.setdefault(unit, []).append(messages[0]["content"])
            return await super().complete_draft(messages, budget)

    invalid_seq = previous_seq if bad_source == "prior-answer" else fresh_seq + 500
    invalid_sources = [previous_seq] if bad_source == "prior-answer" else [fresh_seq, invalid_seq]
    old = next(item for item in request.initial_task.base_draft.content.scope_in if item.id == f"scope-{previous_seq}")

    def stale_scope(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated")
        if unit == "scope":
            rows = {message["seq"]: message for message in data["task"]["messages"]}
            assert rows[fresh_seq]["text"] == latest_text and rows[fresh_seq]["role"] == "user"
            assert previous_seq in rows
            change, = seed["changes"]
            revision = {
                "operation": "update", "section": "scope_in", "item_id": old.id,
                "source_seqs": [fresh_seq],
                "item": {**old.model_dump(mode="json"), "text": "导出记录应包含取消状态。"},
            }
            system = prompts[unit][-1]
            if attempt == 1 or "changes/1/source_seqs" not in system or f"[{fresh_seq}]" not in system:
                change = {**change, "source_seqs": invalid_sources}
            return Completion(json.dumps({"changes": [revision, change]}))

    model = ClarificationModel(request, stale_scope)
    result = validate_output(request, run(model, service, request, "third").content)
    assert result.action == "UPDATE_OUTLINE"
    assert all(fresh_seq in change.source_seqs for change in result.changes)
    assert all(set(change.source_seqs) <= set(request.initial_task.evidence.visible_source_seqs) for change in result.changes)
    assert model.count == {"whole": 1, "plan": 1, "foundation": 1, "flows": 1, "scope": 2, "verification": 1}
    assert f"[{fresh_seq}]" in prompts["whole"][0]
    change_schema, _ = prompts["scope"][0].split("\n按 section 选择 item 的完整类型: ")
    schema = json.loads(change_schema.split("\nJSON Schema: ", 1)[1])
    sources = schema["$defs"]["InitialDraftChange"]["properties"]["source_seqs"]
    assert sources["items"]["enum"] == list(request.initial_task.evidence.visible_source_seqs)
    assert sources["contains"]["enum"] == [fresh_seq]
    retry = prompts["scope"][-1]
    if bad_source == "prior-answer":
        assert "cite at least one source from initial_task.new_source_seqs" in retry
    else:
        assert "keep only source IDs visible in the task snapshot" in retry
        assert str(invalid_seq) not in retry
    assert AgentExecution()._apply(service, update, result.model_dump(mode="json"), "third")
    published, _ = service._load(sid)
    scope = published.initial_draft.content["content"]["scope_in"]
    assert next(item["source_seqs"] for item in scope if item["id"] == f"scope-{previous_seq}") == [previous_seq, fresh_seq]


def test_incremental_request_cannot_send_without_fresh_evidence_text(incremental_setup):
    service, job, _, _ = incremental_setup
    request = job.request
    fresh_seq, = request.initial_task.new_source_seqs
    messages = build_messages(request)
    data = json.loads(messages[1]["content"])
    data["messages"] = [row for row in data["messages"] if row["seq"] != fresh_seq]
    messages[1]["content"] = json.dumps(data)
    model = DraftModel(request)
    engine = adaptive.AdaptiveDraftEngine(model, service.repo, "second", 120)
    with pytest.raises(ProviderError, match="context_evidence_missing"):
        asyncio.run(engine.complete(request, messages))
    assert model.calls == []
    assert progress(service, request)["calls"] == 0


@pytest.mark.parametrize("field", ["target_roles", "resolved_questions"])
def test_incremental_plan_repairs_routing_before_section_calls(incremental_setup, field):
    service, job, _, _ = incremental_setup
    request = job.request
    plan_prompts = []

    class PlanModel(DraftModel):
        async def complete_draft(self, messages, budget):
            if json.loads(messages[1]["content"]).get("unit") == "plan":
                plan_prompts.append(messages[0]["content"])
            return await super().complete_draft(messages, budget)

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated")
        if unit == "plan" and attempt == 1:
            seed.pop("changes")
            if field == "target_roles":
                seed[field] = ["reviewer"]
            else:
                seed[field] = [{"question_id": "invented-question", "reason": "用户已澄清",
                                "source_seqs": list(request.initial_task.new_source_seqs)}]
            return Completion(json.dumps(seed))

    model = PlanModel(request, faults)
    output = validate_output(request, run(model, service, request, "second").content)
    assert output.action == "UPDATE_OUTLINE"
    assert [call[0] for call in model.calls] == ["whole", "plan", "plan", "foundation", "flows", "scope", "verification"]
    assert f"修复服务端校验路径 {field}" in plan_prompts[1]


@pytest.mark.parametrize("resume", [False, True], ids=["fresh", "legacy-checkpoint"])
def test_incremental_assembles_more_changes_than_a_single_call(incremental_setup, resume):
    service, job, generation, database = incremental_setup
    request = job.request
    sid = request.session_id
    fresh_sources = list(request.initial_task.new_source_seqs)
    owner = "second"

    def changes(section, count):
        return [{
            "operation": "add", "section": section, "item_id": f"extra-{section}-{index}",
            "source_seqs": fresh_sources,
            "item": {"id": f"extra-{section}-{index}", "text": f"预约记录导出附加条件 {index}", "status": "proposed"},
        } for index in range(count)]

    additions = {"scope": changes("scope_in", 12), "verification": changes("risks", 13)}

    def fallback(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated", usage={"total_tokens": 8046})
        if not resume and unit in additions:
            existing = [change for change in seed["changes"] if change["section"] in adaptive.GROUPS[unit]]
            return Completion(json.dumps({"changes": existing + additions[unit]}, ensure_ascii=False), {"total_tokens": 200})

    model = DraftModel(request, fallback)
    if resume:
        run(model, service, request, owner)
        with service.repo.connect() as conn:
            key, = conn.execute("SELECT snapshot_key FROM adaptive_drafts WHERE task_id=?",
                                (request.logical_task_id,)).fetchone()
        state = service.repo.read_adaptive_draft(sid, request.logical_task_id, key)
        # 旧版合并 26 条更新失败后，误把路由当成待修章节，删除了计划但保留已有四章。
        for unit, extra in additions.items():
            state["units"][unit]["changes"].extend(extra)
        state["units"].pop("plan")
        state.pop("output")
        state.update(status="paused", active_unit="plan", error="draft_consistency")
        state["repairs"]["plan"] = "final/routing"
        service.repo.write_adaptive_draft(sid, request.logical_task_id, request.input_version, key, owner, state)
        service.repo.release_run(sid, owner, generation, finished=False)
        service = build_service(database)
        owner = "after-restart"
        assert service.repo.claim_run(sid, "real", owner, 120) == generation
        model = DraftModel(request, fallback)

    engine = adaptive.AdaptiveDraftEngine(model, service.repo, owner, 120)
    result = asyncio.run(RoleRunner(sid, model, mode="real").run(request, adaptive_draft=engine))
    assert result.error is None, result.attempts
    assert result.output["action"] == "UPDATE_OUTLINE"
    assert len(result.output["changes"]) == 26
    with pytest.raises(ValidationError, match="at most 24 items"):
        validate_output(request, json.dumps(result.output))
    assert model.count == ({"plan": 1} if resume else {
        "whole": 1, "plan": 1, "foundation": 1, "flows": 1, "scope": 1, "verification": 1,
    })
    assert AgentExecution()._apply(service, job, result.output, owner)
    published, _ = service._load(sid)
    assert published.initial_draft.quality_gate_result["can_publish"]
    for unit_additions in additions.values():
        for change in unit_additions:
            items = published.initial_draft.content["content"][change["section"]]
            assert any(item["id"] == change["item_id"] and item["source_seqs"] == fresh_sources for item in items)


def test_role_reservations_and_draft_are_accounted_beyond_old_limits(draft_setup):
    service, job, owner, _, _ = draft_setup()
    sid = job.request.session_id
    assert service.repo.reserve_role_tokens(sid, owner, 600_001)
    assert service.repo.reserve_role_tokens(sid, owner, 2)
    model = DraftModel(job.request)
    validate_output(job.request, run(model, service, job.request, owner).content)
    assert service.repo.adaptive_session_reservations(sid) == 600_203
    service.repo.settle_role_tokens(sid, owner, 600_001, 100)
    assert service.repo.adaptive_session_reservations(sid) == 302
    with service.repo._write() as conn:
        conn.execute("UPDATE discussion_role_token_budget SET charged_calls=96 WHERE session_id=?", (sid,))
    assert service.repo.reserve_model_call(sid, owner)
    assert service.repo.charged_model_calls(sid) == 97


def test_real_provider_call_budget_survives_restart_and_counts_physical_requests(draft_setup):
    service, job, owner, generation, database = draft_setup()
    sid = job.request.session_id
    sent = []

    def respond(request):
        sent.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})

    provider = DeepSeekProvider(api_key="test-key", model="deepseek-flash", transport=httpx.MockTransport(respond))
    messages = [{"role": "user", "content": "{}"}]
    with provider_context(service.repo, sid, admit=lambda: service.repo.reserve_model_call(sid, owner)):
        asyncio.run(provider.complete(job.request, messages))
        asyncio.run(provider.complete_draft(messages, 32))
    assert len(sent) == 2
    service.repo.release_run(sid, owner, generation, finished=False)
    restarted = build_service(database)
    assert restarted.repo.claim_run(sid, "real", "new-owner", 120) is not None
    assert restarted.repo.charged_model_calls(sid) == 2
    with provider_context(restarted.repo, sid, admit=lambda: restarted.repo.reserve_model_call(sid, "new-owner")):
        asyncio.run(provider.complete_draft(messages, 32))
    assert restarted.repo.charged_model_calls(sid) == len(sent) == 3


def test_denied_call_does_not_use_the_last_local_draft_attempt(draft_setup, monkeypatch):
    service, job, owner, generation, database = draft_setup()
    monkeypatch.setattr(adaptive, "LIFETIME_CALLS", 1)
    request = job.request
    sid = request.session_id
    completion = asyncio.run(SimulationProvider().complete(request, build_messages(request)))
    sent = []

    def respond(http_request):
        sent.append(http_request)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": completion.content}}]})

    provider = DeepSeekProvider(api_key="test-key", model="deepseek-flash", transport=httpx.MockTransport(respond))
    with provider_context(service.repo, sid, admit=lambda: False):
        with pytest.raises(ProviderError, match="discussion_call_budget_exhausted"):
            run(provider, service, request, owner)
    assert not sent
    service.repo.release_run(sid, owner, generation, finished=False)

    restarted = build_service(database)
    assert restarted.repo.claim_run(sid, "real", "new-owner", 120) == generation
    with provider_context(restarted.repo, sid, admit=lambda: restarted.repo.reserve_model_call(sid, "new-owner")):
        result = run(provider, restarted, request, "new-owner")
    assert validate_output(request, result.content).action == "CREATE_OUTLINE"
    assert progress(restarted, request)["calls"] == restarted.repo.charged_model_calls(sid) == len(sent) == 1


def test_cancelled_session_revokes_inflight_checkpoint_writer(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request
    sid = request.session_id
    assert service.repo.claim_run(sid, "real", "contender", 120) is None

    def cancel(unit, attempt, prefix, thinking, seed, data):
        if unit == "flows":
            service.repo.delete_discussion(sid)

    model = DraftModel(request, cancel)
    with pytest.raises(LeaseLost):
        run(model, service, request, owner)
    assert model.count == {"plan": 1, "foundation": 1, "flows": 1}
    saved = progress(service, request)
    assert saved["completed"] == ["plan", "foundation"]


def test_provider_stream_partial_and_native_prefix():
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        calls.append((request.url.path, payload))
        assert payload["max_tokens"] == 8046
        finish = "stop" if request.url.path.startswith("/beta") else "length"
        frames = [
            {"choices": [{"delta": {"content": "续写。" if finish == "stop" else "已有正文，"}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": finish}]},
            {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}},
        ]
        return httpx.Response(200, text="".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n")

    async def scenario():
        provider = DeepSeekProvider(model="deepseek-flash", api_key="local-test-key", max_tokens=8192,
                                    transport=httpx.MockTransport(respond))
        with pytest.raises(ProviderError, match="output_truncated") as exc:
            await provider.complete_draft([{"role": "user", "content": "概览"}], 8046, prose=True)
        assert exc.value.partial == "已有正文，" and exc.value.usage["total_tokens"] == 10
        result = await provider.complete_draft([{"role": "user", "content": "概览"}], 8046, prose=True, prefix=exc.value.partial)
        assert result.content == "续写。"

    asyncio.run(scenario())
    assert calls[1][1]["messages"][-1] == {"role": "assistant", "content": "已有正文，", "prefix": True}


def test_adaptive_unit_fails_before_transport_when_encoded_plan_is_lost(draft_setup, monkeypatch):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request

    def planned(unit, attempt, prefix, thinking, seed, data):
        if unit == "plan":
            for key in ("content", "changes", "plain_summary"):
                seed.pop(key, None)
            seed["chapter_plan"] = {"foundation": ["保留总部预约的用户目标"]}
            return Completion(json.dumps(seed))

    model = DraftModel(request, planned)
    encode = adaptive._json

    def omit_plan(data):
        if isinstance(data, dict) and data.get("unit") == "foundation":
            data = {**data, "plan": {}}
        return encode(data)

    with monkeypatch.context() as fault:
        fault.setattr(adaptive, "_json", omit_plan)
        with pytest.raises(ProviderError, match="context_evidence_missing"):
            run(model, service, request, owner)
    assert model.count == {"plan": 1}
    assert progress(service, request)["completed"] == ["plan"]
    validate_output(request, run(model, service, request, owner).content)
    assert model.count["plan"] == model.count["foundation"] == 1


def test_compacted_incremental_unit_keeps_long_explicitly_targeted_item(incremental_setup):
    service, job, _, _ = incremental_setup
    task = job.request.initial_task
    base = task.base_draft
    targeted = base.content.business_flows[0]
    targeted = targeted.model_copy(update={"text": targeted.text + "完整流程细节。" * 900})
    content = base.content.model_copy(update={"business_flows": (targeted, *base.content.business_flows[1:])})
    request = job.request.model_copy(update={
        "initial_task": task.model_copy(update={"base_draft": base.model_copy(update={"content": content})}),
        "messages": [message.model_copy(update={"text": f"更新流程 {targeted.id}。新增范围：允许管理员导出预约记录。"})
                     if message.seq in task.new_source_seqs else message for message in job.request.messages],
    })

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated")
        if unit == "flows":
            if attempt == 1:
                raise ProviderError("context_exhausted")
            items = data["task"]["initial_task"]["base_draft"]["related_items"]
            assert next(row["item"]["text"] for row in items if row["item"]["id"] == targeted.id) == targeted.text

    model = DraftModel(request, faults)
    validate_output(request, run(model, service, request, "second").content)
    assert model.count["flows"] == 2


@pytest.mark.parametrize("reported,successes", [(8500, 3), (None, 3), (35500, 3)])
def test_parallel_roles_settle_independently_without_refunding_unknown_usage(draft_setup, reported, successes):
    service, job, owner, _, _ = draft_setup()
    sent = []

    class SlowRole:
        model = "deepseek-flash"

        def output_budget(self, request):
            return 8192

        async def complete(self, request, messages):
            sent.append(request.role)
            await asyncio.sleep(0)
            return Completion("{}", {"total_tokens": reported} if reported is not None else None)

    async def batch():
        provider = adaptive.DiscussionBudgetProvider(SlowRole(), service.repo, owner)
        calls = [provider.complete(job.request.model_copy(update={"role": role}),
                                   [{"role": "user", "content": "x" * 28_000}])
                 for role in ("architect", "designer", "product")]
        return await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), timeout=2)

    outcomes = asyncio.run(batch())
    assert len(sent) == successes
    assert len(set(sent)) == successes
    assert sum(isinstance(item, Completion) for item in outcomes) == successes
    for item in outcomes:
        if not isinstance(item, Completion):
            assert isinstance(item, ProviderError) and item.code == "discussion_budget_exhausted"
    charged = service.repo.adaptive_session_reservations(job.request.session_id)
    assert charged == (reported or 36_216) * successes


@pytest.mark.parametrize("version", [0, 1])
def test_foundation_repair_constrains_module_references_to_completed_chapters(draft_setup, version):
    service, job, owner, _, _ = draft_setup(long=True)
    job.request.scribe_contract = version

    class MissingBoundary(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            response = await super().complete_draft(messages, budget, **options)
            if self.calls[-1][0] != "foundation":
                return response
            if self.count["foundation"] == 1:
                body = json.loads(response.content)
                body["modules"][0]["boundary_ids"] = ["unregistered"]
                return Completion(json.dumps(body))
            data = json.loads(messages[1]["content"])
            schema = json.loads(messages[0]["content"].split("JSON Schema: ")[1].splitlines()[0])
            fields = schema["$defs"]["Module"]["properties"]
            if version:
                assert "modules/0/boundary_ids" in messages[0]["content"] and not self.count["flows"]
            for key, section in (("boundary_ids", "boundaries"), ("risk_ids", "risks"),
                                 ("scenario_ids", "scenarios"), ("external_dependency_ids", "external_dependencies")):
                allowed = [item["id"] for item in data["prior_ids"].get(section, [])]
                if allowed:
                    assert fields[key]["items"]["enum"] == allowed
                elif version:
                    assert key not in fields
                else:
                    assert fields[key]["maxItems"] == 0
            return response

    model = MissingBoundary(job.request)
    validate_output(job.request, run(model, service, job.request, owner).content)
    assert model.count["foundation"] == 2 and model.count["scope"] == 1


def test_segmented_outline_keeps_whole_prompt_module_boundaries_and_status(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    seen = {}

    class Capture(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            seen[json.loads(messages[1]["content"])["unit"]] = messages[0]["content"]
            return await super().complete_draft(messages, budget, **options)

    validate_output(job.request, run(Capture(job.request), service, job.request, owner).content)
    for system in (build_messages(job.request)[0]["content"], seen["plan"], seen["foundation"]):
        assert "同一用户操作同一份数据" in system and "权限域" in system
    assert "assumptions 的 status" in seen["verification"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_update_plan_schema_and_empty_placeholders(incremental_setup, wrapped):
    service, job, _, _ = incremental_setup
    request = job.request
    schemas = []

    class PlanModel(DraftModel):
        async def complete_draft(self, messages, budget):
            if json.loads(messages[1]["content"]).get("unit") == "plan":
                schemas.append(json.loads(messages[0]["content"].split("JSON Schema: ")[1]))
            return await super().complete_draft(messages, budget)

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole":
            raise ProviderError("output_truncated")
        if unit == "plan":
            plan = {**seed, "changes": [], "content": None, "plain_summary": ""}
            return Completion(json.dumps({"plan": plan} if wrapped else plan))

    model = PlanModel(request, faults)
    output = validate_output(request, run(model, service, request, "second").content)
    assert output.action == "UPDATE_OUTLINE" and output.changes
    assert model.count["plan"] == 1
    schema, = schemas
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]["action"]["enum"]) == {"ASK_USER", "UPDATE_OUTLINE"}
    assert {"action", "text", "source_seqs"} <= set(schema["required"])


@pytest.mark.parametrize("extra, expected", [
    ({"action": "UPDATE_OUTLINE"}, "CREATE_OUTLINE"),
    ({"action": ["invalid"]}, "action"),
    ({"changes": [{"operation": "delete"}]}, "changes"),
    ({"untrusted-key": "private"}, "顶层"),
])
def test_plan_rejects_conflicting_fields_and_resumes(draft_setup, extra, expected):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request

    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit == "plan" and attempt <= adaptive.UNIT_TRIES:
            plan = {k: v for k, v in seed.items() if k in adaptive.ENVELOPE_FIELDS}
            return Completion(json.dumps({**plan, **extra}))

    model = DraftModel(request, faults)
    with pytest.raises(ProviderError) as error:
        run(model, service, request, owner)
    assert expected in error.value.diagnostic
    assert "untrusted-key" not in error.value.diagnostic
    assert model.count == {"plan": adaptive.UNIT_TRIES}
    output = validate_output(request, run(model, service, request, owner).content)
    assert output.action == "CREATE_OUTLINE"
    assert model.count["plan"] == adaptive.UNIT_TRIES + 1


def test_duplicate_scope_id_repairs_scope_only_and_identifies_both_paths(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request
    def faults(unit, attempt, prefix, thinking, seed, data):
        if unit != "scope":
            return
        content = seed["content"]
        if attempt == 1:
            content["scope_in"] = [{**content["goals"][0]}]
            return Completion(json.dumps({field: content.get(field, []) for field in adaptive.GROUPS[unit]}))
    class Capture(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            unit = json.loads(messages[1]["content"]).get("unit")
            if unit == "flows":
                assert "scope_in-1" not in messages[0]["content"]
            if unit == "scope" and self.count["scope"]:
                prompt = messages[0]["content"]
                assert "/content/scope_in/0/id" in prompt and "/content/goals/0/id" in prompt
                assert "仅给本章冲突的新条目重新编号" in prompt and "duplicate ID:" in prompt
            return await super().complete_draft(messages, budget, **options)

    model = Capture(request, faults)
    validate_output(request, run(model, service, request, owner).content)
    assert model.count["scope"] == 2 and model.count["plan"] == model.count["foundation"] == 1


def test_new_outline_schema_only_advertises_possible_actions_and_eligible_roles(draft_setup):
    from jsonschema import Draft202012Validator
    _, job, *_ = draft_setup()
    request = job.request.model_copy(update={"scribe_contract": 1})
    schema = json.loads(build_messages(request)[0]["content"].splitlines()[-1])
    validator = Draft202012Validator(schema)
    payload = json.loads(asyncio.run(SimulationProvider().complete(request, build_messages(request))).content)
    payload.pop("changes", None)
    payload.pop("base_draft_id", None)
    assert validator.is_valid(payload)
    assert "changes" not in schema["properties"] and "UPDATE_OUTLINE" not in schema["properties"]["action"]["enum"]
    assert schema["properties"]["target_roles"]["items"]["enum"] == list(request.allowed_roles)
    assert not validator.is_valid({**payload, "target_roles": []})
    assert not validator.is_valid({**payload, "target_roles": ["invented"]})
    legacy = request.model_copy(update={"scribe_contract": 0})
    assert "changes" in json.loads(build_messages(legacy)[0]["content"].splitlines()[-1])["properties"]
    assert "/content/scope_in/0/id" in adaptive._unit_diagnostic(
        ValueError("ambiguous working draft target: g at /content/scope_in/0/id also at /content/goals/0/id"))


@pytest.mark.parametrize("staged", [True, False])
def test_real_business_blocker_in_draft_routes_to_clarification_not_a_retry(draft_setup, staged):
    service, job, owner, _, _ = draft_setup(long=staged)
    req = job.request.model_copy(update={"scribe_contract": 1})
    actual = dict(SYNC, question_id="approval", question="申请由谁批准？", reason="审批权未定", source_seqs=[1],
                  suggested_options=["行政人员", "部门负责人"])

    def ask(unit, count, prefix, thinking, seed, data):
        if unit in {"whole", "verification"}:
            seed["content"]["open_questions"] = [actual]

    model = DraftModel(req, ask)
    result = validate_output(req, run(model, service, req, owner).content)
    assert result.action == "ASK_USER" and not result.content
    assert [q.question for q in result.questions] == [actual["question"]]
    assert model.count["verification" if staged else "whole"] == 1
    assert service._load(req.session_id)[0].current_draft is None


def test_final_draft_feedback_keeps_rule_and_field_without_untrusted_values():
    from backend.roles.contracts import RoleRuleError

    error = RoleRuleError("initial_outline quality gate: reference.unknown_id at /content/open_questions/0/affected_modules/0")
    diagnostic = adaptive._final_diagnostic(error, "open_questions", "0/affected_modules/0")
    assert "reference.unknown_id" in diagnostic and "open_questions/0/affected_modules/0" in diagnostic
    with pytest.raises(ValidationError) as caught:
        adaptive.InitialDraftOutput.model_validate({"action": "CREATE_OUTLINE", "text": "test", "source_seqs": [1],
            "content": {"open_questions": [{**SYNC, "category": "untrusted-label"}]}})
    diagnostic = adaptive._final_diagnostic(caught.value, "open_questions", "0")
    assert "category" in diagnostic and "literal_error" in diagnostic
    assert "untrusted-label" not in diagnostic


def test_recovery_localizes_invalid_open_question_and_keeps_sibling_units(draft_setup):
    service, job, owner, _, _ = draft_setup(long=True)
    request = job.request.model_copy(update={"scribe_contract": 1})

    def broken(unit, count, prefix, thinking, seed, data):
        if unit == "verification":
            seed["content"]["open_questions"] = [{**SYNC, "category": "important", "source_seqs": [999]}]

    model = DraftModel(request, broken)
    with pytest.raises(ProviderError, match="draft_consistency") as caught:
        run(model, service, request, owner)
    assert "evidence.invalid_reference" in caught.value.diagnostic
    assert "open_questions/0/source_seqs" in caught.value.diagnostic
    assert model.count["verification"] == 2 and model.count["foundation"] == 1
    assert "verification" not in progress(service, request)["completed"]


def test_whole_retry_points_to_declared_actor_instead_of_inventing_a_role(draft_setup):
    service, job, owner, _, _ = draft_setup()
    request = job.request.model_copy(update={"scribe_contract": 1})
    expected = []

    def fault(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole" and attempt == 1:
            expected.extend(item["id"] for item in seed["content"]["actors"])
            seed["content"]["business_flows"][0]["steps"][0]["actor_id"] = "untrusted-actor"

    class Capture(DraftModel):
        async def complete_draft(self, messages, budget, **options):
            if self.count["whole"]:
                feedback = json.loads(messages[-1]["content"])["previous_validation_error"]
                assert all(actor in feedback for actor in expected)
                assert "actor_id" in feedback and "untrusted-actor" not in feedback
            return await super().complete_draft(messages, budget, **options)

    model = Capture(request, fault)
    output = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": 2}
    assert output.content.business_flows[0].steps[0].actor_id in expected


def test_outline_question_alias_does_not_replace_an_explicit_id_or_relax_validation():
    from backend.initial_drafts.contracts import WorkingDraftContent
    from backend.roles.contracts import normalize_outline_entries

    question = {"id": "q1", "category": "important", "reason": "影响独立查询", "question": "是否提供查询？"}
    data = {"open_questions": [question]}
    normalize_outline_entries(data)
    assert WorkingDraftContent.model_validate(data).open_questions[0].question_id == "q1"
    question["id"] = "q2"
    normalize_outline_entries(data)
    assert question["question_id"] == "q1"
    with pytest.raises(ValueError):
        WorkingDraftContent.model_validate(data)


def test_raw_numeric_brief_blocks_a_conflicting_assumption_before_specialists(draft_setup):
    idea = "离线换算。格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"
    service, job, owner, _, _ = draft_setup(idea=idea)
    request = job.request.model_copy(update={"scribe_contract": 1})
    prompt = build_messages(request)
    assert "含空格无效" in prompt[0]["content"] and idea not in prompt[0]["content"]
    assert json.loads(prompt[1]["content"])["_task_constraints"]["input_format_source"] == idea.split("。")[1]
    assert "只有一个角色时所有步骤同一个 actor_id" in prompt[0]["content"]

    def fault(unit, attempt, prefix, thinking, seed, data):
        if unit == "whole" and attempt == 1:
            seed["content"]["assumptions"] = [
                {"id": "guess", "status": "assumed", "text": "应自动忽略这些空格后再判断数值有效性。"}
            ]

    model = DraftModel(request, fault)
    output = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": 2}
    assert all(x.id != "guess" for x in output.content.assumptions)


def test_outline_nested_assumption_requires_matching_identifier_and_full_validation():
    from backend.initial_drafts.contracts import WorkingDraftContent
    from backend.roles.contracts import normalize_outline_entries

    item = {"id": "a", "status": "assumed", "text": "实现方案待确认"}
    data = {"assumptions": [{"a": item}]}
    normalize_outline_entries(data)
    assert WorkingDraftContent.model_validate(data).assumptions[0].text == item["text"]
    for wrapper in ({"b": item}, {"a": item, "extra": 3}, {"a": {"id": "a"}}):
        data = {"assumptions": [wrapper]}
        normalize_outline_entries(data)
        with pytest.raises(ValueError):
            WorkingDraftContent.model_validate(data)


@pytest.mark.parametrize("kind", ["statement", "response"])
@pytest.mark.parametrize("contract", [0, 1])
def test_specialists_receive_the_session_contract_and_grounded_input_rules(draft_setup, kind, contract):
    idea = "用户输入整数。格式为半角数字，不去空格。"
    service, job, *_ = draft_setup(idea=idea)
    session, _ = service._load(job.request.session_id)
    session.scribe_contract = contract
    from backend.roles.contracts import PriorIssue
    assigned = [PriorIssue(issue_id="i1", severity="blocking", target_item="background", description="需核对字符",
                           closure_condition="明确输入范围", owner_role="architect", source_seqs=[1])]
    work = AgentExecution._job(session, session.messages, idea, "architect", kind, "T1",
                               issues=assigned if kind == "response" else [])
    assert work.request.scribe_contract == contract
    assert ("含空格无效" in build_messages(work.request)[0]["content"]) == bool(contract)
    bad = r"输入校验使用正则 ^\s*-?0*\d{1,3}\s*$"
    args = dict(basis="user_statement", text=bad, source_seqs=[1])
    if kind == "response":
        args.update(text="确认校验规则", responses=[
            dict(issue_id="i1", treatment=bad, verification="输入空串后显示错误", source_seqs=[1])])
    if contract:
        with pytest.raises(ValueError, match="含空格无效"):
            validate_output(work.request, json.dumps(args))
        args["text"] = "按输入格式校验。"
        target = args if kind == "statement" else args["responses"][0]
        if kind == "response":
            target["treatment"] = "按半角数字规则校验。"
        target["verification"] = "输入 ' 5 ' 解析为 5 并显示 41.0 °F。"
        with pytest.raises(ValueError, match="含空格无效"):
            validate_output(work.request, json.dumps(args))
        target["verification"] = "输入 ' 5 ' 提示无效；输入 '05' 解析为 5 并显示 41.0 °F。"
        assert validate_output(work.request, json.dumps(args))
    else:
        assert validate_output(work.request, json.dumps(args))


@pytest.mark.parametrize("error", ["output_truncated", "timeout"])
def test_s1_small_outline_uses_existing_whole_retry_before_section_fallback(draft_setup, error):
    service, job, owner, *_ = draft_setup()
    request = job.request.model_copy(update={"scribe_contract": 1})
    prompts = []

    class Capture(DraftModel):
        async def complete_draft(self, messages, budget):
            prompts.append(messages)
            return await super().complete_draft(messages, budget)

    def fail_once(unit, attempt, *_):
        if unit == "whole" and attempt == 1:
            raise ProviderError(error, partial='{"unsafe":')

    model = Capture(request, fail_once)
    assert validate_output(request, run(model, service, request, owner).content).action == "CREATE_OUTLINE"
    assert model.count == {"whole": 2}
    assert prompts[1][:-1] == prompts[0]
    hint = json.loads(prompts[1][-1]["content"])
    assert hint["previous_validation_error"] == error and "完整" in hint["format_instruction"]
    assert "unsafe" not in prompts[1][-1]["content"]
    assert progress(service, request)["recoveries"] == 1


def test_s1_timeout_on_section_keeps_evidence_and_requests_shorter_output(draft_setup):
    service, job, owner, *_ = draft_setup(long=True)
    request = job.request.model_copy(update={"scribe_contract": 1})
    prompts = []

    class Capture(DraftModel):
        async def complete_draft(self, messages, budget):
            if json.loads(messages[1]["content"]).get("unit") == "foundation":
                prompts.append(messages)
                if len(prompts) == 1:
                    raise TimeoutError
            return await super().complete_draft(messages, budget)

    assert validate_output(request, run(Capture(request), service, request, owner).content).action == "CREATE_OUTLINE"
    assert len(prompts) == 2 and prompts[1][1:] == prompts[0][1:]
    assert "上次生成超时" in prompts[1][0]["content"]


def test_s1_scope_is_not_reopened_as_a_coding_question(draft_setup):
    from backend.roles.prompt_builder import retry_messages

    idea = "用户点击提交。写入被拒绝时保留编辑，若原值未变，刷新恢复原文。"
    service, job, *_ = draft_setup(idea=idea)
    session, _ = service._load(job.request.session_id)
    session.scribe_contract = 1
    assert "不要重议已定条件" in build_messages(job.request.model_copy(update={"scribe_contract": 1}))[0]["content"]
    work = AgentExecution._job(session, session.messages, idea, "architect", "statement", "T1")
    original = build_messages(work.request)
    assert "同一存储值" in original[0]["content"]
    answer = dict(basis="user_statement", source_seqs=[1], text="若编辑内容与存储一致则恢复原文。")
    with pytest.raises(ValueError, match="同一存储值") as error:
        validate_output(work.request, json.dumps(answer))
    retry = retry_messages(original, str(error.value), kind="statement")
    assert retry[:-1] == original and "纯文字" in retry[-1]["content"]
    answer["text"] = "原值未变判断逻辑定义为：比较编辑框当前值与存储值，若相等则视为未变。"
    with pytest.raises(ValueError, match="同一存储值"):
        validate_output(work.request, json.dumps(answer))
    answer["text"] = "无须比较编辑框当前值与存储值，若原值未变则恢复原文。"
    assert validate_output(work.request, json.dumps(answer))
    answer["text"] = "即使编辑内容与存储不同，只要原值未变，刷新仍恢复原文。"
    assert validate_output(work.request, json.dumps(answer))


@pytest.mark.parametrize("extra,tries", [("", 2), ("必须实时同步。", 1), ("必须明确授权边界。", 1)])
@pytest.mark.parametrize("prompt", [
    "现有系统如何提供会议室和固定时段数据？通过 API、文件还是数据库视图？",
    "现有系统如何向本系统提供‘会议室和固定时段’数据？是直接暴露 API 供本系统调用，还是本系统需直接连接其数据库？",
], ids=["transport", "transport-with-recipient"])
def test_source_interface_options_can_be_reconsidered_once_but_never_auto_answered(draft_setup, extra, tries, prompt):
    service, job, owner, *_ = draft_setup(idea=IDEA + SUPPLIED + extra)
    request = job.request.model_copy(update={"scribe_contract": 1})
    question = {**SYNC, "question": prompt, "reason": "决定数据同步架构与模块依赖关系。"}

    def repeat(unit, count, prefix, thinking, seed, data):
        seed["content"]["open_questions"] = [question]
        return Completion(json.dumps(seed))

    model = DraftModel(request, repeat)
    result = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": tries}
    assert result.action == "ASK_USER" and result.questions[0].question == question["question"]
    assert result.questions[0].category == "blocking"


@pytest.mark.parametrize("extra,tries", [("", 2), ("界面涉及敏感信息。", 1)])
def test_read_failure_presentation_recheck_never_answers_or_discards_a_question(draft_setup, extra, tries):
    idea = "读取异常时提示“读取失败”，不覆盖存储值。" + extra
    service, job, owner, *_ = draft_setup(idea=IDEA + idea)
    request = job.request.model_copy(update={"scribe_contract": 1})
    question = {**SYNC, "question": "读取失败时，UI 应显示什么内容？是显示占位符还是留空？",
                "reason": "未定义剩余 UI 表现。"}

    def ask(unit, count, prefix, thinking, seed, data):
        seed["content"]["open_questions"] = [question]
        return Completion(json.dumps(seed))

    model = DraftModel(request, ask)
    result = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": tries}
    assert result.action == "ASK_USER" and result.questions[0].question == question["question"]
    assert result.questions[0].category == "blocking"


@pytest.mark.parametrize("supply,reason,tries", [
    (SUPPLIED, "决定后端数据获取层的实现方式及是否需要中间件。", 2),
    (SUPPLIED, "需要确认授权边界。", 1),
    (SUPPLIED + "历史数据由外部系统提供。", "选择方式。", 1),
    ("历史数据来源不明。", "选择方式。", 1),
])
def test_anonymous_objects_need_one_named_provider_before_reconsideration(draft_setup, supply, reason, tries):
    service, job, owner, *_ = draft_setup(idea=IDEA + supply)
    request = job.request.model_copy(update={"scribe_contract": 1})
    prompt = "现有系统提供数据的具体接口形式是什么？（例如：REST API、GraphQL、共享数据库视图、文件导出等）"

    def repeat(unit, count, prefix, thinking, seed, data):
        seed["content"]["open_questions"] = [{**SYNC, "question": prompt, "reason": reason}]
        return Completion(json.dumps(seed))

    model = DraftModel(request, repeat)
    result = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": tries}
    assert result.action == "ASK_USER" and result.questions[0].question == prompt


@pytest.mark.parametrize("field,wrong", [
    ("plain_summary", "输入允许前导零和空格。"),
    ("module", "整数允许前导零、半角负号、1-3 位数字及空格。"),
    ("acceptance", "输入 ' 05 ' (含空格) -> 有效"),
    ("flow", "输入 ' 05 ' 应显示 41.0 °F。"),
])
def test_outline_rejects_contradictions_in_shared_role_context(draft_setup, field, wrong):
    idea = "输入整数。格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"
    service, job, owner, *_ = draft_setup(idea=idea)
    request = job.request.model_copy(update={"scribe_contract": 1})

    def inject(unit, count, prefix, thinking, seed, data):
        if unit != "whole" or count != 1:
            return
        content = seed["content"]
        if field == "plain_summary":
            seed["plain_summary"] = wrong
        elif field == "module":
            content["modules"][0]["text"] = wrong
        elif field == "acceptance":
            content["modules"][0]["acceptance_criteria"] = [wrong]
        else:
            content["business_flows"][0]["steps"][0]["outcome"] = wrong

    model = DraftModel(request, inject)
    output = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": 2}
    assert wrong not in output.model_dump_json()


def test_recovered_outline_corrects_invalid_examples_before_other_units_see_them(draft_setup):
    idea = "用户输入整数。格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"
    service, job, owner, *_ = draft_setup(long=True, idea=idea)
    request = job.request.model_copy(update={"scribe_contract": 1})
    wrong = "输入 ' 10' (含前导空格) 通过校验（不去空格）。"

    def inject(unit, count, prefix, thinking, seed, data):
        if unit == "foundation" and count == 1:
            seed["content"]["modules"][0]["acceptance_criteria"] = [wrong]
        if unit == "flows":
            assert model.count["foundation"] == 2
            assert wrong not in json.dumps(data, ensure_ascii=False)

    model = DraftModel(request, inject)
    output = validate_output(request, run(model, service, request, owner).content)
    assert model.count["foundation"] == 2 and model.count["flows"] == 1
    assert wrong not in output.model_dump_json()


@pytest.mark.parametrize("spaces,padded", [(4, False), (511, False), (512, True), (7136, True), (8192, True)])
def test_interrupted_adaptive_json_preserves_usage_and_marks_padding(spaces, padded):
    provider = DeepSeekProvider(model="deepseek-flash", api_key="local-test-key")
    envelope = {"usage": {"total_tokens": 8046}, "choices": [
        {"message": {"content": '{"never_replay":' + " " * spaces}, "finish_reason": "length"}]}
    with pytest.raises(ProviderError) as error:
        provider._parse_response(bytearray(json.dumps(envelope).encode()), adaptive=True)
    assert error.value.code == "output_truncated"
    assert (error.value.diagnostic == "excessive_json_whitespace") is padded
    assert error.value.usage["total_tokens"] == 8046 and not error.value.partial


def test_padding_retries_same_unit_once_instead_of_fanning_out(draft_setup):
    service, job, owner, *_ = draft_setup(long=True)
    request = job.request.model_copy(update={"scribe_contract": 1})
    prompts = []

    class Capture(DraftModel):
        async def complete_draft(self, messages, budget):
            prompts.append(str(messages))
            return await super().complete_draft(messages, budget)

    def fault(unit, count, *_):
        if unit == "scope" and count == 1:
            raise ProviderError("output_truncated", diagnostic="excessive_json_whitespace",
                                partial="never_replay", usage={"total_tokens": 8046})

    model = Capture(request, fault)
    output = validate_output(request, run(model, service, request, owner).content)
    assert output.action == "CREATE_OUTLINE"
    assert model.count == {"plan": 1, "foundation": 1, "flows": 1, "scope": 2, "verification": 1}
    assert "never_replay" not in str(prompts) and "紧凑 JSON" in prompts[4]



@pytest.mark.parametrize("changed", ["none", "format", "message", "scope", "module", "decision"])
def test_only_already_witnessed_trim_choice_is_deferred(draft_setup, changed):
    grammar = "格式为可选半角负号和1至3位半角数字，允许前导零，不去空格。"
    idea = ("输入整数。" + grammar + "验收：空、abc、1.5 均清空结果并显示“格式错误”。")
    if changed == "format":
        idea = idea.replace("不去空格", "允许空格")
    if changed == "decision":
        idea += "发布前必须确认空格策略。"
    service, job, owner, *_ = draft_setup(idea=idea)
    request = job.request.model_copy(update={"scribe_contract": 1})
    q = "当用户输入包含空格（如 ' 10' 或 '10 '）时，是严格判定为“格式错误”直接清空，还是尝试去除空格后校验？"
    if changed == "scope":
        q += "需要同步清空云端历史吗？"

    def inject(unit, count, prefix, thinking, seed, data):
        mod = seed["content"]["modules"][0]
        mod.update(text="用户提交整数，按原格式进行校验。", source_seqs=[1])
        mod["acceptance_criteria"] = [grammar, "输入含空格、非整数或空值时，清空结果并显示“格式错误”。"]
        if changed == "message":
            mod["acceptance_criteria"][1] = mod["acceptance_criteria"][1].replace("格式错误", "已清空")
        seed["content"]["open_questions"] = [
            dict(question_id="q_space", question=q, category="blocking", source_seqs=[1],
                 reason="需核对交互提示。", affected_modules=[] if changed == "module" else [mod["id"]])]

    model = DraftModel(request, inject)
    result = validate_output(request, run(model, service, request, owner).content)
    if changed == "none":
        assert result.action == "CREATE_OUTLINE"
        pending, = result.content.open_questions
        assert pending.question == q and pending.category == "deferred"
        assert not result.resolved_questions
    else:
        assert result.action == "ASK_USER" and result.questions[0].question == q


@pytest.mark.parametrize("extra,tries", [("", 2), ("必须确认后才能重新读取。", 1), ("必须得到授权。", 1)])
def test_recheck_distinguishes_recovery_precondition_from_an_extra_action(draft_setup, extra, tries):
    idea = ("写入被拒绝时提示“失败”，保留当前编辑，若原值未变，刷新恢复原文。"
            "验收：保存旧文后输入新文，模拟写入被拒绝，仍显示新文与错误，恢复读取后刷新显示旧文。")
    service, job, owner, *_ = draft_setup(idea=IDEA + idea + extra)
    request = job.request.model_copy(update={"scribe_contract": 1})
    from backend.roles.prompt_builder import input_rules
    hints = "".join(input_rules(request))
    assert ("重新可读的前提" in hints) == (tries == 2)
    assert ("目标和验收使用相同的主语和时点" in hints) == (tries == 2)
    question = {**SYNC, "question": "刷新页面时系统应自动执行“恢复读取”动作吗？还是必须再次保存？",
                "reason": "验收中描述“恢复读取后刷新显示旧文”，触发读取的时机需要确认。"}

    def ask(unit, count, prefix, thinking, seed, data):
        seed["content"]["open_questions"] = [question]
        return Completion(json.dumps(seed))

    model = DraftModel(request, ask)
    result = validate_output(request, run(model, service, request, owner).content)
    assert model.count == {"whole": tries}
    assert result.action == "ASK_USER" and result.questions[0].question == question["question"]
    assert result.questions[0].category == "blocking"


@pytest.mark.parametrize("objects,extra,retry", [
    ("会议室和时段", "", True),
    ("会议室和时段", "必须明确授权边界。", False),
    ("会议室和时段", "其他时段由外部系统提供。", False),
    ("会议室和时段", "仍需实时同步。", False),
    ("会议室和支付", "", False),
    ("会议室和时段及订单", "", False),
    ("会议室和固定时段及订单", "", False),
])
def test_recheck_abbreviated_data_names_only_for_a_unique_provider(draft_setup, objects, extra, retry):
    from types import SimpleNamespace
    from backend.initial_drafts.clarification import implementation_question
    from backend.initial_drafts.contracts import ClarificationQuestion

    _, job, *_ = draft_setup(idea=IDEA + SUPPLIED + extra)
    request = job.request.model_copy(update={"scribe_contract": 1})
    prompt = f"现有系统提供{objects}数据的具体接口形式是什么？是否需要我方开发适配层？"
    question = ClarificationQuestion.model_validate({**SYNC, "source_seqs": [1], "question": prompt})
    output = SimpleNamespace(content=None)
    assert implementation_question(request, output, question, reconsider=True) is retry
    assert not implementation_question(request, output, question)
