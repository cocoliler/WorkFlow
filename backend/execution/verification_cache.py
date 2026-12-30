"""Content-addressed cache for host verification results.

Only primary verification can reuse cached results. Cold replay always runs
again from an independently extracted archive.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath

from backend.platform.contracts import timestamp
from .compiler import digest, dump


SCHEMA_VERSION = "verification-cache/v1"
_NON_VERIFICATION_SUFFIXES = {".md", ".txt", ".rst"}
_NON_VERIFICATION_NAMES = {"release_manifest.json", "sha256sums", "acceptance_report.md"}


def cache_key(
    entries, *, profile=None, canonical=None, browsers=None, runtime=None,
    templates=None,
):
    """Bind a result to every input that can change host verification behavior."""
    artifacts = []
    for entry in entries:
        path = str(entry.get("target_path", "")).replace("\\", "/")
        name = PurePosixPath(path).name.casefold()
        if PurePosixPath(path).suffix.casefold() in _NON_VERIFICATION_SUFFIXES:
            continue
        if name in _NON_VERIFICATION_NAMES:
            continue
        artifacts.append({
            "path": path.casefold(),
            "sha256": entry.get("sha256"),
            "size_bytes": entry.get("size_bytes"),
            "role": entry.get("role") or "CODE",
        })
    material = {
        "schema_version": SCHEMA_VERSION,
        "artifacts": sorted(
            artifacts, key=lambda item: (item["path"], str(item["sha256"])),
        ),
        "verification_profile": profile,
        "canonical_vectors": canonical or [],
        "browser_profiles": browsers or [],
        "runtime": runtime or {},
    }
    if templates:
        material["template_packs"] = list(templates)
    return digest(material), material


def lookup(conn, project_id, key):
    row = conn.execute(
        """SELECT results_json,results_hash,hit_count
           FROM execution_verification_cache
           WHERE project_id=? AND cache_key=?""",
        (project_id, key),
    ).fetchone()
    if row is None:
        return None
    try:
        results = json.loads(row["results_json"])
        if (not isinstance(results, list)
                or digest(results) != row["results_hash"]
                or any(
                    not isinstance(item, dict)
                    or not isinstance(item.get("case_id"), str)
                    or item.get("status") not in {"PASS", "FAIL", "NOT_RUN"}
                    for item in results
                )):
            raise ValueError
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        conn.execute(
            "DELETE FROM execution_verification_cache WHERE project_id=? AND cache_key=?",
            (project_id, key),
        )
        return None
    now = timestamp()
    conn.execute(
        """UPDATE execution_verification_cache
           SET hit_count=hit_count+1,last_hit_at=?
           WHERE project_id=? AND cache_key=?""",
        (now, project_id, key),
    )
    return results


def store(conn, project_id, key, results, material):
    if (not isinstance(results, list)
            or any(
                not isinstance(item, dict)
                or not isinstance(item.get("case_id"), str)
                or item.get("status") not in {"PASS", "FAIL", "NOT_RUN"}
                for item in results
            )):
        return False
    now = timestamp()
    conn.execute(
        """INSERT INTO execution_verification_cache
           (cache_key,project_id,results_hash,results_json,material_json,
            hit_count,created_at,last_hit_at)
           VALUES (?,?,?,?,?,0,?,?)
           ON CONFLICT(cache_key) DO UPDATE SET
             results_hash=excluded.results_hash,
             results_json=excluded.results_json,
             material_json=excluded.material_json,
             last_hit_at=excluded.last_hit_at""",
        (key, project_id, digest(results), dump(results), dump(material), now, now),
    )
    return True


__all__ = ["SCHEMA_VERSION", "cache_key", "lookup", "store"]
