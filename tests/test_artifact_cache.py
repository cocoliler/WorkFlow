"""Cross-run content-addressed artifact cache: deterministic fingerprints and integrity checks."""

import json
from pathlib import Path

import pytest

from backend.execution.artifact_cache import ArtifactCache, fingerprint


def node_payload(**overrides):
    data = {
        "node_id": "T1",
        "source_task_id": "T1",
        "objective": "实现订单模块",
        "requirement_refs": ["R-2", "R-1"],
        "acceptance_criteria": ["可创建订单"],
        "output_ports": [
            {"id": "logic", "description": "订单逻辑", "target_path": "logic.py"},
            {"id": "notes", "description": "说明", "target_path": "NOTES.md"},
        ],
        "task_context": {"package_id": "core", "engineering_contract": {"version": 1},
                         "ui_design": {"required": False}},
    }
    data.update(overrides)
    return data


def fp_inputs():
    return dict(
        project_id="project-1",
        node=node_payload(),
        source={"spec_revision_id": "s1", "plan_revision_id": "p1", "package_hash": "sha256:aaa",
                "origin_mode": "REAL", "engineering_workflow_hash": "sha256:bbb"},
        requirements={"R-1": {"text": "创建订单"}, "R-2": {"text": "查询订单"}, "R-3": {"text": "无关需求"}},
        input_artifacts=[{"input_port": "in-2", "node_id": "T0", "deliverable_id": "b", "sha256": "b" * 64,
                          "id": "random-artifact-id", "path": "candidate-T0-b.v1.py"},
                         {"input_port": "in-1", "node_id": "T0", "deliverable_id": "a", "sha256": "a" * 64,
                          "id": "another-random", "path": "candidate-T0-a.v1.py"}],
        check={"kind": "python", "required_names": ["create_order"], "max_bytes": 16384},
        model_ref="deepseek-chat",
        profile="engineering.native.deepseek/v1",
    )


def test_fingerprint_ignores_volatile_ids_and_input_order_but_tracks_dependencies():
    base = fingerprint(**fp_inputs())
    # 随机 artifact id / 候选路径、输入顺序、无关需求都不应改变指纹。
    reordered = fp_inputs()
    reordered["input_artifacts"] = list(reversed(reordered["input_artifacts"]))
    reordered["requirements"] = {**reordered["requirements"], "R-9": {"text": "新增但未引用"}}
    assert fingerprint(**reordered) == base
    # 任务内容、契约上下文、上游产物摘要、模型、校验配置、冻结版本任一变化都要失效。
    changes = [
        ("node", node_payload(objective="实现订单与支付模块")),
        ("node", node_payload(task_context={"package_id": "core", "engineering_contract": {"version": 2}})),
        ("input_artifacts", [{"input_port": "in-1", "node_id": "T0", "deliverable_id": "a", "sha256": "c" * 64}]),
        ("check", {"kind": "python", "required_names": ["create_order", "list_orders"], "max_bytes": 16384}),
        ("model_ref", "deepseek-reasoner"),
        ("source", {"spec_revision_id": "s2", "plan_revision_id": "p1", "package_hash": "sha256:aaa",
                    "origin_mode": "REAL", "engineering_workflow_hash": "sha256:bbb"}),
    ]
    seen = {base}
    for key, value in changes:
        payload = fp_inputs()
        payload[key] = value
        changed = fingerprint(**payload)
        assert changed != base, key
        seen.add(changed)
    assert len(seen) == len(changes) + 1
    assert len(base) == 64 and all(ch in "0123456789abcdef" for ch in base)


def test_cache_store_lookup_roundtrip_and_overwrite(tmp_path):
    cache = ArtifactCache(tmp_path)
    assert cache.lookup("0" * 64) is None
    first = b"def create_order(order_id, status):\n    return {'order_id': order_id, 'status': status}\n"
    second = b"def create_order(order_id, status):\n    return {'order_id': order_id, 'status': 'pending'}\n"
    import hashlib

    entries = [
        {"deliverable_id": "logic", "sha256": hashlib.sha256(first).hexdigest(), "size_bytes": len(first), "content": first},
        {"deliverable_id": "notes", "sha256": hashlib.sha256(b"# notes\n").hexdigest(), "size_bytes": 8, "content": b"# notes\n"},
    ]
    cache.store("a" * 64, entries)
    loaded = cache.lookup("a" * 64)
    assert loaded and {item["deliverable_id"] for item in loaded} == {"logic", "notes"}
    by_id = {item["deliverable_id"]: item for item in loaded}
    assert open(by_id["logic"]["path"], "rb").read() == first
    assert by_id["notes"]["size_bytes"] == 8 and by_id["notes"]["sha256"] == entries[1]["sha256"]
    # 同指纹覆盖写入新内容后应读取到新内容
    entries[0] = {"deliverable_id": "logic", "sha256": hashlib.sha256(second).hexdigest(),
                  "size_bytes": len(second), "content": second}
    cache.store("a" * 64, entries)
    reloaded = {item["deliverable_id"]: item for item in cache.lookup("a" * 64)}
    assert open(reloaded["logic"]["path"], "rb").read() == second
    # 拒绝写入摘要不匹配的内容
    with pytest.raises(ValueError):
        cache.store("b" * 64, [{"deliverable_id": "x", "sha256": "0" * 64, "size_bytes": 1, "content": b"x"}])


def test_cache_detects_tampering_corruption_and_invalid_fingerprint(tmp_path):
    cache = ArtifactCache(tmp_path)
    data = b"verified output"
    import hashlib

    digest = hashlib.sha256(data).hexdigest()
    cache.store("c" * 64, [{"deliverable_id": "logic", "sha256": digest, "size_bytes": len(data), "content": data}])
    path = cache.lookup("c" * 64)[0]["path"]
    # 内容被篡改 → 摘要不符 → 视为 miss，绝不注入被改过的字节
    open(path, "wb").write(b"tampered output")
    assert cache.lookup("c" * 64) is None
    # 索引被篡改（结构缺失/指纹不符） → miss
    index = str(Path(path).parent.parent / "index.json")
    document = json.loads(open(index, encoding="utf-8").read())
    document["fingerprint"] = "d" * 64
    open(index, "w", encoding="utf-8").write(json.dumps(document))
    assert cache.lookup("c" * 64) is None
    assert cache.lookup("not-a-fingerprint") is None
    with pytest.raises(ValueError):
        cache.store("not-a-fingerprint", [])
    assert cache.count() == 1


def test_service_cache_helpers_roundtrip_policy_and_rework_marker(tmp_path):
    from pathlib import Path
    from uuid import uuid4

    from backend.execution.real_runtime import _candidate_stem
    from backend.execution.runtime import _Workspace, prepare_workspace
    from backend.execution.service import ExecutionService

    service = ExecutionService.__new__(ExecutionService)
    service.root = tmp_path / "storage"
    node = {"node_id": "T1", "output_ports": [{"id": "logic", "target_path": "logic.py"},
                                              {"id": "notes", "target_path": "NOTES.md"}]}
    check = {"kind": "python", "required_names": ["create_order"]}
    assert service._cache_eligible({}, "engineering.native.deepseek/v1") is True
    assert service._cache_eligible({}, "engineering.native.fixture/v1") is False
    assert service._cache_eligible({"logic": {}}, "engineering.native.deepseek/v1") is False
    assert service._cache_rework_target(None) is False
    assert service._cache_rework_target({"rework_target": True}) is True
    assert service._cache_rework_target({"rework_target": False}) is False

    key = fingerprint(**fp_inputs())
    files = prepare_workspace(tmp_path / "work1", str(uuid4()))
    workspace = _Workspace(files)
    content = "def create_order(order_id, status):\n    return {'order_id': order_id}\n".encode("utf-8")
    import hashlib

    digest = hashlib.sha256(content).hexdigest()
    evidence = []
    for port, data in (("logic", content), ("notes", b"# notes\n")):
        name = f"{_candidate_stem('T1', port)}.v1.py"
        workspace.write(name, data)
        evidence.append({"id": str(uuid4()), "deliverable_id": port, "path": name,
                         "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)})
    events = []
    service._store_cached_artifacts(key, files, evidence, node, lambda *event: events.append(event))
    assert events and events[0][0] == "artifact.cache.stored" and events[0][1]["artifacts"] == 2

    # 新工作区命中缓存：产物写入候选命名路径，内容与摘要一致
    files2 = prepare_workspace(tmp_path / "work2", str(uuid4()))
    cached = service._artifact_cache().lookup(key)
    restored = service._materialize_cached_artifacts(files2, node, check, cached)
    assert restored and {item["deliverable_id"] for item in restored} == {"logic", "notes"}
    by_id = {item["deliverable_id"]: item for item in restored}
    assert by_id["logic"]["sha256"] == digest and by_id["logic"]["path"].endswith(".v1.py")
    assert (_Workspace(files2)).read(by_id["logic"]["path"]) == content
    # 同一工作区再次物化应拒绝（避免覆盖已有候选），返回 None
    assert service._materialize_cached_artifacts(files2, node, check, cached) is None
    # 缓存条目缺失或损坏时物化返回 None 且不留下半成品
    files3 = prepare_workspace(tmp_path / "work3", str(uuid4()))
    broken = [{"deliverable_id": "logic", "path": str(tmp_path / "missing.bin"), "sha256": "0" * 64, "size_bytes": 1},
              cached[0] if cached[0]["deliverable_id"] != "logic" else cached[1]]
    assert service._materialize_cached_artifacts(files3, node, check, broken) is None
    assert not list(files3.iterdir())
