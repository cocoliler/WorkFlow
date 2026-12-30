"""Render release-bound documentation without mutating source artifacts."""

from __future__ import annotations

from hashlib import sha256
import re

from .compiler import digest


RULE_VERSION = "release-render/v1"
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_.]*)\s*\}\}")
_TEXT_SUFFIXES = (".md", ".txt", ".rst")


def context(manifest):
    cases = manifest.get("tests", {}).get("cases", ())
    browser = [
        row for row in cases
        if str(row.get("case_id", "")) == "browser"
        or str(row.get("case_id", "")).startswith("browser:")
    ]
    browser_passed = sum(row.get("status") == "PASS" for row in browser)
    browser_status = (
        "PASS" if browser and browser_passed == len(browser)
        else "FAIL" if browser else "NOT_RUN"
    )
    tests = manifest.get("tests", {})
    return {
        "release_id": manifest["release_id"],
        "release_name": manifest.get("name", ""),
        "manifest_hash": manifest["manifest_hash"],
        "generated_at": manifest["created_at"],
        "artifact_count": len(manifest.get("artifacts", ())),
        "verification.cases": ",".join(
            str(row.get("case_id")) for row in cases
        ),
        "tests.passed": str(tests.get("passed", 0)),
        "tests.failed": str(tests.get("failed", 0)),
        "tests.not_run": str(tests.get("not_run", 0)),
        "tests.cold_passed": str(tests.get("cold_passed", 0)),
        "browser.status": browser_status,
        "browser.passed": str(browser_passed),
        "source_runs": ",".join(
            str(row.get("run_id")) for row in manifest.get("source_runs", ())
        ),
    }


def render(data, values):
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return data, False

    def replace(match):
        key = match.group(1)
        return values.get(key, match.group(0))

    rendered = _PLACEHOLDER.sub(replace, text)
    return rendered.encode("utf-8"), rendered != text


def render_documents(files, manifest):
    values = context(manifest)
    rendered_files, records = [], []
    for item in files:
        suffix = "." + item["path"].rsplit(".", 1)[-1].casefold() if "." in item["path"] else ""
        if item.get("role") != "DOC" and suffix not in _TEXT_SUFFIXES:
            rendered_files.append(item)
            continue
        data, changed = render(item["data"], values)
        if not changed:
            rendered_files.append(item)
            continue
        rendered_sha256 = sha256(data).hexdigest()
        rendered_files.append({
            **item,
            "data": data,
            "sha256": rendered_sha256,
            "size_bytes": len(data),
        })
        records.append({
            "path": item["path"],
            "source_sha256": item["sha256"],
            "rendered_sha256": rendered_sha256,
            "size_bytes": len(data),
            "manifest_hash": manifest["manifest_hash"],
            "render_rule_version": RULE_VERSION,
            "source_kind": "WORKFLOW_RENDERED",
        })
    return rendered_files, records


def digest_payload(manifest):
    """Manifest identity excludes the hash and derived render records."""
    return {
        key: value for key, value in manifest.items()
        if key not in {
            "manifest_hash", "rendered_artifacts", "rendered_documents",
            "generated_files",
        }
    }


def verify_manifest(manifest, claimed):
    return claimed == "sha256:" + digest(digest_payload(manifest))


__all__ = [
    "RULE_VERSION",
    "context",
    "digest_payload",
    "render",
    "render_documents",
    "verify_manifest",
]
