"""上下文管理效率回归：规划 token 估算、契约切片、大纲与历史工具结果裁剪。"""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.execution.outline import MAX_OUTLINE_BYTES, kind_for_path, outline_for
from backend.execution import real_runtime
from backend.execution.real_runtime import (
    CONTEXT_AGE_TRIGGER_BYTES, MAX_INPUT_OUTLINES_BYTES, execute_real_node,
)
from backend.execution.runtime import ExecutionFailure, _Workspace, prepare_workspace
from backend.execution.real_runtime import _candidate_stem
from backend.planning.pm.planner import estimate_input_tokens
from backend.planning.pm.prompt import build_prompt
from backend.planning.pm.staged_contracts import (
    EngineeringContract, contract_projection, scoped_contract as planning_scoped_contract,
)
from backend.planning.se_contracts import PlanningMode, TokenUsage
from backend.planning.pm.types import ModelLimits, ProviderResponse

_PM_CORE = str(Path(__file__).resolve().parent / "pm_core")
if _PM_CORE not in sys.path:
    sys.path.insert(0, _PM_CORE)
import pm_support  # noqa: E402

SOURCE = {"spec_revision_id": "spec-v1", "plan_revision_id": "plan-v1"}
REQUIREMENTS = {"R-1": {"id": "R-1", "text": "实现服务入口并复用上游模块"}}
CHECK = {"kind": "python", "required_names": ["handle"]}
SERVICE_CODE = "def handle():\n    return {'ok': True}\n"


def call(name, **arguments):
    return SimpleNamespace(id=str(uuid4()), name=name, arguments=arguments)


def _compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


class Model:
    """离线模型：按脚本返回工具调用，并按实际提示体积报告用量。"""

    model = "context-test-model"

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []

    def complete(self, messages, tools, *, max_tokens, deadline, cancelled):
        self.requests.append((messages.copy(), tools, max_tokens))
        step = self.steps.pop(0)
        actions = step(messages, tools) if callable(step) else step
        raw = len(_compact([[item.name, item.arguments] for item in actions]))
        prompt_bytes = len(_compact({"messages": messages, "tools": tools}))
        input_tokens = prompt_bytes // 3
        output_tokens = min(max_tokens, max(24, raw // 4))
        return SimpleNamespace(text="", calls=tuple(actions), input_tokens=input_tokens,
                               output_tokens=output_tokens, total_tokens=input_tokens + output_tokens,
                               finish_reason="tool_calls" if actions else "stop")


def _node(node_id="SERVICE", outputs=("service",), task_context=None):
    return {
        "node_id": node_id, "title": "服务入口", "objective": "实现服务入口，复用上游业务模块",
        "requirement_refs": ["R-1"], "acceptance_criteria": ["声明 handle 并复用上游模块"],
        "source_task_id": node_id,
        "output_ports": [{"id": item, "required": True, "description": f"{item} 模块"} for item in outputs],
        **({"task_context": task_context} if task_context is not None else {}),
    }


def _budget(**changes):
    return {"model_calls": 20, "tool_calls": 80, "total_tokens": 240_000,
            "output_tokens": 4096, "duration_seconds": 60, "max_repairs": 2, **changes}


def _artifact(workspace, index, content, *, node_id="UP", deliverable_id=None):
    files = _Workspace(workspace)
    deliverable = deliverable_id or f"mod{index}"
    stem = _candidate_stem(node_id, deliverable)
    path = f"{stem}.v1.py"
    data = content.encode("utf-8")
    files.write(path, data)
    return {"id": f"in-{index}", "node_id": node_id, "deliverable_id": deliverable, "path": path,
            "size_bytes": len(data), "sha256": sha256(data).hexdigest()}


def _module_source(index, target_bytes=8500, functions=8):
    parts = [f'"""Business module {index} consumed by the service entry."""',
             "import json", f"MODULE_{index}_LIMIT = {index * 10}"]
    padding = max(4, (target_bytes - 150 - functions * 430) // (functions * 28))
    for step in range(functions):
        body = [f"def mod{index}_fn{step}(payload, limit=10):",
                f'    """Validate, normalize and complete step {step} for module {index}."""',
                "    values = []"]
        body.extend(f"    item_{line} = str(limit) + {line}" for line in range(padding))
        body.extend([
            "    for item in payload:",
            "        normalized = str(item).strip()",
            "        if normalized:",
            "            values.append(normalized)",
            '    return {"ok": True, "step": ' + str(step) + ', "count": len(values), "limit": limit}',
        ])
        parts.append("\n".join(body))
    return "\n".join(parts)

def _run_node(workspace, model, *, node=None, budget=None, inputs=(), events=None):
    events = [] if events is None else events
    return execute_real_node(
        workspace, node=node or _node(), source=SOURCE, requirements=REQUIREMENTS,
        input_artifacts=list(inputs), emit=lambda *event: events.append(event),
        provider=model, budget=budget or _budget(), check=CHECK, cancelled=lambda: False, secret="",
    )


# ---------------------------------------------------------------- planning


def test_planning_estimator_counts_calibrated_tokens_instead_of_raw_bytes():
    messages = [{"role": "system", "content": "x" * 300}, {"role": "user", "content": "中文" * 100}]
    assert estimate_input_tokens(messages) == 100 + 8 + 200 + 8


def test_detailed_constraints_do_not_trip_planning_budget_on_repair():
    """复现：加入详细数据库结构与开发约束后，修复轮被字节当 token 的预留误判超限。"""
    from backend.planning.pm.planner import generate_proposal
    from backend.planning.se_contracts.constants import MAX_OUTPUT_TOKENS, TOKEN_RESERVE_PER_RUN

    spec = pm_support.spec_revision()
    config = pm_support.config(planning_constraints=[
        "数据库表结构：" + "字段说明" * 300,
        "开发约束：" + "必须保持事务一致性" * 190,
    ])
    provider = _ScriptedPlanner([
        ProviderResponse("x" * 9_000, TokenUsage(prompt_tokens=5_672, completion_tokens=3_587, total_tokens=9_259),
                         finish_reason="stop"),
        ProviderResponse(pm_support.example("task-proposal"), TokenUsage(prompt_tokens=6_000, completion_tokens=1_500,
                                                                           total_tokens=7_500), finish_reason="stop"),
    ], ModelLimits(TOKEN_RESERVE_PER_RUN, MAX_OUTPUT_TOKENS))
    clock = _Clock()
    result = asyncio.run(generate_proposal(
        spec, config, PlanningMode.REAL, provider, monotonic=clock.monotonic, sleep=clock.sleep))
    assert result.kind.value == "CANDIDATE", result.error
    assert result.attempt_count == 2
    first = provider.calls[0]["messages"]
    repair = provider.calls[1]["messages"]
    # 旧实现把 26KB 的修复提示算成 26.6K token，加上 8,192 输出预留超过剩余额度；新口径只有约 8.9K。
    assert len(repair[1]["content"].encode("utf-8")) > 23_000
    assert estimate_input_tokens(repair) < 12_000
    assert len(first[1]["content"].encode("utf-8")) < 20_000


class _Clock:
    def __init__(self):
        self.now = 10.0

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class _ScriptedPlanner:
    mode = PlanningMode.REAL
    fixture_id = None

    def __init__(self, replies, limits):
        self.replies = list(replies)
        self.limits = limits
        self.calls = []

    def model_limits(self, model):
        return self.limits

    async def complete_json(self, *, messages, model, max_tokens, timeout_seconds):
        self.calls.append({"messages": messages, "max_tokens": max_tokens})
        return self.replies.pop(0)


def test_build_prompt_with_detailed_constraints_stays_below_context_window():
    spec = pm_support.spec_revision()
    config = pm_support.config(planning_constraints=["数据库结构：" + "表与字段说明" * 300])
    prompt = build_prompt(spec, config, validate_graph=False)
    assert estimate_input_tokens(prompt.messages) * 3 < 40_000
    assert len(prompt.messages[1]["content"].encode("utf-8")) > 11_000


def test_scoped_contract_keeps_own_and_upstream_but_trims_unrelated_details():
    payload = {
        "schema_version": "1.0",
        "architecture": "core 管理订单，api 暴露 HTTP 接口，report 生成汇总。",
        "conventions": {"datetime_format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC", "notes": []},
        "data_models": [
            {"name": "orders", "owner_package": "core", "description": "订单主表",
             "fields": [{"name": f"order_field_{n}", "type": "string", "description": "订单字段说明" * 10}
                        for n in range(4)]},
            {"name": "daily_reports", "owner_package": "report", "description": "日报缓存表",
             "fields": [{"name": "day", "type": "string", "description": "统计日期"},
                        {"name": "total", "type": "integer", "description": "汇总数量"}]},
        ],
        "api_endpoints": [
            {"method": "POST", "path": "/api/orders", "owner_package": "api", "description": "创建订单",
             "request_fields": ["id"], "response_fields": ["id"]},
            {"method": "GET", "path": "/api/reports", "owner_package": "report", "description": "读取日报",
             "request_fields": [], "response_fields": ["total"]},
        ],
        "status_enums": [
            {"name": "order_status", "owner_package": "core", "description": "订单状态", "values": ["pending", "paid"]},
        ],
        "module_interfaces": [
            {"package_id": "core", "responsibility": "订单与状态管理", "exports": ["create_order"], "depends_on": []},
            {"package_id": "api", "responsibility": "HTTP 接口层", "exports": ["handle"], "depends_on": ["core"]},
            {"package_id": "report", "responsibility": "统计日报与长文本说明" * 10, "exports": ["build_report"], "depends_on": []},
        ],
    }
    contract = EngineeringContract.model_validate(payload)
    contract.check({"core": {"inputs": []}, "api": {"inputs": [{"package_id": "core", "output_id": "logic"}]},
                    "report": {"inputs": []}})
    projection = contract_projection(contract)
    scoped = planning_scoped_contract(projection, "api")
    assert scoped["content_hash"] == projection["content_hash"]
    assert scoped["scope"]["package_id"] == "api" and scoped["scope"]["upstream_packages"] == ["core"]
    assert scoped["conventions"] == payload["conventions"]
    # 其他模块的表只保留字段名/类型；本模块拥有的 API 保留完整字段。
    reports = next(item for item in scoped["data_models"] if item["name"] == "daily_reports")
    assert reports == {"name": "daily_reports", "owner_package": "report",
                       "fields": [{"name": "day", "type": "string"}, {"name": "total", "type": "integer"}]}
    assert next(item for item in scoped["api_endpoints"] if item["path"] == "/api/orders")["response_fields"] == ["id"]
    interfaces = {item["package_id"]: item for item in scoped["module_interfaces"]}
    assert interfaces["api"]["responsibility"] == "HTTP 接口层"
    assert interfaces["core"]["responsibility"] == "订单与状态管理"
    # 非上游模块只保留导出符号，用于避免重复实现。
    assert interfaces["report"] == {"package_id": "report", "exports": ["build_report"]}
    assert len(_compact(scoped)) < len(_compact(projection["definition"]))
    assert "长文本说明" * 10 not in json.dumps(scoped, ensure_ascii=False)
    assert "订单字段说明" * 10 not in json.dumps(scoped, ensure_ascii=False)


def test_scoped_contract_cuts_large_contract_payload_for_each_package():
    payload = {
        "schema_version": "1.0", "architecture": "多模块订单系统" * 80,
        "conventions": {"datetime_format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC", "notes": []},
        "data_models": [
            {"name": f"table_{index:02d}", "owner_package": "core",
             "description": "订单明细字段说明" * 6,
             "fields": [{"name": f"field_{n}", "type": "string", "description": "字段中文说明" * 4}
                        for n in range(10)]}
            for index in range(6)
        ],
        "api_endpoints": [], "status_enums": [],
        "module_interfaces": [
            {"package_id": "core", "responsibility": "核心数据层" * 10, "exports": ["load_core"], "depends_on": []},
            {"package_id": "api", "responsibility": "接口层" * 10, "exports": ["handle"], "depends_on": ["core"]},
        ],
    }
    contract = EngineeringContract.model_validate(payload)
    contract.check({"core": {"inputs": []}, "api": {"inputs": [{"package_id": "core", "output_id": "logic"}]}})
    projection = contract_projection(contract)
    scoped = planning_scoped_contract(projection, "api")
    assert len(_compact(scoped)) < len(_compact(projection["definition"])) * 0.6
    assert scoped["module_interfaces"][0]["exports"] == ["load_core"]


# ------------------------------------------------------------------ outline


def test_python_outline_has_signatures_line_numbers_and_no_bodies():
    source = (
        '"""Ledger helpers for orders."""\n'
        "import sqlite3\n"
        "from validation import valid_quantity\n"
        "MAX_ROWS = 100\n\n"
        "class Store:\n"
        '    """SQLite backed store."""\n'
        "    def add(self, item, amount=1) -> bool:\n"
        '        """Add one item."""\n'
        "        secret_body = 'return True'\n"
        "        return secret_body\n\n"
        "async def handle(state, request):\n"
        '    """Dispatch one request."""\n'
        "    return {'ok': True}\n"
    )
    outline = outline_for(source, "python")
    symbols = "\n".join(outline["symbols"])
    assert outline["kind"] == "python" and outline["doc"] == "Ledger helpers for orders."
    assert "L2 import sqlite3" in outline["imports"] or "import sqlite3" in outline["imports"]
    assert "from validation import valid_quantity" in "\n".join(outline["imports"])
    assert any(item.startswith("L4 MAX_ROWS = 100") for item in outline["constants"])
    assert "L6 class Store" in symbols and "SQLite backed store." in symbols
    assert any("L8 def add(self, item, amount=1) -> bool" in line for line in outline["symbols"])
    assert any("L13 async def handle(state, request)" in line for line in outline["symbols"])
    assert "secret_body" not in json.dumps(outline)
    assert "return {'ok': True}" not in json.dumps(outline)


def test_outline_kinds_and_size_cap():
    html = ('<html><head><title>台账</title></head><body>'
            '<form id="app"><input id="name" name="name"></form>'
            '<script>function loadItems() { fetch("/api/action"); }</script></body></html>')
    html_outline = outline_for(html, "html")
    assert html_outline["title"] == "台账"
    assert any("#app" in item for item in html_outline["ids"])
    assert any("loadItems()" in item for item in html_outline["scripts"])
    assert "/api/action" in html_outline["endpoints"]
    json_outline = outline_for('{"title": "x", "items": [{"id": 1, "name": "a"}]}', "json")
    assert json_outline["kind"] == "json" and isinstance(json_outline["shape"], dict)
    wide_json = json.dumps({f"key_{outer}": {f"nested_{inner}": list(range(30)) for inner in range(30)}
                            for outer in range(30)})
    wide_outline = outline_for(wide_json, "json")
    assert len(_compact(wide_outline)) <= MAX_OUTLINE_BYTES
    large = "\n".join(f"def function_{index}(value):\n    return value + {index}\n" for index in range(400))
    outline = outline_for(large, "python")
    assert len(_compact(outline)) <= MAX_OUTLINE_BYTES and outline.get("truncated") is True
    broken = outline_for("def broken(:\n    pass\n", "python")
    assert broken["kind"] == "python" and broken["head"]
    assert kind_for_path("x/code.py") == "python" and kind_for_path("page.HTML") == "html"


# ------------------------------------------------------- runtime context


def test_service_entry_node_reads_six_modules_with_bounded_context(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    modules = [_module_source(index) for index in range(6)]
    assert all(4_000 < len(item.encode("utf-8")) <= 16_384 for item in modules)
    inputs = [_artifact(workspace, index, content) for index, content in enumerate(modules)]
    events = []

    def read_module(index):
        return lambda messages, tools: [call("read_content", source_kind="input", id=inputs[index]["id"])]

    steps = [read_module(index) for index in range(6)]
    steps.append([call("write_candidate", deliverable_id="service", expected_sha256=None, content=SERVICE_CODE),
                  call("submit")])
    model = Model(*steps)
    artifacts = _run_node(workspace, model, inputs=inputs, events=events)
    assert [item["size_bytes"] for item in artifacts] == [len(SERVICE_CODE.encode("utf-8"))]

    task = json.loads(model.requests[0][0][1]["content"])
    assert "input_outlines" in task and len(task["input_outlines"]) >= 4
    assert all(item["outline"]["kind"] == "python" for item in task["input_outlines"])
    assert "def mod0_fn0(payload, limit=10)" in json.dumps(task["input_outlines"][0]["outline"], ensure_ascii=False)
    # 任务里只有结构大纲，不预置上游正文。
    assert "normalized = str(item).strip()" not in json.dumps(task, ensure_ascii=False)

    started = [payload for kind, payload, _ in events if kind == "model.started"]
    trimmed = [payload for kind, payload, _ in events if kind == "agent.context.trimmed"]
    assert len(started) == 7 and trimmed
    assert all(item["model_calls"] == 0 for item in trimmed)
    assert max(item["after_bytes"] for item in trimmed) < max(item["before_bytes"] for item in trimmed)
    # 首轮提示很小；历史读取老化后，写文件轮不再携带全部 6 份正文。
    assert started[0]["prompt_bytes"] < 20_000
    assert started[-1]["prompt_bytes"] < CONTEXT_AGE_TRIGGER_BYTES + 12_000
    assert max(item["prompt_bytes"] for item in started) < 44_000

    final_messages = model.requests[-1][0]
    tool_payloads = []
    for message in final_messages:
        if message.get("role") != "tool":
            continue
        try:
            tool_payloads.append(json.loads(message["content"]))
        except (TypeError, ValueError):
            continue
    aged = [item for item in tool_payloads if item.get("aged") is True]
    assert len(aged) >= 4
    assert all(len(_compact(item)) <= MAX_OUTLINE_BYTES + 400 for item in aged)
    assert any("def mod" in json.dumps(item.get("outline", {}), ensure_ascii=False) for item in aged)
    assert all("outline" in item or "read_outline" in item.get("note", "") for item in aged)
    # 较早模块的正文已被裁剪，最新一次读取仍完整保留。
    assert not any("def mod0_fn0(payload, limit=10):\n" in (item.get("content") or "") for item in tool_payloads)
    assert any((item.get("content") or "").startswith('"""Business module 5') for item in tool_payloads)


def test_read_outline_and_read_lines_are_available_on_demand(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    source = "\n".join(f"def mod_fn{index}(value):\n    return value + {index}" for index in range(30)) + "\n"
    artifact = _artifact(workspace, 0, source)
    events = []

    def outline_step(messages, tools):
        return [call("read_outline", source_kind="input", id=artifact["id"])]

    def lines_step(messages, tools):
        results = [json.loads(message["content"]) for message in messages if message.get("role") == "tool"]
        assert "outline" in results[0] and "content" not in results[0]
        assert any("mod_fn29(value)" in item for item in results[0]["outline"]["symbols"])
        return [call("read_lines", source_kind="input", id=artifact["id"], start_line=7, line_count=4)]

    def invalid_then_finish(messages, tools):
        results = [json.loads(message["content"]) for message in messages if message.get("role") == "tool"]
        assert results[-1]["lines"].startswith("7: def mod_fn3(value):")
        assert "8:     return value + 3" in results[-1]["lines"]
        assert results[-1]["total_lines"] == 60
        return [call("read_lines", source_kind="input", id=artifact["id"], start_line=1, line_count=999),
                call("write_candidate", deliverable_id="service", expected_sha256=None, content=SERVICE_CODE)]

    def finish(messages, tools):
        results = [json.loads(message["content"]) for message in messages if message.get("role") == "tool"]
        assert any(item.get("code") == "TOOL_CALL_REJECTED" for item in results)
        return [call("submit")]

    model = Model(outline_step, lines_step, invalid_then_finish, finish)
    artifacts = _run_node(workspace, model, inputs=[artifact], events=events)
    assert artifacts[0]["sha256"] == sha256(SERVICE_CODE.encode()).hexdigest()
    assert not any("value + 20" in json.dumps(message, ensure_ascii=False) for message in model.requests[1][0])


def test_contract_prompt_is_scoped_but_host_still_rejects_foreign_table(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    from test_engineering_contract import frozen_contract
    contract = frozen_contract()
    node = _node(task_context={
        "package_id": "api", "engineering_contract": contract, "input_contract": [],
        "upstream_contracts": [], "package_artifacts": [],
        "modules": [{"id": "api", "name": "api", "kind": "WORK_PACKAGE"}],
    })
    bad = "import sqlite3\ndef handle():\n    conn = sqlite3.connect(':memory:')\n    conn.execute('CREATE TABLE orders (id TEXT)')\n    return True\n"
    model = Model(lambda messages, tools: [call("write_candidate", deliverable_id="service", expected_sha256=None,
                                                content=bad), call("submit")],
                  lambda messages, tools: [call("submit")])
    with pytest.raises(ExecutionFailure, match="REPAIR_LIMIT_REACHED"):
        _run_node(workspace, model, node=node)
    payload = json.loads(model.requests[0][0][1]["content"])
    scoped = payload["engineering_contract"]
    assert scoped["scope"]["package_id"] == "api"
    assert scoped["content_hash"] == contract["content_hash"]
    assert scoped["scope"]["upstream_packages"] == ["core"]
    orders = next(item for item in scoped["data_models"] if item["name"] == "orders")
    assert "description" not in orders["fields"][0]  # 其他模块的字段描述已裁剪


def test_age_tool_history_keeps_recent_turn_and_replaces_only_old_reads():
    messages = [
        {"role": "system", "content": "sys"}, {"role": "user", "content": "task"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read_content", "arguments": '{"source_kind":"input","id":"a"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"content": _module_source(0, 14000), "sha256": "h1"})},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c2", "type": "function", "function": {"name": "list_workspace", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"inputs": []})},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c3", "type": "function", "function": {"name": "read_content", "arguments": '{"source_kind":"input","id":"b"}'}}]},
        {"role": "tool", "tool_call_id": "c3", "content": json.dumps({"content": _module_source(1, 14000), "sha256": "h2"})},
    ]
    tools = SimpleNamespace(kind_of=lambda kind, identifier: "python")
    events = []
    aged = real_runtime._age_tool_history(messages, [], tools, lambda *event: events.append(event))
    assert aged == {"c1"}
    assert json.loads(messages[3]["content"])["aged"] is True
    assert json.loads(messages[7]["content"]).get("content", "").startswith('"""Business module 1')
    assert events and events[0][0] == "agent.context.trimmed"
    assert events[0][1]["trimmed_results"] == 1


def test_input_outlines_skip_small_or_low_savings_inputs(tmp_path):
    workspace = prepare_workspace(tmp_path / "runs", str(uuid4()))
    small = _artifact(workspace, 0, "def handle():\n    return 1\n")
    large = _artifact(workspace, 1, _module_source(3, 6000))
    model = Model([call("write_candidate", deliverable_id="service", expected_sha256=None, content=SERVICE_CODE),
                   call("submit")])
    _run_node(workspace, model, inputs=[small, large])
    task = json.loads(model.requests[0][0][1]["content"])
    outlines = task.get("input_outlines") or []
    assert [item["id"] for item in outlines] == [large["id"]]
    assert outlines[0]["deliverable_id"] == "mod1"
    assert len(_compact(outlines)) < MAX_INPUT_OUTLINES_BYTES
