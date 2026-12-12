import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.discussions.errors import ApiError
from backend.main import create_app
from backend.planning.runtime_workflow import RuntimeSource, compile_runtime
from test_planning_service import await_status, load_fixture, run_job, seed
from backend.planning import provider


def rag_fixture():
    sample = Path(__file__).parents[1] / "spec_handoff/samples/campus-meeting.spec.json"
    spec = json.loads(sample.read_text(encoding="utf-8"))
    spec.update(product_name="文档问答", background="基于已审核文档回答问题。", goals=["检索文档并生成带出处的答案"],
                target_users=["查询资料的员工"], delivery_requirements=["交付可验收的问答服务"],
                acceptance_criteria=["答案含来源或说明未找到资料"], requirements=[
                    {"id": "R1", "kind": "functional", "priority": "must", "text": "检索相关文档",
                     "acceptance_criteria": ["返回相关文档及原文 ID"]},
                    {"id": "R2", "kind": "functional", "priority": "must", "text": "根据检索结果生成答案",
                     "acceptance_criteria": ["回答关联实际来源"]},
                ])
    retrieve = {"id": "retrieve", "module_id": "retrieval", "actor_id": "service", "source_seqs": [1],
                "text": "检索用户问题对应的文档", "outcome": "返回文档和来源"}
    answer = {"id": "answer", "module_id": "generation", "actor_id": "service", "source_seqs": [1],
              "text": "根据文档生成带出处的答案", "outcome": "返回答案及出处"}
    flow_steps = [{"step_id": "retrieve", "type": "knowledge_retrieval",
                   "config": {"knowledge_ref": "knowledge-docs", "query_template": "{{query}}"},
                   "inputs": [{"field": "query", "source_field": "question"}], "output_fields": ["passages"]},
                  {"step_id": "answer", "type": "llm",
                   "config": {"model_ref": "answer-model", "prompt_template": "依据 {{context}} 回答 {{question}}"},
                   "inputs": [{"field": "context", "source_step_id": "retrieve", "source_field": "passages"},
                              {"field": "question", "source_field": "question"}], "output_fields": ["answer"]}]
    parameters = [{"id": "question", "name": "用户问题", "kind": "parameter"}]
    declaration = {"flow_id": "qa", "parameters": parameters, "steps": flow_steps}
    retrieval_only = {**declaration, "flow_id": "search", "steps": flow_steps[:1]}
    modules = [{"id": key, "name": title, "parent_id": None, "child_ids": [], "depends_on": [],
                "interacts_with": [], "status": "confirmed", "requirement_ids": [rid]}
               for key, title, rid in (("retrieval", "检索", "R1"), ("generation", "答案生成", "R2"))]
    package = {"schema_version": "1.0", "modules": modules,
               "traceability": {"requirements": {rid: {"scope": "modules", "source_seqs": [1]}
                                                 for rid in ("R1", "R2")}},
               "decisions": [{"id": "ADR-QA", "topic": "运行期工作流", "status": "accepted", "source_seqs": [1],
                              "conclusion": json.dumps(declaration)}],
               "design": {"business_flows": [{"id": "qa", "text": "检索问答", "steps": [retrieve, answer]},
                                             {"id": "search", "text": "文档搜索", "steps": [retrieve]},
                                             {"id": "opaque", "text": "待定义操作", "steps": [retrieve]}],
                          "custom_sections": {"runtime_workflows": [json.dumps(retrieval_only)]}}}
    return spec, package


def test_rag_runtime_reads_signed_design_and_versions_independently(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCUSSION_AGENT_MODE", "off")
    spec, package = rag_fixture()
    fixture = load_fixture("course-selection")
    for task, title in zip(fixture["tasks"], ["实现知识检索接口", "集成问答模型服务"]):
        task["name"] = title
    path = tmp_path / "rag-planning.json"
    path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setitem(provider.FIXTURES, "rag-p3", path)
    app = create_app(tmp_path / "runtime.sqlite3")

    with TestClient(app) as client:
        base, revision = seed(client, app, spec, design_package=package)
        run = await_status(client, base, run_job(client, base, revision, fixture="rag-p3"))
        assert run["status"] == "SUCCEEDED", run["result"].get("error")
        applied = client.post(base + f"/planning-runs/{run['id']}/apply", json={"expected_revision": 0})
        assert applied.status_code == 200, applied.text
        plan = applied.json()
        intent = {"plan_revision_id": plan["id"]}
        url = base + "/workflow-drafts/from-plan"
        software = client.post(url, json=intent).json()
        assert [item["type"] for item in software["definition"]["nodes"]] == ["start", "task", "task", "end"]
        flows = client.get(base + f"/planning-plans/{plan['id']}/runtime-flows").json()
        assert {item["id"]: item["configured"] for item in flows["items"]} == {
            "qa": True, "search": True, "opaque": False,
        }
        runtime_intent = {**intent, "workflow_type": "application_runtime", "flow_id": "qa"}
        response = client.post(url, json=runtime_intent)
        assert response.status_code == 200, response.text
        runtime = response.json()
        assert runtime["id"] != software["id"]
        assert runtime["plan_revision_id"] == plan["id"] and runtime["spec_revision_id"] == revision["id"]
        graph = runtime["definition"]
        assert [item["type"] for item in graph["nodes"]] == ["start", "knowledge_retrieval", "llm", "end"]
        assert all(not item["task_refs"] for item in graph["nodes"])
        assert graph["nodes"][1]["requirement_refs"] == ["R1"]
        assert graph["data_bindings"][1]["source"] == {"kind": "node_output", "node_id": "step-1", "field": "passages"}
        assert graph["outputs"][0]["source_node_id"] == "step-2"
        trace = graph["execution_policy"]["runtime_design"]
        assert trace["design_package_hash"] == flows["design_package_hash"]
        assert trace["architecture_evidence"] == "ADR-QA"
        assert trace["step_sources"]["step-1"]["id"] == "retrieve"
        same = client.post(url, json=runtime_intent).json()
        assert same["id"] == runtime["id"] and same["revision"] == runtime["revision"]
        search = client.post(url, json={**runtime_intent, "flow_id": "search"}).json()
        assert search["id"] not in {runtime["id"], software["id"]}
        assert client.post(url, json={**runtime_intent, "flow_id": "opaque"}).status_code == 409

        version_url = base + f"/workflow-drafts/{runtime['id']}/versions"
        version = client.post(version_url, json={"expected_revision": runtime["revision"]})
        assert version.status_code == 200, version.text
        historical = version.json()
        assert historical["source_state"]["status"] == "PREVIEW_ONLY"
        assert not historical["validation"]["readiness"]["execution_ready"]
        assert client.get(base + f"/workflow-drafts/{software['id']}/versions").json() == []
        assert client.post(f"/api/v1/projects/{uuid4()}/workflow-drafts/from-plan", json=runtime_intent).status_code == 404
        with app.state.discussion.repo._write() as conn:
            conn.execute("UPDATE project_design_packages SET content='{}' WHERE draft_id=?", (revision["draft_id"],))
        assert client.post(version_url, json={"expected_revision": runtime["revision"]}).status_code == 409
        readback = client.get(version_url + "/" + historical["id"]).json()
        assert readback["content_hash"] == historical["content_hash"]
        assert not readback["source_state"]["source_matches"]


def test_signed_runtime_rejects_data_from_an_unknown_producer():
    _, package = rag_fixture()
    decision = package["decisions"][0]
    declared = json.loads(decision["conclusion"])
    declared["steps"][1]["inputs"][0]["source_step_id"] = "unknown"
    decision["conclusion"] = json.dumps(declared)
    source = RuntimeSource.from_context(SimpleNamespace(package=package, package_hash="a" * 64))
    with pytest.raises(ApiError) as error:
        compile_runtime(source, "qa", workflow_id=str(uuid4()), project_id=str(uuid4()),
                        plan_revision_id=str(uuid4()), spec_revision_id=str(uuid4()), revision=1)
    assert error.value.code == "VALIDATION_FAILED"
