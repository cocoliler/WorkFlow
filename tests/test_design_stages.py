import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

import pytest

from backend.roles.contracts import RoleRequest, SourceMessage, build_messages, validate_output
from backend.roles.design_stages import DesignStages
from backend.roles.provider import Completion, ProviderError


class Checkpoints:
    def __init__(self):
        self.records = {}

    def read_adaptive_draft(self, session, task, key):
        return deepcopy(self.records.get((session, task, key)))

    def write_adaptive_draft(self, session, task, revision, key, owner, state, *, status):
        assert revision == 1 and owner == "lease" and status == "discussing"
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
