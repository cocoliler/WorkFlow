"""回归：并行产物冲突、返工范围收敛与返工前证据归档回滚（P1-01/P1-02/P1-03）。"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.execution import journal, rework
from backend.execution.real_runtime import execute_real_node
from backend.execution.runtime import ExecutionFailure, _Workspace
from backend.platform.storage import SQLiteStore

SOURCE = {"spec_revision_id": "spec-v1", "plan_revision_id": "plan-v1"}
REQUIREMENTS = {"R-1": {"id": "R-1", "text": "实现返回任务名的小函数"}}
BUDGET = {"model_calls": 12, "tool_calls": 30, "total_tokens": 60000,
          "output_tokens": 2048, "duration_seconds": 60, "max_repairs": 3}
CHECK = {"kind": "python", "required_names": ["title"]}
GOOD = "def title():\n    return 'Task'\n"
UPDATED = "def title():\n    return 'Updated'\n"
NODE = {"node_id": "T1", "title": "实现任务标题", "objective": "编写 title 函数", "requirement_refs": ["R-1"],
        "acceptance_criteria": ["声明 title 函数"], "output_ports": [{"id": "script", "required": True,
                                                                      "description": "任务标题模块"}]}


def call(name, **arguments):
    return SimpleNamespace(id=str(uuid4()), name=name, arguments=arguments)


def write(content, expected=None):
    return call("write_candidate", deliverable_id="script", expected_sha256=expected, content=content)


def reply(*calls, total_tokens=200):
    return SimpleNamespace(text="", calls=calls, input_tokens=total_tokens - 30, output_tokens=30,
                           total_tokens=total_tokens, finish_reason="tool_calls" if calls else "stop")


class Provider:
    model = "test-provider"

    def __init__(self, *replies):
        self.replies = list(replies)

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        item = self.replies.pop(0)
        return item(messages) if callable(item) else item


def run(workspace, provider, events=None):
    events = [] if events is None else events
    return execute_real_node(
        workspace, source=SOURCE, requirements=REQUIREMENTS, input_artifacts=[],
        emit=lambda *event: events.append(event), provider=provider, budget=BUDGET, check=CHECK,
        cancelled=lambda: False, secret="", node=NODE)


def setup(tmp_path):
    return tmp_path / "runs" / str(uuid4())


# ---------- P1-01 并行智能体 / 候选提交冲突 ----------

def test_first_write_omitting_expected_sha_is_accepted_without_false_conflict(tmp_path):
    """省略 expected_sha256 的首写是合法的 null 语义，不再被误报为冲突。"""
    workspace = setup(tmp_path)
    workspace.mkdir(parents=True)
    provider = Provider(reply(call("write_candidate", deliverable_id="script", content=GOOD)),
                        reply(call("submit")))
    [artifact] = run(workspace, provider)
    assert artifact["path"].endswith(".v1.py")
    assert (workspace / artifact["path"]).read_text(encoding="utf-8") == GOOD


def test_conflict_preserves_draft_and_rebase_candidate_reapplies_without_rewriting(tmp_path):
    """冲突被拒的正文不会丢失：保留草稿，rebase_candidate 可直接在最新候选上重放。"""
    workspace = setup(tmp_path)
    workspace.mkdir(parents=True)
    original_sha = sha256(GOOD.encode()).hexdigest()
    stale = call("write_candidate", deliverable_id="script", expected_sha256="a" * 64, content=UPDATED)

    def repair(messages):
        payloads = [json.loads(message["content"]) for message in messages
                    if message.get("role") == "tool" and isinstance(message.get("content"), str)]
        conflict = next(item for item in reversed(payloads) if item.get("code") == "CANDIDATE_CONFLICT")
        assert conflict["current_sha256"] == original_sha
        assert conflict["draft_preserved"] is True
        assert conflict["draft_sha256"] == sha256(UPDATED.encode()).hexdigest()
        return reply(call("rebase_candidate", deliverable_id="script", expected_sha256=original_sha),
                     call("submit"))

    events = []
    [artifact] = run(workspace, Provider(reply(write(GOOD)), reply(stale, call("submit")), repair), events)
    assert artifact["path"].endswith(".v2.py")
    assert (workspace / artifact["path"]).read_text(encoding="utf-8") == UPDATED
    # 冲突被保留，且后续提交没有被误判为"未解决冲突"。
    assert not any(data.get("code") == "SUBMISSION_DEFERRED" for kind, data, _ in events if kind == "tool.completed")


def test_resolved_conflict_in_same_batch_allows_submission(tmp_path):
    """同一批内先冲突再以正确 SHA 写入成功后，提交不再被旧的冲突标记连坐。"""
    workspace = setup(tmp_path)
    workspace.mkdir(parents=True)
    original_sha = sha256(GOOD.encode()).hexdigest()
    conflict = call("write_candidate", deliverable_id="script", expected_sha256="a" * 64, content=UPDATED)
    retry = write(UPDATED, original_sha)
    events = []
    [artifact] = run(workspace, Provider(reply(write(GOOD)), reply(conflict, retry, call("submit"))), events)
    assert artifact["path"].endswith(".v2.py")
    assert not any(data.get("code") == "SUBMISSION_DEFERRED" for kind, data, _ in events if kind == "tool.completed")


def test_parallel_isolated_workspaces_do_not_share_candidate_versions(tmp_path):
    """并行节点各有独立目录与候选版本：两个任务写同名产物互不冲突。"""
    one, two = setup(tmp_path), setup(tmp_path / "other")
    one.mkdir(parents=True)
    two.mkdir(parents=True)
    provider_one = Provider(reply(write(GOOD)), reply(call("submit")))
    provider_two = Provider(reply(write(UPDATED)), reply(call("submit")))
    [first] = run(one, provider_one)
    [second] = run(two, provider_two)
    assert first["path"] == second["path"]
    assert (one / first["path"]).read_text(encoding="utf-8") == GOOD
    assert (two / second["path"]).read_text(encoding="utf-8") == UPDATED


# ---------- P1-02 返工范围收敛 ----------

ENTRIES = [
    {"node_id": "parser", "target_path": "csv_parser.py", "deliverable_id": "logic"},
    {"node_id": "image", "target_path": "image_compress.py", "deliverable_id": "logic"},
    {"node_id": "tests", "target_path": "tests/test_csv.py", "deliverable_id": "tests"},
]


def test_test_only_failure_maps_to_test_node_and_imported_implementation(tmp_path):
    root = tmp_path / "assembled"
    (root / "tests").mkdir(parents=True)
    (root / "csv_parser.py").write_text("def parse(text):\n    return text.splitlines()\n", encoding="utf-8")
    (root / "image_compress.py").write_text("def compress(data):\n    return data\n", encoding="utf-8")
    (root / "tests" / "test_csv.py").write_text(
        "import csv_parser\n\nassert csv_parser.parse('a,b')[0] == 'a,b,'\n", encoding="utf-8")
    failing = [{"case_id": "unittest", "status": "FAIL", "layer": "L3",
                "stderr_tail": 'File "tests/test_csv.py", line 3\nAssertionError: header mismatch'}]
    assert rework.failure_nodes(failing, ENTRIES) == ["tests"]
    assert rework.imported_nodes(root, ENTRIES, failing) == ["parser"]
    # 两个来源并集排除无关模块
    mapped = set(rework.failure_nodes(failing, ENTRIES)) | set(rework.imported_nodes(root, ENTRIES, failing))
    assert mapped == {"parser", "tests"}


def test_fallback_never_defaults_to_every_artifact_node():
    failing = [{"case_id": "unittest", "status": "FAIL", "layer": "L3", "code": "L3_UNIT_TESTS_FAILED"}]
    assert rework.fallback_nodes(ENTRIES, failing) == ["tests"] or "image" not in rework.fallback_nodes(ENTRIES, failing)


def test_service_rework_scope_excludes_control_only_succeeded_nodes_but_keeps_data_dependents():
    from backend.execution.service import ExecutionService

    ir = {
        "nodes": [{"node_id": "parser", "kind": "agent"}, {"node_id": "tests", "kind": "agent"},
                  {"node_id": "image", "kind": "agent"}],
        "control_edges": [{"from": "parser", "to": "tests", "on": "success"},
                          {"from": "tests", "to": "image", "on": "success"}],
        "data_bindings": [{"type": "artifact_ref", "from_node": "parser", "from_port": "logic",
                           "to_node": "tests", "to_port": "in"}],
    }
    # 已成功的控制下游 image 不返工；通过 artifact_ref 消费 parser 产物的 tests 返工。
    assert ExecutionService._rework_scope(ir, ["parser"], completed={"parser", "tests", "image"}) == [
        "parser", "tests"]
    assert ExecutionService._rework_scope(ir, ["parser"], completed={"parser", "image"}) == [
        "parser", "tests"]  # tests 未完成，作为未完成下游仍需进入


def _assemble_harness(tmp_path, files, nodes, data_bindings, control_edges):
    root = tmp_path / "storage"
    store = SQLiteStore(root / "db.sqlite")
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(Path(__file__).resolve().parents[1].joinpath(
            "backend", "execution", "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
    workspace = root / "run-1"
    workspace.mkdir(parents=True)
    with store.connect() as conn:
        for node_id in nodes:
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status) "
                         "VALUES ('run-1',?,'s',?,'agent','SUCCEEDED')", (node_id, node_id))
        for index, (target, text) in enumerate(files.items()):
            node_id = next(node for node, path in nodes.items() if path == target)
            data = text.encode("utf-8")
            flat = target.rsplit("/", 1)[-1]
            (workspace / flat).write_bytes(data)
            conn.execute("INSERT INTO execution_evidence VALUES (?,?,?,?,?,?,?)",
                         (f"e{index}", "run-1", node_id, "out", flat,
                          sha256(data).hexdigest(), len(data)))
    binding_nodes = [{"node_id": node_id, "output_ports": [{"id": "out", "target_path": path}]}
                     for node_id, path in nodes.items()]
    binding = {"ir": {"nodes": binding_nodes, "control_edges": control_edges,
                      "data_bindings": data_bindings}}
    from backend.execution.service import ExecutionService
    service = ExecutionService(store, None, None, enabled=True)
    service.root = root
    with store.connect() as conn:
        conn.execute("BEGIN")
        run = journal.require_run(conn, "p1", "run-1")
    return service, store, workspace, binding, run


def test_assembly_verification_attributes_csv_test_failure_to_parser_and_tests_only(tmp_path):
    files = {
        "csv_parser.py": "def parse(text):\n    return ['wrong']\n",
        "image_compress.py": "def compress(data):\n    return data\n",
        "tests/test_csv.py": (
            "import unittest\nimport csv_parser\n\n"
            "class CsvTest(unittest.TestCase):\n"
            "    def test_header(self):\n"
            "        self.assertEqual(csv_parser.parse('a,b')[0], 'a,b')\n"),
    }
    nodes = {"parser": "csv_parser.py", "image": "image_compress.py", "tests": "tests/test_csv.py"}
    bindings = [{"type": "artifact_ref", "from_node": "parser", "from_port": "out",
                 "to_node": "tests", "to_port": "in"}]
    edges = [{"from": "parser", "to": "tests", "on": "success"},
             {"from": "tests", "to": "image", "on": "success"}]
    service, store, workspace, binding, run = _assemble_harness(tmp_path, files, nodes, bindings, edges)
    outcome = service._assemble_and_verify_strict(run, binding, workspace, False, attempt=1)
    assert outcome["status"] == "FAILED"
    assert outcome["acceptance"]["failed_layers"] == ["L3"]
    # 只定位到真正相关的解析模块与测试模块，无关模块不进入返工范围。
    assert set(outcome["node_ids"]) == {"parser", "tests"}
    assert "image" not in outcome["node_ids"]
    from backend.execution.service import ExecutionService
    scope = ExecutionService._rework_scope(binding["ir"], outcome["node_ids"],
                                           completed={"parser", "image", "tests"})
    assert set(scope) == {"parser", "tests"}


# ---------- P1-03 返工开始不提前销毁成功产物，失败可回滚 ----------

def _rework_harness(tmp_path):
    from backend.execution.real_runtime import _candidate_stem

    store = SQLiteStore(tmp_path / "loop.sqlite")
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(Path(__file__).resolve().parents[1].joinpath(
            "backend", "execution", "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     ("run-1", "p1", "b1", "pl1", "idem", "c1", "RUNNING", "now", "now", None, 0, 0))
    service = ExecutionService(store, _Services(), None, enabled=True)
    service.root = tmp_path / "runs"
    service._require_current = lambda *args, **kwargs: None
    workspace = service.root / "run-1"
    workspace.mkdir(parents=True)
    files = _Workspace(workspace)
    content_one = b"def parse(text):\n    return text\n"
    content_two = b"def compress(data):\n    return data\n"
    name_one = _candidate_stem("n1", "d1") + ".v1.py"
    name_two = _candidate_stem("n2", "d1") + ".v1.py"
    files.write(name_one, content_one)
    files.write(name_two, content_two)
    nodes = [{"node_id": "n1", "kind": "agent", "stage_id": "s", "title": "n1",
              "output_ports": [{"id": "d1", "target_path": "n1.py"}], "resource_binding_id": "r",
              "requirement_refs": []},
             {"node_id": "n2", "kind": "agent", "stage_id": "s", "title": "n2",
              "output_ports": [{"id": "d1", "target_path": "n2.py"}], "resource_binding_id": "r",
              "requirement_refs": []}]
    ir = {
        "nodes": nodes,
        "control_edges": [{"from": "n1", "to": "n2", "on": "success"}],
        "data_bindings": [],
        "stages": [{"stage_id": "s", "node_ids": ["n1", "n2"], "gate": None}],
        "resource_bindings": [{"binding_id": "r", "profile_revision": "engineering.native.deepseek/v1",
                               "budget": {}}],
        "source": {"project_id": "p1", "spec_revision_id": "s1", "spec_hash": content_hash({"requirements": []}),
                   "origin_mode": "REAL", "plan_revision_id": "pl1", "plan_hash": "h", "package_hash": "x"},
    }
    binding = {"ir": ir, "configuration": {"profile_revision": "engineering.native.deepseek/v1",
                                           "base_snapshot": {"kind": "empty_directory"}}}
    with store.connect() as conn:
        for node_id, data in (("n1", content_one), ("n2", content_two)):
            conn.execute("INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status,outcome) "
                         "VALUES ('run-1',?,'s',?,'agent','SUCCEEDED','success')", (node_id, node_id))
            conn.execute("INSERT INTO execution_evidence VALUES (?,?,?,?,?,?,?)",
                         (f"e-{node_id}", "run-1", node_id, "d1",
                          (name_one if node_id == "n1" else name_two), sha256(data).hexdigest(), len(data)))
        conn.execute("INSERT INTO execution_rework (run_id,attempt,status,signature,failures_json,nodes_json,"
                     "created_at,updated_at) VALUES ('run-1',1,'FAILED','sig',?,?,'now','now')",
                     (json.dumps({"failures": [{"case_id": "unittest", "status": "FAIL", "exit_code": 1,
                                               "stderr_tail": "AssertionError", "stdout_tail": ""}]}),
                      json.dumps(["n1"])))
    with store.connect() as conn:
        conn.execute("BEGIN")
        run = journal.require_run(conn, "p1", "run-1")
    return service, store, binding, run, workspace


class _Specs:
    def get(self, project_id, spec_id):
        content = {"requirements": []}
        return {"content": content, "content_hash": content_hash(content)}


class _Services:
    def __init__(self):
        self.specs = _Specs()


def test_rework_hard_failure_rolls_back_preserved_evidence_and_files(tmp_path, monkeypatch):
    from threading import Event
    import backend.execution.service as service_module

    service, store, binding, run, workspace = _rework_harness(tmp_path)
    name_one = next(path.name for path in workspace.iterdir() if path.name.endswith(".v1.py")
                    and path.read_bytes().startswith(b"def parse"))
    monkeypatch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (workspace, {}))
    monkeypatch.setattr(service_module, "execute_graph",
                        lambda *args, **kwargs: (_ for _ in ()).throw(ExecutionFailure("CANDIDATE_CONFLICT")))
    with pytest.raises(ExecutionFailure):
        service._execute(run, binding, Event())

    with store.connect() as conn:
        nodes = {row["node_id"]: row["status"] for row in conn.execute(
            "SELECT node_id,status FROM execution_nodes WHERE run_id='run-1'")}
        artifacts = {row["node_id"] for row in journal.artifacts(conn, "run-1")}
        archived = conn.execute("SELECT COUNT(*) FROM execution_rework_archive WHERE run_id='run-1'").fetchone()[0]
        events = [json.loads(row["body_json"])["type"] for row in conn.execute(
            "SELECT body_json FROM run_events WHERE run_id='run-1' ORDER BY seq")]
    # 返工尝试失败后，上一轮成功产物重新出现在有效证据列表，n2 从未被波及。
    assert nodes == {"n1": "SUCCEEDED", "n2": "SUCCEEDED"}
    assert artifacts == {"n1", "n2"}
    assert archived == 0
    assert "rework.started" in events and "rework.rolled_back" in events
    assert (workspace / name_one).is_file()

    # 再次返工成功替换时，新证据取代旧证据且不再回滚。
    outcome = {"signature": "sig", "checks": [], "issues": [], "node_ids": ["n1"]}
    with store._write() as conn:
        service._settle_rework(conn, run, 2, "FAILED", outcome)
    with monkeypatch.context() as patch:
        patch.setattr(service_module, "load_checkpoint", lambda *args, **kwargs: (workspace, {}))
        failures, _ = service._prepare_attempt(run, binding["ir"], 3, {})
    assert set(failures) == {"n1"}
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM execution_nodes WHERE run_id='run-1' AND node_id='n1'").fetchone()
        archived = conn.execute("SELECT COUNT(*) FROM execution_rework_archive WHERE run_id='run-1'").fetchone()[0]
    assert row["status"] == "PENDING" and archived == 1
    new_content = b"def parse(text):\n    return text.strip()\n"
    new_name = "replacement.py"
    _Workspace(workspace).write(new_name, new_content)
    attempt = {"id": str(uuid4()), "agent_id": None}
    with store._write() as conn:
        conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) "
                     "VALUES (?, 'run-1','n1','a','RUNNING')", (attempt["id"],))
        conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id='run-1' AND node_id='n1'")
    service._finish_node(run, {"node_id": "n1", "kind": "llm", "stage_id": "s"}, attempt,
                         [{"id": str(uuid4()), "deliverable_id": "d1", "path": new_name,
                           "sha256": sha256(new_content).hexdigest(), "size_bytes": len(new_content)}],
                         binding["ir"]["source"], "engineering.native.deepseek/v1", "success")
    with store.connect() as conn:
        evidence = {row["node_id"]: row["path"] for row in journal.artifacts(conn, "run-1")}
        archived = conn.execute("SELECT COUNT(*) FROM execution_rework_archive WHERE run_id='run-1'").fetchone()[0]
    assert evidence["n1"] == new_name and "n2" in evidence
    assert archived == 0
    assert service._rollback_retracted(run, workspace) == []


from spec_handoff import content_hash  # noqa: E402
from backend.execution.service import ExecutionService  # noqa: E402
