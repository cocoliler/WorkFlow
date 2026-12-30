"""Deterministic projection of frozen template bindings onto a compiled IR."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path


class TemplateProjectionError(ValueError):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _digest(value):
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + sha256(encoded).hexdigest()


def _target_rows(ir):
    result = {}
    for node in ir.get("nodes", ()):
        for port in node.get("output_ports", ()):
            path = port.get("target_path")
            if not path:
                continue
            normalized = str(path).replace("\\", "/")
            key = normalized.casefold()
            if key in result:
                raise TemplateProjectionError("TEMPLATE_PATH_CONFLICT")
            result[key] = {
                "node_id": node["node_id"],
                "deliverable_id": port["id"],
                "target_path": normalized,
                "format": port.get("format", "bundle/json"),
            }
    return result


def _node_profile(ir):
    language_by_suffix = {
        ".py": "python", ".js": "javascript", ".mjs": "javascript",
        ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript",
        ".tsx": "typescript", ".html": "html", ".htm": "html",
        ".css": "css",
    }
    profiles = {}
    for node in ir.get("nodes", ()):
        paths = [
            str(port.get("target_path") or "")
            for port in node.get("output_ports", ())
        ]
        profiles[node["node_id"]] = {
            "capability": (node.get("task_context") or {}).get("capability"),
            "formats": {
                port.get("format", "bundle/json")
                for port in node.get("output_ports", ())
            },
            "languages": {
                language_by_suffix[Path(path).suffix.casefold()]
                for path in paths
                if Path(path).suffix.casefold() in language_by_suffix
            },
        }
    return profiles


def _matches(profile, compatibility):
    capabilities = set(compatibility.get("capabilities") or ())
    formats = set(compatibility.get("artifact_formats") or ())
    languages = set(compatibility.get("languages") or ())
    if capabilities and profile["capability"] not in capabilities:
        return False
    if formats and profile["formats"].isdisjoint(formats):
        return False
    if languages and profile["languages"].isdisjoint(languages):
        return False
    return True


def project(bindings, ir):
    """Bind v2 host/baseline/model/document declarations to frozen targets."""
    v2 = [
        binding for binding in bindings
        if binding.get("schema_version") == "template-pack/v2"
    ]
    if not v2:
        return {
            "version": 2,
            "host_files": [],
            "documents": [],
            "verification_profile_refs": [],
            "delivery_profile_refs": [],
            "tasks": {},
        }

    targets = _target_rows(ir)
    node_profiles = _node_profile(ir)
    host_files, documents = [], []
    occupied = set()
    declared_targets = {}
    task_rows = {}
    profile_refs = set()
    delivery_profile_refs = set()

    def claim(path, code="TEMPLATE_PATH_CONFLICT"):
        normalized = str(path).replace("\\", "/")
        key = normalized.casefold()
        if key in occupied:
            raise TemplateProjectionError(code)
        occupied.add(key)
        return normalized

    for binding in v2:
        compatibility = binding.get("compatibility") or {}
        matched_nodes = [
            node_id for node_id, profile in node_profiles.items()
            if _matches(profile, compatibility)
        ]
        if not matched_nodes:
            raise TemplateProjectionError("TEMPLATE_INCOMPATIBLE")
        reference = {
            "template_id": binding["template_id"],
            "version": binding["version"],
            "manifest_hash": binding["manifest_hash"],
        }
        pack_task_ids = set()
        for item in binding.get("files", ()):
            role = item["role"]
            path = str(item["path"]).replace("\\", "/")
            if role == "host_file":
                normalized = claim(path)
                if normalized.casefold() in targets:
                    raise TemplateProjectionError("TEMPLATE_PATH_CONFLICT")
                host_files.append({
                    **deepcopy(item),
                    "path": normalized,
                    "asset_origin": "HOST_TEMPLATE",
                    "template_refs": [reference],
                })
                continue
            target = targets.get(path.casefold())
            if target is None:
                raise TemplateProjectionError("TEMPLATE_ARTIFACT_UNBOUND")
            if target["node_id"] not in matched_nodes:
                raise TemplateProjectionError("TEMPLATE_INCOMPATIBLE")
            path_key = path.casefold()
            owner = declared_targets.get(path_key)
            if owner is not None and owner != reference["template_id"]:
                raise TemplateProjectionError("TEMPLATE_PATH_CONFLICT")
            declared_targets[path_key] = reference["template_id"]
            row = task_rows.setdefault(target["node_id"], {
                "template_refs": [],
                "baseline_files": [],
                "model_artifacts": [],
            })
            if reference not in row["template_refs"]:
                row["template_refs"].append(reference)
            pack_task_ids.add(target["node_id"])
            if role == "baseline_file":
                row["baseline_files"].append({
                    **deepcopy(item),
                    "deliverable_id": target["deliverable_id"],
                    "target_path": target["target_path"],
                    "template_refs": [reference],
                })
            elif role == "model_artifact":
                row["model_artifacts"].append({
                    **deepcopy(item),
                    "deliverable_id": target["deliverable_id"],
                    "target_path": target["target_path"],
                    "template_refs": [reference],
                })

        for item in binding.get("documents", ()):
            normalized = claim(item["path"])
            reserved = normalized.casefold() in {
                "release_manifest.json", "sha256sums", "release_readme.md",
            }
            if reserved or normalized.casefold() in targets:
                raise TemplateProjectionError("TEMPLATE_PATH_CONFLICT")
            documents.append({
                **deepcopy(item),
                "path": normalized,
                "asset_origin": "HOST_GENERATED",
                "template_refs": [reference],
            })

        for node_id in matched_nodes:
            row = task_rows.setdefault(node_id, {
                "template_refs": [],
                "baseline_files": [],
                "model_artifacts": [],
            })
            if reference not in row["template_refs"]:
                row["template_refs"].append(reference)
        profile_refs.update(
            binding.get("workflow", {}).get("verification_profile_refs") or (),
        )
        delivery_profile_refs.update(
            binding.get("workflow", {}).get("delivery_profile_refs") or (),
        )

        pack_projection = {
            "reference": reference,
            "variables": binding.get("variables", {}),
            "files": binding.get("files", []),
            "documents": binding.get("documents", []),
            "workflow": binding.get("workflow", {}),
            "task_ids": sorted(set(matched_nodes) | pack_task_ids),
        }
        binding["projection_digest"] = _digest(pack_projection)

    return {
        "version": 2,
        "host_files": host_files,
        "documents": documents,
        "verification_profile_refs": sorted(profile_refs),
        "delivery_profile_refs": sorted(delivery_profile_refs),
        "tasks": {
            node_id: {
                **row,
                "template_refs": sorted(
                    row["template_refs"],
                    key=lambda item: (
                        item["template_id"], item["version"], item["manifest_hash"],
                    ),
                ),
            }
            for node_id, row in sorted(task_rows.items())
        },
    }


__all__ = ["TemplateProjectionError", "project"]
