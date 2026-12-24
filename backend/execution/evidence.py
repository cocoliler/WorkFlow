"""Verified evidence paths, copies, and recovery from committed node outputs."""

from hashlib import sha256
from pathlib import PurePosixPath
from uuid import UUID

from . import journal
from .real_runtime import _candidate_stem
from .runtime import ExecutionFailure, _Workspace, _file_name, prepare_workspace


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


def retract_outputs(workspace, nodes, node_ids, baseline=None):
    """删除被撤回节点在共享工作区里的旧产物文件。

    非隔离工作区的文件由节点身份确定性派生，写入又是独占创建：返工重跑前
    若不清掉上一轮残留，节点会撞上自己的旧文件而被拒绝为 PATH_DENIED。
    只清理本轮会被重写的节点，其他节点的已验证证据保持不动。
    """
    files = _Workspace(workspace)
    for node_id in node_ids:
        node = nodes.get(node_id)
        if node is None:
            continue
        files.discard(_file_name("request", node_id))
        files.discard(_file_name("model-output", node_id))
        files.discard(_file_name("builtin-report", node_id))
        files.discard(_file_name("builtin-package", node_id).removesuffix(".json") + ".zip")
        if baseline is not None:
            for port in baseline.files_for(node_id):
                files.discard(_file_name("git-base", baseline.snapshot["sha256"], port))
        for port in node.get("output_ports", ()):
            deliverable_id = port["id"]
            files.discard(_file_name("artifact", node_id, deliverable_id))
            files.discard_prefix(_candidate_stem(node_id, deliverable_id) + ".v")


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
