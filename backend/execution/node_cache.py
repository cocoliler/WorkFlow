"""Content-addressed reuse of verified node artifacts across plan revisions."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat

from backend.planning.contracts import compile_task_contract
from backend.platform.contracts import new_id, timestamp
from .compiler import digest, dump
from .evidence import read_evidence
from .runtime import ExecutionFailure


CACHE_VERSION = "node-cache/v2"
ALLOWED_SUFFIXES = {
    ".py", ".md", ".txt", ".json", ".toml", ".cfg", ".ini",
    ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".svg", ".xml", ".yaml", ".yml", ".zip", ".tar",
}


class CacheMiss(LookupError):
    """No reusable entry exists, or its verified content is no longer intact."""


def _task_contract(node, source, check=None, verification_profile=None):
    task_context = node.get("task_context") or {}
    contract = task_context.get("contract")
    if isinstance(contract, dict) and contract.get("contract_hash"):
        # Bind-time enrichment may add a concrete check while preserving the
        # planning contract hash.  The check is separately included below.
        return contract
    task = {
        "task_id": node.get("source_task_id") or node["node_id"],
        "acceptance_criteria": node.get("acceptance_criteria", ()),
        "source_requirement_ids": node.get("requirement_refs", ()),
        "deliverables": [
            {"id": port["id"], "text": port.get("description", ""),
             **({"target_path": port["target_path"]} if port.get("target_path") else {})}
            for port in node.get("output_ports", ())
        ],
    }
    spec = {"requirements": [
        {"id": requirement_id, "acceptance_criteria": []}
        for requirement_id in node.get("requirement_refs", ())
    ]}
    return compile_task_contract(
        task, spec, check=check, verification_profile=verification_profile,
    )


def material_key(
    node,
    source,
    resource,
    configuration,
    input_artifacts,
    *,
    template_version=None,
    baseline_files=None,
    verification_digest=None,
):
    """Compute the exact inputs that make a verified node result reusable."""
    check = configuration.get("check")
    contract = _task_contract(
        node, source, check=check, verification_profile=resource.get("verification_profile_ref"),
    )
    dependencies = sorted(
        (
            {
                "node_id": row.get("node_id"),
                "deliverable_id": row.get("deliverable_id"),
                "sha256": row.get("sha256"),
                "size_bytes": row.get("size_bytes"),
            }
            for row in input_artifacts
        ),
        key=lambda row: (str(row["node_id"]), str(row["deliverable_id"]), str(row["sha256"])),
    )
    base_files = [
        {"id": key, **(value if isinstance(value, dict) else {"value": value})}
        for key, value in sorted((baseline_files or {}).items())
    ]
    material = {
        "cache_version": CACHE_VERSION,
        "project_id": source.get("project_id"),
        "task_contract_hash": contract.get("contract_hash"),
        "task_instruction_digest": digest({
            "objective": node.get("objective"),
            "acceptance_criteria": node.get("acceptance_criteria", ()),
            "output_ports": node.get("output_ports", ()),
            "task_context": {
                key: value
                for key, value in (node.get("task_context") or {}).items()
                if key != "contract"
            },
        }),
        "spec_refs_digest": contract.get("spec_refs_digest"),
        "dependency_artifacts": dependencies,
        "executor_profile": {
            key: resource.get(key)
            for key in ("executor", "profile_revision", "model_ref", "tool_registry_version")
        },
        "verification_profile": {
            "ref": resource.get("verification_profile_ref"),
            "check": check,
            "browser": configuration.get("verification_profile"),
            "browser_profiles": configuration.get("browser_profile_metadata"),
            "canonical_vectors": configuration.get("canonical_vector_metadata"),
            "verification_digest": verification_digest,
        },
        "template_version": (
            template_version
            or source.get("workflow_revision_hash")
            or source.get("engineering_workflow_hash")
            or source.get("package_hash")
            or source.get("plan_hash")
        ),
        "base_snapshot": (configuration.get("base_snapshot") or {}).get("sha256"),
        "base_files": base_files,
    }
    if configuration.get("template_refs"):
        material["template_packs"] = configuration["template_refs"]
    if configuration.get("template_binding_version") == 2:
        material["template_binding_version"] = 2
        material["template_binding_digests"] = [
            {
                key: row[key]
                for key in (
                    "template_id", "version", "manifest_hash",
                    "values_digest", "projection_digest",
                )
            }
            for row in configuration.get("template_bindings", ())
        ]
        material["template_projection_digest"] = configuration.get(
            "template_projection_digest",
        )
        material["template_verification_profiles"] = [
            {
                key: row[key]
                for key in (
                    "profile_id", "version", "manifest_hash",
                    "runner",
                )
            } | (
                {"entry_path": row["entry_path"]}
                if "entry_path" in row else {}
            )
            for row in configuration.get("template_verification_profiles", ())
        ]
    if configuration.get("delivery_profile"):
        material["delivery_policy"] = configuration["delivery_profile"]
    material["cache_key"] = digest(material)
    return material


def cache_key(node, source, resource, configuration, input_artifacts, **kwargs):
    return material_key(
        node, source, resource, configuration, input_artifacts, **kwargs,
    )["cache_key"]


def eligible(node, resource, configuration):
    """Only verified model-authored content is reusable.

    Human gates, build steps, external tools and fixture placeholders remain
    fresh execution facts and must never be mistaken for real deliverables.
    """
    profile = str(resource.get("profile_revision", ""))
    return (
        node.get("kind") in {"agent", "llm"}
        and "fixture" not in profile.casefold()
        and configuration.get("profile_revision") != "engineering.native.fixture/v1"
        and bool(node.get("output_ports"))
        and (node.get("task_context") or {}).get("capability") != "engineering.documentation"
    )


def _object_path(root, sha256_value):
    if not isinstance(sha256_value, str) or len(sha256_value) != 64:
        raise CacheMiss("invalid digest")
    try:
        if len(bytes.fromhex(sha256_value)) != 32:
            raise CacheMiss("invalid digest")
    except ValueError:
        raise CacheMiss("invalid digest") from None
    return Path(root) / "node-cache" / "objects" / sha256_value[:2] / sha256_value


def _write_object(root, data):
    digest_value = sha256(data).hexdigest()
    path = _object_path(root, digest_value)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if _read_object(root, digest_value, len(data)) == data:
                return digest_value
        except CacheMiss:
            # A new verified write is allowed to repair a damaged object.
            pass
    temporary = path.with_name(path.name + "." + new_id() + ".tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise CacheMiss("cache object write failed") from None
    return digest_value


def _read_object(root, digest_value, expected_size):
    path = _object_path(root, digest_value)
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != expected_size):
            raise CacheMiss("cache object metadata changed")
        data = path.read_bytes()
    except OSError:
        raise CacheMiss("cache object unavailable") from None
    if len(data) != expected_size or sha256(data).hexdigest() != digest_value:
        raise CacheMiss("cache object digest changed")
    return data


def store(conn, root, run, node, attempt, evidence, workspace, material, *, isolated=False):
    """Persist blobs first and only then publish the cache index row."""
    if not evidence:
        return False
    artifacts = []
    try:
        for item in evidence:
            data = read_evidence(workspace, item, isolated=isolated)
            stored_digest = _write_object(root, data)
            if stored_digest != item["sha256"]:
                raise CacheMiss("artifact changed while caching")
            suffix = PurePosixPath(item["path"]).suffix.casefold()
            if suffix not in ALLOWED_SUFFIXES:
                suffix = ".bin"
            artifacts.append({
                "deliverable_id": item["deliverable_id"],
                "sha256": stored_digest,
                "size_bytes": len(data),
                "suffix": suffix,
            })
        # An unverified older run must not permanently block a newer attempt
        # from becoming the reusable source.  A previously verified entry is
        # immutable unless the same run's later rework replaces it.
        conn.execute(
            """DELETE FROM execution_node_cache
               WHERE cache_key=? AND source_run_id<>?
                 AND NOT EXISTS (
                   SELECT 1 FROM execution_runs r
                   WHERE r.id=execution_node_cache.source_run_id AND r.status='SUCCEEDED'
                     AND (
                       EXISTS(SELECT 1 FROM execution_assemblies a
                              WHERE a.run_id=r.id AND a.status='PASSED')
                       OR EXISTS(SELECT 1 FROM execution_deliveries d WHERE d.run_id=r.id)
                     )
                 )""",
            (material["cache_key"], run["id"]),
        )
        now = timestamp()
        conn.execute(
            """INSERT INTO execution_node_cache
               (cache_key,project_id,source_run_id,source_node_id,source_attempt_id,
                artifacts_json,material_json,created_at,last_hit_at,hit_count)
               VALUES (?,?,?,?,?,?,?,?,?,0)
               ON CONFLICT(cache_key) DO UPDATE SET
                 source_attempt_id=excluded.source_attempt_id,
                 artifacts_json=excluded.artifacts_json,
                 material_json=excluded.material_json,
                 created_at=excluded.created_at,
                 last_hit_at=excluded.last_hit_at
               WHERE execution_node_cache.source_run_id=excluded.source_run_id""",
            (
                material["cache_key"], run["project_id"], run["id"], node["node_id"],
                attempt["id"], dump(artifacts), dump(material), now, now,
            ),
        )
        return conn.execute(
            "SELECT 1 FROM execution_node_cache WHERE cache_key=? AND source_run_id=?",
            (material["cache_key"], run["id"]),
        ).fetchone() is not None
    except (ExecutionFailure, CacheMiss, OSError, ValueError, TypeError, KeyError):
        # Caching is an optimization.  A storage failure must not turn a
        # verified execution into a failed node.
        return False


def lookup(conn, root, project_id, key):
    """Load and re-verify every cached blob before exposing a hit."""
    row = conn.execute(
        """SELECT c.*, r.status AS source_run_status,
                  EXISTS(SELECT 1 FROM execution_assemblies a
                         WHERE a.run_id=r.id AND a.status='PASSED') AS assembly_passed,
                  EXISTS(SELECT 1 FROM execution_deliveries d
                         WHERE d.run_id=r.id) AS delivery_verified
           FROM execution_node_cache c
           JOIN execution_runs r ON r.id=c.source_run_id
           WHERE c.project_id=? AND c.cache_key=?""",
        (project_id, key),
    ).fetchone()
    if (row is None or row["source_run_status"] != "SUCCEEDED"
            or not (row["assembly_passed"] or row["delivery_verified"])):
        raise CacheMiss("no completed verified source")
    try:
        artifacts = json.loads(row["artifacts_json"])
        material = json.loads(row["material_json"])
        if not isinstance(artifacts, list) or not artifacts:
            raise CacheMiss("empty cache manifest")
        verified = []
        for item in artifacts:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("deliverable_id"), str)
                    or type(item.get("size_bytes")) is not int
                    or not isinstance(item.get("suffix"), str)):
                raise CacheMiss("invalid cache manifest")
            data = _read_object(root, item.get("sha256"), item["size_bytes"])
            verified.append({**item, "data": data})
    except (CacheMiss, ValueError, TypeError, KeyError, json.JSONDecodeError):
        conn.execute(
            "DELETE FROM execution_node_cache WHERE project_id=? AND cache_key=?",
            (project_id, key),
        )
        raise CacheMiss("cache entry invalid") from None
    conn.execute(
        """UPDATE execution_node_cache
           SET hit_count=hit_count+1,last_hit_at=?
           WHERE project_id=? AND cache_key=?""",
        (timestamp(), project_id, key),
    )
    return {
        "cache_key": key,
        "source_run_id": row["source_run_id"],
        "source_node_id": row["source_node_id"],
        "source_attempt_id": row["source_attempt_id"],
        "material": material,
        "artifacts": verified,
    }


def _quota(value=None):
    if value is not None:
        return max(0, int(value))
    raw = os.getenv("FLOWSTUDIO_EXECUTION_CACHE_MAX_BYTES", str(512 * 1024 * 1024))
    try:
        return max(0, int(raw))
    except ValueError:
        return 512 * 1024 * 1024


def _referenced_artifacts(raw):
    try:
        rows = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(rows, list):
        return None
    result = {}
    for row in rows:
        if (not isinstance(row, dict)
                or not isinstance(row.get("sha256"), str)
                or len(row["sha256"]) != 64
                or type(row.get("size_bytes")) is not int
                or row["size_bytes"] <= 0):
            return None
        result[row["sha256"]] = row["size_bytes"]
    return result or None


def gc(conn, root, *, project_id=None, max_bytes=None, protected_run_ids=()):
    """Evict invalid/stale cache entries and enforce a project or global LRU quota."""
    quota = _quota(max_bytes)
    protected_runs = set(protected_run_ids)
    rows = conn.execute(
        """SELECT c.cache_key,c.project_id,c.source_run_id,c.artifacts_json,
                  c.created_at,c.last_hit_at,
                  r.status AS source_run_status,
                  EXISTS(SELECT 1 FROM execution_assemblies a
                         WHERE a.run_id=r.id AND a.status='PASSED') AS assembly_passed,
                  EXISTS(SELECT 1 FROM execution_deliveries d WHERE d.run_id=r.id) AS delivery_verified
           FROM execution_node_cache c
           JOIN execution_runs r ON r.id=c.source_run_id"""
    ).fetchall()
    valid, delete_keys = {}, []
    for row in rows:
        artifacts = _referenced_artifacts(row["artifacts_json"])
        protected_source = row["source_run_id"] in protected_runs
        if (artifacts is None or (not protected_source and (
                row["source_run_status"] != "SUCCEEDED"
                or not (row["assembly_passed"] or row["delivery_verified"])))):
            delete_keys.append(row["cache_key"])
        else:
            valid[row["cache_key"]] = (row, artifacts)
    protected, candidates = {}, []
    for key, (row, artifacts) in valid.items():
        if project_id is not None and row["project_id"] != project_id:
            protected[key] = (row, artifacts)
        else:
            candidates.append((key, row, artifacts))
    used_refs = {
        digest_value
        for _, artifacts in protected.values()
        for digest_value in artifacts
    }
    used_bytes = 0
    candidates.sort(
        key=lambda entry: (
            entry[1]["last_hit_at"] or entry[1]["created_at"],
            entry[1]["created_at"],
            entry[0],
        ),
        reverse=True,
    )
    for key, _row, artifacts in candidates:
        new_shas = set(artifacts) - used_refs
        new_bytes = sum(artifacts[digest_value] for digest_value in new_shas)
        if used_bytes + new_bytes > quota:
            delete_keys.append(key)
            continue
        used_refs.update(new_shas)
        used_bytes += new_bytes
    for key in delete_keys:
        conn.execute("DELETE FROM execution_node_cache WHERE cache_key=?", (key,))
    objects_root = Path(root) / "node-cache" / "objects"
    removed_objects = removed_bytes = 0
    if objects_root.exists():
        for path in sorted(objects_root.glob("*/*")):
            if not path.is_file() or path.name in used_refs:
                continue
            try:
                size = path.stat().st_size
                path.unlink()
                removed_objects += 1
                removed_bytes += size
            except OSError:
                continue
        for directory in sorted(objects_root.glob("*"), reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass
        try:
            objects_root.rmdir()
        except OSError:
            pass
    return {
        "entries_deleted": len(delete_keys),
        "objects_deleted": removed_objects,
        "bytes_deleted": removed_bytes,
        "entries_kept": len(protected) + len(candidates) - sum(
            key in set(delete_keys) for key, _, _ in candidates
        ),
        "bytes_kept": used_bytes,
        "quota_bytes": quota,
    }


def stats(conn, root, project_id):
    rows = conn.execute(
        """SELECT artifacts_json FROM execution_node_cache
           JOIN execution_runs r ON r.id=execution_node_cache.source_run_id
           WHERE execution_node_cache.project_id=? AND r.status='SUCCEEDED'
             AND (
               EXISTS(SELECT 1 FROM execution_assemblies a
                      WHERE a.run_id=r.id AND a.status='PASSED')
               OR EXISTS(SELECT 1 FROM execution_deliveries d WHERE d.run_id=r.id)
             )""",
        (project_id,),
    ).fetchall()
    refs = {}
    for row in rows:
        refs.update(_referenced_artifacts(row["artifacts_json"]) or {})
    return {"entries": len(rows), "objects": len(refs), "bytes": sum(refs.values())}


__all__ = [
    "CACHE_VERSION",
    "CacheMiss",
    "cache_key",
    "eligible",
    "gc",
    "lookup",
    "material_key",
    "stats",
    "store",
]
