import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.discussions.project_design import review_context
from backend.roles.contracts import RoleRequest, SourceMessage, build_messages, validate_output
from backend.roles.design_stages import DesignStages
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.runner import RoleRunner


class Checkpoints:
    def __init__(self):
        self.records = {}

    def completed_review(self, session, task):
        return next(deepcopy(value) for (sid, tid, _), value in self.records.items() if (sid, tid) == (session, task))

    def read_adaptive_draft(self, session, task, key):
        return deepcopy(self.records.get((session, task, key)))

    def write_adaptive_draft(self, session, task, revision, key, owner, state, *, status):
        assert revision == 1 and owner == "lease" and status in {"discussing", "reviewing"}
        self.records[session, task, key] = deepcopy(state)


class Fixture:
    model = "fixture"

    def __init__(self):
        path = Path(__file__).resolve().parents[1] / "spec_handoff/samples/campus-meeting.spec.json"
        self.spec = json.loads(path.read_text(encoding="utf-8"))
        self.calls = Counter()


def test_segmented_review_resumes_only_missing_module_with_full_frozen_evidence():
    spec = Fixture().spec
    requirement = spec["requirements"][0]
    requirements = [{**requirement, "id": f"FR-{n}", "text": "完整冻结需求。" * 45 + f"第 {n} 项"}
                    for n in range(1, 32)]
    modules = [{"id": f"M{n}", "name": f"模块 {n}"} for n in range(4)]
    modules[0]["depends_on"] = ["M1"]
    details = [{**module, "text": f"{module['name']} 冻结职责", "source_seqs": [3]}
               if module["id"] == "M1" else module for module in modules]
    dependency_evidence = "M1 读取权限由目录服务统一控制。"
    step_evidence = "发起请求后先查询目录权限，再完成登记。"
    step = {"id": "S1", "status": "proposed", "text": "读取目录权限", "module_id": "M0", "actor_id": "A1",
            "outcome": "只接受已授权请求", "source_seqs": [4]}
    flow_data = {"business_flows": [{"id": "F1", "status": "proposed", "text": "登记请求", "steps": [step]}]}
    flow_index = review_context(
        SimpleNamespace(working_base_of=lambda _: SimpleNamespace(content={"content": flow_data})),
        SimpleNamespace(content={}, patch_metadata=None),
    )["flow_index"]
    evidence = "冻结决定的完整引用。" * 180 + "禁止向第三方同步访客记录。"
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
                          input_version=1, topic_id="T1", user_input="复核冻结规格", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="只允许本地使用。"),
        SourceMessage(session_id="room", input_version=1, seq=2, role="architect", text=evidence),
        SourceMessage(session_id="room", input_version=1, seq=3, role="architect", text=dependency_evidence),
        SourceMessage(session_id="room", input_version=1, seq=4, role="architect", text=step_evidence),
    ], draft={
        "id": "draft-1", "session_id": "room", "input_version": 1, "revision": 1,
        "content": {**spec, "requirements": requirements},
        "source_map": {item["id"]: [2] for item in requirements},
        "design_context": {
            "module_index": modules, "module_details": details, "flow_index": flow_index,
            "requirement_scopes": {item["id"]: {"module_ids": [modules[n % 4]["id"]]}
                                   for n, item in enumerate(requirements)},
        },
    })

    class ReviewFixture:
        model = "fixture"

        def __init__(self):
            self.calls = Counter()
            self.can_resume = False

        async def complete(self, request, messages):
            data = json.loads(messages[1]["content"])
            key = request.logical_task_id
            self.calls[key] += 1
            if key.endswith(":M2") and not self.can_resume:
                raise ProviderError("output_truncated")
            actual = {row["seq"]: row["text"] for row in data["messages"]}
            assert actual[2] == evidence
            if key.endswith(":M0"):
                assert actual[3] == dependency_evidence
                assert details[1] in data["draft"]["design_context"]["module_details"]
            flows = data["draft"]["design_context"]["flow_index"]
            if key.endswith(":M0") or key == "review":
                assert actual[4] == step_evidence
                assert flows[0]["steps"] == [step]
            else:
                assert not flows and 4 not in actual
            if key.endswith(":M2") or key.endswith(":M3"):
                assert 3 not in actual
            assert all(item in requirements for item in data["draft"]["content"]["requirements"])
            if key == "review":
                assert data["draft"]["content"]["requirements"] == requirements
            return Completion(json.dumps({
                "draft_id": "draft-1", "verdict": "PASS", "findings": [], "questions": [],
                "text": "冻结需求和验收条件均已复核。", "source_seqs": [2],
            }))

    provider = ReviewFixture()
    stages = DesignStages(provider, Checkpoints(), "lease")
    messages = build_messages(request)
    with pytest.raises(ProviderError, match="output_truncated"):
        asyncio.run(stages.complete(request, messages))
    provider.can_resume = True
    output = validate_output(request, asyncio.run(stages.complete(request, messages)).content)
    assert set(output.module_reviews) == {module["id"] for module in modules}
    assert provider.calls == {"review:module:M0": 1, "review:module:M1": 1, "review:module:M2": 3,
                              "review:module:M3": 1, "review": 1}

def test_review_checks_public_targets_and_preserves_seventh_module():
    from backend.roles.prompt_builder import fit_role_prompt, ContextProblem

    spec = Fixture().spec
    modules = [{"id": f"M{i}", "name": f"模块{i}"} for i in range(7)]
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
                          input_version=1, topic_id="T1", user_input="复核冻结规格", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="第七模块必须离线"),
    ], draft={
        "id": "draft-1", "session_id": "room", "input_version": 1, "revision": 1,
        "content": spec, "source_map": {item["id"]: [1] for item in spec["requirements"]},
        "design_context": {"module_index": modules, "module_details": modules,
                           "review_target_ids": ["@product_name", "product_name", "M6"], "ambiguous_ids": []},
    })
    messages = build_messages(request)
    fit_role_prompt(request, messages)
    data = json.loads(messages[1]["content"])
    assert data["_task_constraints"]["review_target_ids"] == ["M6", "product_name"]
    assert "review_target_ids" not in data["draft"]["design_context"]
    assert data["draft"]["design_context"]["module_details"] == modules
    data["draft"]["design_context"]["module_details"].pop()
    messages[1]["content"] = json.dumps(data)
    with pytest.raises(ContextProblem):
        fit_role_prompt(request, messages)


def test_candidate_compacts_only_optional_history_and_keeps_evidence_in_full():
    from backend.roles.prompt_builder import fit_role_prompt
    text = "按原房间和原时长查找。" * 200
    request = RoleRequest(role="host", kind="draft", session_id="room", logical_task_id="draft",
                          topic_id="T1", input_version=1, user_input=text, protected_source_seqs=[3],
                          messages=[SourceMessage(session_id="room", input_version=1, seq=seq, role=role, text=text)
                                    for seq, role in [(1, "user"), (2, "architect"), (3, "critic")]])
    messages = build_messages(request)
    data = json.loads(messages[1]["content"])
    assert len(data["user_input"]) < 400
    assert data["messages"][0]["text"] == text
    assert len(data["messages"][1]["text"]) < 400
    assert data["messages"][2]["text"] == text
    fit_role_prompt(request, messages)


def test_incremental_review_matches_full_blockers_and_dependency_coverage():
    spec = Fixture().spec
    modules = [{"id": f"M{i}", "name": f"模块{i}", "source_seqs": [1]} for i in range(4)]
    modules[1]["depends_on"] = ["M0"]
    modules[2]["depends_on"] = ["M1"]
    scopes = {item["id"]: {"module_ids": ["M0"]} for item in spec["requirements"]}
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="parent", session_id="room",
        input_version=1, topic_id="T1", user_input="复核规格", allowed_roles=["product"],
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="数据按用户隔离。")],
        draft={"id": "draft-1", "session_id": "room", "input_version": 1, "revision": 1,
               "content": spec, "source_map": {rid: [1] for rid in scopes},
               "design_context": {"module_index": modules, "module_details": modules, "flow_index": [],
                                  "requirement_scopes": scopes, "design_decisions": [], "ambiguous_ids": []}})

    class Reviewer:
        def __init__(self):
            self.calls = []

        async def complete(self, request, messages):
            self.calls.append(request.logical_task_id)
            findings = []
            if request.logical_task_id.endswith(":module:M3"):
                findings.append({"issue_id": "isolation", "target_item": "M3", "severity": "blocking",
                                 "owner_role": "product", "status": "open", "description": "缺少隔离规则。",
                                 "closure_condition": "明确用户隔离边界。", "source_seqs": [1]})
            if ":module:" not in request.logical_task_id:
                assert "缺少隔离规则" in messages[-1]["content"]
            return Completion(json.dumps({"draft_id": request.draft.id, "verdict": "REVISE" if findings else "PASS",
                                          "questions": [], "findings": findings, "text": "已核查。", "source_seqs": [1]}))

    provider = Reviewer()
    stages = DesignStages(provider, Checkpoints(), "lease")

    def run(task):
        provider.calls.clear()
        request.logical_task_id = task
        response = asyncio.run(stages.complete(request, build_messages(request)))
        return validate_output(request, response.content).model_dump(mode="json")

    parent = run("parent")
    request.draft.review_parent = {"draft": "draft-1", "task": "parent", "reports": parent["module_reviews"]}
    request.draft.id = "draft-2"
    request.draft.content["requirements"][0]["acceptance_criteria"] = ["成功后显示流水号。"]
    incremental = run("incremental")
    assert set(provider.calls) == {"incremental", *(f"incremental:module:M{i}" for i in range(3))}
    request.draft.review_parent = None
    full = run("full")
    assert len(provider.calls) == 5
    assert incremental == full and full["verdict"] == "REVISE"
    assert full["findings"] == parent["findings"]


def test_global_review_rejects_changed_module_after_prompt_serialization():
    spec = Fixture().spec
    modules = [{"id": "M", "name": "预约", "text": "仅本人可取消", "source_seqs": [1]}]
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
                          input_version=1, topic_id="T1", user_input="核对权限", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="仅本人可以取消预约。"),
    ], draft={"id": "draft-1", "session_id": "room", "input_version": 1, "revision": 1,
              "content": spec, "source_map": {item["id"]: [1] for item in spec["requirements"]},
              "design_context": {"module_index": modules, "module_details": modules}})
    messages = build_messages(request)
    request.draft.design_context["module_details"][0]["text"] = "任何人可取消"
    calls = []

    class Reviewer:
        async def complete(self, scoped, prompt):
            calls.append(scoped.logical_task_id)
            return Completion(json.dumps({"draft_id": scoped.draft.id, "verdict": "PASS", "text": "已核查。",
                                          "source_seqs": [1], "findings": [], "questions": []}))

    with pytest.raises(ProviderError, match="context_evidence_missing") as error:
        asyncio.run(DesignStages(Reviewer(), Checkpoints(), "lease").complete(request, messages))
    assert error.value.diagnostic.startswith("review:global:")
    assert calls == ["review:module:M"]


def test_review_checkpoint_engine_rejects_candidate_before_read():
    request = RoleRequest(session_id="s", logical_task_id="t", input_version=1, role="scribe", kind="draft", topic_id="T1", user_input="网页计数器",
                          messages=[SourceMessage(session_id="s", input_version=1, seq=1, role="user", text="网页计数器")])
    provider, repo = Fixture(), Checkpoints()
    with pytest.raises(ValueError, match="review"):
        asyncio.run(DesignStages(provider, repo, "lease").complete(request, build_messages(request)))
    assert not repo.records and not provider.calls


def _candidate(modules=1, count=0, *, focused=False):
    spec = json.loads(Path("backend/fixtures/meeting-discussion-spec.json").read_text(encoding="utf8"))
    user = "内部会议室预约，员工预约时不允许双重占用。"
    if count:
        spec["requirements"] = [dict(spec["requirements"][0], id=f"FR-{i}",
                                     text=f"第{i}会议室的员工可预约{i}号工位。") for i in range(count)]
    refs = {item["id"]: [1] for item in spec["requirements"]}
    draft = dict(id="d", session_id="s", input_version=1, revision=1, content=spec, source_map=refs)
    review = dict(draft_id="w", revision=1, product_name="会议室预约", from_staged_outline=True,
                  goals=[], constraints=[], assumptions=[], topic_refs=[],
                  entries=[dict(target_id=f"M{i}", section="modules",
                                content=dict(id=f"M{i}", name=f"会议室{i}", source_seqs=[1])) for i in range(modules)])
    task = RoleRequest(session_id="s", logical_task_id="t", role="scribe", kind="draft", topic_id="room",
                       user_input=user, input_version=1, working_review=review, draft=draft if count else None,
                       revision_focus=["FR-0"] if focused else [],
                       messages=[SourceMessage(session_id="s", seq=1, input_version=1, role="user", text=user)])
    return task, dict(text="提交候选", source_seqs=[1], content=deepcopy(spec), source_map=deepcopy(refs),
                      agreements=[], alternatives=[], disagreements=[], assumptions=[], risks=[])


class WholeProvider:
    model = "fixture"

    def __init__(self, *results):
        self.prompts = []
        self.results = iter(results)

    async def complete(self, request, messages):
        self.prompts.append(messages)
        response = next(self.results)
        if isinstance(response, BaseException):
            raise response
        return Completion(response)

    async def complete_section(self, *args):
        pytest.fail("candidate must not be paginated")


@pytest.mark.parametrize("modules", [1, 4, 8])
@pytest.mark.parametrize("count", [0, 24, 25, 36, 37])
def test_whole_candidate_preserves_sources_constraints_acceptance(modules, count):
    task, expected = _candidate(modules, count)
    provider = WholeProvider(json.dumps(expected))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert not result.error, result.attempts
    assert result.output["source_map"] == expected["source_map"]
    assert result.output["content"] == expected["content"]
    assert len(provider.prompts) == 1


@pytest.mark.parametrize("failure", ['{"content":', ProviderError("output_truncated", partial="UNSAFE")])
def test_candidate_retries_once_without_prefix(failure):
    task, expected = _candidate()
    provider = WholeProvider(failure, json.dumps(expected))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task, max_attempts=5))
    assert result.output and len(provider.prompts) == 2
    first, second = provider.prompts
    assert second[:-1] == first and "UNSAFE" not in str(second)
    assert json.loads(second[-1]["content"])["previous_validation_error"]


@pytest.mark.parametrize("invalid_fields,diagnostic", [
    ({"constraint_ids": []}, "extra_forbidden at design_decisions/0"),
    ({"status": "accepted"}, "literal_error at design_decisions/0/status"),
])
def test_candidate_retry_separates_decision_links_from_requirement_scope(invalid_fields, diagnostic):
    task, expected = _candidate()
    decision = dict(id="D1", topic="会议室占用", conclusion="拒绝重复预约", rationale="避免双重占用",
                    module_ids=["M0"], requirement_ids=[expected["content"]["requirements"][0]["id"]],
                    source_seqs=[1], status="proposed")
    invalid = dict(expected, design_decisions=[dict(decision, **invalid_fields)])
    corrected = dict(expected, design_decisions=[decision])
    provider = WholeProvider(json.dumps(invalid), json.dumps(corrected))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert result.output and len(provider.prompts) == 2
    feedback = json.loads(provider.prompts[1][-1]["content"])
    assert feedback["previous_validation_error"] == diagnostic
    if "constraint_ids" in invalid_fields:
        assert "requirement_ids" in feedback["format_instruction"]
        assert "constraint_ids 仅用于 requirement_scopes" in feedback["format_instruction"]
    assert result.output["design_decisions"][0]["requirement_ids"] == decision["requirement_ids"]


def test_candidate_second_error_stops_without_fallback():
    task, expected = _candidate()
    provider = WholeProvider("bad", ProviderError("output_truncated"), json.dumps(expected))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task, max_attempts=5))
    assert result.error == "output_truncated" and not result.output and len(provider.prompts) == 2


def test_whole_output_plan_limits_only_full_rewrites(monkeypatch):
    provider = DeepSeekProvider(api_key="fixture", model="deepseek-flash", max_tokens=8192, candidate_max_tokens=65536)
    task, _ = _candidate(8, 37)
    assert 8192 < provider.output_budget(task) <= 65536
    focused, _ = _candidate(8, 37, focused=True)
    assert provider.output_budget(focused) == 8192
    small = DeepSeekProvider(api_key="fixture", model="deepseek-chat", max_tokens=8192, candidate_max_tokens=65536)
    monkeypatch.setattr(small, "_send", lambda *args: pytest.fail("over capacity"))
    result = asyncio.run(RoleRunner("s", small, mode="real").run(task))
    assert result.error == "context_exhausted" and "8192" in result.attempts[0].diagnostic


def test_recovery_ignores_candidate_checkpoint_and_allows_one_attempt():
    task, expected = _candidate(4)
    provider = WholeProvider("bad", json.dumps(expected))
    repo = Checkpoints()
    repo.records["s", "t", "legacy"] = {"design_stage": "candidate", "units": {"final": expected}}
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(
        task, adaptive_draft=DesignStages(provider, repo, "lease"), validation_diagnostic="output_truncated"))
    assert result.error == "invalid_output" and not result.output and len(provider.prompts) == 1
    assert len(repo.records) == 1


def test_focused_revision_keeps_whole_draft_and_unrelated_priority_and_sources():
    task, expected = _candidate(8, 37, focused=True)
    change = {"id": "FR-0", "acceptance_criteria": ["员工提交后可看到预约确认。"]}
    delta = dict(expected, content={"requirements": [change]}, source_map={})
    unrelated = dict(delta, content={"requirements": [change, {"id": "FR-1", "priority": "could"}]})
    provider = WholeProvider(json.dumps(unrelated), json.dumps(delta))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert [a.error for a in result.attempts] == ["invalid_output", None], result.attempts
    expected["content"]["requirements"][0].update(change)
    assert result.output["content"] == expected["content"]
    assert result.output["source_map"] == expected["source_map"]


def test_long_chinese_evidence_and_negative_constraint_survive_retry():
    task, expected = _candidate(4)
    long_text = "员工内部预约会议室。" * 4000 + "不允许双重占用。"
    task = task.model_copy(update={"user_input": long_text,
                                   "messages": [task.messages[0].model_copy(update={"text": long_text})]})
    invalid = deepcopy(expected)
    invalid["source_map"]["FR-01"] = [99]
    provider = WholeProvider(json.dumps(invalid), json.dumps(expected))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert [a.error for a in result.attempts] == ["invalid_output", None], result.attempts
    for prompt in provider.prompts:
        assert json.loads(prompt[1]["content"])["messages"][0]["text"] == long_text
        assert prompt[1]["content"].count(long_text) == 1


def test_interrupted_write_discards_partial_and_can_restart():
    task, expected = _candidate()
    provider = WholeProvider(asyncio.CancelledError(), json.dumps(expected))
    runner = RoleRunner("s", provider, mode="real")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runner.run(task))
    result = asyncio.run(runner.run(task))
    assert result.output["content"] == expected["content"]
    assert provider.prompts[0] == provider.prompts[1]


@pytest.mark.parametrize("fault", ["duplicate", "missing_id", "missing_acceptance", "missing_source"])
def test_bad_whole_candidate_does_not_replace_parent(fault):
    task, expected = _candidate(4, 25)
    before = task.draft.model_dump()
    rows = expected["content"]["requirements"]
    if fault == "duplicate":
        rows[-1]["text"] = rows[0]["text"]
    elif fault == "missing_id":
        expected["source_map"].pop(rows.pop()["id"])
    elif fault == "missing_acceptance":
        rows[-1]["acceptance_criteria"] = []
    else:
        expected["source_map"].pop(rows[-1]["id"])
    provider = WholeProvider(json.dumps(expected), json.dumps(expected))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert result.error == "invalid_output" and not result.output
    assert len(provider.prompts) == 2 and task.draft.model_dump() == before


def test_focused_delta_defers_approved_decisions_to_frozen_parent():
    from backend.discussions.project_design import retain_design_links, validate_design
    from backend.roles.contracts import build_draft_content
    task, expected = _candidate(count=2, focused=True)
    decision = dict(id="D1", topic="权限", conclusion="本人预约", rationale="用户确认",
                    requirement_ids=["FR-0"], source_seqs=[1], status="accepted")
    task.draft.design_context = {"design_decisions": [decision]}
    out = validate_output(task, json.dumps(expected)).model_dump()
    restored = retain_design_links(build_draft_content(out), {"design_decisions": [decision]}, {"D1"})
    assert restored["design_decisions"] == [decision]
    assert validate_design(restored, (), (), {1}, {1})[0].status == "accepted"
    with pytest.raises(ValueError, match="recorded decision"):
        validate_design(restored, (), (), {1}, ())


def test_candidate_names_allowed_module_and_constraint_ids():
    task, _ = _candidate(modules=2)
    req = json.loads(build_messages(task)[-1]["content"])["_task_constraints"]
    assert req["allowed_module_ids"] == ["M0", "M1"]
    assert req["allowed_constraint_ids"] == []


def test_review_delta_only_carries_explicitly_open_issues_and_requires_closure_proof():
    from backend.roles.design_stages import expand_review_delta
    from backend.roles.contracts import RoleRuleError

    spec = Fixture().spec
    target = spec["requirements"][0]["id"]
    issues = [dict(issue_id=f"old-{i}", target_item=target, severity="blocking",
                   description="未实现", closure_condition=f"关闭条件 {i}", source_seqs=[1],
                   closure_source_seqs=[2], owner_role="architect") for i in range(2)]
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="预约", issues=issues, messages=[
            SourceMessage(session_id="room", input_version=1, seq=seq, role="user", text="预约") for seq in [1, 2]],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1,
               "content": spec, "source_map": {row["id"]: [1, 2] for row in spec["requirements"]}})
    request.issues[0].closure_source_seqs = []
    limits = json.loads(build_messages(request)[-1]["content"])["_task_constraints"]
    assert limits["must_remain_open"] == ["old-0"]
    assert limits["reassessment_ids"] == ["old-0", "old-1"]
    result = dict(draft_id="d", verdict="REVISE", text="独立评审", source_seqs=[1], questions=[],
                  new_findings=[], unchanged_open=["R1"],
                  reassessments=[dict(issue_id="R2", status="closed", description="已核对", source_seqs=[2])])
    def check(data):
        return validate_output(request, expand_review_delta(request, json.dumps(data)))
    assert {item.issue_id: item.status for item in check(result).findings} == {"old-0": "open", "old-1": "closed"}
    assert check([result]) == check(json.dumps(result)) == check(result)
    with pytest.raises(RoleRuleError, match="顶层"):
        check([result, result])
    with pytest.raises(RoleRuleError):
        check(dict(result, unchanged_open=[]))
    with pytest.raises(RoleRuleError):
        check(dict(result, unchanged_open=["unknown"]))
    result["reassessments"][0]["source_seqs"] = [1]
    with pytest.raises(RoleRuleError):
        check(result)


def test_candidate_module_repair_is_versioned_and_validates_graph_and_evidence():
    from backend.roles.contracts import check_module_updates, RoleRuleError, build_draft_content
    from discussion_orchestration.candidate_references import bound_design
    from discussion_orchestration.review_validation import implemented_blocker_targets

    modules = [{"id": "ui", "source_seqs": [1]}, {"id": "storage"}]
    updates = {"ui": dict(depends_on=["storage"], interacts_with=["storage"],
                          acceptance_criteria=["本地写入失败时保留输入并提示失败"], source_seqs=[8])}
    check_module_updates(updates, modules, {8})
    for invalid in (dict(depends_on=["unknown"]), dict(interacts_with=["ui"]), dict(source_seqs=[9])):
        with pytest.raises(RoleRuleError):
            check_module_updates({"ui": {**updates["ui"], **invalid}}, modules, {8})
    with pytest.raises(RoleRuleError):
        check_module_updates(updates, [modules[0], dict(id="storage", depends_on=["ui"])], {8})
    content = build_draft_content(dict(content={"requirements": []}, source_map={}, requirement_changes=[],
                                       module_updates=updates))
    draft = SimpleNamespace(content=content, patch_metadata=None)
    session = SimpleNamespace(working_base_of=lambda _: SimpleNamespace(content={"content": {"modules": modules}}))
    assert bound_design(session, draft)["modules"][0]["depends_on"] == ["storage"]
    assert bound_design(session, draft)["modules"][0]["source_seqs"] == [1, 8]
    assert modules[0] == {"id": "ui", "source_seqs": [1]}
    issue = SimpleNamespace(response=SimpleNamespace(source_seqs=[1], treatment="写入", verification="提示"),
                            response_seq=8, source_seqs=[1], closure_condition="不误报成功")
    assert implemented_blocker_targets(draft, issue)["ui"] == {8}


def test_large_review_waits_for_retry_and_preserves_validation_feedback():
    spec = Fixture().spec
    issues = [dict(issue_id=f"old-{i}", target_item=spec["requirements"][0]["id"], severity="blocking",
                   description=f"failure {i}", closure_condition=f"condition {i}", source_seqs=[1],
                   owner_role="architect") for i in range(12)]
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="meeting", issues=issues, messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="meeting")],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1,
               "content": spec, "design_context": {}, "source_map": {row["id"]: [1] for row in spec["requirements"]}})
    result = dict(draft_id="d", verdict="REVISE", text="review", source_seqs=[1], questions=[],
                  new_findings=[], unchanged_open=[f"R{i}" for i in range(1, 13)], reassessments=[])
    provider = WholeProvider(json.dumps(dict(result, unchanged_open=["unknown"])), json.dumps(result))
    repo = Checkpoints()
    stages = DesignStages(provider, repo, "lease")
    with pytest.raises(ProviderError, match="invalid_output"):
        asyncio.run(stages.complete(request, build_messages(request)))
    assert len(provider.prompts) == 1
    state = repo.completed_review("room", "review")
    assert state["validation_feedback"]["review:global"]
    response = asyncio.run(stages.complete(request, build_messages(request)))
    assert len(provider.prompts) == 2
    assert len(json.loads(response.content)["findings"]) == 12
    assert not repo.completed_review("room", "review")["validation_feedback"]


def test_review_unit_retries_false_alarm_with_feedback_before_checkpointing():
    from backend.roles.contracts import PriorIssue

    spec = Fixture().spec
    target = spec["requirements"][0]["id"]
    criterion = spec["requirements"][0]["acceptance_criteria"][0]
    issue = PriorIssue(issue_id="old", target_item=target, severity="blocking", description="超时仍写入",
                       closure_condition="超时自动回滚", owner_role="product", source_seqs=[1],
                       unchanged_criteria=[criterion])
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="复核", issues=[issue],
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="需要自动回滚")],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1, "content": spec,
               "source_map": {item["id"]: [1] for item in spec["requirements"]}, "design_context": {}})
    prompts = []

    class Provider:
        model = "fixture"

        async def complete(self, scoped, messages):
            prompts.append(messages)
            description = ("已同时明确相关要求。" if len(prompts) == 1
                           else f"原验收条文「{criterion}」。反例：断网超时仍写入。")
            return Completion(json.dumps({
                "draft_id": "d", "verdict": "PASS", "text": "复核完成", "source_seqs": [1], "questions": [],
                "findings": [{"issue_id": "old", "target_item": target, "severity": "blocking",
                              "owner_role": "product", "status": "closed", "description": description,
                              "closure_condition": "超时自动回滚", "source_seqs": [1]}],
            }))

    stages = DesignStages(Provider(), Checkpoints(), "lease")
    response = asyncio.run(stages.complete(request, build_messages(request)))
    assert validate_output(request, response.content).findings[0].status == "closed"
    assert len(prompts) == 2
    assert "未修改条目的误报复核" in json.dumps(prompts[1], ensure_ascii=False)


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("severity", ["advisory", "blocking"])
def test_unproven_closure_preserves_issue_and_completed_review(strict, severity):
    from backend.roles.repair_plan import quote_entries

    spec = Fixture().spec
    row = spec["requirements"][0]
    target = row["id"]
    criterion = row["acceptance_criteria"][0]
    issue = dict(issue_id="old", target_item=target, severity=severity, description="覆盖提示待核对",
                 closure_condition="说明覆盖后果", owner_role="product", source_seqs=[1],
                 closure_source_seqs=[1], unchanged_criteria=[criterion])
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="复核", issues=[
            issue, dict(issue, issue_id="verified"),
            dict(issue, issue_id="invalid-index", severity="advisory"),
            dict(issue, issue_id="no-proof", severity="advisory", closure_source_seqs=[]),
        ],
        scribe_contract=int(strict),
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="覆盖前须确认")],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1, "content": spec,
               "source_map": {item["id"]: [1] for item in spec["requirements"]}, "design_context": {}})
    ref = next(code for _, code, line in quote_entries(request.draft, target) if line == criterion)
    prompts = []

    class Provider:
        model = "fixture"

        async def complete(self, scoped, messages):
            prompts.append(messages)
            answer = dict(draft_id="d", verdict="PASS", source_seqs=[1], questions=[], reassessments=[
                dict(issue_id="old", status="closed", description="已经满足要求。", source_seqs=[1],
                     current_quote=ref if strict else None),
                dict(issue_id="verified", status="closed", source_seqs=[1],
                     description="原验收[1] 输入：选择空备份 核对结果：确认前保留原书库"),
                dict(issue_id="invalid-index", status="closed", source_seqs=[1],
                     description="原验收[2] 输入：选择空备份 核对结果：确认前保留原书库"),
                dict(issue_id="no-proof", status="closed", source_seqs=[1],
                     description="原验收[1] 输入：选择空备份 核对结果：确认前保留原书库"),
            ])
            if strict:
                answer["checks"] = []
            else:
                answer.update(text="复核完成", new_findings=[])
            return Completion(json.dumps(answer))

    stages = DesignStages(Provider(), Checkpoints(), "lease")
    for _ in range(2):
        result = asyncio.run(stages.complete(request, build_messages(request)))
        checked = validate_output(request, result.content)
        findings = {f.issue_id: f for f in checked.findings}
        assert findings["old"].status == "open" and findings["old"].severity == severity
        assert findings["old"].description == issue["description"]
        assert findings["verified"].status == "closed" and criterion in findings["verified"].description
        assert findings["invalid-index"].status == findings["no-proof"].status == "open"
        assert checked.verdict == ("PASS" if severity == "advisory" else "REVISE")
    assert len(prompts) == (1 if severity == "advisory" else 2)


def test_review_retries_stale_quote_and_closes_each_fixed_issue():
    spec = Fixture().spec
    row = spec["requirements"][0]
    stale = "导入前预览所有记录总数。"
    criterion = "有效空备份即使有附属记录，仍显示将导入 0 本书。"
    row["acceptance_criteria"] = [criterion]
    issue = dict(issue_id="old", target_item=row["id"], severity="blocking", owner_role="product",
                 description=f"导入预览混用单位。 当前稿原文「{stale}」",
                 closure_condition="书籍计数排除附属记录", source_seqs=[1], closure_source_seqs=[1],
                 verification="验收条文：" + criterion)
    issues = [issue, dict(issue, issue_id="duplicate")]
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="复核", issues=issues,
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text=criterion)],
        draft=dict(id="d", session_id="room", input_version=1, revision=6, content=spec,
                   source_map={item["id"]: [1] for item in spec["requirements"]}, design_context={}))
    prompts = []

    class Provider:
        model = "fixture"

        async def complete(self, scoped, messages):
            prompts.append(messages)
            first = len(prompts) == 1
            return Completion(json.dumps(dict(
                draft_id="d", verdict="REVISE" if first else "PASS", text="完成复核", source_seqs=[1],
                questions=[], new_findings=[], reassessments=[
                    dict(issue_id=i["issue_id"], status="open" if first and i == issue else "closed",
                         description=i["description"] if first and i == issue else criterion, source_seqs=[1])
                    for i in issues],
            )))

    result = asyncio.run(DesignStages(Provider(), Checkpoints(), "lease").complete(request, build_messages(request)))
    checked = validate_output(request, result.content)
    assert checked.verdict == "PASS"
    assert {f.issue_id: f.status for f in checked.findings} == {"old": "closed", "duplicate": "closed"}
    assert len(prompts) == 2
    assert "上版引文已不在本版" in prompts[0][0]["content"]
    assert "每组先共用一次反例核对" in prompts[0][0]["content"]
    assert "重新判断报错所指问题" in prompts[1][-1]["content"]


def test_outer_review_rejection_invalidates_named_unit_and_replays_feedback():
    from backend.roles.contracts import PriorIssue

    spec = Fixture().spec
    target = spec["requirements"][0]["id"]
    criterion = spec["requirements"][0]["acceptance_criteria"][0]
    issue = PriorIssue(issue_id="old", target_item=target, severity="blocking", description="超时仍写入",
                       closure_condition="超时自动回滚", owner_role="product", source_seqs=[1],
                       unchanged_criteria=[criterion])
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="复核", issues=[issue],
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="需要自动回滚")],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1, "content": spec,
               "source_map": {item["id"]: [1] for item in spec["requirements"]}, "design_context": {}})
    prompts = []

    class Provider:
        model = "fixture"

        async def complete(self, scoped, messages):
            prompts.append(messages)
            return Completion(json.dumps({
                "draft_id": "d", "verdict": "PASS", "text": "复核完成", "source_seqs": [1], "questions": [],
                "findings": [{"issue_id": "old", "target_item": target, "severity": "blocking",
                              "owner_role": "product", "status": "closed",
                              "description": f"原验收条文「{criterion}」。反例：断网超时仍写入。",
                              "closure_condition": "超时自动回滚", "source_seqs": [1]}],
            }))

    repo = Checkpoints()
    stages = DesignStages(Provider(), repo, "lease")
    messages = build_messages(request)
    asyncio.run(stages.complete(request, messages))
    assert len(prompts) == 1
    diagnostic = "未修改条目的误报复核须引用原验收条文并说明具体反例（问题 old）"
    asyncio.run(stages.complete(request, messages, validation_diagnostic=diagnostic))
    assert len(prompts) == 2
    assert diagnostic in json.dumps(prompts[1], ensure_ascii=False)


def test_vague_review_rejection_rechecks_cached_final_to_invalidate_only_named_unit():
    from hashlib import sha256
    from backend.roles.contracts import PriorIssue

    spec = Fixture().spec
    target = spec["requirements"][0]["id"]
    criterion = spec["requirements"][0]["acceptance_criteria"][0]
    issue = PriorIssue(issue_id="old", target_item=target, severity="blocking", description="超时仍写入",
                       closure_condition="超时自动回滚", owner_role="product", source_seqs=[1],
                       unchanged_criteria=[criterion])
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="复核", issues=[issue],
        messages=[SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="需要自动回滚")],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1, "content": spec,
               "source_map": {item["id"]: [1] for item in spec["requirements"]}, "design_context": {}})
    prompts = []

    class Provider:
        model = "fixture"

        async def complete(self, scoped, messages):
            prompts.append(messages)
            return Completion(json.dumps({
                "draft_id": "d", "verdict": "PASS", "text": "复核完成", "source_seqs": [1], "questions": [],
                "findings": [{"issue_id": "old", "target_item": target, "severity": "blocking",
                              "owner_role": "product", "status": "closed",
                              "description": f"原验收条文「{criterion}」。反例：断网超时仍写入。",
                              "closure_condition": "超时自动回滚", "source_seqs": [1]}],
            }))

    repo = Checkpoints()
    messages = build_messages(request)
    bad = {"draft_id": "d", "verdict": "PASS", "text": "复核完成", "source_seqs": [1], "questions": [],
           "findings": [{"issue_id": "old", "target_item": target, "severity": "blocking",
                         "owner_role": "product", "status": "closed", "description": "已同时明确相关要求。",
                         "closure_condition": "超时自动回滚", "source_seqs": [1]}],
           "module_reviews": {}, "question_options": {}}
    key = sha256(json.dumps(["design/v2", True, "fixture", messages, ()],
                            ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    repo.records["room", "review", key] = {
        "design_stage": "module_review", "units": {"review:global": deepcopy(bad), "final": deepcopy(bad)},
        "attempts": {}, "status": "complete",
    }
    stages = DesignStages(Provider(), repo, "lease")
    response = asyncio.run(stages.complete(request, messages, validation_diagnostic="评审提交校验未通过"))
    assert len(prompts) == 1
    feedback = json.dumps(prompts[0], ensure_ascii=False)
    assert "未修改条目的误报复核" in feedback and "问题 old" in feedback
    assert validate_output(request, response.content).findings[0].status == "closed"


def test_missing_module_repair_requires_its_own_evidence_or_explicit_dispute():
    from backend.roles.contracts import PriorIssue, RoleRuleError
    task, output = _candidate(count=1)
    clause = "预约冲突时拒绝第二次提交"
    issue = PriorIssue(issue_id="check", severity="blocking", target_item="M0", description="互斥冲突",
                       closure_condition="不能重复预约", owner_role="architect", treatment="按房间和时段互斥",
                       verification="验收条文：" + clause, source_seqs=[1, 2], closure_source_seqs=[2])
    task.issues = [issue]
    task.messages.append(SourceMessage(session_id="s", seq=2, input_version=1, role="architect", text=clause))
    output["disagreements"] = ["other：其他事项尚未确认"]
    with pytest.raises(RoleRuleError, match="check→M0"):
        validate_output(task, json.dumps(output))
    output["module_updates"] = {"M0": dict(depends_on=[], interacts_with=[], acceptance_criteria=[clause], source_seqs=[1])}
    with pytest.raises(RoleRuleError, match="check→M0"):
        validate_output(task, json.dumps(output))
    output["module_updates"]["M0"]["source_seqs"].append(2)
    assert validate_output(task, json.dumps(output)).module_updates["M0"].source_seqs == [1, 2]
    output.pop("module_updates")
    output["disagreements"].append("check：新规则与已确认的审批顺序冲突，需要裁决")
    assert not validate_output(task, json.dumps(output)).module_updates


@pytest.mark.parametrize("diagnostic", ["extra_forbidden at <root>: omit fields not declared for this task",
                                        "invalid DesignSpecContent at []: additionalProperties"])
def test_draft_retry_separates_envelope_from_content(diagnostic):
    from backend.roles.prompt_builder import retry_messages

    feedback = retry_messages([], diagnostic, kind="draft")
    outer, content = json.loads(feedback[-1]["content"])["format_instruction"].split("content 内仅允许")
    assert "module_updates" in outer and "module_updates" not in content
    assert "requirements" in content


@pytest.mark.parametrize("refs,expected", [
    (["M0", "risk"], ["M0"]), (["M0", "M1"], []), (["FR-0", "M0"], []), (["risk"], []),
])
def test_answered_discussion_repair_needs_one_editable_target(refs, expected):
    from backend.discussions.agent_execution import AgentExecution
    from backend.roles.repair_plan import repair_plan
    from discussion_orchestration.enums import IssueStatus, Role, Severity
    from discussion_orchestration.models import Issue, IssueResponse

    task, _ = _candidate(modules=2, count=1)
    response = IssueResponse("I", "保留先到的预约", "验收条文：拒绝重复提交。", (1,))
    issue = Issue("I", "room", Role.PRODUCT, "重复提交", Severity.BLOCKING, source_seqs=(1,),
                  assignee=Role.PRODUCT, status=IssueStatus.ANSWERED, response_seq=2, response=response,
                  draft_refs=tuple(refs))
    visible = {2: SimpleNamespace(seq=2)}
    task.issues = [AgentExecution._prior_issue(visible, issue, "product", for_draft=True)]
    plan = repair_plan(task)
    assert list(plan) == expected
    if expected:
        assert plan["M0"]["I"] == {"acceptance_criterion": "拒绝重复提交。", "source_seqs": [2]}
    issue.status = IssueStatus.CLOSED
    task.issues = [AgentExecution._prior_issue(visible, issue, "product", for_draft=True)]
    assert not repair_plan(task)


def test_misplaced_module_metadata_keeps_validation_and_avoids_retry():
    from backend.roles.contracts import RoleRuleError

    task, output = _candidate()
    update = dict(depends_on=[], interacts_with=[], acceptance_criteria=["重复预约被拒绝"], source_seqs=[1])
    output["content"]["module_updates"] = {"M0": update}
    provider = WholeProvider(json.dumps(output))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert len(provider.prompts) == 1 and result.output["module_updates"]["M0"] == update
    update["depends_on"] = ["M0"]
    with pytest.raises(RoleRuleError, match="不能引用自身"):
        validate_output(task, json.dumps(output))
    output["module_updates"] = {}
    with pytest.raises(RoleRuleError, match="additionalProperties"):
        validate_output(task, json.dumps(output))


def test_module_update_list_requires_unique_explicit_ids():
    from pydantic import ValidationError
    from backend.roles.contracts import RoleRuleError

    task, output = _candidate()
    row = dict(module_id="M0", depends_on=[], interacts_with=[], acceptance_criteria=["显示编号"], source_seqs=[1])
    output["module_updates"] = [row]
    assert validate_output(task, json.dumps(output)).module_updates["M0"].source_seqs == [1]
    for invalid in ([row, row], [{}], [dict(row, module_id="unknown")], [dict(row, source_seqs=[99])]):
        output["module_updates"] = invalid
        with pytest.raises((ValidationError, RoleRuleError)):
            validate_output(task, json.dumps(output))


def test_global_acceptance_split_preserves_detailed_evidence():
    from backend.roles.contracts import RoleRuleError
    from backend.roles.prompt_builder import retry_messages

    task, output = _candidate()
    clause = "已登录的员工在会议室列表提交预约后，可在预约列表看到刚才选择的房间和时段；" * 4
    output["content"]["acceptance_criteria"] = [clause]
    output["content"]["requirements"][0]["acceptance_criteria"] = [clause]
    result = validate_output(task, json.dumps(output))
    assert "".join(result.content["acceptance_criteria"]) == clause
    assert len(result.content["acceptance_criteria"]) > 1
    assert result.content["requirements"][0]["acceptance_criteria"] == [clause]
    output["content"]["acceptance_criteria"] = ["甲" * 161]
    with pytest.raises(RoleRuleError, match="maxLength") as exc:
        validate_output(task, json.dumps(output))
    feedback = json.loads(retry_messages([], str(exc.value), kind="draft")[-1]["content"])
    assert "完整整改条文" in feedback["format_instruction"]


def test_legacy_revision_retry_can_select_missing_criterion_without_recopying_it():
    task, candidate = _candidate(count=2)
    task.working_review = None
    target = "FR-0"
    old = candidate["content"]["requirements"][0]["acceptance_criteria"][0]
    protected = "取消导入时保留现有数据。"
    task.draft.content["requirements"][0]["acceptance_criteria"].append(protected)
    clause = "校验成功后仅显示备份中的书籍数量，附属记录单独计数。"
    already_present = "备份没有书籍时预览显示 0 本书。"
    task.messages.append(task.messages[0].model_copy(update={"seq": 2, "role": "product", "text": clause}))
    from backend.roles.contracts import PriorIssue, RoleRuleError
    issue = dict(issue_id="missing", target_item=target, severity="blocking", owner_role="product",
                 description=f"口径冲突。 当前稿原文「{old}」", closure_condition="书籍单独计数",
                 treatment="明确书籍计数", verification="验收条文：" + clause,
                 source_seqs=[1], closure_source_seqs=[2])
    task.issues = [PriorIssue(**issue), PriorIssue(**{**issue, "issue_id": "already",
                   "verification": "验收条文：" + already_present})]
    task.messages.append(task.messages[0].model_copy(update={"seq": 3, "role": "product", "text": "待分配的讨论意见"}))
    task.issues.append(PriorIssue(**{**issue, "issue_id": "unassigned", "target_item": "background",
                                   "closure_source_seqs": [3], "verification": "验收条文：待分配的验收。"}))
    row = candidate["content"]["requirements"][0]
    row["acceptance_criteria"] = ["预览显示覆盖风险，确认前原库不变。", protected, already_present]
    other = deepcopy(candidate["content"]["requirements"][1])
    retry = deepcopy(dict(candidate, repair_criterion_ids={target: ["unassigned", "missing", "missing"]}))
    retry["content"]["requirements"][0]["acceptance_criteria"].append(already_present)
    provider = WholeProvider(json.dumps(candidate), json.dumps(retry))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert not result.error, result.attempts
    hint = json.dumps(provider.prompts[1], ensure_ascii=False)
    assert "missing_repairs" in hint and "reviewed_criteria" in hint
    assert result.output["content"]["requirements"][0]["acceptance_criteria"] == [*row["acceptance_criteria"], clause]
    assert result.output["content"]["requirements"][1] == other
    assert result.output["source_map"][target] == [1, 2]
    assert "repair_criterion_ids" not in result.output
    with pytest.raises(RoleRuleError, match="整改漏项.*missing"):
        validate_output(task, json.dumps(dict(candidate, repair_criterion_ids={target: ["unassigned"]})))
    with pytest.raises(RoleRuleError, match="没有本目标"):
        validate_output(task, json.dumps(dict(candidate, repair_criterion_ids={"FR-1": ["missing"]})))
    incomplete = deepcopy(retry)
    incomplete["content"]["requirements"][0]["acceptance_criteria"].remove(protected)
    with pytest.raises(RoleRuleError, match="不得删除未被当前阻断点名"):
        validate_output(task, json.dumps(incomplete))


def test_global_repair_plan_uses_same_split_as_preflight():
    from backend.roles.contracts import PriorIssue, RoleRuleError

    task, output = _candidate(count=1)
    clause = "验收预约情况：" + "甲" * 70 + "；" + "乙" * 75 + "。"
    task.issues = [PriorIssue(issue_id="i", severity="blocking", target_item="acceptance_criteria",
        description="缺少验收", closure_condition="确认验收", owner_role="product", treatment="补齐验收",
        verification="验收条文：" + clause, source_seqs=[1], closure_source_seqs=[1])]
    plan = json.loads(build_messages(task)[-1]["content"])["_task_constraints"]["repair_plan"]
    parts = plan["acceptance_criteria"]["i"]["acceptance_criteria"]
    assert len(parts) == 2 and "".join(parts) == clause
    output["content"]["acceptance_criteria"] = parts
    assert validate_output(task, json.dumps(output)).content["acceptance_criteria"] == parts
    output["content"]["acceptance_criteria"] = parts[:1]
    with pytest.raises(RoleRuleError, match="整改漏项"):
        validate_output(task, json.dumps(output))


def test_new_requirement_id_normalization_keeps_links_and_refuses_collisions():
    from backend.roles.contracts import RoleRuleError

    task, output = _candidate()
    rows = output["content"]["requirements"]
    rid = rows[0]["id"]
    output["source_map"]["req.first"] = output["source_map"].pop(rid)
    rows[0]["id"] = "req.first"
    output["requirement_scopes"] = {"req.first": {"module_ids": ["M0"]}}
    output["design_decisions"] = [dict(id="D1", topic="占用", conclusion="拒绝重复预约",
                                       rationale="避免冲突", requirement_ids=["req.first"], source_seqs=[1])]
    validated = validate_output(task, json.dumps(output))
    assert validated.content["requirements"][0]["id"] == "req-first"
    assert validated.source_map["req-first"] == [1]
    assert validated.requirement_scopes["req-first"].module_ids == ("M0",)
    assert validated.design_decisions[0].requirement_ids == ("req-first",)
    rows[1]["id"] = "req-first"
    with pytest.raises(RoleRuleError, match="pattern"):
        validate_output(task, json.dumps(output))


def test_candidate_catches_conflicting_environment_before_review():
    from backend.initial_drafts.collaboration import DraftEntry

    task, output = _candidate()
    constraint = DraftEntry(target_id="delivery-environment", section="constraints",
                            content={"text": "桌面 Chrome", "source_seqs": [1]})
    task.working_review = task.working_review.model_copy(update={"constraints": (constraint,)})
    invalid = deepcopy(output)
    invalid["content"]["delivery_requirements"].append("运行环境：桌面 Chrome，另需公网。")
    provider = WholeProvider(json.dumps(invalid), json.dumps(output))
    result = asyncio.run(RoleRunner("s", provider, mode="real").run(task))
    assert result.output and len(provider.prompts) == 2
    feedback = json.loads(provider.prompts[1][-1]["content"])
    assert "delivery-environment" in feedback["previous_validation_error"]
    assert "不得改变主值" in feedback["format_instruction"]
    assert result.output["content"]["technical_constraints"] == ["运行环境：桌面 Chrome"]


@pytest.mark.parametrize("focused", [True, False])
def test_scribe_prompt_schema_matches_accepted_content_and_resolves_refs(focused):
    from jsonschema import Draft202012Validator
    from backend.roles.contracts import SPEC_SCHEMA

    task, output = _candidate(count=2, focused=focused)
    schema = json.loads(build_messages(task)[0]["content"].splitlines()[-1])
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    delta = {"requirements": [{"id": "FR-0", "acceptance_criteria": ["冲突时拒绝预约。"]}]}
    if focused:
        output.pop("source_map")
        output["content"] = delta
    else:
        assert not validator.is_valid(dict(output, content=delta))
    validator.validate(output)
    assert validate_output(task, json.dumps(output)).source_map["FR-0"] == [1]
    output["content"]["source_map"] = {}
    assert not validator.is_valid(output)
    assert "text" in SPEC_SCHEMA["$defs"]["Requirement"]["required"]


def _inline_candidate():
    task, old = _candidate(2)
    content = deepcopy(old["content"])
    content.pop("schema_version")
    old["content"]["product_name"] = task.working_review.product_name
    content.pop("product_name")
    old["requirement_scopes"] = {}
    for row in content["requirements"]:
        key = row.pop("id")
        row.update(module_ids=["M0", "M1"], source_seqs=[1])
        old["requirement_scopes"][key] = dict(module_ids=row["module_ids"], scope="modules")
    return task, old, dict(text=old["text"], **content)


def test_s1_inline_projects_identically_and_contract_is_pinned():
    from backend.roles.contracts import validate_output, build_draft_content
    task, old, inline = _inline_candidate()
    legacy = validate_output(task, json.dumps(old))
    assert "source_map" in build_messages(task)[0]["content"]
    task.scribe_contract = 1
    schema = json.loads(build_messages(task)[0]["content"].splitlines()[-1])
    assert not {"source_map", "requirement_scopes", "content", "product_name"} & schema["properties"].keys()
    provider = WholeProvider(json.dumps(inline))
    runner = RoleRunner("s", provider, mode="real")
    result = asyncio.run(runner.run(task))
    assert not result.error, result.attempts
    assert result.output["source_map"] == legacy.source_map
    assert asyncio.run(runner.run(task.model_copy(update={"scribe_contract": 0}))).error == "task_snapshot_conflict"
    output = validate_output(task, json.dumps(inline))
    assert build_draft_content(output.model_dump()) == build_draft_content(legacy.model_dump())
    assert output.source_map == legacy.source_map
    with pytest.raises(ValueError):
        validate_output(task, json.dumps(old))
    duplicate = '{"text":"changed",' + json.dumps(inline)[1:]
    with pytest.raises(ValueError):
        validate_output(task, duplicate)


@pytest.mark.parametrize("change", [
    {"id": "FR-01"}, {"module_ids": ["M0", "M0"]}, {"scope": "global"},
    {"module_ids": ["unknown"]}, {"module_ids": []}, {"source_seqs": [True]},
    {"source_seqs": [2]}, {"source_seqs": [1, 1]}, {"status": "accepted"},
])
def test_s1_invalid_claim_never_falls_back(change):
    from backend.roles.contracts import validate_output
    task, _, wire = _inline_candidate()
    task.scribe_contract = 1
    wire["requirements"][0].update(change)
    with pytest.raises(ValueError):
        validate_output(task, json.dumps(wire))


def test_ambiguous_module_scope_fails_the_advertised_schema():
    from backend.roles.scribe_wire import contract
    task, _, wire = _inline_candidate()
    task.scribe_contract = 1
    schema = contract(task, "initial")
    assert schema.is_valid(wire)
    wire["requirements"][0]["scope"] = "global"
    assert not schema.is_valid(wire)


def test_s1_local_delta_inherits_provenance_and_notes():
    from backend.roles.contracts import validate_output
    task, old = _candidate(count=2, focused=True)
    task.scribe_contract = 1
    task.draft.analysis = {"risks": ["未决风险"], "disagreements": ["保留异议"]}
    row = old["content"]["requirements"][0]
    patch = dict(text="补充验收", requirements=[dict(id=row["id"], source_seqs=[1],
                 acceptance_criteria=row["acceptance_criteria"] + ["预约成功后显示确认记录。"])])
    actual = validate_output(task, json.dumps(patch))
    assert actual.content["requirements"][1] == old["content"]["requirements"][1]
    assert actual.risks == ["未决风险"] and actual.disagreements == ["保留异议"]
    assert actual.source_map == old["source_map"]
    for key in ("module_updates", "design_decisions", "source_map"):
        with pytest.raises(ValueError):
            validate_output(task, json.dumps({**patch, key: {}}))
    patch["requirements"][0]["id"] = "FR-1"
    with pytest.raises(ValueError):
        validate_output(task, json.dumps(patch))


def test_patch_schema_follows_frozen_targets_across_calls():
    from backend.roles.scribe_wire import contract, wire_messages

    task, _ = _candidate(count=2, focused=True)
    task.scribe_contract = 1
    first = contract(task, "patch")
    row = dict(id="FR-0", source_seqs=[1], acceptance_criteria=["预约成功后显示确认记录。"])
    delta = dict(text="补充验收", requirements=[row])
    assert first.is_valid(delta)
    task.revision_focus = ["FR-1"]
    second = contract(task, "patch")
    assert not second.is_valid(delta)
    assert first.is_valid(delta)
    prompt = wire_messages(task, "patch", None)[0]["content"]
    assert '["FR-1"]' in prompt
    other = {**row, "id": "FR-1"}
    assert second.is_valid({**delta, "requirements": [other]})
    assert not second.is_valid({**delta, "requirements": [other, other]})
    task.revision_focus = ["FR-0", "FR-1"]
    both = contract(task, "patch")
    assert not both.is_valid(delta)
    assert both.is_valid({**delta, "requirements": [row, other]})


def test_patch_explicit_append_is_bound_to_target_and_source():
    from backend.roles.contracts import PriorIssue
    from backend.roles.prompt_builder import retry_messages

    task, _ = _candidate(count=2, focused=True)
    task.scribe_contract = 1
    before = deepcopy(task.draft.content)
    clause = "预约成功后显示确认记录。"
    task.issues = [PriorIssue(
        issue_id="RV-1", severity="blocking", target_item="FR-0",
        description="缺少预约确认", closure_condition="确认记录可见", owner_role="product",
        treatment="补充确认", verification="验收条文：" + clause,
        source_seqs=[1], closure_source_seqs=[1])]
    row = dict(id="FR-0", source_seqs=[1], append_issue_ids=["RV-1"])
    patch = dict(text="补充验收", requirements=[row])
    prompt = build_messages(task)
    feedback = retry_messages(prompt, "scribe/patch type at <root>", kind="draft")
    assert "append_issue_ids" in json.loads(feedback[-1]["content"])["format_instruction"]
    for wrapped in (patch, [patch], json.dumps(patch)):
        result = validate_output(task, json.dumps(wrapped))
        expected = before["requirements"][0]["acceptance_criteria"] + [clause]
        assert result.content["requirements"][0]["acceptance_criteria"] == expected
        assert result.content["requirements"][1] == before["requirements"][1]
    assert task.draft.content == before
    for bad in ([patch, patch], [[patch]], [row], "invalid"):
        with pytest.raises(ValueError):
            validate_output(task, json.dumps(bad))
    for change in (dict(source_seqs=[2]), dict(append_issue_ids=["RV-2"]),
                   dict(append_issue_ids=["RV-1", "RV-1"]), dict(acceptance_criteria=[clause])):
        with pytest.raises(ValueError):
            validate_output(task, json.dumps(dict(patch, requirements=[dict(row, **change)])))
    task.issues[0].target_item = "FR-1"
    with pytest.raises(ValueError, match="repair_plan"):
        validate_output(task, json.dumps(patch))
    task.issues[0].target_item = "FR-0"
    task.draft.content["requirements"][0]["acceptance_criteria"] = [f"验收{i}" for i in range(20)]
    with pytest.raises(ValueError, match="maxItems"):
        validate_output(task, json.dumps(patch))


def test_s1_no_sibling_clause_loss_even_within_one_edited_array():
    from backend.roles.contracts import validate_output
    task, _ = _candidate(count=2, focused=True)
    task.scribe_contract = 1
    before = deepcopy(task.draft.content)
    patch = dict(text="新增验收", requirements=[dict(id="FR-0", source_seqs=[1], acceptance_criteria=["额外验收"])])
    with pytest.raises(ValueError, match="不得删除"):
        validate_output(task, json.dumps(patch))
    assert task.draft.content == before


def test_repair_keeps_unquoted_clauses_and_names_the_dropped_clause():
    from backend.roles.contracts import PriorIssue
    from backend.roles.prompt_builder import retry_messages

    task, _ = _candidate(count=1, focused=True)
    task.scribe_contract = 1
    row = task.draft.content["requirements"][0]
    old = ["写入后读回无法确认时，页面不显示保存成功，并提示状态不确定。",
           "进入状态不确定后，后续改变持久化数据的操作不发起新写入，页面给出文本反馈。",
           "通过恢复入口重新读取并确认后，原挂起变更不自动重提，用户可选择重试或放弃。"]
    row["acceptance_criteria"] = list(old)
    clause = "预约成功后显示确认记录。"
    task.issues = [PriorIssue(
        issue_id="RV-1", severity="blocking", target_item=row["id"],
        description=f"读回结果未区分。 当前稿原文「{row['text']}」", closure_condition="明确读回分支",
        owner_role="product", treatment="补充四路分支", verification="验收条文：" + clause,
        source_seqs=[1], closure_source_seqs=[1])]
    prompt = build_messages(task)
    constraints = json.loads(prompt[-1]["content"])["_task_constraints"]
    assert constraints["retain_criteria"] == {row["id"]: old}
    assert "删除与之冲突的旧条文" not in prompt[0]["content"]
    assert "retain_criteria" in prompt[0]["content"]
    task.revision_focus = []
    full = build_messages(task)
    assert "删除与之冲突的旧条文" not in full[0]["content"]
    assert "retain_criteria" in full[0]["content"]
    task.revision_focus = [row["id"]]

    kept = dict(text="补充验收", requirements=[dict(id=row["id"], source_seqs=[1],
                 acceptance_criteria=old + [clause])])
    assert validate_output(task, json.dumps(kept)).content["requirements"][0]["acceptance_criteria"] == old + [clause]
    dropped = dict(text="补充验收", requirements=[dict(id=row["id"], source_seqs=[1],
                   acceptance_criteria=old[:2] + [clause])])
    with pytest.raises(ValueError, match="当前稿原文") as error:
        validate_output(task, json.dumps(dropped))
    assert old[2] in str(error.value)
    feedback = json.loads(retry_messages(prompt, str(error.value), kind="draft")[-1]["content"])
    assert "逐字保留" in feedback["format_instruction"] and "不得合并" in feedback["format_instruction"]

    task.issues[0].description = f"该条需改写。 当前稿原文「{old[0]}」"
    constraints = json.loads(build_messages(task)[-1]["content"])["_task_constraints"]
    assert constraints["retain_criteria"] == {row["id"]: old[1:]}
    replaced = dict(text="补充验收", requirements=[dict(id=row["id"], source_seqs=[1],
                   acceptance_criteria=[clause] + old[1:])])
    assert validate_output(task, json.dumps(replaced)).content["requirements"][0]["acceptance_criteria"] == [clause] + old[1:]


def test_s1_unobservable_must_criterion_is_caught_before_freeze():
    from backend.roles.contracts import validate_output
    task, _, wire = _inline_candidate()
    task.scribe_contract = 1
    row = wire["requirements"][0]
    from backend.roles.scribe_wire import wire_messages
    prompt = wire_messages(task, "initial", None)[0]["content"]
    assert "development_constraints 仅填写用户" in prompt
    assert "交付 Web 应用。" in prompt and "仅指定 Web 平台" in prompt
    row.update(priority="must", acceptance_criteria=["用户点击按钮。"])
    with pytest.raises(ValueError, match="缺少可观察验收"):
        validate_output(task, json.dumps(wire))
    row["acceptance_criteria"] = ["服务重启后已成功的预约仍在。"]
    validate_output(task, json.dumps(wire))
    row["acceptance_criteria"] = ["服务重启后，数据库中已提交的预约记录依然存在且未被丢失。"]
    validate_output(task, json.dumps(wire))
    del wire["acceptance_criteria"]
    with pytest.raises(ValueError, match="缺少 acceptance_criteria"):
        validate_output(task, json.dumps(wire))


def test_initial_discussion_blocker_prompt_does_not_refer_to_unassigned_revision_targets():
    from backend.roles.contracts import PriorIssue
    task, _, _ = _inline_candidate()
    task.scribe_contract = 1
    task.issues = [PriorIssue(issue_id="i1", severity="blocking", target_item="background",
                              description="时段冲突", closure_condition="同一时段不可重复预约", owner_role="architect",
                              treatment="拒绝第二个请求", verification="验收条文：冲突返回占用提示。",
                              source_seqs=[1], closure_source_seqs=[1])]
    prompt = build_messages(task)
    assert "首次成稿前" in prompt[0]["content"] and "_task_constraints.repair_plan" not in prompt[0]["content"]
    assert json.loads(prompt[1]["content"])["issues"][0]["closure_source_seqs"] == [1]


def test_answered_advice_keeps_initial_wire_and_evidence_without_becoming_a_mandatory_patch():
    from backend.roles.contracts import PriorIssue, validate_output
    from backend.roles.scribe_wire import narrow_mode

    task, full, inline = _inline_candidate()
    task.scribe_contract = 1
    advice = PriorIssue(issue_id="I-1", severity="advisory", target_item="background", description="操作提示",
                        closure_condition="明确反馈", owner_role="designer", treatment="给出反馈",
                        source_seqs=[1], closure_source_seqs=[1])
    task.issues = [advice]
    assert narrow_mode(task) == "initial"
    prompt = json.loads(build_messages(task)[1]["content"])
    assert prompt["issues"][0]["treatment"] == advice.treatment
    assert validate_output(task, json.dumps(inline)).source_map
    task.issues = [advice.model_copy(update={"severity": "blocking"})]
    assert narrow_mode(task) is None
    full["content"]["requirements"][0].update(priority="must", acceptance_criteria=["点击按钮。"])
    with pytest.raises(ValueError, match="缺少可观察验收"):
        validate_output(task, json.dumps(full))


def test_short_s1_budget_scales_with_real_work_and_retries_timeout_with_original_evidence():
    from backend.roles.contracts import PriorIssue

    task, _, inline = _inline_candidate()
    provider = DeepSeekProvider(api_key="fixture", model="deepseek-flash", max_tokens=8192)
    assert provider.output_budget(task) == 8192
    task.scribe_contract = 1
    assert provider.output_budget(task) == 4096
    large = _candidate(7)[0].model_copy(update={"scribe_contract": 1})
    assert provider.output_budget(large) == 8192
    blocked = task.model_copy(update={"issues": [PriorIssue(
        issue_id="i", target_item="background", owner_role="architect", severity="blocking",
        description="冲突", closure_condition="仅一人成功", treatment="互斥写入", source_seqs=[1])]})
    assert provider.output_budget(blocked) == 8192
    fake = WholeProvider(ProviderError("timeout", True), json.dumps(inline))
    result = asyncio.run(RoleRunner("s", fake, mode="real").run(task))
    assert result.output and [item.error for item in result.attempts] == ["timeout", None]
    assert fake.prompts[1][:-1] == fake.prompts[0]
    assert "超时" in json.loads(fake.prompts[1][-1]["content"])["format_instruction"]


@pytest.mark.parametrize("kind", ["statement", "challenge", "response"])
def test_short_s1_turn_cannot_spend_whole_candidate_budget_on_a_single_opinion(kind):
    task = _candidate()[0].model_copy(update={"scribe_contract": 1, "kind": kind})
    provider = DeepSeekProvider(api_key="fixture", model="deepseek-flash", max_tokens=8192)
    assert provider.output_budget(task) == 2048
    assert provider.output_budget(task.model_copy(update={"scribe_contract": 0})) == 8192
    assert DeepSeekProvider(api_key="test", model="deepseek-flash", max_tokens=768).output_budget(task) == 768


def test_first_draft_requires_one_joint_witness_per_answered_blocker_or_an_explicit_dispute():
    from backend.roles.contracts import PriorIssue
    task, full, _ = _inline_candidate()
    task.scribe_contract = 1
    clause = "冲突时拒绝第二个请求。"
    task.messages.append(SourceMessage(session_id="s", seq=2, input_version=1, role="architect", text=clause))
    task.issues = [PriorIssue(issue_id="check", severity="blocking", target_item="background", description="时段冲突",
        closure_condition="不可重复预约", owner_role="architect", treatment="第二人被拒绝",
        verification="验收条文：" + clause, source_seqs=[1, 2], closure_source_seqs=[2])]
    full["source_seqs"] = [1, 2]
    first = full["content"]["requirements"][0]
    first["acceptance_criteria"].append(clause)
    with pytest.raises(ValueError, match="check→首稿验收"):
        validate_output(task, json.dumps(full))
    full["source_map"][first["id"]].append(2)
    assert validate_output(task, json.dumps(full))
    first["acceptance_criteria"].pop()
    with pytest.raises(ValueError, match="check→首稿验收"):
        validate_output(task, json.dumps(full))
    full["disagreements"].append("check：现有规则冲突，需要确认。")
    assert validate_output(task, json.dumps(full))


@pytest.mark.parametrize("diagnostic", ["requirements 数组下标 2 缺少可观察验收。", "scribe/initial oneOf at requirements/0"])
def test_initial_criterion_repair_retains_module_and_source_instructions(diagnostic):
    from backend.roles.prompt_builder import retry_messages
    feedback = json.loads(retry_messages([], diagnostic, kind="draft")[-1]["content"])
    assert all(label in feedback["format_instruction"] for label in ("module_ids", "scope=global", "source_seqs"))
    assert "顶层 acceptance_criteria" in feedback["format_instruction"]


def test_initial_format_rule_is_cited_as_data_and_examples_cannot_replace_it():
    from backend.roles.prompt_builder import retry_messages
    from discussion_orchestration.candidate_scope import explicit_input_format

    source = "只接受 -60 至 40 的整数，格式为可选半角负号和1至2位半角数字，允许前导零，不去空格"
    task, _, wire = _inline_candidate()
    task.scribe_contract = 1
    text = task.user_input + source + "。验收：输入 03 显示 3。验收：断网可用。"
    task.messages = [SourceMessage(session_id="s", seq=1, input_version=1, role="user", text=text)]
    msg = build_messages(task)
    assert source not in msg[0]["content"]
    assert json.loads(msg[1]["content"])["_task_constraints"]["input_format_source"] == source
    assert json.loads(msg[1]["content"])["_task_constraints"]["input_acceptance_sources"] == ["输入 03 显示 3", "断网可用"]
    row = wire["requirements"][0]
    row.update(text="校验数字范围和格式。", acceptance_criteria=["输入 03 显示 3。"])
    wire["background"] = text
    with pytest.raises(ValueError, match="输入格式限定丢失") as error:
        validate_output(task, json.dumps(wire))
    retry = retry_messages(msg, str(error.value), kind="draft")
    assert "input_format_source" in retry[-1]["content"] and retry[:-1] == msg
    for changed in ("12至2位", "1至20位", "1至3位"):
        row["text"] = source.replace("1至2位", changed)
        with pytest.raises(ValueError, match="输入格式限定丢失"):
            validate_output(task, json.dumps(wire))
    row["text"] = source.replace("1至2位", "1 至 2 位")
    assert validate_output(task, json.dumps(wire))
    assert not explicit_input_format({1: text, 2: "改为任意字符串。"})
    assert not explicit_input_format({1: text + "改为允许前导空格。"})
    assert not explicit_input_format({1: "保留输入中的全部空格。"})


def test_verbatim_format_reference_is_scoped_and_does_not_replace_untrusted_prose():
    task, _, wire = _inline_candidate()
    task.scribe_contract = 1
    row = wire["requirements"][0]
    row["text"] = "@input_format"
    with pytest.raises(ValueError, match="@input_format"):
        validate_output(task, json.dumps(wire))
    source = "点击时只接受整数，格式为可选半角负号和1至4位半角数字，允许前导零，不去空格。"
    task.messages[0] = task.messages[0].model_copy(update={"text": task.user_input + source})
    prompt = build_messages(task)
    assert "@input_format" in prompt[0]["content"] and source not in prompt[0]["content"]
    result = validate_output(task, json.dumps(wire))
    assert result.content["requirements"][0]["text"] == source
    assert row["text"] == "@input_format"
    assert result.source_map[result.content["requirements"][0]["id"]] == [1]
    for bad in ("允许空格 @input_format", "@input_format 允许空格"):
        row["text"] = bad
        with pytest.raises(ValueError, match="@input_format"):
            validate_output(task, json.dumps(wire))
    row["text"] = "@input_format"
    row["acceptance_criteria"].append("@input_format")
    with pytest.raises(ValueError, match="@input_format"):
        validate_output(task, json.dumps(wire))
    row["acceptance_criteria"].pop()
    row["source_seqs"] = [77]
    with pytest.raises(ValueError):
        validate_output(task, json.dumps(wire))
    row["source_seqs"] = [1]
    row["acceptance_criteria"].append("输入 ' 6' 校验通过。")
    with pytest.raises(ValueError, match="含空格无效"):
        validate_output(task, json.dumps(wire))
