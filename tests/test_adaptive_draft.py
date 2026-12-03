import asyncio
import json
import re
from collections import Counter
from uuid import uuid4

import httpx
import pytest

from backend.discussions.agent_execution import AgentExecution
from backend.discussions.repository import LeaseLost
from backend.discussions.routes import build_service
from backend.roles import adaptive_draft as adaptive
from backend.roles.contracts import build_messages, validate_output
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.simulation import SimulationProvider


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
            field = next(field for field, value in content.items() if isinstance(value, list) and value)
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

    model = DraftModel(request, faults)
    validate_output(request, run(model, service, request, owner).content)
    assert model.count["flows"] == 2
    assert model.count["foundation"] == 1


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


@pytest.mark.parametrize("stale_change", ["none", "response", "checkpoint", "flow_shape", "flow_reference"])
def test_incremental_fallback_merges_only_section_changes(draft_setup, monkeypatch, stale_change):
    service, job, owner, generation, _ = draft_setup()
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
    assert base and service.repo.claim_run(sid, "real", "second", 120)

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


def test_role_reservations_and_draft_share_one_discussion_limit(draft_setup, monkeypatch):
    service, job, owner, _, _ = draft_setup()
    request = job.request
    sid = request.session_id
    monkeypatch.setattr(adaptive, "SESSION_TOKENS", 30_000)
    assert service.repo.reserve_role_tokens(sid, owner, 29_999, 30_000)
    assert not service.repo.reserve_role_tokens(sid, owner, 2, 30_000)
    model = DraftModel(request)
    with pytest.raises(ProviderError, match="discussion_budget_exhausted"):
        run(model, service, request, owner)
    assert not model.calls
    service.repo.settle_role_tokens(sid, owner, 29_999, 100)
    validate_output(request, run(model, service, request, owner).content)
    assert service.repo.adaptive_session_reservations(sid) == 300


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
