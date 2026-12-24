"""Redacted role snapshots. Do not count the manually recovered run as automatic."""
import json
from pathlib import Path

import pytest

from discussion_orchestration.review_validation import contains_criterion, requested_criterion
from spec_handoff.draft import DraftSpec
from spec_handoff.numeric_examples import numeric_findings

CASE = json.loads(Path(__file__).with_name("fixtures").joinpath("s1_shipping.json").read_text("utf-8"))
VERSIONS = CASE["revisions"]


def test_shipping_reference_and_counterexamples():
    assert len(VERSIONS) == 6
    assert all(len(row["requirements"]) == 1 for row in VERSIONS.values())
    with pytest.raises(json.JSONDecodeError):
        json.loads(VERSIONS["1"]["acceptance_criteria"][1].split("返回 ")[-1])
    assert json.loads(VERSIONS["2"]["acceptance_criteria"][1].split("返回 ")[-1]) == {
        "state": {}, "result": {"fee": 12}
    }
    assert not list(numeric_findings(DraftSpec.parse(VERSIONS["6"])))
    clause = requested_criterion(CASE["verification"])
    assert contains_criterion([clause], clause)
    assert not contains_criterion(VERSIONS["3"]["acceptance_criteria"], clause)
    # Baseline a062d18 also rejects v4 even though all six clauses are present.
    assert not contains_criterion(VERSIONS["4"]["acceptance_criteria"], clause)


@pytest.mark.parametrize("left,right", [
    ("限 10 人", "限 20 人"), ("只允许本人查看", "所有人可以查看"), ("保留记录", "不保留记录"),
])
def test_unsafe_combinations_cannot_be_accepted_by_vote(left, right):
    from types import SimpleNamespace
    from backend.initial_drafts.collaboration import business_conflicts, joint_writes
    suggestions = [SimpleNamespace(target_id="m", operation="update", proposed_change=t,
                                   requires_user_confirmation=False, severity="advisory") for t in (left, right)]
    assert business_conflicts(suggestions) == {"m"}
    assert not joint_writes(suggestions, {})
