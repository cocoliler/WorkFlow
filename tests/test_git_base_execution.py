"""用本地临时 Git 仓库验证原生 Agent 源码修改和绑定边界。"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from backend.execution.model import ModelReply, ToolCall
from test_delivery_targets import key
from test_execution_control import events, graph, project
from test_native_execution import wait_run


ORIGINAL = b"def answer():\n    return 1\n"
UPDATED = b"def answer():\n    return 2\n"


def git(root, *args, input=None):
    # 测试仓库只使用自己的配置，避免 Windows 恢复环境变量时丢失 Git 配置中的空值。
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    result = subprocess.run(["git", "-C", str(root), *args], input=input, capture_output=True, env=env)
    if result.returncode:
        pytest.fail(f"temporary repository git {args[0]} failed: {result.stderr.decode('utf-8', errors='replace').strip()}")
    return result.stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "target-source"
    root.mkdir()
    git(root, "init", "--quiet")
    git(root, "config", "core.autocrlf", "false")
    git(root, "config", "user.email", "workflow-fixture@example.test")
    git(root, "config", "user.name", "Workflow fixture")
    (root / "src").mkdir()
    (root / "src" / "logic.py").write_bytes(ORIGINAL)
    (root / "notes.txt").write_text("tracked and outside the write grant", encoding="utf-8")
    (root / ".env.example").write_bytes(b"FEATURE_ENABLED=false\n")
    git(root, "add", ".")
    git(root, "commit", "--quiet", "-m", "Initialize source fixture")
    monkeypatch.setenv("FLOWSTUDIO_ENABLE_EXECUTION_DEEPSEEK", "1")
    monkeypatch.setenv("FLOWSTUDIO_EXECUTION_GIT_REPOSITORIES", json.dumps({"sample": str(root)}))
    return root


def binding(client, base, plan, *, files=None, repository_id="sample", definition=None, **extra):
    if files is None:
        files = [{"node_id": "work", "output_port": "patch", "path": "src/logic.py"}]
    return client.post(base + "/execution-bindings", json={
        "plan_revision_id": plan["id"], "workflow": definition or graph(human=False),
        "mode": "DEEPSEEK", "check": {"kind": "python", "required_names": ["answer"]},
        "git_base": {"repository_id": repository_id, "files": files}, **extra,
    })


def provider(*, on_write=None, changed=True):
    class Model:
        def __init__(self, _, model):
            self.model = model

        def complete(self, messages, tools, **kwargs):
            task = json.loads(messages[1]["content"])
            assert task["task_id"] == "work"
            [original] = task["workspace"]["inputs"]
            assert original["node_id"] == "git-base" and original["deliverable_id"] == "patch"
            assert original["sha256"] == sha256(ORIGINAL).hexdigest()
            reads = [json.loads(message["content"]) for message in messages if message["role"] == "tool"]
            if not reads:
                calls = (ToolCall("read-original", "read_content", {"source_kind": "input", "id": original["id"]}),)
            else:
                [read] = reads
                assert read == {"content": ORIGINAL.decode(), "sha256": original["sha256"]}
                if on_write is not None:
                    on_write()
                calls = (
                    ToolCall("write-modified", "write_candidate", {
                        "deliverable_id": "patch", "expected_sha256": None,
                        "content": (UPDATED if changed else ORIGINAL).decode(),
                    }),
                    ToolCall("submit", "submit", {}),
                )
            return ModelReply("", calls, 50, 20, 70, "tool_calls")

    return Model


def test_agent_reads_frozen_git_source_and_publishes_verified_patch(project, repo):
    app, frozen = project
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client)
        assert client.get(base + "/execution-runs").json()["git_repositories"] == ["sample"]
        response = binding(client, base, plan)
        assert response.status_code == 200, response.text
        bound = response.json()
        snapshot = bound["configuration"]["base_snapshot"]
        assert snapshot["kind"] == "git" and snapshot["head"] == head
        claim, = snapshot["files"]
        assert claim["path"] == "src/logic.py" and claim["sha256"] == sha256(ORIGINAL).hexdigest()
        assert claim["git_blob"] == git(repo, "rev-parse", "HEAD:src/logic.py").decode().strip()
        assert str(repo) not in response.text

        started = client.post(base + "/execution-runs", json={"binding_id": bound["id"]}, headers=key())
        assert started.status_code == 202, started.text
        path = base + "/execution-runs/" + started.json()["id"]
        run = wait_run(client, path)
        assert run["status"] == "SUCCEEDED", run
        artifact, = run["artifacts"]
        endpoint = path + "/artifacts/" + artifact["id"]
        assert client.get(endpoint + "?download=true").content == UPDATED
        change = client.get(endpoint).json()["git_change"]
        assert change["head"] == head and change["path"] == claim["path"]
        assert change["snapshot_sha256"] == snapshot["sha256"]
        assert change["base_sha256"] == claim["sha256"]
        assert change["sha256"] == sha256(UPDATED).hexdigest() == artifact["sha256"]
        assert "-    return 1\n+    return 2\n" in change["diff"]
        git(repo, "apply", "--check", "-", input=change["diff"].encode())
        registered, = [event for event in events(client, path) if event["type"] == "artifact.registered"]
        assert registered["payload"]["git_change"] == change
        assert "nodes/" in artifact["path"] and not Path(artifact["path"]).is_absolute()

    assert (repo / "src" / "logic.py").read_bytes() == ORIGINAL
    assert git(repo, "rev-parse", "HEAD").decode().strip() == head
    assert git(repo, "status", "--porcelain") == b""


@pytest.mark.parametrize("path", ["../logic.py", "src\\logic.py", "/src/logic.py", "C:logic.py", "src/logic.py:meta",
                                  "src/logic.py.", "src/LOGIC.PY", "src/LOGIC~1.PY", "src/con.py", ".git/config.py"])
def test_binding_rejects_noncanonical_or_untracked_source_paths(project, repo, path):
    app, frozen = project
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client)
        response = binding(client, base, plan, files=[{"node_id": "work", "output_port": "patch", "path": path}])
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] in {"GIT_BASE_PATH_INVALID", "GIT_BASE_FILE_UNTRACKED"}


@pytest.mark.parametrize("mutation,code", [
    ("changed", "GIT_BASE_DIRTY"), ("staged", "GIT_BASE_DIRTY"), ("untracked", "GIT_BASE_DIRTY"),
    ("new-head", "GIT_BASE_MOVED"),
])
def test_binding_is_rechecked_before_run_creation(project, repo, mutation, code):
    app, frozen = project
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client)
        response = binding(client, base, plan)
        assert response.status_code == 200, response.text
        if mutation in {"changed", "staged"}:
            (repo / "src" / "logic.py").write_bytes(UPDATED)
            if mutation == "staged":
                git(repo, "add", "src/logic.py")
                (repo / "src" / "logic.py").write_bytes(ORIGINAL)
        elif mutation == "untracked":
            (repo / "new.txt").write_text("untracked", encoding="utf-8")
        else:
            git(repo, "commit", "--quiet", "--allow-empty", "-m", "Advance HEAD")
        started = client.post(base + "/execution-runs", json={"binding_id": response.json()["id"]}, headers=key())
        assert started.status_code == 409, started.text
        assert started.json()["error"]["code"] == code


def test_git_baseline_changed_during_model_call_prevents_publication(project, repo):
    app, frozen = project
    with TestClient(app(execution_provider_factory=provider(
            on_write=lambda: (repo / "notes.txt").write_text("edited", encoding="utf-8")))) as client:
        base, plan = frozen(client)
        response = binding(client, base, plan)
        assert response.status_code == 200, response.text
        started = client.post(base + "/execution-runs", json={"binding_id": response.json()["id"]}, headers=key())
        assert started.status_code == 202, started.text
        path = base + "/execution-runs/" + started.json()["id"]
        run = wait_run(client, path)
        assert run["status"] == "FAILED" and run["error_code"] == "GIT_BASE_DIRTY", run
        assert run["artifacts"] == []


@pytest.mark.parametrize("kind", ["symlink", "submodule"])
def test_binding_rejects_link_entries_even_when_other_file_is_granted(project, repo, kind):
    app, frozen = project
    if kind == "symlink":
        oid = git(repo, "hash-object", "-w", "--stdin", input=b"notes.txt").decode().strip()
        mode = "120000"
    else:
        oid = git(repo, "rev-parse", "HEAD").decode().strip()
        mode = "160000"
    git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{oid},linked")
    git(repo, "commit", "--quiet", "-m", "Add fixture Git link")
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client)
        response = binding(client, base, plan)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "GIT_BASE_UNSUPPORTED_ENTRY"


def test_binding_requires_registered_exact_repository_root(project, repo, monkeypatch):
    app, frozen = project
    monkeypatch.setenv("FLOWSTUDIO_EXECUTION_GIT_REPOSITORIES", json.dumps({"sample": str(repo / "src")}))
    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client)
        for code, repo_id in [("GIT_REPOSITORY_UNAUTHORIZED", "other"), ("GIT_REPOSITORY_INVALID", "sample")]:
            response = binding(client, base, plan, repository_id=repo_id)
            assert response.status_code in {409, 422}, response.text
            assert response.json()["error"]["code"] == code


def test_multiple_agents_cannot_claim_same_git_path(project, repo):
    app, frozen = project
    definition = graph(human=False)
    definition["nodes"].append({"node_id": "second", "kind": "agent", "source_task_id": "T2"})
    definition["stages"][0]["node_ids"].append("second")
    definition["control_edges"] += [{"from": "entry", "to": "second"}, {"from": "second", "to": "exit"}]

    def add_task(record):
        record["tasks"].append({**record["tasks"][0], "task_id": "T2", "name": "独立开发任务", "dependencies": []})
        return record

    with TestClient(app(execution_provider_factory=provider())) as client:
        base, plan = frozen(client, transform=add_task)
        response = binding(client, base, plan, definition=definition, files=[
            {"node_id": node, "output_port": "patch", "path": "src/logic.py"} for node in ("work", "second")
        ])
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "GIT_BASE_WRITE_CONFLICT"


def test_clean_autocrlf_checkout_freezes_committed_bytes(repo):
    from backend.execution import git_base

    git(repo, "config", "core.autocrlf", "true")
    target = repo / "src" / "logic.py"
    target.unlink()
    git(repo, "checkout-index", "--all", "--force")
    git(repo, "add", "--", "src/logic.py")
    assert target.read_bytes() == ORIGINAL.replace(b"\n", b"\r\n")
    assert git(repo, "status", "--porcelain") == b""

    snapshot = _capture(repo)
    claim, = snapshot["files"]
    assert claim["sha256"] == sha256(ORIGINAL).hexdigest()
    assert git_base.verify({"sample": repo}, snapshot, "").contents["src/logic.py"] == ORIGINAL


def test_tracked_attributes_can_disable_line_end_conversion(repo):
    from backend.discussions.errors import ApiError

    (repo / ".gitattributes").write_bytes(b"*.py -text\n")
    git(repo, "add", ".gitattributes")
    git(repo, "commit", "--quiet", "-m", "Keep exact source bytes")
    git(repo, "config", "core.autocrlf", "true")
    (repo / "src" / "logic.py").write_bytes(ORIGINAL.replace(b"\n", b"\r\n"))
    assert git(repo, "status", "--porcelain")
    with pytest.raises(ApiError) as error:
        _capture(repo)
    assert error.value.code == "GIT_BASE_DIRTY"


def test_worktree_redirect_cannot_override_registration(repo, tmp_path):
    from backend.discussions.errors import ApiError

    git(repo, "config", "core.worktree", str(tmp_path))
    with pytest.raises(ApiError) as error:
        _capture(repo)
    assert error.value.code == "GIT_REPOSITORY_INVALID"


def test_reparse_source_directory_is_never_used(repo, tmp_path):
    import os

    from backend.discussions.errors import ApiError

    source = repo / "src"
    alternate = tmp_path / "alternate"
    source.rename(alternate)
    if os.name == "nt":
        from _winapi import CreateJunction
        CreateJunction(str(alternate), str(source))
    else:
        source.symlink_to(alternate, target_is_directory=True)
    try:
        with pytest.raises(ApiError) as error:
            _capture(repo)
        assert error.value.code == "GIT_BASE_UNSUPPORTED_ENTRY"
    finally:
        if os.name == "nt":
            source.rmdir()
        else:
            source.unlink()


def _capture(repo):
    from backend.execution import git_base

    source = git_base.GitBase(repository_id="sample", files=[
        {"node_id": "work", "output_port": "patch", "path": "src/logic.py"},
    ])
    ir = {"nodes": [{"node_id": "work", "kind": "agent", "output_ports": [{"id": "patch", "required": True}]}]}
    return git_base.bind({"sample": repo}, source, ir, {"kind": "python"}, "")


@pytest.mark.parametrize("marker", ["commondir", "gitdir"])
def test_git_metadata_cannot_redirect_to_other_root(repo, tmp_path, marker):
    from backend.discussions.errors import ApiError

    (repo / ".git" / marker).write_text(str(tmp_path), encoding="utf-8")
    with pytest.raises(ApiError) as error:
        _capture(repo)
    assert error.value.code == "GIT_REPOSITORY_INVALID"


def test_standard_packed_objects_and_refs_can_be_verified(repo):
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "pack-refs", "--all")
    git(repo, "gc", "--quiet")
    assert _capture(repo)["head"] == head


def test_host_project_context_reaches_model_task_and_prompt(project, repo):
    """P1-07：宿主仓库既有角色/权限片段随任务上下文进入执行提示，避免另起一套角色体系。"""
    (repo / "src" / "roles.py").write_text(
        "ROLE_ADMIN = 'cinema_admin'\nROLE_STAFF = 'cinema_staff'\n", encoding="utf-8")
    git(repo, "add", "src/roles.py")
    git(repo, "commit", "--quiet", "-m", "Add host roles")
    seen = {}
    base_factory = provider()

    class Capturing:
        def __init__(self, api_key, model):
            self.inner = base_factory(api_key, model)
            self.model = self.inner.model

        def complete(self, messages, tools, **kwargs):
            seen["messages"] = messages
            return self.inner.complete(messages, tools, **kwargs)

    app, frozen = project
    with TestClient(app(execution_provider_factory=Capturing)) as client:
        base, plan = frozen(client)
        response = binding(client, base, plan)
        assert response.status_code == 200, response.text
        started = client.post(base + "/execution-runs", json={"binding_id": response.json()["id"]}, headers=key())
        assert started.status_code == 202, started.text
        run = wait_run(client, base + "/execution-runs/" + started.json()["id"])
        assert run["status"] == "SUCCEEDED", run
    task = json.loads(seen["messages"][1]["content"])
    host = task["engineering_context"]["host_project"]
    assert host["context"][0]["path"] == "src/roles.py"
    assert "cinema_admin" in host["context"][0]["excerpt"]
    assert "host_project" in seen["messages"][0]["content"]
