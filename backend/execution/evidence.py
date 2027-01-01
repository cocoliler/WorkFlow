"""Verified evidence paths, copies, and recovery from committed node outputs."""

from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
from uuid import UUID

from . import journal
from .real_runtime import _candidate_stem
from .runtime import (ExecutionFailure, _Workspace, _check_directories, _file_name, _io_path,
                      prepare_workspace)


def matches_outputs(node, artifacts):
    required = {port["id"] for port in node["output_ports"] if port["required"]}
    return len(artifacts) == len(required) and {row["deliverable_id"] for row in artifacts} == required


def _evidence_location(artifact, *, isolated=False):
    parts = PurePosixPath(artifact["path"]).parts
    if len(parts) == 1 and not isolated:
        return (), parts[0]
    if len(parts) == 3 and parts[0] == "nodes":
        try:
            if str(UUID(parts[1])) == parts[1]:
                return parts[:2], parts[2]
        except ValueError:
            pass
    raise ExecutionFailure("INPUT_ARTIFACT_INVALID")


def read_evidence(workspace, artifact, *, isolated=False):
    directory, filename = _evidence_location(artifact, isolated=isolated)
    data = _Workspace(workspace.joinpath(*directory)).read(filename)
    if sha256(data).hexdigest() != artifact["sha256"] or len(data) != artifact["size_bytes"]:
        raise ExecutionFailure("INPUT_ARTIFACT_INVALID")
    return data


def _stash_file(files, stash, name, moved):
    """把共享工作区里的旧文件移入暂存目录；不直接删除，失败可回滚恢复。"""
    if stash is None:
        files.discard(name)
        return
    try:
        data = files.read(name)
    except ExecutionFailure:
        # 不存在或已不可读：沿用原语义清理，不把半成品留在根目录。
        files.discard(name)
        return
    stash.discard(name)
    stash.write(name, data)
    files.discard(name)
    moved.append(name)


def _stash_prefix(files, stash, prefix, moved):
    if not prefix or any(char in prefix for char in "/\\:") or prefix in (".", ".."):
        raise ExecutionFailure("PATH_DENIED")
    try:
        _check_directories(files.root)
        with os.scandir(_io_path(files.root)) as entries:
            names = sorted(entry.name for entry in entries if entry.name.startswith(prefix))
    except OSError:
        raise ExecutionFailure("WORKSPACE_IO_FAILED") from None
    for name in names:
        _stash_file(files, stash, name, moved)


def retract_outputs(workspace, nodes, node_ids, baseline=None, stash_dir=None):
    """把被返工节点的旧产物从共享工作区移入暂存目录（而非直接删除）。

    非隔离工作区的文件由节点身份确定性派生，写入是独占创建：返工重跑前必须
    清出根目录，否则节点会撞上自己的旧文件而被拒绝为 PATH_DENIED。这里改为移入
    ``stash_dir`` 并在数据库归档证据：只有新证据提交成功才真正取代旧产物；本轮
    失败或取消时由宿主按归档回滚恢复文件与证据。隔离工作区中旧文件位于各自
    尝试目录，无需移动，返回空映射。
    """
    files = _Workspace(workspace)
    stash = None
    if stash_dir is not None:
        Path(stash_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
        stash = _Workspace(Path(stash_dir))
    moved = {}
    for node_id in node_ids:
        node = nodes.get(node_id)
        if node is None:
            continue
        names = []
        for name in (
            _file_name("request", node_id),
            _file_name("model-output", node_id),
            _file_name("builtin-report", node_id),
            _file_name("builtin-package", node_id).removesuffix(".json") + ".zip",
        ):
            _stash_file(files, stash, name, names)
        if baseline is not None:
            for port in baseline.files_for(node_id):
                _stash_file(files, stash, _file_name("git-base", baseline.snapshot["sha256"], port), names)
        for port in node.get("output_ports", ()):
            deliverable_id = port["id"]
            _stash_file(files, stash, _file_name("artifact", node_id, deliverable_id), names)
            _stash_prefix(files, stash, _candidate_stem(node_id, deliverable_id) + ".v", names)
        moved[node_id] = names
    return {node_id: names for node_id, names in moved.items() if names}


def restore_stashed(workspace, stash_dir, names):
    """把暂存文件移回工作区根目录，用于返工失败后的回滚。"""
    if not names:
        return
    root = Path(workspace)
    stash_path = Path(stash_dir)
    if not stash_path.is_dir():
        return
    files, stash = _Workspace(root), _Workspace(stash_path)
    for name in names:
        try:
            data = stash.read(name)
        except ExecutionFailure:
            continue
        # 该节点尚未成功提交新证据，根目录同名文件只可能是本轮未登记的残留候选；
        # 先清除再写回旧文件，确保恢复后的证据摘要与文件内容一致。
        files.discard(name)
        files.write(name, data)
        stash.discard(name)


def stage_inputs(run_workspace, node_workspace, artifacts):
    """Copy verified, explicitly bound artifacts into the current attempt only."""
    destination = _Workspace(node_workspace)
    copied, staged = set(), []
    for artifact in artifacts:
        _, filename = _evidence_location(artifact, isolated=True)
        if artifact["id"] not in copied:
            destination.write(filename, read_evidence(run_workspace, artifact, isolated=True))
            copied.add(artifact["id"])
        staged.append({**artifact, "path": filename})
    return staged


def load_checkpoint(store, root, run, ir):
    run_id = run["id"]
    with store.connect() as conn:
        conn.execute("BEGIN")
        completed = conn.execute("""SELECT n.node_id,n.status,n.outcome, EXISTS (
                SELECT 1 FROM execution_attempts a
                WHERE a.run_id=n.run_id AND a.node_id=n.node_id AND a.status='SUCCEEDED'
            ) AS accepted_attempt FROM execution_nodes n
            WHERE n.run_id=? AND (n.status='SUCCEEDED' OR n.outcome='skipped')""", (run_id,)).fetchall()
        resumed = bool(completed) or conn.execute("""SELECT 1 FROM run_events WHERE run_id=?
            AND json_extract(body_json,'$.type')='run.started' LIMIT 1 OFFSET 1""", (run_id,)).fetchone() is not None
        if not resumed:
            # 返工轮会先撤回节点证据：此时可能没有任何 SUCCEEDED 节点，但工作区与
            # 台账行仍在，必须按恢复运行打开已有目录，否则会误报 WORKSPACE_UNAVAILABLE。
            resumed = conn.execute("SELECT 1 FROM execution_rework WHERE run_id=? LIMIT 1",
                                   (run_id,)).fetchone() is not None
        artifacts = journal.artifacts(conn, run_id)

    workspace = prepare_workspace(root, run_id, resume=resumed)
    nodes = {row["node_id"]: row for row in ir["nodes"]}
    checkpoint = {row["node_id"]: ([], row["outcome"] or "success") for row in completed}
    try:
        for artifact in artifacts:
            read_evidence(workspace, artifact)
            checkpoint[artifact["node_id"]][0].append(artifact)
        for row in completed:
            node_id = row["node_id"]
            outputs, outcome = checkpoint[node_id]
            if outcome == "skipped":
                valid = row["status"] == "BLOCKED" and not outputs and not row["accepted_attempt"]
            else:
                valid = row["accepted_attempt"] and matches_outputs(nodes[node_id], outputs)
            if not valid or node_id not in nodes:
                raise ExecutionFailure("CHECKPOINT_EVIDENCE_INVALID")
    except (KeyError, ExecutionFailure):
        raise ExecutionFailure("CHECKPOINT_EVIDENCE_INVALID") from None
    return workspace, checkpoint
