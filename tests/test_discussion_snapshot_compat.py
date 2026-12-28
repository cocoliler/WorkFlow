"""旧讨论、取消累计预算的快照和扩展字段可以一起往返。"""
import json

import pytest

from backend.discussions.codec import dump_session, load_session
from discussion_orchestration import DiscussionSession


@pytest.mark.parametrize("limits", [{}, {"token_budget": 600000, "call_budget": 96},
                                     {"token_budget": None, "call_budget": None}])
def test_snapshot_retains_explicit_limits_and_extensions(limits):
    envelope = json.loads(dump_session(DiscussionSession("s", "p")))
    for k in ("call_budget", "token_budget"):
        envelope["data"].pop(k, None)
    envelope["data"].update(limits, consolidation={"before": 122, "after": 48})
    restored = load_session(json.dumps(envelope))
    saved = json.loads(dump_session(restored))["data"]
    assert saved["consolidation"] == {"before": 122, "after": 48}
    assert all(saved[k] == v for k, v in limits.items())


def test_new_and_pre_contract_sessions_resume_with_their_own_output_format():
    envelope = json.loads(dump_session(DiscussionSession("s", "p")))
    envelope["data"].pop("scribe_contract")
    historical = load_session(json.dumps(envelope))
    assert historical.scribe_contract == 0
    historical.scribe_contract = 1
    assert load_session(dump_session(historical)).scribe_contract == 1
