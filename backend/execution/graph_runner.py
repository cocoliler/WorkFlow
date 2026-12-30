"""以控制边、阶段门禁和实际产物决定节点是否可执行。"""
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from graphlib import TopologicalSorter
from pathlib import PurePosixPath
from .controls import Deferred
from .runtime import ExecutionFailure


SKIPPED = "skipped"
REVIEW_VERDICTS = {"pass", "changes_required"}
MAX_PARALLEL_NODES = 8


def parallel_limit(ir):
    """IR 声明的并发上限：显式工作流至少并行两个，计划派生按 max_parallel 取值。

    任何大于 1 的声明都按数值生效，不再用 ``== 2`` 精确匹配——否则配置成 3 或 4
    会静默退化回串行。
    """
    declared = ir.get("max_parallel")
    if isinstance(declared, bool) or not isinstance(declared, int):
        declared = 1
    if ir["source"].get("workflow_revision_id"):
        declared = max(declared, 2)
    return max(1, min(declared, MAX_PARALLEL_NODES))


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


def review_routes(ir, review_ids):
    conditions = {node["node_id"] for node in ir["nodes"] if node.get("kind") == "condition"}
    return {ref["to_node"]: ref["from_node"] for ref in ir["data_bindings"]
            if ref["type"] == "artifact_ref" and ref["to_node"] in conditions
            and ref["from_node"] in review_ids and ref["from_port"] == "report"}


def edge_matches(edge, actual, review_ids, routers):
    source, expected = edge["from"], edge["on"]
    # 既有 Review→Condition 的 success 边表示交付报告供该 Condition 分流。
    return actual == expected or (actual == "reused" and expected == "success") or (
        source in review_ids and expected == "success"
                                  and (actual == "pass" or source == routers.get(edge["to"]) and actual == "changes_required"))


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
    review_ids = {node_id for node_id, node in nodes.items() if node.get("kind") == "review"}
    routers = review_routes(ir, review_ids)
    parents = {node_id: {edge["from"] for edge in incoming[node_id]} | set(gates.get(node_id, ()))
               | set(nodes[node_id].get("required_predecessors", ())) for node_id in nodes}
    ordered = tuple(TopologicalSorter({node: sorted(required) for node, required in parents.items()}).static_order())
    reviews_before = {}
    for node_id in ordered:
        direct = parents[node_id]
        reviews_before[node_id] = (review_ids & direct).union(*(reviews_before[parent] for parent in direct))
    pending = dict.fromkeys(ordered)
    active, outcomes, evidence, repair_scopes = {}, {}, {}, {}
    open_reviews, deferred = set(), []
    verified_replacements = defaultdict(set)
    if not pending:
        raise ExecutionFailure("WORKFLOW_STALLED")
    workers = min(parallel_limit(ir), len(nodes))

    def matched_edges(node_id):
        return [edge for edge in incoming[node_id] if edge_matches(edge, outcomes[edge["from"]], review_ids, routers)]

    def repair_scope(edges):
        scope = set().union(*(repair_scopes[edge["from"]] for edge in edges))
        for edge in edges:
            if edge["on"] == "changes_required":
                source = edge["from"]
                review = routers.get(source, source)
                if review in review_ids and outcomes[review] == "changes_required":
                    scope.add(review)
        return scope

    def verify_repair(node_id, original):
        prior = {ref["to_port"]: (ref["from_node"], ref["from_port"]) for ref in artifact_inputs[original]}
        revised = {ref["to_port"]: (ref["from_node"], ref["from_port"]) for ref in artifact_inputs[node_id]}
        replacements = [(prior[port], key) for port, key in revised.items() if key != prior[port]]
        changed = set()
        for old_key, new_key in replacements:
            old, new = evidence[old_key], evidence[new_key]
            if (original not in repair_scopes[new_key[0]]
                    or PurePosixPath(old["path"]).suffix.lower() != PurePosixPath(new["path"]).suffix.lower()):
                raise ExecutionFailure("REVIEW_REPAIR_EVIDENCE_INVALID")
            if old["sha256"] != new["sha256"]:
                changed.add(old_key)
        if not changed:
            raise ExecutionFailure("REVIEW_REPAIR_EVIDENCE_INVALID")
        return changed

    def record(node_id, artifacts, outcome):
        if node_id in review_ids:
            if outcome == "changes_required":
                open_reviews.add(node_id)
            elif outcome == "pass":
                original = nodes[node_id].get("review_resolves")
                if original is not None:
                    verified_replacements[node_id] = verify_repair(node_id, original)
                    open_reviews.discard(original)
            elif outcome != SKIPPED:
                raise ExecutionFailure("REVIEW_REPORT_INVALID")
        outcomes[node_id] = outcome
        evidence.update({(node_id, item["deliverable_id"]): {**item, "node_id": node_id} for item in artifacts})

    checkpoint = checkpoint or {}
    if checkpoint.keys() - nodes.keys():
        raise ExecutionFailure("CHECKPOINT_EVIDENCE_INVALID")
    for node_id in ordered:
        if node_id not in checkpoint:
            continue
        artifacts, outcome = checkpoint[node_id]
        if (parents[node_id] - outcomes.keys()
                or node_id in review_ids and outcome not in REVIEW_VERDICTS | {SKIPPED}):
            raise ExecutionFailure("CHECKPOINT_EVIDENCE_INVALID")
        repair_scopes[node_id] = set() if outcome == SKIPPED else repair_scope(matched_edges(node_id))
        original = nodes[node_id].get("review_resolves")
        if outcome != SKIPPED and original is not None and original not in repair_scopes[node_id] & open_reviews:
            raise ExecutionFailure("CHECKPOINT_EVIDENCE_INVALID")
        del pending[node_id]
        try:
            record(node_id, artifacts, outcome)
        except (KeyError, ExecutionFailure):
            raise ExecutionFailure("CHECKPOINT_EVIDENCE_INVALID") from None

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="workflow-node") as workers_pool:
        try:
            while pending or active:
                if cancelled():
                    raise ExecutionFailure("EXECUTION_CANCELED")
                progressed = False
                paused = pausing()
                for node_id in (() if paused else list(pending)):
                    if parents[node_id] - outcomes.keys():
                        continue
                    node = nodes[node_id]
                    matched = matched_edges(node_id)
                    activated = bool(matched) if node.get("join") == "any" else len(matched) == len(incoming[node_id])
                    scope = repair_scope(matched)
                    rejected = open_reviews & reviews_before[node_id]
                    original = node.get("review_resolves")
                    # 活跃修复分支可以编排修订工作，构建与成功结束仍须通过相关评审。
                    allowed = scope | {routers.get(node_id)} if node.get("kind") not in {"build", "end"} else set()
                    if not activated or rejected - allowed or (original is not None and original not in scope & rejected):
                        skip_node(node_id)
                        repair_scopes[node_id] = set()
                        record(node_id, [], SKIPPED)
                        del pending[node_id]
                        progressed = True
                        continue
                    if len(active) >= workers:
                        continue
                    if any(outcomes[parent] != "success" for parent in node.get("required_predecessors", ())):
                        raise ExecutionFailure("EXECUTION_REQUIRED_PREDECESSOR_UNAVAILABLE")
                    obsolete = set().union(*(verified_replacements[review] for review in reviews_before[node_id]))
                    refs = [((ref["from_node"], ref["from_port"]), ref["to_port"]) for ref in artifact_inputs[node_id]]
                    if any(key in obsolete for key, _ in refs):
                        raise ExecutionFailure("REVIEW_REPAIRED_INPUT_STALE")
                    try:
                        inputs = [{**evidence[key], "input_port": port} for key, port in refs]
                    except KeyError:
                        raise ExecutionFailure("EXECUTION_REQUIRED_INPUT_UNAVAILABLE") from None
                    if original is not None:
                        verify_repair(node_id, original)
                    repair_scopes[node_id] = scope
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
    if open_reviews:
        raise ExecutionFailure("REVIEW_CHANGES_REQUIRED")
    end = next((node_id for node_id, node in nodes.items() if node.get("kind") == "end"), None)
    if end is not None and outcomes[end] != "success":
        raise ExecutionFailure("WORKFLOW_END_INACTIVE")
