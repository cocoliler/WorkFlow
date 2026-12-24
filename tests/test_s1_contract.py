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
