"""Immutable release composition across verified execution runs.

Only bytes registered by WorkFlow evidence are eligible.  Human scratch files
are never scanned, so a release cannot silently absorb manual modifications.
"""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from uuid import UUID
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from backend.platform.contracts import new_id, timestamp
from backend.platform.services import append_event
from . import assembly, assembly_verify, document_render, journal
from .compiler import digest, dump
from .runtime import ExecutionFailure


SCHEMA_VERSION = "release-manifest/v1"
MAX_RELEASE_FILES = 2048
MAX_RELEASE_BYTES = 128 * 1024 * 1024
_RESERVED = {
    "release_manifest.json", "sha256sums", "release_readme.md", "acceptance_report.md",
}


def _normal(path):
    normalized = str(path).replace("\\", "/")
    issue = assembly.path_issue(normalized)
    if issue:
        raise ExecutionFailure("RELEASE_PATH_INVALID")
    if normalized.casefold() in _RESERVED:
        raise ExecutionFailure("RELEASE_PATH_RESERVED")
    return normalized


def _binding_contracts(binding):
    result = {}
    formats = {}
    targets = {}
    for node in binding["ir"]["nodes"]:
        context = node.get("task_context") or {}
        contract = context.get("contract") or {}
        result[node["node_id"]] = contract.get("contract_hash")
        for port in node.get("output_ports", ()):
            key = (node["node_id"], port["id"])
            formats[key] = port.get("format", "bundle/json")
            if port.get("target_path"):
                targets[key] = port["target_path"]
    return result, formats, targets


def _checks(conn, run_id):
    return [
        dict(row)
        for row in conn.execute(
            """SELECT case_id,status,exit_code,duration_ms,origin
               FROM execution_verifications WHERE run_id=?
               ORDER BY case_id""",
            (run_id,),
        )
    ]


def _behavior_proved(checks):
    return any(
        row.get("status") == "PASS"
        and (
            str(row.get("case_id", "")).startswith("canonical:")
            or assembly_verify.is_browser_check(row.get("case_id", ""))
            or str(row.get("case_id", "")).split(":")[-1]
            in {"unittest", "node-test"}
        )
        for row in checks
    )


def _run_verification(conn, run):
    checks = _checks(conn, run["id"])
    delivery = conn.execute(
        "SELECT manifest_json FROM execution_deliveries WHERE run_id=?",
        (run["id"],),
    ).fetchone()
    assembly_row = conn.execute(
        "SELECT * FROM execution_assemblies WHERE run_id=?",
        (run["id"],),
    ).fetchone()
    manifest_checks = []
    if delivery is not None:
        manifest = json.loads(delivery["manifest_json"])
        manifest_checks = manifest.get("checks", ())
    if checks and any(row["status"] == "FAIL" for row in checks):
        raise ExecutionFailure("RELEASE_VERIFICATION_FAILED")
    if manifest_checks and any(row.get("status") != "PASS" for row in manifest_checks):
        raise ExecutionFailure("RELEASE_VERIFICATION_FAILED")
    if assembly_row is not None and not manifest_checks:
        try:
            entries = json.loads(assembly_row["entries_json"])
            roles = {
                row.get("role") or assembly.classify(row["target_path"])
                for row in entries
            }
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            raise ExecutionFailure("RELEASE_VERIFICATION_REQUIRED") from None
        if "CODE" in roles and not _behavior_proved(checks):
            raise ExecutionFailure("RELEASE_VERIFICATION_REQUIRED")
        web_entry = any(
            str(row.get("target_path", "")).replace("\\", "/").rsplit("/", 1)[-1].casefold()
            == "index.html"
            for row in entries
        )
        if web_entry and not any(
            assembly_verify.is_browser_check(row["case_id"])
            and row["status"] == "PASS" for row in checks
        ):
            raise ExecutionFailure("RELEASE_VERIFICATION_REQUIRED")
    passed = bool(
        manifest_checks
        or (checks and any(row["status"] == "PASS" for row in checks))
        or (assembly_row is not None and assembly_row["status"] == "PASSED")
    )
    if not passed:
        raise ExecutionFailure("RELEASE_VERIFICATION_REQUIRED")
    refs = [row["case_id"] for row in checks if row["status"] == "PASS"]
    refs.extend(
        row["case_id"] for row in manifest_checks
        if row.get("status") == "PASS" and row.get("case_id") not in refs
    )
    return checks, refs, assembly_row, delivery


def _artifact_map(conn, run_id):
    return {
        (row["node_id"], row["deliverable_id"]): dict(row)
        for row in conn.execute(
            """SELECT id,node_id,deliverable_id,path,sha256,size_bytes
               FROM execution_evidence WHERE run_id=?""",
            (run_id,),
        )
    }


def _source_filter(source):
    return (
        set(source.get("node_ids") or ()),
        set(source.get("artifact_ids") or ()),
    )


def _selected(source, node_id, artifact_id):
    nodes, artifacts = _source_filter(source)
    return (not nodes or node_id in nodes) and (not artifacts or artifact_id in artifacts)


def _assembly_files(conn, root, run, source, contracts, targets, refs):
    row = conn.execute(
        "SELECT * FROM execution_assemblies WHERE run_id=?",
        (run["id"],),
    ).fetchone()
    if row is None or not row["archive_path"]:
        return None
    try:
        if str(UUID(run["id"])) != run["id"]:
            raise ValueError
    except ValueError:
        raise ExecutionFailure("RELEASE_ARTIFACT_UNAVAILABLE") from None
    run_root = (Path(root) / run["id"]).resolve()
    path = (run_root / row["archive_path"]).resolve()
    if not path.is_relative_to(run_root):
        raise ExecutionFailure("RELEASE_ARTIFACT_UNAVAILABLE")
    evidence = _artifact_map(conn, run["id"])
    entries = json.loads(row["entries_json"])
    result = []
    try:
        with ZipFile(path) as archive:
            for entry in entries:
                target = _normal(entry["target_path"])
                original = evidence.get((entry["node_id"], entry["deliverable_id"]), {})
                artifact_id = original.get("id")
                if not _selected(source, entry["node_id"], artifact_id):
                    continue
                try:
                    data = archive.read(target)
                except (KeyError, BadZipFile, OSError):
                    raise ExecutionFailure("RELEASE_ARTIFACT_UNAVAILABLE") from None
                if (len(data) != entry["size_bytes"]
                        or sha256(data).hexdigest() != entry["sha256"]):
                    raise ExecutionFailure("RELEASE_ARTIFACT_INTEGRITY")
                result.append({
                    "path": target,
                    "sha256": entry["sha256"],
                    "size_bytes": entry["size_bytes"],
                    "source_run_id": run["id"],
                    "source_node_id": entry["node_id"],
                    "source_deliverable_id": entry["deliverable_id"],
                    "source_artifact_id": artifact_id,
                    "task_contract_hash": contracts.get(entry["node_id"]),
                    "verification_refs": refs,
                    "source_kind": "WORKFLOW",
                    "manual_modified": False,
                    "data": data,
                })
    except (OSError, BadZipFile, KeyError, TypeError, ValueError):
        raise ExecutionFailure("RELEASE_ARTIFACT_UNAVAILABLE") from None
    return result


def _evidence_files(conn, run, source, contracts, targets, refs, read):
    delivery = conn.execute(
        "SELECT manifest_json FROM execution_deliveries WHERE run_id=?",
        (run["id"],),
    ).fetchone()
    source_names = {}
    if delivery is not None:
        manifest = json.loads(delivery["manifest_json"])
        source_names = {
            item["id"]: item["name"]
            for item in manifest.get("source_snapshot", ())
            if isinstance(item, dict) and item.get("id") and item.get("name")
        }
    result = []
    for item in journal.artifacts(conn, run["id"]):
        key = (item["node_id"], item["deliverable_id"])
        if not _selected(source, item["node_id"], item["id"]):
            continue
        target = targets.get(key) or source_names.get(item["id"])
        if target is None:
            suffix = PurePosixPath(item["path"]).suffix or ".bin"
            if item["deliverable_id"] == "package":
                target = "package.zip"
            else:
                target = f"{item['node_id']}/{item['deliverable_id']}{suffix}"
        target = _normal(target)
        try:
            data = read(run["id"], item)
        except ExecutionFailure:
            raise ExecutionFailure("RELEASE_ARTIFACT_UNAVAILABLE") from None
        if len(data) != item["size_bytes"] or sha256(data).hexdigest() != item["sha256"]:
            raise ExecutionFailure("RELEASE_ARTIFACT_INTEGRITY")
        result.append({
            "path": target,
            "sha256": item["sha256"],
            "size_bytes": item["size_bytes"],
            "source_run_id": run["id"],
            "source_node_id": item["node_id"],
            "source_deliverable_id": item["deliverable_id"],
            "source_artifact_id": item["id"],
            "task_contract_hash": contracts.get(item["node_id"]),
            "verification_refs": refs,
            "source_kind": "WORKFLOW",
            "manual_modified": False,
            "data": data,
        })
    return result


def request_hash(project_id, sources, name=None):
    return digest({"project_id": project_id, "sources": sources, "name": name})


def _template_refs(binding):
    rows = binding.get("configuration", {}).get("template_refs") or ()
    result = []
    for row in rows:
        if (not isinstance(row, dict)
                or not isinstance(row.get("template_id"), str)
                or not isinstance(row.get("version"), str)
                or not isinstance(row.get("manifest_hash"), str)
                or len(row["manifest_hash"]) != 71
                or not row["manifest_hash"].startswith("sha256:")):
            raise ExecutionFailure("RELEASE_TEMPLATE_REFERENCE_INVALID")
        result.append({
            "template_id": row["template_id"],
            "version": row["version"],
            "manifest_hash": row["manifest_hash"],
        })
    return sorted(
        result,
        key=lambda row: (row["template_id"], row["version"], row["manifest_hash"]),
    )


def create(
    conn,
    root,
    project_id,
    sources,
    *,
    idempotency_key,
    request_digest,
    name=None,
    read=None,
    request_id="",
):
    """Create an immutable directory and ZIP for one composed release."""
    prior = conn.execute(
        """SELECT * FROM execution_releases
           WHERE project_id=? AND idempotency_key=?""",
        (project_id, idempotency_key),
    ).fetchone()
    if prior is not None:
        if prior["request_hash"] != request_digest:
            raise ExecutionFailure("RELEASE_IDEMPOTENCY_CONFLICT")
        return json.loads(prior["manifest_json"])
    if not sources or len(sources) > 16:
        raise ExecutionFailure("RELEASE_SOURCE_REQUIRED")

    files, seen, runs, checks_summary, cold_checks = [], {}, [], [], []
    template_refs = {}
    total_bytes = 0
    for source in sources:
        run = conn.execute(
            "SELECT * FROM execution_runs WHERE project_id=? AND id=?",
            (project_id, source["run_id"]),
        ).fetchone()
        if run is None:
            raise ExecutionFailure("RELEASE_RUN_NOT_FOUND")
        if run["status"] != "SUCCEEDED":
            raise ExecutionFailure("RELEASE_EXECUTION_INCOMPLETE")
        binding_row = conn.execute(
            "SELECT binding_json FROM execution_bindings WHERE project_id=? AND id=?",
            (project_id, run["binding_id"]),
        ).fetchone()
        binding = json.loads(binding_row["binding_json"])
        run_templates = _template_refs(binding)
        for reference in run_templates:
            key = (reference["template_id"], reference["version"])
            previous = template_refs.get(key)
            if previous is not None and previous["manifest_hash"] != reference["manifest_hash"]:
                raise ExecutionFailure("RELEASE_TEMPLATE_CONFLICT")
            template_refs[key] = reference
        if "fixture" in str(binding.get("configuration", {}).get("profile_revision", "")).casefold():
            raise ExecutionFailure("RELEASE_FIXTURE_NOT_ALLOWED")
        checks, refs, assembly_row, delivery = _run_verification(conn, run)
        for row in checks:
            target = cold_checks if str(row["case_id"]).startswith("cold:") else checks_summary
            target.append({"run_id": run["id"], **row})
        contracts, _formats, targets = _binding_contracts(binding)
        candidates = _assembly_files(
            conn, root, run, source, contracts, targets, refs,
        )
        if candidates is None:
            candidates = _evidence_files(
                conn, run, source, contracts, targets, refs, read,
            )
        if not candidates:
            raise ExecutionFailure("RELEASE_ARTIFACT_REQUIRED")
        for item in candidates:
            item["asset_origin"] = "MODEL_ARTIFACT"
            item["template_refs"] = run_templates
        candidate_roles = {assembly.classify(item["path"]) for item in candidates}
        if (delivery is None and "CODE" in candidate_roles
                and not _behavior_proved(checks)):
            raise ExecutionFailure("RELEASE_VERIFICATION_REQUIRED")
        if (delivery is None and any(
            PurePosixPath(item["path"]).name.casefold() == "index.html"
            for item in candidates
        ) and not any(
            assembly_verify.is_browser_check(row["case_id"])
            and row["status"] == "PASS" for row in checks
        )):
            raise ExecutionFailure("RELEASE_VERIFICATION_REQUIRED")
        for item in candidates:
            key = item["path"].casefold()
            previous = seen.get(key)
            if previous is not None:
                if previous["sha256"] != item["sha256"]:
                    raise ExecutionFailure("RELEASE_PATH_CONFLICT")
                # Identical bytes from two revisions remain fully traceable.
                previous.setdefault("additional_sources", []).append({
                    "source_run_id": item["source_run_id"],
                    "source_node_id": item["source_node_id"],
                    "source_deliverable_id": item["source_deliverable_id"],
                    "source_artifact_id": item["source_artifact_id"],
                    "task_contract_hash": item["task_contract_hash"],
                    "verification_refs": item["verification_refs"],
                })
                continue
            seen[key] = item
            if len(files) >= MAX_RELEASE_FILES or total_bytes + item["size_bytes"] > MAX_RELEASE_BYTES:
                raise ExecutionFailure("RELEASE_LIMIT_EXCEEDED")
            files.append(item)
            total_bytes += item["size_bytes"]
        runs.append({
            "run_id": run["id"],
            "binding_id": run["binding_id"],
            "plan_revision_id": run["plan_revision_id"],
            "verified_cases": refs,
            "template_refs": run_templates,
        })

    release_id, now = new_id(), timestamp()
    public_files = [
        {key: value for key, value in item.items() if key != "data"}
        for item in sorted(files, key=lambda row: row["path"])
    ]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "release_id": release_id,
        "project_id": project_id,
        "name": name or project_id,
        "status": "DELIVERED",
        "created_at": now,
        "source_runs": runs,
        "template_refs": [
            template_refs[key] for key in sorted(template_refs)
        ],
        "artifacts": public_files,
        "document_binding": {
            "mode": "source-sha256",
            "manifest_file": "RELEASE_MANIFEST.json",
            "acceptance_report": "ACCEPTANCE_REPORT.md",
            "render_rule_version": document_render.RULE_VERSION,
            "paths": [
                item["path"] for item in public_files
                if PurePosixPath(item["path"]).suffix.casefold() in {".md", ".txt"}
            ],
        },
        "tests": {
            "passed": sum(row["status"] == "PASS" for row in checks_summary),
            "failed": sum(row["status"] == "FAIL" for row in checks_summary),
            "not_run": sum(row["status"] == "NOT_RUN" for row in checks_summary),
            "cases": checks_summary,
            "cold_passed": sum(row["status"] == "PASS" for row in cold_checks),
            "cold_failed": sum(row["status"] == "FAIL" for row in cold_checks),
            "cold_not_run": sum(row["status"] == "NOT_RUN" for row in cold_checks),
        },
        "delivery_stages": [
            {"stage": "EXECUTION_SUCCEEDED", "passed": True},
            {"stage": "ARTIFACTS_MATERIALIZED", "passed": True},
            {"stage": "VERIFICATION_PASSED", "passed": True},
            {"stage": "DELIVERED", "passed": True},
        ],
        "source_isolation": {
            "generated_release": True,
            "manual_modified": False,
            "manual_scratch_included": False,
        },
    }
    manifest_hash = "sha256:" + digest(manifest)
    manifest["manifest_hash"] = manifest_hash
    delivery_files, rendered_artifacts = document_render.render_documents(
        files, manifest,
    )
    if rendered_artifacts:
        manifest["rendered_artifacts"] = rendered_artifacts

    release_root = Path(root) / "releases" / release_id
    release_root.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=release_id + ".", dir=release_root.parent))
    try:
        materialized = temporary / "generated_release"
        materialized.mkdir()
        for item in delivery_files:
            target = materialized.joinpath(*PurePosixPath(item["path"]).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(item["data"])
        manifest_bytes = dump(manifest).encode("utf-8")
        (materialized / "RELEASE_MANIFEST.json").write_bytes(manifest_bytes)
        checksums = "".join(
            f"{item['sha256']}  {item['path']}\n"
            for item in delivery_files
        )
        (materialized / "SHA256SUMS").write_text(checksums, encoding="utf-8")
        readme = (
            f"# {manifest['name']}\n\n"
            f"Release: `{release_id}`\n\n"
            f"Manifest: `{manifest_hash}`\n\n"
            f"Artifacts: {len(public_files)} files from {len(runs)} verified run(s).\n\n"
            "See `ACCEPTANCE_REPORT.md` for host verification totals and case IDs.\n\n"
            "All source artifacts come from WorkFlow evidence. Manual scratch files are excluded.\n"
        )
        (materialized / "RELEASE_README.md").write_text(readme, encoding="utf-8")
        case_lines = "\n".join(
            f"- `{row['case_id']}` · {row['status']} · `{row['run_id']}`"
            for row in checks_summary
        ) or "- No individual cases recorded."
        acceptance = (
            f"# Acceptance Report\n\n"
            f"Manifest: `{manifest_hash}`\n\n"
            f"- Tests passed: {manifest['tests']['passed']}\n"
            f"- Tests failed: {manifest['tests']['failed']}\n"
            f"- Tests not run: {manifest['tests']['not_run']}\n"
            f"- Cold replay checks passed: {manifest['tests']['cold_passed']}\n"
            f"- Source runs: {len(runs)}\n"
            f"- Released artifacts: {len(public_files)}\n\n"
            f"## Verification Cases\n\n{case_lines}\n\n"
            "This report is generated by the host from frozen verification evidence.\n"
        )
        (materialized / "ACCEPTANCE_REPORT.md").write_text(acceptance, encoding="utf-8")
        archive = temporary / "release.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
            for path in sorted(materialized.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(materialized).as_posix())
        archive_sha = sha256(archive.read_bytes()).hexdigest()
        os.replace(temporary, release_root)
    except OSError:
        shutil.rmtree(temporary, ignore_errors=True)
        raise ExecutionFailure("RELEASE_WRITE_FAILED") from None

    archive_path = f"releases/{release_id}/release.zip"
    try:
        conn.execute(
            """INSERT INTO execution_releases
               (id,project_id,idempotency_key,request_hash,manifest_hash,manifest_json,
                archive_path,archive_sha256,status,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                release_id, project_id, idempotency_key, request_digest, manifest_hash,
                dump(manifest), archive_path, archive_sha, "DELIVERED", now,
            ),
        )
        append_event(
            conn, project_id, "execution", "release.created",
            {
                "release_id": release_id, "manifest_hash": manifest_hash,
                "artifact_count": len(public_files),
                "source_run_ids": [row["run_id"] for row in runs], "status": "DELIVERED",
            }, request_id,
        )
    except Exception:
        shutil.rmtree(release_root, ignore_errors=True)
        raise
    return manifest


def list_releases(conn, project_id, limit=20):
    rows = conn.execute(
        """SELECT id,manifest_hash,manifest_json,status,created_at
           FROM execution_releases WHERE project_id=?
           ORDER BY created_at DESC,id DESC LIMIT ?""",
        (project_id, limit),
    )
    return [
        {
            "id": row["id"],
            "status": row["status"],
            "manifest_hash": row["manifest_hash"],
            "created_at": row["created_at"],
            "artifact_count": len(json.loads(row["manifest_json"]).get("artifacts", ())),
            "name": json.loads(row["manifest_json"]).get("name"),
        }
        for row in rows
    ]


def get_release(conn, project_id, release_id):
    row = conn.execute(
        """SELECT id,status,manifest_hash,manifest_json,archive_path,archive_sha256,created_at
           FROM execution_releases WHERE project_id=? AND id=?""",
        (project_id, release_id),
    ).fetchone()
    if row is None:
        raise ExecutionFailure("RELEASE_NOT_FOUND")
    manifest = json.loads(row["manifest_json"])
    claimed = manifest.pop("manifest_hash", None)
    if (claimed != row["manifest_hash"]
            or not document_render.verify_manifest(manifest, claimed)):
        raise ExecutionFailure("RELEASE_MANIFEST_INTEGRITY")
    return {
        "id": row["id"],
        "status": row["status"],
        "manifest_hash": row["manifest_hash"],
        "manifest": {**manifest, "manifest_hash": claimed},
        "archive_path": row["archive_path"],
        "archive_sha256": row["archive_sha256"],
        "created_at": row["created_at"],
    }


def archive_bytes(conn, root, project_id, release_id):
    record = get_release(conn, project_id, release_id)
    base = Path(root).resolve()
    path = (base / record["archive_path"]).resolve()
    if not path.is_relative_to(base):
        raise ExecutionFailure("RELEASE_ARCHIVE_INTEGRITY")
    try:
        data = path.read_bytes()
    except OSError:
        raise ExecutionFailure("RELEASE_ARCHIVE_UNAVAILABLE") from None
    if sha256(data).hexdigest() != record["archive_sha256"]:
        raise ExecutionFailure("RELEASE_ARCHIVE_INTEGRITY")
    return data, record["archive_sha256"]


__all__ = [
    "SCHEMA_VERSION",
    "archive_bytes",
    "create",
    "get_release",
    "list_releases",
    "request_hash",
]
