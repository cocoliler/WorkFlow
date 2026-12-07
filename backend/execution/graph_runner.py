"""以控制边、阶段门禁和实际产物决定节点是否可执行。"""
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .compiler import ordered_nodes
from .controls import Deferred
from .runtime import ExecutionFailure


SKIPPED = "skipped"


def stage_predecessors(ir):
    """带门禁的阶段等待所有先前阶段，普通阶段标签不改变依赖。"""
    previous = []
    required = {}
    for stage in ir["stages"]:
        if stage["gate"] == "all_required_succeeded":
            for node_id in stage["node_ids"]:
                required[node_id] = tuple(previous)
        previous.extend(stage["node_ids"])
    return required


def execute_graph(ir, run_node, skip_node, *, cancelled, abort, checkpoint=None, pausing=lambda: False):
    """调度已校验的图。显式工作流可并行两个已就绪节点。"""
    incoming, artifact_inputs = defaultdict(list), defaultdict(list)
    for edge in ir["control_edges"]:
        incoming[edge["to"]].append(edge)
    for ref in ir["data_bindings"]:
        if ref["type"] == "artifact_ref":
            artifact_inputs[ref["to_node"]].append(ref)
    gates = stage_predecessors(ir)
    nodes = {node["node_id"]: node for node in ir["nodes"]}
    pending = dict.fromkeys(ordered_nodes(ir))
    active, outcomes, evidence = {}, {}, {}
    deferred = []
    if not pending:
        raise ExecutionFailure("WORKFLOW_STALLED")
    workers = 2 if ir["source"]["workflow_revision_id"] else 1

    def record(node_id, artifacts, outcome):
        outcomes[node_id] = outcome
        evidence.update({(node_id, item["deliverable_id"]): {**item, "node_id": node_id} for item in artifacts})

    for node_id, result in (checkpoint or {}).items():
        del pending[node_id]
        record(node_id, *result)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="workflow-node") as workers_pool:
        try:
            while pending or active:
                if cancelled():
                    raise ExecutionFailure("EXECUTION_CANCELED")
                progressed = False
                paused = pausing()
                for node_id in (() if paused else list(pending)):
                    edges = incoming[node_id]
                    frozen = nodes[node_id].get("required_predecessors", [])
                    upstream = [edge["from"] for edge in edges]
                    if any(parent not in outcomes for parent in (*upstream, *gates.get(node_id, ()), *frozen)):
                        continue
                    matched = [outcomes[edge["from"]] == edge["on"] for edge in edges]
                    activated = any(matched) if nodes[node_id].get("join") == "any" else all(matched)
                    if not activated:
                        skip_node(node_id)
                        outcomes[node_id] = SKIPPED
                        del pending[node_id]
                        progressed = True
                        continue
                    if len(active) >= workers:
                        continue
                    if any(outcomes[parent] != "success" for parent in frozen):
                        raise ExecutionFailure("EXECUTION_REQUIRED_PREDECESSOR_UNAVAILABLE")
                    try:
                        inputs = [{**evidence[(ref["from_node"], ref["from_port"])], "input_port": ref["to_port"]}
                                  for ref in artifact_inputs[node_id]]
                    except KeyError:
                        raise ExecutionFailure("EXECUTION_REQUIRED_INPUT_UNAVAILABLE") from None
                    active[workers_pool.submit(run_node, node_id, inputs)] = node_id
                    del pending[node_id]
                    progressed = True
                if active:
                    done, _ = wait(active, timeout=0.05, return_when=FIRST_COMPLETED)
                    for future in sorted(done, key=active.__getitem__):
                        node_id = active.pop(future)
                        try:
                            record(node_id, *future.result())
                        except Deferred as waiting:
                            deferred.append(waiting)
                elif paused or (deferred and not progressed):
                    return deferred
                elif pending and not progressed:
                    raise ExecutionFailure("WORKFLOW_STALLED")
        except BaseException:
            abort.set()
            raise

    if deferred:
        return deferred
    end = next((node_id for node_id, node in nodes.items() if node.get("kind") == "end"), None)
    if end is not None and outcomes[end] != "success":
        raise ExecutionFailure("WORKFLOW_END_INACTIVE")
