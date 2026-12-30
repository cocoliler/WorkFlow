"""Opt-in end-to-end benchmark for the optimized snake replay path.

Run through ``scripts/benchmark_workflow_optimization.py``.  The provider is
deliberately scripted and offline; the resulting counts prove host behavior,
but must not be presented as real-model latency or token cost.
"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic, perf_counter, sleep

from fastapi.testclient import TestClient
import pytest

from backend.execution import (
    assembly_verify, browser_gate, canonical_vectors, node_cache, verification_cache,
)
from backend.execution.model import ModelReply, ToolCall
from test_delivery_targets import key
from test_execution_control import project


ROOT = Path(__file__).resolve().parents[1]
SNAKE = ROOT / "snake-game"


def _patched_web_sources():
    core = (SNAKE / "game-core.js").read_text(encoding="utf-8")
    game = (SNAKE / "game.js").read_text(encoding="utf-8")
    original_sound = "let soundEnabled = true;"
    original_toggle = (
        "soundEnabled = !soundEnabled;\n"
        "    elements.soundToggle.setAttribute"
    )
    original_update = (
        "  updateInterface();\n  window.requestAnimationFrame"
    )
    for value in (original_sound, original_toggle, original_update):
        assert value in game
    game = game.replace(
        original_sound,
        "let soundEnabled = (() => { try { return localStorage.getItem('snake-club-sound') !== '0'; } "
        "catch (error) { return true; } })();",
    ).replace(
        original_toggle,
        "soundEnabled = !soundEnabled;\n"
        "    try { localStorage.setItem('snake-club-sound', soundEnabled ? '1' : '0'); } catch (error) {}\n"
        "    elements.soundToggle.setAttribute",
    ).replace(
        original_update,
        "  updateInterface();\n"
        "  elements.soundToggle.setAttribute('aria-pressed', String(soundEnabled));\n"
        "  elements.soundLabel.textContent = soundEnabled ? '音效 开' : '音效 关';\n"
        "  window.requestAnimationFrame",
    )
    styles = (SNAKE / "styles.css").read_text(encoding="utf-8")
    hidden = ".game-overlay[hidden] {\n  visibility: hidden;"
    assert hidden in styles
    styles = styles.replace(hidden, ".game-overlay[hidden] {\n  display: none;\n  visibility: hidden;")
    # The benchmark uses the real 12x12 UI.  Strip formatting-only whitespace so
    # each source fits the production single-candidate size ceiling.
    game = "\n".join(
        line.strip()
        for line in game.splitlines()
        if line.strip() and not line.strip().startswith("//")
    ).replace(" = ", "=")
    styles = "\n".join(line.strip() for line in styles.splitlines() if line.strip())
    return {
        "core": core,
        "app": game,
        "style": styles,
        "page": (SNAKE / "index.html").read_text(encoding="utf-8"),
        "report": (
            "# 贪吃蛇验收报告\n\n"
            "Manifest: `{{manifest_hash}}`\n\n"
            "宿主验证：{{tests.passed}} 项通过，{{tests.not_run}} 项未执行。\n"
            "浏览器：{{browser.status}}（{{browser.passed}} 项）。\n"
        ),
    }


def _five_task_plan(record):
    seed = record["tasks"][0]
    rows = [
        ("T1", "实现贪吃蛇核心规则", "implementation", "core", "game-core.js", None, None),
        ("T2", "实现浏览器交互与持久化", "implementation", "app", "game.js", "T1", "core"),
        ("T3", "实现响应式游戏界面", "implementation", "style", "styles.css", "T2", "app"),
        ("T4", "实现可访问入口页面", "implementation", "page", "index.html", "T3", "style"),
        ("T5", "生成最终验收报告", "documentation", "report", "docs/acceptance-report.md", "T4", "page"),
    ]
    record["tasks"] = []
    for task_id, name, category, deliverable, target, dependency, input_port in rows:
        record["tasks"].append({
            **seed,
            "task_id": task_id,
            "name": name,
            "description": name + "，并满足冻结规格和宿主验收要求",
            "category": category,
            "dependencies": [dependency] if dependency else [],
            "inputs": ([{
                "kind": "task", "task_id": dependency, "deliverable_id": input_port,
            }] if dependency else []),
            "deliverables": [{"id": deliverable, "text": name, "target_path": target}],
            "acceptance_criteria": [name + "可通过宿主冻结检查"],
            "assumptions": [],
        })
    return record


class SnakeBenchmarkProvider:
    model = "offline-scripted-snake"

    def __init__(self, _key, _model):
        self.sources = _patched_web_sources()
        self.calls = 0
        self.calls_by_node = {}

    def complete(self, messages, _tools, **_kwargs):
        self.calls += 1
        task = json.loads(messages[1]["content"])
        node_id = task["task_id"]
        self.calls_by_node[node_id] = self.calls_by_node.get(node_id, 0) + 1
        prefix = f"{node_id}-{self.calls_by_node[node_id]}"
        deliverable, = task["deliverables"]
        resume = task.get("resume_checkpoint") or {}
        if deliverable["id"] == "report":
            if "report" in resume.get("buffered_streams", ()):
                calls = (
                    ToolCall(prefix + "-finish", "finish_stream", {
                        "deliverable_id": "report", "expected_sha256": None,
                    }),
                    ToolCall(prefix + "-submit", "submit", {}),
                )
                return ModelReply("", calls, 100, 60, 160, "tool_calls")
            text = self.sources[deliverable["id"]]
            calls = (
                ToolCall(prefix + "-begin", "begin_stream", {
                    "deliverable_id": deliverable["id"], "reset": False,
                }),
                ToolCall(prefix + "-append-1", "append_stream", {
                    "deliverable_id": deliverable["id"], "chunk": text[:37],
                }),
                ToolCall(prefix + "-append-2", "append_stream", {
                    "deliverable_id": deliverable["id"], "chunk": text[37:],
                }),
                ToolCall(prefix + "-finish", "finish_stream", {
                    "deliverable_id": deliverable["id"], "expected_sha256": None,
                }),
                ToolCall(prefix + "-submit", "submit", {}),
            )
        else:
            candidate = next((
                row for row in resume.get("candidates", ())
                if row.get("deliverable_id") == deliverable["id"]
            ), {})
            calls = (
                ToolCall(prefix + "-write", "write_candidate", {
                    "deliverable_id": deliverable["id"],
                    "expected_sha256": candidate.get("sha256"),
                    "content": self.sources[deliverable["id"]],
                }),
                ToolCall(prefix + "-submit", "submit", {}),
            )
        return ModelReply("", calls, 100, 60, 160, "tool_calls")


def _events(client, path):
    return [
        json.loads(line[6:])
        for line in client.get(path + "/events?follow=false").text.splitlines()
        if line.startswith("data: ")
    ]


def _wait_run(client, path, timeout=60):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        state = client.get(path).json()
        if state["status"] not in {"QUEUED", "RUNNING"}:
            return state
        sleep(0.05)
    raise AssertionError("native benchmark execution did not finish")


def _scenario(app, frozen, monkeypatch, *, disable_reuse):
    counters = {
        "node_checks": 0,
        "canonical_runs": 0,
        "browser_gates": 0,
        "browser_sessions": 0,
    }
    lock = Lock()
    original_execute = assembly_verify._execute
    original_canonical = canonical_vectors.run
    original_browser = browser_gate.run
    original_browser_process = browser_gate._limited_process

    def counted_execute(directory, argv, timeout):
        if Path(argv[0]).name.casefold().startswith("node"):
            with lock:
                counters["node_checks"] += 1
        return original_execute(directory, argv, timeout)

    def counted_canonical(*args, **kwargs):
        with lock:
            counters["canonical_runs"] += 1
        return original_canonical(*args, **kwargs)

    def counted_browser(*args, **kwargs):
        with lock:
            counters["browser_gates"] += 1
        return original_browser(*args, **kwargs)

    def counted_browser_process(*args, **kwargs):
        with lock:
            counters["browser_sessions"] += 1
        return original_browser_process(*args, **kwargs)

    provider = SnakeBenchmarkProvider(None, "offline-scripted-snake")
    with monkeypatch.context() as scoped:
        scoped.setattr(assembly_verify, "_execute", counted_execute)
        scoped.setattr(canonical_vectors, "run", counted_canonical)
        scoped.setattr(browser_gate, "run", counted_browser)
        scoped.setattr(browser_gate, "_limited_process", counted_browser_process)
        if disable_reuse:
            scoped.setattr(node_cache, "lookup", lambda *_args, **_kwargs: None)
            scoped.setattr(verification_cache, "lookup", lambda *_args, **_kwargs: None)
            scoped.setattr(verification_cache, "store", lambda *_args, **_kwargs: False)

        started = perf_counter()
        with TestClient(
            app(execution_provider_factory=lambda _key, _model: provider),
        ) as client:
            base, plan = frozen(client, transform=_five_task_plan)
            planning_and_freeze = perf_counter() - started
            binding = client.post(base + "/execution-bindings", json={
                "plan_revision_id": plan["id"],
                "mode": "DEEPSEEK",
                "check": {"kind": "javascript", "required_names": []},
                "canonical_vectors": [{
                    "profile_id": "snake-core-v1", "target_path": "game-core.js",
                }],
                "browser_profiles": [{
                    "profile_id": "snake-web-v1", "entry_path": "index.html",
                }],
                "template_packs": [{
                    "template_id": "docs/acceptance-report",
                    "version": "2.0.0",
                    "variables": {"product_name": "Snake Benchmark"},
                }],
            })
            assert binding.status_code == 200, binding.text
            binding_id = binding.json()["id"]

            paths, states, run_seconds = [], [], []
            for _ in range(2):
                run_started = perf_counter()
                queued = client.post(
                    base + "/execution-runs",
                    json={"binding_id": binding_id},
                    headers=key(),
                )
                assert queued.status_code == 202, queued.text
                path = base + "/execution-runs/" + queued.json()["id"]
                state = _wait_run(client, path)
                run_seconds.append(perf_counter() - run_started)
                paths.append(path)
                states.append(state)
            assert [state["status"] for state in states] == ["SUCCEEDED", "SUCCEEDED"], [
                (state["status"], state["error_code"]) for state in states
            ]

            spec_revisions = len(client.get(base + "/spec-revisions").json())
            qualities = client.get(base + "/execution-quality").json()
            event_counts = Counter(
                event["type"] for path in paths for event in _events(client, path)
            )
            second_outcomes = Counter(
                node["outcome"] for node in states[1]["nodes"]
            )
            release_seconds = 0.0
            release = None
            if not disable_reuse:
                release_started = perf_counter()
                response = client.post(
                    base + "/execution-releases",
                    json={"name": "snake-optimization-benchmark",
                          "source_run_ids": [states[1]["id"]]},
                    headers=key(),
                )
                release_seconds = perf_counter() - release_started
                assert response.status_code == 201, response.text
                release = response.json()["manifest"]
            total_seconds = perf_counter() - started

    public_artifacts = release["artifacts"] if release else []
    complete_artifacts = []
    for item in public_artifacts:
        workflow_source = (
            item.get("source_kind") == "WORKFLOW"
            and item.get("manual_modified") is False
            and item.get("source_run_id")
            and item.get("source_artifact_id")
            and item.get("verification_refs")
        )
        host_source = (
            item.get("asset_origin") == "HOST_GENERATED"
            and item.get("manual_modified") is False
            and item.get("template_refs")
        )
        if workflow_source or host_source:
            complete_artifacts.append(item)
    rendered = release.get("rendered_artifacts", []) if release else []
    rendered_documents = release.get("rendered_documents", []) if release else []
    node_launches = (
        counters["node_checks"]
        + counters["canonical_runs"]
        + counters["browser_sessions"]
    )
    verification_cache_quality = qualities["verification"]["cache"]
    return {
        "reuse_enabled": not disable_reuse,
        "wall_seconds": round(total_seconds, 3),
        "phase_seconds": {
            "spec_plan_and_freeze": round(planning_and_freeze, 3),
            "first_run": round(run_seconds[0], 3),
            "second_run": round(run_seconds[1], 3),
            "release": round(release_seconds, 3),
        },
        "versions": {
            "spec_revisions": spec_revisions,
            "frozen_plan_revisions": qualities["planning"]["revisions"],
            "execution_runs": qualities["execution"]["runs"],
        },
        "quality": {
            "first_pass_rate": qualities["verification"]["first_pass_rate"],
            "error_codes": qualities["execution"]["error_codes"],
            "automatic_repairs": qualities["execution"]["automatic_repairs"],
            "cold_passed": (
                release["tests"]["cold_passed"] if release else None
            ),
            "cold_failed": (
                release["tests"]["cold_failed"] if release else None
            ),
        },
        "reuse": {
            "second_run_reused_nodes": second_outcomes.get("reused", 0),
            "second_run_rerun_nodes": (
                len(states[1]["nodes"]) - second_outcomes.get("reused", 0)
            ),
            "second_run_reuse_rate": round(
                second_outcomes.get("reused", 0) / len(states[1]["nodes"]), 4,
            ),
            "task_reused_events": event_counts["task.reused"],
            "checkpoint_restores": event_counts["node.checkpoint.restored"],
            "verification_cache": verification_cache_quality,
        },
        "resources": {
            "model_calls": provider.calls,
            "model_calls_by_node": provider.calls_by_node,
            "tool_calls": qualities["execution"]["tool_calls"],
            "tokens": qualities["execution"]["tokens"],
            "node_check_launches": counters["node_checks"],
            "canonical_runner_launches": counters["canonical_runs"],
            "browser_gates": counters["browser_gates"],
            "browser_sessions": counters["browser_sessions"],
            "node_launcher_invocations": node_launches,
        },
        "delivery": {
            "release_status": release["status"] if release else None,
            "release_artifacts": len(public_artifacts),
            "source_complete_artifacts": len(complete_artifacts),
            "source_completeness_rate": (
                round(len(complete_artifacts) / len(public_artifacts), 4)
                if public_artifacts else None
            ),
            "rendered_artifacts": len(rendered),
            "rendered_documents": len(rendered_documents),
            "rendered_manifest_bound": bool(rendered and rendered_documents) and all(
                row.get("manifest_hash") == release.get("manifest_hash")
                and row.get("source_sha256") != row.get("rendered_sha256")
                for row in [*rendered, *rendered_documents]
            ),
        },
    }


@pytest.mark.skipif(
    os.getenv("FLOWSTUDIO_RUN_WORKFLOW_BENCHMARK") != "1",
    reason="opt-in full snake benchmark",
)
def test_full_snake_replay_with_and_without_reuse(project, monkeypatch):
    assert (SNAKE / "game-core.js").is_file()
    assert (SNAKE / "index.html").is_file()
    assert browser_gate.executable(), "a local Chromium browser is required"
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    app, frozen = project

    mode = os.getenv("FLOWSTUDIO_WORKFLOW_BENCHMARK_MODE", "both")
    baseline = (
        _scenario(app, frozen, monkeypatch, disable_reuse=True)
        if mode != "optimized" else None
    )
    optimized = (
        _scenario(app, frozen, monkeypatch, disable_reuse=False)
        if mode != "baseline" else None
    )

    if baseline is not None:
        assert baseline["reuse"]["second_run_reused_nodes"] == 0
        assert baseline["resources"]["model_calls"] == 10
    if optimized is not None:
        assert optimized["reuse"]["second_run_reused_nodes"] == 4
        assert optimized["reuse"]["second_run_rerun_nodes"] == 1
        assert optimized["resources"]["model_calls"] == 6
        assert optimized["resources"]["model_calls_by_node"] == {"T1": 1, "T2": 1, "T3": 1, "T4": 1, "T5": 2}
        assert optimized["reuse"]["verification_cache"]["misses"] == 1
        assert optimized["reuse"]["verification_cache"]["hits"] == 3
        assert optimized["resources"]["browser_gates"] == 3
        assert optimized["resources"]["browser_sessions"] >= 3
        assert optimized["resources"]["canonical_runner_launches"] == 3
        assert optimized["delivery"] == {
            "release_status": "DELIVERED",
            "release_artifacts": 6,
            "source_complete_artifacts": 6,
            "source_completeness_rate": 1.0,
            "rendered_artifacts": 1,
            "rendered_documents": 1,
            "rendered_manifest_bound": True,
        }
    if baseline is not None:
        assert baseline["resources"]["browser_gates"] == 6
        assert baseline["resources"]["browser_sessions"] >= 6
        assert baseline["resources"]["canonical_runner_launches"] == 6

    output = os.getenv("FLOWSTUDIO_WORKFLOW_BENCHMARK_OUTPUT", "").strip()
    if output:
        sample = {
            "schema_version": "workflow-optimization-benchmark-sample/v1",
            "benchmark_kind": "offline-deterministic-scripted-provider",
            "baseline": baseline,
            "optimized": optimized,
        }
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(sample, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
