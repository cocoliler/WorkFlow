"""Core Template Pack loading, freezing, rendering and cache invalidation."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "backend"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from backend.execution import node_cache, verification_cache  # noqa: E402
from backend.execution.templates import (  # noqa: E402
    TemplateRegistry, TemplateRegistryError, TemplateRenderError, render,
)
from backend.execution.templates.cas import (  # noqa: E402
    gc, snapshot_bindings, verify_binding_snapshot, write_object,
)
from backend.execution.templates.contracts import TemplateVariable  # noqa: E402
from backend.execution.profile_pack import (  # noqa: E402
    ProfilePackError, VerificationProfileRegistry,
)
from backend.main import create_app  # noqa: E402
from backend.planning.contracts import compile_task_contract  # noqa: E402


def manifest(template_id="example/core", version="1.0.0", **overrides):
    return {
        "schema_version": "template-pack/v1",
        "template_id": template_id,
        "version": version,
        "kind": ["workflow"],
        "description": "test template",
        "compatibility": {
            "languages": [],
            "capabilities": [],
            "artifact_formats": [],
        },
        "variables": {},
        "workflow": {
            "stages": [],
            "roles": [],
            "verification_profile_refs": [],
        },
        "files": [],
        "documents": [],
        **overrides,
    }


def write_pack(root, content, assets=None):
    directory = (
        Path(root) / content["template_id"] / content["version"]
    )
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in (assets or {}).items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (directory / "template.json").write_text(
        json.dumps(content, ensure_ascii=False), encoding="utf-8",
    )
    return directory


class TemplateRegistryTest(unittest.TestCase):
    def test_builtin_registry_lists_and_freezes_immutable_references(self):
        registry = TemplateRegistry([
            ROOT / "backend" / "execution" / "templates" / "packs",
        ])
        listed = registry.list()
        self.assertEqual(
            [
                (row["template_id"], row["version"])
                for row in listed["packs"]
            ],
            [
                ("docs/acceptance-report", "1.0.0"),
                ("docs/acceptance-report", "2.0.0"),
                ("node-test/base", "2.0.0"),
                ("static-web/single-page", "2.0.0"),
                ("static-web/single-page", "2.1.0"),
                ("verification/static-web-baseline", "1.0.0"),
                ("verification/static-web-baseline", "2.0.0"),
            ],
        )
        frozen = registry.freeze([{
            "template_id": "docs/acceptance-report", "version": "1.0.0",
        }])
        self.assertEqual(set(frozen[0]), {
            "template_id", "version", "manifest_hash",
        })
        self.assertRegex(frozen[0]["manifest_hash"], r"^sha256:[0-9a-f]{64}$")
        detail = registry.get("docs/acceptance-report", "1.0.0")
        self.assertEqual(detail["manifest_hash"], frozen[0]["manifest_hash"])
        self.assertEqual(detail["assets"][0]["path"], "assets/acceptance-report.md")

    def test_selected_pack_is_rehashed_and_mutation_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "packs"
            copied = root / "copy"
            shutil.copytree(
                ROOT / "backend" / "execution" / "templates" / "packs",
                copied,
            )
            registry = TemplateRegistry([root])
            before = registry.freeze([{
                "template_id": "docs/acceptance-report", "version": "1.0.0",
            }])
            manifest_path = copied / "docs" / "acceptance-report-v1" / "template.json"
            manifest_path.write_text(
                manifest_path.read_text(encoding="utf-8").replace(
                    "稳定验收报告版式", "被修改的验收报告版式",
                ),
                encoding="utf-8",
            )
            with self.assertRaises(TemplateRegistryError) as caught:
                registry.freeze([{
                    "template_id": "docs/acceptance-report", "version": "1.0.0",
                }])
            self.assertEqual(caught.exception.code, "TEMPLATE_INTEGRITY_CHANGED")
            self.assertEqual(before[0]["version"], "1.0.0")

    def test_persisted_registry_rejects_reusing_a_version_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "packs"
            pack = write_pack(root, manifest(
                template_id="example/persisted", version="1.2.3",
            ))
            database = Path(directory) / "template.sqlite3"
            environment = {"FLOWSTUDIO_TEMPLATE_ROOTS": str(root)}
            with patch.dict("os.environ", environment, clear=False):
                with TestClient(create_app(database)):
                    pass
                manifest_path = pack / "template.json"
                manifest_path.write_text(
                    manifest_path.read_text(encoding="utf-8").replace(
                        "test template", "rewritten template",
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(TemplateRegistryError) as caught:
                    with TestClient(create_app(database)):
                        pass
            self.assertEqual(
                caught.exception.code, "TEMPLATE_VERSION_IMMUTABLE",
            )

    def test_persisted_profile_registry_rejects_version_rewrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profiles"
            profile_path = root / "custom" / "profile.json"
            profile_path.parent.mkdir(parents=True)
            profile = {
                "schema_version": "verification-profile-pack/v1",
                "profile_id": "custom/browser",
                "version": "1.0.0",
                "description": "first",
                "runner": "browser",
                "target_extensions": [".html"],
                "browser": {
                    "steps": [], "viewports": None,
                },
            }
            profile["browser"].pop("viewports")
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            database = Path(directory) / "profiles.sqlite3"
            environment = {"FLOWSTUDIO_PROFILE_ROOTS": str(root)}
            with patch.dict("os.environ", environment, clear=False):
                with TestClient(create_app(database)):
                    pass
                profile["description"] = "rewritten"
                profile_path.write_text(json.dumps(profile), encoding="utf-8")
                with self.assertRaises(ProfilePackError) as caught:
                    with TestClient(create_app(database)):
                        pass
            self.assertEqual(caught.exception.code, "PROFILE_VERSION_IMMUTABLE")

    def test_schema_duplicate_version_and_asset_digest_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "packs"
            unknown = manifest(**{"unexpected": True})
            write_pack(root, unknown)
            with self.assertRaises(TemplateRegistryError) as caught:
                TemplateRegistry([root])
            self.assertEqual(caught.exception.code, "TEMPLATE_SCHEMA_INVALID")

        with tempfile.TemporaryDirectory() as directory:
            first, second = Path(directory) / "a", Path(directory) / "b"
            write_pack(first, manifest())
            write_pack(second, manifest())
            with self.assertRaises(TemplateRegistryError) as caught:
                TemplateRegistry([first, second])
            self.assertEqual(caught.exception.code, "TEMPLATE_DUPLICATE_VERSION")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "packs"
            data = b"body{}\n"
            content = manifest(files=[{
                "path": "styles/base.css",
                "role": "host_file",
                "source": "assets/base.css",
                "sha256": "0" * 64,
                "required": True,
            }])
            write_pack(root, content, {"assets/base.css": data})
            with self.assertRaises(TemplateRegistryError) as caught:
                TemplateRegistry([root])
            self.assertEqual(caught.exception.code, "TEMPLATE_ASSET_DIGEST_MISMATCH")

    def test_v2_binding_values_are_normalized_and_phase_separated(self):
        registry = TemplateRegistry([
            ROOT / "backend" / "execution" / "templates" / "packs",
        ])
        bound = registry.bind([{
            "template_id": "static-web/single-page",
            "version": "2.0.0",
            "variables": {"product_name": " Demo "},
        }])
        self.assertEqual(bound[0]["variables"], {
            "entry_path": "index.html", "product_name": " Demo ",
        })
        self.assertEqual(bound[0]["schema_version"], "template-pack/v2")
        self.assertTrue(bound[0]["values_digest"].startswith("sha256:"))
        with self.assertRaises(TemplateRegistryError) as caught:
            registry.bind([{
                "template_id": "static-web/single-page",
                "version": "2.0.0",
                "variables": {},
            }])
        self.assertEqual(caught.exception.code, "TEMPLATE_VALUE_INVALID")
        with self.assertRaises(TemplateRegistryError) as caught:
            registry.bind([{
                "template_id": "docs/acceptance-report",
                "version": "2.0.0",
                "variables": {
                    "product_name": "Demo",
                    "manifest_hash": "client cannot set this",
                },
            }])
        self.assertEqual(caught.exception.code, "TEMPLATE_VALUE_INVALID")

    def test_profile_pack_and_snapshot_survive_source_removal(self):
        profiles = VerificationProfileRegistry([
            ROOT / "backend" / "execution" / "profiles" / "packs",
        ])
        self.assertIn(
            "verification/browser-baseline",
            {row["profile_id"] for row in profiles.list()["profiles"]},
        )
        profile, = profiles.bind(["verification/browser-baseline@1.0.0"])
        self.assertTrue(
            profile["profile"]["baseline_checks"]["accessible_names"],
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "packs"
            copied = root / "copy"
            shutil.copytree(
                ROOT / "backend" / "execution" / "templates" / "packs",
                copied,
            )
            registry = TemplateRegistry([root])
            bindings = registry.bind([{
                "template_id": "static-web/single-page",
                "version": "2.0.0",
                "variables": {"product_name": "Demo"},
            }])
            execution_root = Path(directory) / "execution"
            snapshot_bindings(registry, execution_root, bindings)
            orphan = write_object(execution_root, b"orphan")
            collected = gc(execution_root, {
                item["sha256"]
                for binding in bindings
                for item in [*binding["files"], *binding["documents"]]
                if item.get("source")
            })
            self.assertEqual(collected["objects_deleted"], 1)
            self.assertFalse(
                (execution_root / "template-objects" / orphan[:2] / orphan).exists(),
            )
            shutil.rmtree(copied)
            verify_binding_snapshot(execution_root, bindings)

    def test_path_traversal_absolute_control_and_links_are_rejected(self):
        for bad in ("../outside.md", "/absolute.md", "C:/drive.md", "bad\x00.md"):
            with self.subTest(path=bad), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "packs"
                write_pack(root, manifest(documents=[{
                    "path": "REPORT.md", "template": bad,
                    "role": "rendered_document",
                }]))
                with self.assertRaises(TemplateRegistryError) as caught:
                    TemplateRegistry([root])
                self.assertEqual(caught.exception.code, "TEMPLATE_PATH_INVALID")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "packs"
            pack = write_pack(root, manifest())
            outside = Path(directory) / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            try:
                (pack / "assets.txt").symlink_to(outside)
            except OSError:
                self.skipTest("file symlinks are unavailable")
            with self.assertRaises(TemplateRegistryError) as caught:
                TemplateRegistry([root])
            self.assertEqual(caught.exception.code, "TEMPLATE_LINK_DENIED")


class TemplateRendererTest(unittest.TestCase):
    def variables(self):
        return {
            "name": TemplateVariable.model_validate({
                "type": "text", "required": True, "max_length": 20,
            }),
            "count": TemplateVariable.model_validate({
                "type": "number", "required": True, "minimum": 0,
            }),
            "path": TemplateVariable.model_validate({
                "type": "path", "required": True,
            }),
        }

    def test_render_is_single_pass_bounded_and_path_safe(self):
        result = render(
            "# {{ name }}\nCount={{count}}\nPath={{path}}\n",
            self.variables(),
            {"name": "demo {{count}}", "count": 2, "path": "dist\\index.html"},
        )
        self.assertEqual(
            result["content"],
            "# demo {{count}}\nCount=2\nPath=dist/index.html\n",
        )
        self.assertEqual(
            result["sha256"],
            sha256(result["content"].encode("utf-8")).hexdigest(),
        )
        with self.assertRaises(TemplateRenderError):
            render("{{name}}", self.variables(), {
                "name": "demo", "count": 1, "path": "../outside",
            })

    def test_unknown_values_and_undeclared_placeholders_fail(self):
        values = {"name": "demo", "count": 1, "path": "index.html"}
        with self.assertRaises(TemplateRenderError):
            render("{{ name }}", self.variables(), {**values, "extra": "x"})
        with self.assertRaises(TemplateRenderError):
            render("{{unknown}}", self.variables(), values)
        with self.assertRaises(TemplateRenderError):
            render("{{ name + 1 }}", self.variables(), values)


class TemplateCacheKeyTest(unittest.TestCase):
    def test_template_reference_changes_the_stable_task_contract(self):
        task = {
            "task_id": "T1",
            "description": "实现功能",
            "source_requirement_ids": ["FR-01"],
            "acceptance_criteria": ["返回结果等于 2"],
            "deliverables": [{"id": "app", "text": "实现", "target_path": "app.py"}],
        }
        spec = {"requirements": [{
            "id": "FR-01", "text": "实现功能",
            "acceptance_criteria": ["返回结果等于 2"],
        }]}
        without = compile_task_contract(task, spec)
        first = compile_task_contract(task, spec, template_packs=[{
            "template_id": "example/core", "version": "1.0.0",
            "manifest_hash": "sha256:" + "1" * 64,
        }])
        second = compile_task_contract(task, spec, template_packs=[{
            "template_id": "example/core", "version": "1.0.1",
            "manifest_hash": "sha256:" + "2" * 64,
        }])
        self.assertNotIn("template_packs", without)
        self.assertEqual(first["template_packs"][0]["version"], "1.0.0")
        self.assertNotEqual(first["contract_hash"], second["contract_hash"])

    def test_template_manifest_changes_node_and_verification_cache_keys(self):
        node = {
            "node_id": "T1",
            "kind": "agent",
            "output_ports": [{"id": "app"}],
            "task_context": {"contract": {"contract_hash": "c" * 64}},
        }
        source = {"project_id": "project", "plan_hash": "a" * 64}
        resource = {
            "executor": "engineering.native",
            "profile_revision": "engineering.native.deepseek/v1",
            "model_ref": "model",
            "tool_registry_version": "tools/v1",
            "verification_profile_ref": "static-source/v1",
        }
        refs = lambda version: [{
            "template_id": "example/core",
            "version": version,
            "manifest_hash": "sha256:" + ("1" if version == "1.0.0" else "2") * 64,
        }]
        first = node_cache.material_key(node, source, resource, {
            "profile_revision": resource["profile_revision"],
            "check": {"kind": "python", "required_names": []},
            "template_refs": refs("1.0.0"),
        }, [])
        second = node_cache.material_key(node, source, resource, {
            "profile_revision": resource["profile_revision"],
            "check": {"kind": "python", "required_names": []},
            "template_refs": refs("1.0.1"),
        }, [])
        self.assertNotEqual(first["cache_key"], second["cache_key"])
        self.assertEqual(first["template_packs"], refs("1.0.0"))

        entries = [{
            "target_path": "app.py", "sha256": "b" * 64,
            "size_bytes": 10, "role": "CODE",
        }]
        verified_first = verification_cache.cache_key(
            entries, templates=refs("1.0.0"),
        )[0]
        verified_second = verification_cache.cache_key(
            entries, templates=refs("1.0.1"),
        )[0]
        self.assertNotEqual(verified_first, verified_second)


if __name__ == "__main__":
    unittest.main()
