"""S4.4 注册节点的文件校验、路由与归档回归。"""

from hashlib import sha256
from io import BytesIO
import json
from threading import Event
from uuid import uuid4
from zipfile import ZipFile

import pytest

from backend.execution.runtime import ExecutionFailure, _Workspace, prepare_workspace
from backend.execution.workflow_operations import execute_builtin


def setup(tmp_path):
    return prepare_workspace(tmp_path / "runs", str(uuid4()))


def add(workspace, path, data, *, node="coding", port="source"):
    _Workspace(workspace).write(path, data)
    return {
        "id": f"{node}-{port}", "path": path, "node_id": node, "deliverable_id": port,
        "sha256": sha256(data).hexdigest(), "size_bytes": len(data),
    }


def run(workspace, kind, inputs=(), *, events=None, required=(), cancelled=lambda: False):
    return execute_builtin(
        workspace, node={"node_id": kind, "kind": kind, "required_names": list(required)},
        inputs=list(inputs), emit=lambda *event: events.append(event) if events is not None else None,
        cancelled=cancelled,
    )


@pytest.mark.parametrize("kind", ["start", "end"])
def test_control_boundary_has_no_files(tmp_path, kind):
    workspace = setup(tmp_path)
    assert run(workspace, kind) == ([], "success")
    assert list(workspace.iterdir()) == []


@pytest.mark.parametrize(
    ("source", "required", "expected", "issue"),
    [
        (b"def slug(text):\n    return text.strip()\nraise RuntimeError('imports are prohibited')\n",
         ("slug",), "pass", None),
        (b"def slug():\n    continue\n", (), "changes_required", "PYTHON_SYNTAX"),
        (b"def slug():\n    return 'hello'\n", ("normalize",), "changes_required", "REQUIRED_NAMES_MISSING"),
    ],
)
def test_review_produces_verified_report_and_condition_routes(tmp_path, source, required, expected, issue):
    workspace = setup(tmp_path)
    events = []
    artifact = add(workspace, "source.py", source)
    [report], outcome = run(workspace, "review", [artifact], events=events, required=required)
    assert outcome == expected
    data = _Workspace(workspace).read(report["path"])
    body = json.loads(data)
    assert body["decision"] == expected
    assert body["checks"][0]["artifact_id"] == artifact["id"]
    assert body["checks"][0]["sha256"] == artifact["sha256"]
    assert (body["checks"][0]["issue"] or {}).get("code") == issue
    assert report["sha256"] == sha256(data).hexdigest()
    assert run(workspace, "condition", [{**report, "node_id": "review"}], events=events) == ([], expected)
    assert {event[2] for event in events if event[0] == "tool.started"} == {
        event[2] for event in events if event[0] == "tool.completed"
    }
    assert any(name == "review.completed" and facts["outcome"] == expected for name, facts, _ in events)
    assert any(name == "condition.resolved" and facts["outcome"] == expected for name, facts, _ in events)


def test_condition_rejects_forged_review_provenance(tmp_path):
    workspace = setup(tmp_path)
    source = add(workspace, "source.json", b'{"id":1}')
    [report], _ = run(workspace, "review", [source])
    with pytest.raises(ExecutionFailure, match="REVIEW_REPORT_INVALID"):
        run(workspace, "condition", [{**report, "node_id": "another"}])


def test_registered_check_requires_valid_source_before_publishing(tmp_path):
    workspace = setup(tmp_path)
    events = []
    artifact = add(workspace, "source.json", b'{"name":1,"name":2}')
    with pytest.raises(ExecutionFailure, match="STATIC_CHECK_FAILED"):
        run(workspace, "tool", [artifact], events=events, required=("name",))
    assert not list(workspace.glob("builtin-report-*"))
    assert events[-1][0] == "tool.completed"
    assert events[-1][1]["code"] == "STATIC_CHECK_FAILED"


def test_build_contains_verified_sources_and_reproducible_manifest(tmp_path):
    packages = []
    for reverse in (False, True):
        workspace = setup(tmp_path)
        sources = [
            add(workspace, "data.json", b'{"ready":true}', node="design", port="data"),
            add(workspace, "feature.py", b"def label():\n    return 'WorkFlow'\n"),
        ]
        [package], outcome = run(workspace, "build", sources[::-1] if reverse else sources)
        assert outcome == "success"
        data = _Workspace(workspace).read(package["path"])
        assert package["sha256"] == sha256(data).hexdigest()
        packages.append(data)
        with ZipFile(BytesIO(data)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["schema_version"] == "workflow-package/v1"
            assert len(manifest["files"]) == len(sources)
            assert sorted(archive.namelist()) == sorted(["manifest.json", *[r["member"] for r in manifest["files"]]])
            for item in manifest["files"]:
                assert "/" not in item["member"] and "\\" not in item["member"]
                assert sha256(archive.read(item["member"])).hexdigest() == item["sha256"]
    assert packages[0] == packages[1]


def test_builtin_refuses_tampering_and_out_of_scope_path(tmp_path):
    workspace = setup(tmp_path)
    artifact = add(workspace, "source.json", b'{"original":true}')
    for changed, code in (
        ({**artifact, "sha256": "a" * 64}, "INPUT_ARTIFACT_INVALID"),
        ({**artifact, "path": "../outside.json"}, "PATH_DENIED"),
        ({**artifact, "path": "CON.json"}, "PATH_DENIED"),
    ):
        with pytest.raises(ExecutionFailure, match=code):
            run(workspace, "build", [changed])
    assert not list(workspace.glob("*.zip"))


def test_builtin_checks_cancellation_before_writing(tmp_path):
    workspace = setup(tmp_path)
    cancelled = Event()
    artifact = add(workspace, "source.json", b'{"safe":true}')
    with pytest.raises(ExecutionFailure, match="EXECUTION_CANCELED"):
        execute_builtin(
            workspace, node={"node_id": "build", "kind": "build"}, inputs=[artifact],
            emit=lambda kind, payload, activity: cancelled.set() if kind == "tool.started" else None,
            cancelled=cancelled.is_set,
        )
    assert not list(workspace.glob("*.zip"))
