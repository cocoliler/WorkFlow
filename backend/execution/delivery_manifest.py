"""交付清单、独立验证和用户验收状态。"""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import BadZipFile, ZipFile

from backend.discussions.errors import ApiError
from backend.platform.contracts import timestamp
from . import journal
from .compiler import digest, dump
from .delivery_profile import REPRODUCE
from .runtime import ExecutionFailure


def case_results(profile, evidence):
    """把验收记录中的逐用例结果映射回声明的用例集；记录缺失即视为未执行。

    清单不能只凭"产物存在"就写 PASS——否则一个用例失败或根本没跑的交付包
    仍然会被标成全部通过。
    """
    recorded = {}
    for row in evidence.get("cases") or []:
        if isinstance(row, dict) and isinstance(row.get("case_id"), str):
            recorded[row["case_id"]] = row
    results = []
    for case in profile["cases"]:
        row = recorded.get(case["id"])
        if row is None:
            status = "NOT_RUN"
        else:
            status = "PASS" if row.get("status") == "PASS" else "FAIL"
        results.append({"case_id": case["id"], "requirement_ids": case["requirement_ids"], "status": status,
                        "steps": row.get("steps") if isinstance(row, dict) else None,
                        "failure": row.get("failure") if isinstance(row, dict) else None})
    return results


def create(conn, run, binding, spec, read):
    profile = binding["ir"]["delivery"]
    artifacts = journal.artifacts(conn, run["id"])
    packages = [row for row in artifacts if row["node_id"] == profile["build_node_id"]
                and row["deliverable_id"] == "package"]
    if len(packages) != 1:
        raise ExecutionFailure("DELIVERY_PACKAGE_REQUIRED")
    package = packages[0]
    verification_row = next((row for row in artifacts if row["node_id"] == profile["check_node_id"]
                             and row["deliverable_id"] == "report"), None)
    if verification_row is None:
        raise ExecutionFailure("DELIVERY_VERIFICATION_MISSING")
    try:
        with ZipFile(BytesIO(read(package))) as archive:
            app = archive.read("app.pyz")
            evidence = json.loads(archive.read("verification.json"))
            if archive.testzip() is not None or evidence["app_sha256"] != sha256(app).hexdigest():
                raise ValueError
    except (BadZipFile, KeyError, ValueError, TypeError):
        raise ExecutionFailure("DELIVERY_PACKAGE_INVALID") from None
    required_artifacts = [package, verification_row]
    source_refs = {source["id"] for source in evidence["sources"]}
    sources = [row for row in artifacts if row["id"] in source_refs]
    if len(sources) != len(source_refs):
        raise ExecutionFailure("DELIVERY_VERIFICATION_INVALID")
    required_artifacts.extend(sources)
    for artifact in required_artifacts[1:]:
        read(artifact)

    acceptance_report = evidence.get("acceptance")
    if isinstance(acceptance_report, dict):
        if (acceptance_report.get("status") != "PASSED" or acceptance_report.get("failed_layers")
                or acceptance_report.get("schema_version") != "acceptance-report/v1"):
            raise ExecutionFailure("DELIVERY_ACCEPTANCE_INCOMPLETE")
        layer_status = {layer.get("id"): layer.get("status") for layer in acceptance_report.get("layers") or ()
                        if isinstance(layer, dict)}
        if layer_status.get("L4") != "PASS":
            raise ExecutionFailure("DELIVERY_ACCEPTANCE_INCOMPLETE")

    producer = {row["node_id"]: row["id"] for row in conn.execute("""
        SELECT n.node_id,a.id FROM execution_nodes n JOIN execution_attempts a
          ON a.run_id=n.run_id AND a.node_id=n.node_id AND a.status='SUCCEEDED'
        WHERE n.run_id=?""", (run["id"],))}
    cases = case_results(profile, evidence)
    check_nodes = []
    for row in cases:
        entry = {"case_id": row["case_id"], "requirement_ids": row["requirement_ids"],
                 "node_id": profile["check_node_id"], "attempt_id": producer[profile["check_node_id"]],
                 "status": row["status"], "evidence_id": verification_row["id"]}
        if row["steps"] is not None:
            entry["steps"] = row["steps"]
        if row["failure"] is not None:
            entry["failure"] = row["failure"]
        check_nodes.append(entry)
    failed = [row["case_id"] for row in check_nodes if row["status"] != "PASS"]
    if failed:
        raise ExecutionFailure("DELIVERY_CHECK_FAILED")
    coverage = []
    for req in spec["requirements"]:
        matched = [row for row in check_nodes if req["id"] in row["requirement_ids"]]
        if not matched:
            status = "NOT_VERIFIED"
        elif all(row["status"] == "PASS" for row in matched):
            status = "PASS"
        else:
            status = "FAIL"
        coverage.append({"requirement_id": req["id"], "status": status,
                         "checks": [row["case_id"] for row in matched],
                         "artifact_ids": [package["id"], verification_row["id"]] if matched else []})
    source = binding["ir"]["source"]
    now = timestamp()
    manifest = {"schema_version": "delivery-manifest/v1", "run_id": run["id"], "project_id": run["project_id"],
                "binding_id": binding["id"], "source": source, "ir_hash": binding["ir_hash"],
                "target_revision": "sha256:" + digest(evidence["sources"]), "source_snapshot": evidence["sources"],
                "build_profile": profile["profile"], "build_environment": profile["runtime"],
                "build_attempt_id": producer[profile["build_node_id"]],
                "artifacts": [{**row, "attempt_id": producer[row["node_id"]]} for row in required_artifacts],
                "package_contents": {"app.pyz": {"sha256": evidence["app_sha256"], "size_bytes": len(app)}},
                "checks": check_nodes, "smoke": evidence["smoke"], "coverage": coverage,
                **({"acceptance": acceptance_report} if isinstance(acceptance_report, dict) else {}),
                "delivery_requirements": spec["delivery_requirements"], "technical_constraints": spec["technical_constraints"],
                "development_constraints": spec["development_constraints"], "reproduction_commands": REPRODUCE,
                "known_limitations": ["本机 Web 运行，需要 CPython 3.11 或以上。"],
                "generated_at": now}
    manifest_hash = "sha256:" + digest(manifest)
    conn.execute("""INSERT INTO execution_deliveries (run_id,manifest_hash,manifest_json) VALUES (?,?,?)""",
                 (run["id"], manifest_hash, dump(manifest)))
    journal.append(conn, run, "delivery.manifest.created", {"manifest_hash": manifest_hash,
                   "artifact_ids": [row["id"] for row in required_artifacts], "status": "AWAITING_ACCEPTANCE"})
    return {**manifest, "manifest_hash": manifest_hash}


def status(conn, run):
    row = conn.execute("SELECT * FROM execution_deliveries WHERE run_id=?", (run["id"],)).fetchone()
    if row is None:
        return {"status": "NOT_DELIVERED", "manifest": None, "manifest_hash": None, "accepted_at": None,
                "reason": run["error_code"]}
    return {"status": "ACCEPTED" if row["accepted_at"] else "AWAITING_ACCEPTANCE",
            "manifest": json.loads(row["manifest_json"]), "manifest_hash": row["manifest_hash"],
            "accepted_at": row["accepted_at"]}


def accept(conn, run, manifest_hash, read):
    delivery = status(conn, run)
    if delivery["manifest_hash"] != manifest_hash or run["status"] != "SUCCEEDED":
        raise ApiError("REVISION_CONFLICT", "当前运行暂无可验收的对应版本产物", status=409)
    for item in delivery["manifest"]["artifacts"]:
        try:
            read(item)
        except ExecutionFailure:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "交付产物摘要已变化", status=409) from None
    if not delivery["accepted_at"]:
        now = timestamp()
        conn.execute("UPDATE execution_deliveries SET accepted_at=? WHERE run_id=?", (now, run["id"]))
        journal.append(conn, run, "delivery.accepted", {"manifest_hash": manifest_hash, "status": "ACCEPTED"})
        delivery.update(status="ACCEPTED", accepted_at=now)
    return delivery
