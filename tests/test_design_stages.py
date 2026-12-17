import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.discussions.project_design import review_context
from backend.roles.contracts import RoleRequest, SourceMessage, build_messages, validate_output
from backend.roles.design_stages import DesignStages, PageFormatError, REQUIREMENTS_SCHEMA, _requirement_page
from backend.roles.provider import Completion, ProviderError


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


class BrokenWholeDraft:
    model = "fixture"

    def __init__(self):
        path = Path(__file__).resolve().parents[1] / "spec_handoff/samples/campus-meeting.spec.json"
        self.spec = json.loads(path.read_text(encoding="utf-8"))
        self.calls = Counter()
        self.repair = False

    async def complete(self, request, messages):
        self.calls["whole"] += 1
        return Completion('{"text":"规格不完整","content":{}}')

    async def complete_section(self, request, messages, budget):
        data = json.loads(messages[1]["content"])
        if "scope" not in data:
            self.calls["foundation"] += 1
            return Completion(json.dumps({"text": "候选规格", "source_seqs": [1],
                "content": {key: value for key, value in self.spec.items() if key != "requirements"}}))
        second = bool(data["covered"])
        self.calls["second" if second else "first"] += 1
        for field in ("goals", "technical_constraints", "delivery_requirements", "acceptance_criteria"):
            assert data["global_specification"][field] == self.spec[field]
        if second and not self.repair:
            raise ProviderError("output_truncated")
        requirements = self.spec["requirements"][1:] if second else self.spec["requirements"][:1]
        return Completion(json.dumps({"requirements": requirements,
            "source_map": {item["id"]: [1] for item in requirements}, "more": not second}))


def test_invalid_foundation_notes_retry_before_checkpoint():
    class InvalidNote(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            result = await super().complete_section(request, messages, budget)
            body = json.loads(result.content)
            if "content" in body and self.calls["foundation"] == 1:
                return Completion(json.dumps({**body, "risks": [{"unknown": "bad"}]}))
            return result

    provider = InvalidNote()
    provider.repair = True
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="write", session_id="room",
                          input_version=1, topic_id="T1", user_input="预约", messages=[
                              SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="预约")])
    result = asyncio.run(DesignStages(provider, Checkpoints(), "lease").complete(request, build_messages(request)))
    assert validate_output(request, result.content).risks == []
    assert provider.calls["foundation"] == 2
    assert provider.calls["first"] == 1


def test_single_module_fallback_writes_one_requirement_set():
    provider = BrokenWholeDraft()
    provider.repair = True
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="write", session_id="room",
        input_version=1, topic_id="T1", user_input="会议室预约", messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="会议室预约")],
        working_review={"draft_id": "base", "revision": 1, "product_name": "会议室预约", "topic_refs": [],
                        "goals": [], "constraints": [], "assumptions": [],
                        "entries": [{"target_id": "booking", "section": "modules",
                                     "content": {"id": "booking", "name": "预约", "source_seqs": [1]}}]})
    result = asyncio.run(DesignStages(provider, Checkpoints(), "lease").complete(request, build_messages(request)))
    output = validate_output(request, result.content)
    assert provider.calls["first"] == 1
    assert len(output.content["requirements"]) == len(provider.spec["requirements"])
    assert set(output.requirement_scopes) == set(output.source_map)
    assert all(scope.module_ids == ("booking",) for scope in output.requirement_scopes.values())


def test_malformed_whole_then_truncated_shard_resumes_only_unfinished_unit():
    provider, repo = BrokenWholeDraft(), Checkpoints()
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="write", session_id="room",
                          input_version=1, topic_id="T1", user_input="会议室预约", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="会议室预约"),
    ])
    messages = build_messages(request)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert caught.value.code == "output_truncated"
    assert provider.calls == {"whole": 1, "foundation": 1, "first": 1, "second": 2}
    provider.repair = True
    completion = asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    output = validate_output(request, completion.content)
    assert len(output.content["requirements"]) == len(provider.spec["requirements"])
    assert len(set(output.source_map)) == len(provider.spec["requirements"])
    assert provider.calls == {"whole": 1, "foundation": 1, "first": 1, "second": 3}
    assert asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages)).content == completion.content


def test_large_candidate_is_assembled_from_bounded_pages():
    class LargeFixture(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" not in data:
                return await super().complete_section(request, messages, budget)
            self.calls["page"] += 1
            assert budget <= 4800
            offset = len(data["covered"])
            template = self.spec["requirements"][0]
            items = [{**template, "id": f"FR-{n}", "text": f"保留第 {n} 项预订审核记录。"}
                     for n in range(offset + 1, min(offset + 10, 100) + 1)]
            return Completion(json.dumps({"requirements": items, "source_map": {item["id"]: [1] for item in items},
                                          "more": offset + len(items) < 100}))

    provider = LargeFixture()
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="large", session_id="room",
                          input_version=1, topic_id="T1", user_input="归档需求", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="归档已经审核的预订记录。"),
    ])
    output = asyncio.run(DesignStages(provider, Checkpoints(), "lease").complete(request, build_messages(request)))
    candidate = validate_output(request, output.content)
    assert len(candidate.content["requirements"]) == len(candidate.source_map) == 100
    assert provider.calls["page"] == 10


def test_candidate_foundation_recovers_layout_without_resending_the_checkpoint():
    class LayoutFixture(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            response = await super().complete_section(request, messages, budget)
            if "scope" not in json.loads(messages[1]["content"]):
                return Completion(response.content.replace(', "source_seqs"', '\n "source_seqs"', 1))
            return response

    provider, repo = LayoutFixture(), Checkpoints()
    provider.repair = True
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="layout", session_id="room",
                          input_version=1, topic_id="T1", user_input="会议室预约", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="会议室预约"),
    ])
    output = asyncio.run(DesignStages(provider, repo, "lease").complete(request, build_messages(request)))
    candidate = validate_output(request, output.content)
    assert candidate.source_seqs == [1]
    assert provider.calls == {"whole": 1, "foundation": 1, "first": 1, "second": 1}


def test_candidate_keeps_tentative_defaults_out_of_confirmed_assumptions():
    class EvidenceFixture(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" not in data:
                assert [(entry["seq"], entry["role"]) for entry in data["evidence"]] == [(1, "user"), (2, "host")]
                assert "confirmed_assumptions 仅记录用户明确确认" in messages[0]["content"]
                assert "暂定默认" in messages[0]["content"] and "supplemental_text" in messages[0]["content"]
            return await super().complete_section(request, messages, budget)

    provider = EvidenceFixture()
    provider.repair = True
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="assumptions", session_id="room",
                          input_version=1, topic_id="T1", user_input="预约失败只显示错误",
                          protected_source_seqs=[2], messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="预约失败只显示错误。"),
        SourceMessage(session_id="room", input_version=1, seq=2, role="host", text="暂定默认保留上一页。"),
    ])
    messages = build_messages(request)
    assert "confirmed_assumptions 仅记录用户明确确认" in messages[0]["content"]
    result = asyncio.run(DesignStages(provider, Checkpoints(), "lease").complete(request, messages))
    assert validate_output(request, result.content).content["confirmed_assumptions"] == provider.spec["confirmed_assumptions"]


def test_segmented_candidate_preserves_full_user_evidence_and_rejects_unsent_citations():
    class ScopedFixture(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            assert data["evidence"][0]["text"].endswith("禁止向外部发送预约记录。")
            assert {message["seq"] for message in data["evidence"]} == {1}
            response = await super().complete_section(request, messages, budget)
            if "scope" not in data:
                invalid = json.loads(response.content)
                invalid["source_seqs"] = [2]
                return Completion(json.dumps(invalid))
            return response

    provider = ScopedFixture()
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="scope", session_id="room",
                          input_version=1, topic_id="T1", user_input="核对预约设计", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user",
                      text="保留预约背景。" * 300 + "禁止向外部发送预约记录。"),
        SourceMessage(session_id="room", input_version=1, seq=2, role="architect", text="额外历史发言。"),
    ])
    with pytest.raises(ProviderError) as caught:
        asyncio.run(DesignStages(provider, Checkpoints(), "lease").complete(request, build_messages(request)))
    assert caught.value.code == "invalid_output"
    assert "source_seqs outside the task snapshot" in caught.value.diagnostic


def test_segmented_review_resumes_only_missing_module_with_full_frozen_evidence():
    spec = BrokenWholeDraft().spec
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


def test_section_encoding_losing_evidence_blocks_transport_and_resumes(monkeypatch):
    from backend.roles import design_stages

    provider, repo = BrokenWholeDraft(), Checkpoints()
    provider.repair = True
    task = RoleRequest(role="scribe", kind="draft", logical_task_id="write", session_id="room",
                       input_version=1, topic_id="T1", user_input="会议室预约", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="仅保留本地会议预约记录"),
    ])
    stage = DesignStages(provider, repo, "lease")
    prompt = build_messages(task)
    encode = design_stages._json

    def omit_evidence(data):
        if isinstance(data, dict) and data.get("scope") == "global" and data["covered"]:
            data = {**data, "evidence": []}
        return encode(data)

    with monkeypatch.context() as fault:
        fault.setattr(design_stages, "_json", omit_evidence)
        with pytest.raises(ProviderError, match="context_evidence_missing"):
            asyncio.run(stage.complete(task, prompt))
    assert provider.calls == {"whole": 1, "foundation": 1, "first": 1}
    assert asyncio.run(stage.complete(task, prompt)).content
    assert provider.calls == {"whole": 1, "foundation": 1, "first": 1, "second": 1}


def test_requirement_page_retries_missing_pagination_status():
    class MissingPagination(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            response = await super().complete_section(request, messages, budget)
            data = json.loads(response.content)
            if "requirements" in data and data["more"] and self.calls["first"] == 1:
                del data["more"]
            return Completion(json.dumps(data))

    provider = MissingPagination()
    provider.repair = True
    task = RoleRequest(role="scribe", kind="draft", logical_task_id="write", session_id="room",
                       input_version=1, topic_id="T1", user_input="会议室预约", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="仅保留本地会议预约记录"),
    ])
    response = asyncio.run(DesignStages(provider, Checkpoints(), "lease").complete(task, build_messages(task)))
    assert len(validate_output(task, response.content).content["requirements"]) == len(provider.spec["requirements"])
    assert provider.calls["first"] == 2


def test_review_checks_public_targets_and_preserves_seventh_module():
    from backend.roles.prompt_builder import fit_role_prompt, ContextProblem

    spec = BrokenWholeDraft().spec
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


def test_revision_never_reuses_a_decision_id_by_page_position():
    from backend.roles.design_stages import decision_id
    prior = dict(id="ADR-old-1", topic="并发", conclusion="提交全序", module_ids=["booking"], requirement_ids=["r1"])
    current = dict(prior, topic="权限", conclusion="员工仅能撤销本人预约")
    assert decision_id(prior, [prior], "ADR-elsewhere-2") == "ADR-old-1"
    assert decision_id(current, [prior], "ADR-old-1") != "ADR-old-1"
    assert decision_id(dict(prior, requirement_ids=["r2"]), [prior], "ADR-old-1") != "ADR-old-1"


def test_topic_keeps_complete_evidence_once_and_preserves_related_flow():
    from backend.initial_drafts.collaboration import DraftEntry, WorkingDraftReview

    source = "不允许跨部门预约。" * 60
    module = {"id": "reserve", "name": "预约", "source_seqs": [1]}
    flow = {"id": "flow", "steps": [{"module_id": "reserve", "source_seqs": [2]}]}
    review = WorkingDraftReview(
        draft_id="initial", revision=1, product_name="预订", from_staged_outline=True,
        goals=(), constraints=(), assumptions=(), topic_refs=("reserve",), entries=(
            DraftEntry(target_id="reserve", section="modules", content=module),
            DraftEntry(target_id="flow", section="business_flows", content=flow),
        ))
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="candidate", session_id="room",
                          input_version=1, topic_id="T1", user_input=source, working_review=review, messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text=source),
        SourceMessage(session_id="room", input_version=1, seq=2, role="architect", text="部门由登录态确定。"),
    ])

    class Inspect(BrokenWholeDraft):
        async def complete(self, scoped, messages):
            data = json.loads(messages[1]["content"])
            body = json.loads(data["draft_excerpt"][0])
            assert [m["text"] for m in data["messages"]] == [source, "部门由登录态确定。"]
            assert data["protected_source_seqs"] == [1, 2]
            assert "evidence" not in body
            assert body["module"] == module and body["related_design"] == [flow]
            raise RuntimeError("request inspected")

    with pytest.raises(RuntimeError, match="request inspected"):
        asyncio.run(DesignStages(Inspect(), Checkpoints(), "lease").complete(request, build_messages(request)))


def test_incremental_review_matches_full_blockers_and_dependency_coverage():
    spec = BrokenWholeDraft().spec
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


@pytest.mark.parametrize("failure", ["source_map", "status", "module_ids", "requirement_ids"])
def test_counter_retry_only_regenerates_failed_page_and_checks_sources(failure):
    modules = ["mod-ui", "mod-counter-core", "mod-persistence"]
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="counter", session_id="room",
        input_version=1, topic_id="T1", user_input="计数器", messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="点击加一。")],
        working_review={"draft_id": "base", "revision": 1, "product_name": "计数器", "topic_refs": [],
                        "goals": [], "constraints": [], "assumptions": [],
                        "entries": [{"target_id": mid, "section": "modules",
                                     "content": {"id": mid, "name": mid, "source_seqs": [1]}} for mid in modules]})

    class CounterModel(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" not in data:
                return await super().complete_section(request, messages, budget)
            mid = data.get("module", {}).get("id", "global")
            self.calls[mid] += 1
            if mid != "mod-counter-core":
                return Completion(json.dumps({"requirements": [], "source_map": {}, "more": False}))
            item = {**self.spec["requirements"][0], "id": "FR-1", "text": "点击加一。"}
            if self.calls[mid] <= 2:
                if failure == "source_map":
                    return Completion(json.dumps({"requirements": [item], "more": False}))
                assert data["valid_module_ids"] == sorted(modules)
                decision = {"id": "D1", "topic": "计数", "conclusion": "本机保存", "rationale": "离线",
                            "source_seqs": [1], failure: "accepted" if failure == "status" else ["missing"]}
                return Completion(json.dumps({"requirements": [item], "source_map": {"FR-1": [1]},
                                              "design_decisions": [decision], "more": False}))
            assert failure in data["上次校验反馈"]
            return Completion(json.dumps({"requirements": [{**item, "source_seqs": [1]}], "more": False}))

    provider, repo = CounterModel(), Checkpoints()
    messages = build_messages(request)
    with pytest.raises(ProviderError) as error:
        asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert len(next(iter(repo.records.values()))["units"]) == 4
    assert failure in error.value.diagnostic
    response = asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert list(validate_output(request, response.content).source_map.values()) == [[1]]
    assert provider.calls == {"whole": 1, "foundation": 1, "global": 1, "mod-ui": 1,
                              "mod-counter-core": 3, "mod-persistence": 1}


def test_requirement_page_contract():
    from jsonschema import Draft202012Validator
    schema = Draft202012Validator(json.loads(REQUIREMENTS_SCHEMA))
    item = BrokenWholeDraft().spec["requirements"][0]
    assert schema.schema["properties"]["design_decisions"]["items"]["properties"]["status"]["enum"] == [
        "proposed", "deferred"]
    schema.validate({"requirements": [], "source_map": {}, "more": False})
    schema.validate({"requirements": [item], "source_map": {item["id"]: [1]}, "more": True})
    assert not schema.is_valid({"requirements": [item] * 13, "source_map": {}, "more": True})
    assert not schema.is_valid({"requirements": [item]})
    assert _requirement_page('{"requirements": [], "more": false}')["source_map"] == {}


@pytest.mark.parametrize("payload, field", [
    ({"requirements": [], "source_map": {}}, "more"),
    ({"requirements": [], "more": True}, "more"),
    ({"requirements": [], "more": "false"}, "more"),
    ({"requirements": [{"id": "A"}] * 13}, "requirements"),
    ({"requirements": [{"id": "A"}], "source_map": {"A": [True]}}, "source_map"),
    ({"requirements": [{"id": "A", "source_seqs": [2]}], "source_map": {"A": [1]}}, "source_map"),
    ({"requirements": [], "source_map": {"A": [1]}}, "source_map"),
])
def test_page_errors_identify_field_without_dropping_evidence(payload, field):
    with pytest.raises(PageFormatError, match=field):
        _requirement_page(json.dumps(payload))


def test_global_review_rejects_changed_module_after_prompt_serialization():
    spec = BrokenWholeDraft().spec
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


@pytest.mark.parametrize("field", ["delivery_requirements", "acceptance_criteria"])
@pytest.mark.parametrize("code", ["discussion_budget_exhausted", "discussion_call_budget_exhausted"])
def test_global_limit_feedback_survives_budget_pause(field, code):
    class Interrupted(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" in data:
                return await super().complete_section(request, messages, budget)
            if self.calls["foundation"]:
                assert field in data["上次校验反馈"] and "120" in data["上次校验反馈"]
            if self.calls["foundation"] == 1:
                self.calls["foundation"] += 1
                raise ProviderError(code)
            response = await super().complete_section(request, messages, budget)
            if self.calls["foundation"] == 1:
                body = json.loads(response.content)
                body["content"][field] = ["长" * 121]
                return Completion(json.dumps(body))
            return response

    request = RoleRequest(role="scribe", kind="draft", logical_task_id="counter", session_id="room",
                          input_version=1, topic_id="T1", user_input="计数器", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="点击加一。")])
    provider, repo = Interrupted(), Checkpoints()
    provider.repair = True
    messages = build_messages(request)
    with pytest.raises(ProviderError, match=code):
        asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert provider.calls == {"whole": 1, "foundation": 2}
    result = asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert validate_output(request, result.content).content[field] == provider.spec[field]
    assert provider.calls["foundation"] == 3
    assert not next(iter(repo.records.values()))["page_feedback"]


def test_parallel_budget_denial_stops_queued_pages_and_preserves_invalid_id_feedback():
    modules = ["ui", "core", "storage"]
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="revision", session_id="room",
        input_version=1, topic_id="T1", user_input="计数器", previous_requirement_ids=["FR-1"], messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="点击加一。")],
        working_review={"draft_id": "base", "revision": 1, "product_name": "计数器", "topic_refs": [],
                        "goals": [], "constraints": [], "assumptions": [],
                        "entries": [{"target_id": mid, "section": "modules",
                                     "content": {"id": mid, "name": mid, "source_seqs": [1]}} for mid in modules]})

    class Limited(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" not in data:
                return await super().complete_section(request, messages, budget)
            mid = data.get("module", {}).get("id", "global")
            self.calls[mid] += 1
            if mid == "core" and not self.repair:
                raise ProviderError("discussion_call_budget_exhausted")
            if mid == "global" or mid == "ui" and not self.repair:
                item = {**self.spec["requirements"][0], "id": "FR-1"}
                return Completion(json.dumps({"requirements": [item], "source_map": {"FR-1": [1]}, "more": False}))
            if mid == "ui":
                assert "旧需求 ID" in data["上次校验反馈"]
            return Completion(json.dumps({"requirements": [], "source_map": {}, "more": False}))

    provider, repo = Limited(), Checkpoints()
    messages = build_messages(request)
    with pytest.raises(ProviderError, match="discussion_call_budget_exhausted"):
        asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert provider.calls == {"whole": 1, "foundation": 1, "global": 1, "ui": 2, "core": 1}
    provider.repair = True
    completion = asyncio.run(DesignStages(provider, repo, "lease").complete(request, messages))
    assert validate_output(request, completion.content).source_map == {"FR-1": [1]}
    assert provider.calls["global"] == provider.calls["storage"] == 1


@pytest.mark.parametrize("failure", ["omitted", "replayed", "wrong_batch", "no_progress"])
def test_counter_revision_resumes_pending_ids_without_reusing_old_slots(failure):
    mid = "mod-counter-core"
    ids = [f"REQ-fa4d085c483a-{i}" for i in range(1, 10)]
    spec = BrokenWholeDraft().spec
    rows = [{**spec["requirements"][0], "id": rid, "text": f"计数行为 {i}"} for i, rid in enumerate(ids)]
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="revise", session_id="room",
        input_version=1, topic_id="T1", user_input="计数器", messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="点击加一。")],
        working_review={"draft_id": "base", "revision": 1, "product_name": "计数器", "topic_refs": [],
                        "goals": [], "constraints": [], "assumptions": [],
                        "entries": [{"target_id": mid, "section": "modules",
                                     "content": {"id": mid, "name": mid, "source_seqs": [1]}}]},
        draft={"id": "prior", "session_id": "room", "input_version": 1, "revision": 1,
               "content": {**spec, "requirements": rows}, "source_map": {rid: [1] for rid in ids},
               "design_context": {"requirement_scopes": {rid: {"module_ids": [mid]} for rid in ids}}})

    class Revision(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" not in data:
                return await super().complete_section(request, messages, budget)
            pending = [item["id"] for item in data["previous"]]
            self.calls[tuple(pending)] += 1
            more, changes = False, []
            if data["scope"] == "global":
                items = []
            elif pending == ids[:8]:
                # A new requirement occupies an old slot. Explicitly replace the first old ID.
                items = [{**rows[0], "id": "NEW-1", "text": "新增计数规则"}, *rows[1:5]]
                changes = [{"previous_id": ids[0], "replacement_ids": ["NEW-1"], "reason": "替换首项"}]
                more = True
            elif pending == ids[5:8]:
                items = rows[5:8]
                if not self.repair:
                    more = failure == "no_progress"
                    items = {"omitted": items[:-1], "replayed": [rows[1]], "wrong_batch": [rows[8]],
                             "no_progress": [{**rows[0], "id": "NEW-2"}]}[failure]
                elif failure == "omitted":
                    assert ids[7] in data["上次校验反馈"]
            else:
                assert pending == ids[8:]
                items = rows[8:]
            return Completion(json.dumps({"requirements": items, "requirement_changes": changes,
                "source_map": {item["id"]: [1] for item in items}, "more": more}))

    model, repo = Revision(), Checkpoints()
    messages = build_messages(request)
    with pytest.raises(ProviderError, match="invalid_output"):
        asyncio.run(DesignStages(model, repo, "lease").complete(request, messages))
    model.repair = True
    response = asyncio.run(DesignStages(model, repo, "lease").complete(request, messages))
    candidate = validate_output(request, response.content)
    new_id, = set(candidate.source_map) - set(ids)
    assert set(candidate.source_map) == {new_id, *ids[1:]}
    assert candidate.requirement_changes[0].replacement_ids == [new_id]
    assert candidate.source_map[new_id] == [1]
    assert model.calls[tuple(ids[:8])] == model.calls[tuple(ids[8:])] == 1
    assert model.calls[tuple(ids[5:8])] == 3


def test_first_draft_shares_written_behaviors_and_compacts_before_checkpoint():
    modules = ["ui", "storage"]
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="first", session_id="room",
        input_version=1, topic_id="T1", user_input="离线保存", messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="离线保存")],
        working_review={"draft_id": "base", "revision": 1, "product_name": "记录", "topic_refs": [],
                        "goals": [], "constraints": [], "assumptions": [],
                        "entries": [{"target_id": mid, "section": "modules",
                                     "content": {"id": mid, "name": mid, "source_seqs": [1]}} for mid in modules]})

    class RepeatingWriter(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if "scope" not in data:
                result = json.loads((await super().complete_section(request, messages, budget)).content)
                result["ownership"] = [{"behavior": "保存", "owner": "ui"}]
                return Completion(json.dumps(result))
            assert data["ownership"] == {"保存": "ui"}
            if data["scope"] == "global":
                return Completion(json.dumps({"requirements": [], "source_map": {}, "more": False}))
            mid = data["module"]["id"]
            if mid == "storage":
                assert data["written"] == [["ui", "断网时保存记录"]]
            item = {**self.spec["requirements"][0], "id": "NEW-1",
                    "text": "断网时保存记录" if mid == "ui" else "离线时保存记录。",
                    "acceptance_criteria": ["刷新后可见" if mid == "ui" else "重启后可见"]}
            return Completion(json.dumps({"requirements": [item], "source_map": {"NEW-1": [1]}, "more": False}))

    repo = Checkpoints()
    result = asyncio.run(DesignStages(RepeatingWriter(), repo, "lease").complete(request, build_messages(request)))
    candidate = json.loads(result.content)
    item, = candidate["content"]["requirements"]
    assert candidate["requirement_scopes"][item["id"]]["module_ids"] == modules
    assert item["acceptance_criteria"] == ["刷新后可见", "重启后可见"]
    assert next(iter(repo.records.values()))["units"]["final"] == candidate


def test_module_reuses_open_issue_and_keeps_blocker_when_global_marks_closed():
    spec = BrokenWholeDraft().spec
    prior = dict(issue_id="prior", target_item="M", severity="blocking", description="离线保存失败",
                 owner_role="architect", closure_condition="刷新后保留记录", source_seqs=[1])
    module = {"id": "M", "name": "存储", "source_seqs": [1]}
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="离线保存", issues=[prior], messages=[
            SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="断网保存")],
        draft={"id": "draft-1", "session_id": "room", "input_version": 1, "revision": 1,
               "content": spec, "source_map": {row["id"]: [1] for row in spec["requirements"]},
               "design_context": {"module_index": [module], "module_details": [module]}})

    class Provider:
        model = "fixture"

        async def complete(self, task, messages):
            local = task.logical_task_id.endswith(":M")
            if local:
                context = json.loads(messages[1]["content"])["draft"]["design_context"]
                assert context["tracked_obligations"][0][0] == "prior"
            finding = {**prior, "status": "open" if local else "closed",
                       "closure_condition": "刷新后仍可读回" if local else prior["closure_condition"]}
            return Completion(json.dumps(dict(draft_id="draft-1", verdict="REVISE" if local else "PASS",
                text="独立复核", questions=[], findings=[finding], source_seqs=[1])))

    result = asyncio.run(DesignStages(Provider(), Checkpoints(), "lease").complete(request, build_messages(request)))
    output = validate_output(request, result.content)
    finding, = output.findings
    assert (output.verdict, finding.issue_id, finding.status) == ("REVISE", "prior", "open")
    assert finding.closure_condition == prior["closure_condition"]
    assert output.module_reviews["M"].finding_ids == ["prior"]


def test_page_accepts_only_identical_duplicate_keys_and_rejects_repeated_ids():
    raw = '{"requirements":[{"id":"R"}],"source_map":{"R":[1],"R":[1]},"more":false,"more":false}'
    assert _requirement_page(raw)["source_map"] == {"R": [1]}
    for conflict in (raw.replace('[1],"R":[1]', '[1],"R":[2]'),
                     raw.replace('[1],"R":[1]', '[1],"R":[true]'),
                     raw.replace('false,"more":false', 'false,"more":true')):
        with pytest.raises(PageFormatError, match="同名字段"):
            _requirement_page(conflict)
    with pytest.raises(PageFormatError, match="ID 重复"):
        _requirement_page(raw.replace('{"id":"R"}', '{"id":"R"},{"id":"R"}'))


def test_conflicting_page_retains_feedback_across_restart_and_only_retries_that_page():
    class Conflict(BrokenWholeDraft):
        async def complete_section(self, request, messages, budget):
            data = json.loads(messages[1]["content"])
            if not data.get("covered"):
                return await super().complete_section(request, messages, budget)
            if data["上次校验反馈"]:
                assert "同名字段" in data["上次校验反馈"]
            if not self.repair:
                return Completion('{"requirements":[],"source_map":{},"more":false,"more":true}')
            assert "同名字段" in data["上次校验反馈"]
            return await super().complete_section(request, messages, budget)

    model, repo = Conflict(), Checkpoints()
    request = RoleRequest(role="scribe", kind="draft", logical_task_id="resume-page", session_id="room",
                          input_version=1, topic_id="T1", user_input="预约", messages=[
        SourceMessage(session_id="room", input_version=1, seq=1, role="user", text="预订会议室。")])
    messages = build_messages(request)
    with pytest.raises(ProviderError, match="invalid_output"):
        asyncio.run(DesignStages(model, repo, "lease").complete(request, messages))
    checkpoint = next(iter(repo.records.values()))
    assert checkpoint["status"] == "paused"
    assert "requirements:global:0:1" in checkpoint["page_feedback"]
    model.repair = True
    result = asyncio.run(DesignStages(model, repo, "lease").complete(request, messages))
    assert len(validate_output(request, result.content).source_map) == len(model.spec["requirements"])
    assert model.calls["first"] == model.calls["foundation"] == 1
    assert not next(iter(repo.records.values()))["page_feedback"]


def test_review_delta_only_carries_explicitly_open_issues_and_requires_closure_proof():
    from backend.roles.design_stages import expand_review_delta
    from backend.roles.contracts import RoleRuleError

    spec = BrokenWholeDraft().spec
    target = spec["requirements"][0]["id"]
    issues = [dict(issue_id=f"old-{i}", target_item=target, severity="blocking",
                   description="未实现", closure_condition=f"关闭条件 {i}", source_seqs=[1],
                   closure_source_seqs=[2], owner_role="architect") for i in range(2)]
    request = RoleRequest(role="reviewer", kind="review", logical_task_id="review", session_id="room",
        input_version=1, topic_id="T1", user_input="预约", issues=issues, messages=[
            SourceMessage(session_id="room", input_version=1, seq=seq, role="user", text="预约") for seq in [1, 2]],
        draft={"id": "d", "session_id": "room", "input_version": 1, "revision": 1,
               "content": spec, "source_map": {row["id"]: [1, 2] for row in spec["requirements"]}})
    result = dict(draft_id="d", verdict="REVISE", text="独立评审", source_seqs=[1], questions=[],
                  new_findings=[], unchanged_open=["R1"],
                  reassessments=[dict(issue_id="R2", status="closed", description="已核对", source_seqs=[2])])
    def check(data):
        return validate_output(request, expand_review_delta(request, json.dumps(data)))
    assert {item.issue_id: item.status for item in check(result).findings} == {"old-0": "open", "old-1": "closed"}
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

    modules = [{"id": "ui"}, {"id": "storage"}]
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
    assert modules[0] == {"id": "ui"}
    issue = SimpleNamespace(response=SimpleNamespace(source_seqs=[1], treatment="写入", verification="提示"),
                            response_seq=8, source_seqs=[1], closure_condition="不误报成功")
    assert implemented_blocker_targets(draft, issue)["ui"] == {8}
