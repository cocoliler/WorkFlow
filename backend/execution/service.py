"""执行绑定、顺序调度和可信本地工作区的应用服务。"""
import asyncio
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from threading import Event, Lock
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from backend.discussions.errors import ApiError
from backend.planning.contracts import artifact_format, compile_task_contract
from backend.platform.contracts import new_id, timestamp
from backend.platform.storage import StorageBusy
from spec_handoff import content_hash
from . import (assembly, assembly_verify, browser_gate, controls, delivery_build, delivery_manifest, delivery_profile, git_base,
               canonical_vectors as canonical_vector_registry, journal, model_nodes, node_cache,
               adaptive_budget, node_checkpoint, release_manifest, rework, verification_agent,
               verification_cache, profile_pack, delivery_policy, preview)
from .migrations import initialize
from .compiler import (DEEPSEEK_PROFILE, DELEGATION_PROFILE, PROFILE, RESOURCE, capability_issues, compile_package, deepseek_resource,
                       digest, dump, run_budget_limits, validate_executor)
from .evidence import load_checkpoint, matches_outputs, read_evidence, retract_outputs, stage_inputs
from .graph_runner import execute_graph, parallel_limit
from .real_runtime import MAX_DIFF_BYTES, _candidate_stem, _clip, _private, execute_real_node
from .runtime import ExecutionFailure, _Workspace, execute_node, prepare_workspace
from .workflow import workflow_resources
from .workflow_operations import execute_builtin
from .templates import TemplateRegistry, TemplateRegistryError
from .templates import binding as template_binding
from .templates import cas as template_cas


logger = logging.getLogger("flowstudio.execution")
MAX_PENDING = 25
MAX_DEEPSEEK_NODES = 20
CANCELED = "EXECUTION_CANCELED"


def _checklist(results):
    """把一轮检查压成进度事件载荷：界面只需要用例名与通过与否。"""
    return {"status": "PASSED" if all(item["status"] == "PASS" for item in results) else "FAILED",
            "checks": [{"case_id": item["case_id"], "status": item["status"]} for item in results]}


class ExecutionService:
    def __init__(self, store, services, packages, *, enabled, model=None, model_secret='',
                 delivery_enabled=False, git_repositories=None):
        self.store = store
        self.services = services
        self.packages = packages
        self.enabled = enabled
        self.model = model
        self.model_secret = model_secret
        self.delivery_enabled = delivery_enabled
        self.git_repositories = git_repositories or {}
        template_roots = [Path(__file__).resolve().parent / "templates" / "packs"]
        template_roots.extend(
            Path(value).expanduser()
            for value in os.getenv("FLOWSTUDIO_TEMPLATE_ROOTS", "").split(os.pathsep)
            if value.strip()
        )
        self.templates = TemplateRegistry(template_roots)
        profile_roots = [
            Path(__file__).resolve().parent / "profiles" / "packs",
        ]
        profile_roots.extend(
            Path(value).expanduser()
            for value in os.getenv("FLOWSTUDIO_PROFILE_ROOTS", "").split(os.pathsep)
            if value.strip()
        )
        self.profiles = profile_pack.VerificationProfileRegistry(profile_roots)
        self._active = {}
        self._active_lock = Lock()
        self._dispatch_lock = Lock()
        self.previews = preview.StaticPreviewManager()
        db = store.db_path.resolve()
        self.root = db.with_name(db.name + ".execution")
        self.configuration = {"profile_revision": PROFILE, "workspace_root": self.root.name,
                              "base_snapshot": {"kind": "empty_directory", "sha256": digest([])}}
        self.worker = None
        self.owner_id = new_id()
        self.stopping = False

    def start_worker(self):
        initialize(self.store)
        self._register_template_versions()
        self._register_profile_versions()
        with self.store._write() as conn:
            self._recover(conn, startup=True)
        self.stopping = False
        if self.enabled or self.model is not None:
            self.worker = asyncio.create_task(self._work())

    def _register_template_versions(self):
        """Persist the first observed digest so a version cannot be rewritten later."""
        packs = self.templates.list()["packs"]
        with self.store._write() as conn:
            for pack in packs:
                prior = conn.execute(
                    """SELECT manifest_hash FROM execution_template_versions
                       WHERE template_id=? AND version=?""",
                    (pack["template_id"], pack["version"]),
                ).fetchone()
                if prior is not None:
                    if prior["manifest_hash"] != pack["manifest_hash"]:
                        raise TemplateRegistryError(
                            "TEMPLATE_VERSION_IMMUTABLE",
                            f"{pack['template_id']}@{pack['version']}",
                        )
                    continue
                conn.execute(
                    """INSERT INTO execution_template_versions
                       (template_id,version,manifest_hash,registered_at)
                       VALUES (?,?,?,?)""",
                    (
                        pack["template_id"], pack["version"],
                        pack["manifest_hash"], timestamp(),
                    ),
                )

    def _register_profile_versions(self):
        profiles = self.profiles.list()["profiles"]
        with self.store._write() as conn:
            for profile in profiles:
                prior = conn.execute(
                    """SELECT manifest_hash FROM execution_profile_versions
                       WHERE profile_id=? AND version=?""",
                    (profile["profile_id"], profile["version"]),
                ).fetchone()
                if prior is not None:
                    if prior["manifest_hash"] != profile["manifest_hash"]:
                        raise profile_pack.ProfilePackError(
                            "PROFILE_VERSION_IMMUTABLE",
                            f"{profile['profile_id']}@{profile['version']}",
                        )
                    continue
                conn.execute(
                    """INSERT INTO execution_profile_versions
                       (profile_id,version,manifest_hash,registered_at)
                       VALUES (?,?,?,?)""",
                    (
                        profile["profile_id"], profile["version"],
                        profile["manifest_hash"], timestamp(),
                    ),
                )

    async def stop_worker(self):
        with self._active_lock:
            self.stopping = True
            for token in self._active.values():
                token.set()
        if self.worker is not None:
            await self.worker
            self.worker = None
        self.previews.stop_all()

    def _profile(self, mode, check=None, allow_delegation=False):
        if mode == "FIXTURE":
            if not self.enabled:
                raise ApiError("EXECUTION_FIXTURE_DISABLED", "本机验证运行尚未启用", status=409)
            return self.configuration, RESOURCE
        if not self.model:
            raise ApiError("EXECUTION_DEEPSEEK_DISABLED", "请先启用真实执行并配置 DeepSeek 密钥", status=409)
        resource = deepseek_resource(self.model.model, allow_delegation)
        configuration = {**self.configuration, "profile_revision": resource["profile_revision"], "check": check}
        return configuration, resource

    @staticmethod
    def _require_not_canceled(conn, run_id):
        if journal.cancel_requested(conn, run_id):
            raise ExecutionFailure(CANCELED)

    def _require_current(self, conn, source):
        """绑定、启动与调度在写事务内核对源头，避免冻结版本切换竞争。"""
        pid = source["project_id"]
        if self.services.projects.require_in(conn, pid)["archived_at"]:
            raise ApiError("EXECUTION_PROJECT_ARCHIVED", "归档项目不能启动工程执行", status=409)
        if "package_hash" in source:
            plan, state = self.packages.repo.require_verified_plan(conn, pid, source["plan_revision_id"])
            if (plan["mode"] != "REAL" or state["stale"] or state["superseded"] or not state["plan_valid"]
                    or plan["spec_revision_id"] != source["spec_revision_id"]
                    or plan["spec_hash"] != source["spec_hash"] or plan["plan_hash"] != source["plan_hash"]):
                raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "工程规划交付包的冻结来源已失效", status=409)
            return
        spec = conn.execute("""SELECT id,content_hash FROM project_spec_revisions WHERE project_id=?
                               ORDER BY revision DESC LIMIT 1""", (pid,)).fetchone()
        plan = conn.execute("""SELECT id,plan_json FROM planning_frozen_revisions
                               WHERE project_id=? AND mode='REAL' ORDER BY revision DESC LIMIT 1""", (pid,)).fetchone()
        if (source["origin_mode"] != "REAL" or spec is None or plan is None
                or spec["id"] != source["spec_revision_id"] or spec["content_hash"] != source["spec_hash"]
                or plan["id"] != source["plan_revision_id"] or json.loads(plan["plan_json"])["plan_hash"] != source["plan_hash"]):
            raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "仅可执行当前已签收规格的最新 REAL 冻结计划", status=409)

    @staticmethod
    def _binding(conn, pid, binding_id):
        row = conn.execute("SELECT binding_json FROM execution_bindings WHERE project_id=? AND id=?",
                           (pid, binding_id)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到当前项目的执行绑定")
        return json.loads(row["binding_json"])

    def package_status(self, pid, plan_id, request_id):
        package = self.packages.get(pid, plan_id, request_id)
        content = package.content
        if package.handoff.status == "AWAITING_EXECUTION_BINDING":
            compile_package(package, RESOURCE)
        issues = capability_issues(content)
        if len(content.tasks) > MAX_DEEPSEEK_NODES:
            issues.append({"message": f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个模型节点"})
        with self.store.connect() as conn:
            bound = conn.execute("""SELECT 1 FROM execution_bindings WHERE project_id=? AND plan_revision_id=?
                AND json_extract(binding_json,'$.ir.source.package_hash')=? LIMIT 1""",
                                 (pid, plan_id, package.package_hash)).fetchone()
        language_by_suffix = {
            ".py": "python", ".js": "javascript", ".mjs": "javascript",
            ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript",
            ".tsx": "typescript", ".html": "html", ".htm": "html",
            ".css": "css",
        }
        compatibility = {
            "languages": sorted({
                language_by_suffix[Path(str(item.target_path)).suffix.casefold()]
                for task in content.tasks
                for item in task.deliverables
                if item.target_path
                and Path(str(item.target_path)).suffix.casefold() in language_by_suffix
            }),
            "capabilities": sorted({
                row.capability
                for row in content.capability_requirements.engineering
            }),
            "artifact_formats": sorted({
                artifact_format(item.model_dump(mode="json"))
                for task in content.tasks
                for item in task.deliverables
            }),
        }
        return {"plan_revision_id": plan_id, "package_hash": package.package_hash,
                "status": package.handoff.status, "reasons": package.handoff.reasons,
                "registered": package.handoff.registered, "bound": bound is not None,
                "task_count": len(content.tasks),
                "work_package_count": sum(row.kind == "WORK_PACKAGE" for row in content.modules),
                "compatibility": compatibility,
                "real_issues": issues}

    def canonical_vectors(self, pid):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
        profiles = []
        for row in self.profiles.list()["profiles"]:
            if row["runner"] != "canonical":
                continue
            profile = self.profiles.bind([{
                "profile_id": row["profile_id"], "version": row["version"],
            }])[0]
            profiles.append({
                **profile["profile"],
                "profile_hash": digest(profile["profile"]),
                "version": profile["version"],
                "manifest_hash": profile["manifest_hash"],
            })
        return {
            "schema_version": canonical_vector_registry.SCHEMA_VERSION,
            "profiles": sorted(
                profiles, key=lambda row: row["profile_id"],
            ),
        }

    def browser_profiles(self, pid):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
        profiles = []
        for row in self.profiles.list()["profiles"]:
            if row["runner"] != "browser":
                continue
            profile = self.profiles.bind([{
                "profile_id": row["profile_id"], "version": row["version"],
            }])[0]
            profiles.append({
                "profile_id": profile["profile_id"],
                "profile_hash": digest(profile["profile"]),
                "version": profile["version"],
                "manifest_hash": profile["manifest_hash"],
                "steps": profile["profile"].get("steps", []),
            })
        return {
            "schema_version": "browser-profiles/v1",
            "profiles": sorted(
                profiles, key=lambda row: row["profile_id"],
            ),
        }

    def template_packs(self, pid):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
        return self.templates.list()

    def template_pack(self, pid, template_id, version):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
        try:
            return self.templates.get(template_id, version)
        except TemplateRegistryError as error:
            raise ApiError(error.code, "找不到指定版本的宿主模板", status=404) from None

    def verification_profiles(self, pid):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
        return self.profiles.list()

    def _freeze_templates(self, references):
        try:
            return self.templates.freeze(references)
        except TemplateRegistryError as error:
            raise ApiError(
                error.code, "模板引用、版本或完整性校验失败", status=422,
            ) from None

    def _bind_templates(self, selections):
        try:
            bound = self.templates.bind(selections)
            for kind in ("scaffold", "documentation"):
                if sum(kind in row.get("kind", ()) for row in bound) > 1:
                    raise TemplateRegistryError("TEMPLATE_BINDING_CONFLICT")
            return bound
        except TemplateRegistryError as error:
            raise ApiError(
                error.code, "模板引用、变量、版本或完整性校验失败", status=422,
            ) from None

    def _bind_canonical_vectors(self, values):
        if values in (None, []):
            return [], [], []
        profiles, runs = {}, {}
        try:
            for row in values:
                profile_id = row.get("profile_id") if isinstance(row, dict) else None
                if not isinstance(profile_id, str):
                    raise ExecutionFailure("CANONICAL_VECTOR_PROFILE_INVALID")
                resolved = self.profiles.latest(profile_id, "canonical")
                profiles[profile_id] = resolved["profile"]
                runs[(profile_id, resolved["version"])] = resolved
            normalized = canonical_vector_registry.validate_bindings(
                values, profiles,
            )
        except (ExecutionFailure, profile_pack.ProfilePackError):
            raise ApiError(
                "CANONICAL_VECTOR_PROFILE_INVALID",
                "canonical vectors 配置或目标路径无效",
                status=422,
            ) from None
        metadata = canonical_vector_registry.metadata(normalized, profiles)
        resolved_runs = []
        for binding, item in zip(normalized, metadata):
            profile = runs[
                (binding["profile_id"], self.profiles.latest(
                    binding["profile_id"], "canonical",
                )["version"])
            ]
            resolved_runs.append({
                "profile_id": profile["profile_id"],
                "version": profile["version"],
                "manifest_hash": profile["manifest_hash"],
                "target_path": binding["target_path"],
                "profile": profile["profile"],
            })
            item["version"] = profile["version"]
            item["manifest_hash"] = profile["manifest_hash"]
        return normalized, metadata, resolved_runs

    def _bind_browser_profiles(self, values):
        if values in (None, []):
            return [], [], []
        known = {
            row["profile_id"]
            for row in self.profiles.list()["profiles"]
            if row["runner"] == "browser"
        }
        try:
            normalized = browser_gate.validate_bindings(values, known)
            runs, metadata = [], []
            for binding in normalized:
                profile = self.profiles.latest(
                    binding["profile_id"], "browser",
                )
                metadata.append({
                    "profile_id": binding["profile_id"],
                    "profile_hash": digest(profile["profile"]),
                    "version": profile["version"],
                    "manifest_hash": profile["manifest_hash"],
                    "entry_path": binding["entry_path"],
                })
                runs.append({
                    "profile_id": profile["profile_id"],
                    "version": profile["version"],
                    "manifest_hash": profile["manifest_hash"],
                    "runner": "browser",
                    "entry_path": binding["entry_path"],
                    "profile": profile["profile"],
                    "case_id": "browser:" + binding["profile_id"],
                })
        except (
            ExecutionFailure, profile_pack.ProfilePackError,
        ):
            raise ApiError(
                "BROWSER_PROFILE_BINDING_INVALID",
                "浏览器宿主 Profile 或入口路径无效",
                status=422,
            ) from None
        return normalized, metadata, runs

    def _resolve_template_profiles(self, projection, bindings, ir):
        try:
            profiles = self.profiles.bind(
                projection.get("verification_profile_refs") or (),
            )
        except profile_pack.ProfilePackError as error:
            raise ApiError(
                error.code,
                "模板引用的验证 Profile 无效或完整性发生变化",
                status=422,
            ) from None
        targets = [
            str(port.get("target_path") or "").replace("\\", "/")
            for node in ir.get("nodes", ())
            for port in node.get("output_ports", ())
            if port.get("target_path")
        ]
        result = []
        for profile in profiles:
            if profile["runner"] == "command":
                result.append({
                    "profile_id": profile["profile_id"],
                    "version": profile["version"],
                    "manifest_hash": profile["manifest_hash"],
                    "runner": profile["runner"],
                    "profile": profile["profile"],
                    "case_id": (
                        "command:" + profile["profile_id"] + "@"
                        + profile["version"]
                    ),
                })
                continue
            if profile["runner"] != "browser":
                raise ApiError(
                    "TEMPLATE_PROFILE_RUNNER_UNSUPPORTED",
                    "模板引用了当前入口不支持的 Profile runner",
                    status=422,
                )
            reference = f"{profile['profile_id']}@{profile['version']}"
            owners = [
                binding for binding in bindings
                if reference in (
                    binding.get("workflow", {}).get(
                        "verification_profile_refs", (),
                    )
                )
            ]
            candidates = []
            for binding in owners:
                variable = binding.get("workflow", {}).get(
                    "browser_entry_variable",
                )
                if variable and binding.get("variables", {}).get(variable):
                    candidates.append(binding["variables"][variable])
            if candidates:
                normalized = {
                    str(path).replace("\\", "/")
                    for path in candidates
                }
                if len(normalized) != 1:
                    raise ApiError(
                        "TEMPLATE_PROFILE_TARGET_CONFLICT",
                        "模板验证 Profile 的入口变量不一致",
                        status=422,
                    )
                entry_path = next(iter(normalized))
            else:
                matching = {
                    path for path in targets
                    if Path(path).suffix.casefold() in set(profile["target_extensions"])
                }
                if len(matching) != 1:
                    raise ApiError(
                        "TEMPLATE_PROFILE_TARGET_MISSING",
                        "无法为模板验证 Profile 唯一确定浏览器入口",
                        status=422,
                    )
                entry_path = next(iter(matching))
            if entry_path not in targets:
                raise ApiError(
                    "TEMPLATE_PROFILE_TARGET_MISSING",
                    "模板验证 Profile 入口未匹配冻结 HTML 产物",
                    status=422,
                )
            result.append({
                "profile_id": profile["profile_id"],
                "version": profile["version"],
                "manifest_hash": profile["manifest_hash"],
                "runner": profile["runner"],
                "entry_path": entry_path,
                "profile": profile["profile"],
            })
        return result

    def bind(self, pid, plan_id, executor, request_id, *, mode="FIXTURE", check=None, allow_delegation=False,
             workflow=None, git_source=None, expected_package_hash=None, verification_profile=None,
             canonical_vectors=None, browser_profiles=None, template_packs=None,
             token_budget_mode="soft", delivery_profile=None):
        validate_executor(executor)
        if token_budget_mode not in {"off", "soft", "hard"}:
            raise ApiError(
                "BUDGET_POLICY_INVALID",
                "节点 Token 预算策略必须是 off、soft 或 hard",
                status=422,
            )
        if git_source is not None:
            if workflow is None or mode != "DEEPSEEK" or check is None:
                raise ApiError("GIT_BASE_MODE_UNSUPPORTED", "Git 源码修改需要显式工作流和 DeepSeek 静态验收", status=422)
            if workflow.delivery is not None:
                raise ApiError("GIT_BASE_BUILD_UNSUPPORTED", "Git 源码修改支持静态验收，当前构建配置无法执行该源码", status=422)
        configuration, resource = self._profile(mode, check, allow_delegation)
        configuration = {
            **configuration,
            "token_budget_mode": token_budget_mode,
        }
        if verification_profile is not None:
            try:
                normalized_profile = browser_gate.validate_profile(verification_profile)
            except ExecutionFailure:
                raise ApiError("VERIFICATION_PROFILE_INVALID", "浏览器验证配置超出结构或规模限制", status=422) from None
            if _private(dump(normalized_profile), self.model_secret):
                raise ApiError("VALIDATION_FAILED", "浏览器验证配置不能包含密钥", status=422)
            configuration = {**configuration, "verification_profile": normalized_profile}
        normalized_vectors = []
        if canonical_vectors is not None:
            normalized_vectors, vector_metadata, vector_runs = (
                self._bind_canonical_vectors(canonical_vectors)
            )
            if _private(dump(normalized_vectors), self.model_secret):
                raise ApiError("VALIDATION_FAILED", "canonical vectors 配置不能包含密钥", status=422)
            if normalized_vectors:
                configuration = {
                    **configuration,
                    "canonical_vectors": normalized_vectors,
                    "canonical_vector_metadata": vector_metadata,
                    "canonical_profile_runs": vector_runs,
                }
        normalized_browsers = []
        if browser_profiles is not None:
            normalized_browsers, browser_metadata, browser_runs = (
                self._bind_browser_profiles(browser_profiles)
            )
            if _private(dump(normalized_browsers), self.model_secret):
                raise ApiError("VALIDATION_FAILED", "浏览器宿主 Profile 配置不能包含密钥", status=422)
            if normalized_browsers:
                configuration = {
                    **configuration,
                    "browser_profiles": normalized_browsers,
                    "browser_profile_metadata": browser_metadata,
                    "browser_profile_runs": browser_runs,
                }
        resolved_templates = self._bind_templates(template_packs or ())
        if resolved_templates and _private(
            dump(resolved_templates), self.model_secret,
        ):
            raise ApiError(
                "VALIDATION_FAILED",
                "模板绑定变量不能包含密钥",
                status=422,
            )
        template_refs = [
            {
                "template_id": row["template_id"],
                "version": row["version"],
                "manifest_hash": row["manifest_hash"],
            }
            for row in resolved_templates
        ]
        v2_templates = [
            row for row in resolved_templates
            if row["schema_version"] == "template-pack/v2"
        ]
        if template_refs:
            configuration = {
                **configuration,
                "template_refs": template_refs,
            }
        package = self.packages.get(pid, plan_id, request_id)
        if expected_package_hash is not None and package.package_hash != expected_package_hash:
            raise ApiError("REVISION_CONFLICT", "工程规划交付包摘要已变化，请重新读取", status=409)
        if "ARCHIVED_PROJECT" in package.handoff.reasons:
            raise ApiError("EXECUTION_PROJECT_ARCHIVED", "归档项目不能启动工程执行", status=409)
        if mode == "DEEPSEEK" and len(package.content.tasks) > MAX_DEEPSEEK_NODES:
            raise ApiError("EXECUTION_PLAN_LIMIT", f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个节点", status=422)
        ir = compile_package(package, resource, workflow=workflow)
        template_projection = None
        template_profile_runs = []
        if template_refs:
            self._validate_template_compatibility(template_refs, ir, check)
            if not ir.get("template"):
                ir["template"] = {}
            ir["template"]["packs"] = template_refs
        if v2_templates:
            try:
                template_projection = template_binding.project(v2_templates, ir)
                template_profile_runs = self._resolve_template_profiles(
                    template_projection, v2_templates, ir,
                )
                template_product = [
                    {
                        key: profile[key]
                        for key in (
                            "profile_id", "version", "manifest_hash",
                            "runner",
                        )
                    } | (
                        {"entry_path": profile["entry_path"]}
                        if "entry_path" in profile else {}
                    )
                    for profile in template_profile_runs
                ]
                template_projection["verification_profiles"] = template_product
                template_projection["projection_digest"] = (
                    "sha256:" + digest(template_projection)
                )
                template_cas.snapshot_bindings(
                    self.templates, self.root, v2_templates,
                )
            except template_binding.TemplateProjectionError as error:
                raise ApiError(
                    error.code,
                    "宿主模板投影或路径校验失败",
                    status=422,
                ) from None
            except template_cas.TemplateAssetError:
                raise ApiError(
                    "TEMPLATE_SNAPSHOT_UNAVAILABLE",
                    "模板资产无法冻结到执行仓库",
                    status=422,
                ) from None
            configuration = {
                **configuration,
                "template_binding_version": 2,
                "template_bindings": v2_templates,
                "template_projection_digest": template_projection["projection_digest"],
                "template_verification_profiles": template_profile_runs,
            }
            ir["template_binding_version"] = 2
            ir["template_bindings"] = [
                {
                    "template_id": row["template_id"],
                    "version": row["version"],
                    "manifest_hash": row["manifest_hash"],
                    "values_digest": row["values_digest"],
                    "projection_digest": row["projection_digest"],
                }
                for row in v2_templates
            ]
            ir["template_projection"] = template_projection
        delivery_refs = list(
            (template_projection or {}).get("delivery_profile_refs", ())
        )
        if delivery_profile is not None:
            if delivery_refs and delivery_refs != [delivery_profile]:
                raise ApiError(
                    "DELIVERY_POLICY_CONFLICT",
                    "显式交付策略与模板冻结的交付策略不一致",
                    status=422,
                )
            delivery_refs = [delivery_profile]
        if delivery_refs:
            entry_paths = {
                row["entry_path"]
                for row in (
                    *template_profile_runs,
                    *normalized_browsers,
                )
                if row.get("runner", "browser") == "browser"
                and row.get("entry_path")
            }
            if len(entry_paths) > 1:
                raise ApiError(
                    "DELIVERY_ENTRY_CONFLICT",
                    "交付策略无法在多个浏览器入口之间确定唯一入口",
                    status=422,
                )
            try:
                resolved_delivery = delivery_policy.resolve(
                    delivery_refs,
                    ir,
                    entry_path=next(iter(entry_paths), None),
                )
            except ExecutionFailure as error:
                messages = {
                    "DELIVERY_POLICY_INVALID": "交付策略无效或包含多个策略",
                    "DELIVERY_POLICY_REQUIRED": "交付策略引用不能为空",
                    "DELIVERY_ENTRY_MISSING": "交付入口未匹配冻结的 HTML 产物",
                    "DELIVERY_ENTRY_INVALID": "交付入口必须是 HTML 文件",
                    "DELIVERY_PATH_RESERVED": "模型产物占用了宿主交付文件路径",
                }
                raise ApiError(
                    error.code,
                    messages.get(error.code, "交付策略校验失败"),
                    status=422,
                ) from None
            available_profiles = {
                f"{row['profile_id']}@{row['version']}"
                for row in template_profile_runs
            }
            missing_profiles = [
                reference
                for reference in resolved_delivery.get(
                    "verification_profile_refs", (),
                )
                if reference not in available_profiles
            ]
            if missing_profiles:
                raise ApiError(
                    "DELIVERY_VERIFICATION_REQUIRED",
                    "静态 Web 交付策略缺少冻结验证 Profile："
                    + "、".join(missing_profiles),
                    status=422,
                )
            reserved = {
                path.casefold()
                for path in resolved_delivery.get("reserved_paths", ())
            }
            occupied = {
                str(path).replace("\\", "/").casefold()
                for path in [
                    *(
                        row.get("path")
                        for row in (template_projection or {}).get(
                            "host_files", (),
                        )
                    ),
                    *(
                        row.get("path")
                        for row in (template_projection or {}).get(
                            "documents", (),
                        )
                    ),
                    *(
                        port.get("target_path")
                        for node in ir.get("nodes", ())
                        for port in node.get("output_ports", ())
                    ),
                ]
                if path
            }
            if reserved & occupied:
                raise ApiError(
                    "DELIVERY_PATH_RESERVED",
                    "模板或模型产物占用了宿主交付文件路径",
                    status=422,
                )
            if _private(dump(resolved_delivery), self.model_secret):
                raise ApiError(
                    "VALIDATION_FAILED",
                    "交付策略不能包含模型凭据",
                    status=422,
                )
            configuration = {
                **configuration,
                "delivery_profile": resolved_delivery,
            }
            ir["delivery_profile"] = resolved_delivery
        v2_reference_keys = {
            (
                row["template_id"], row["version"], row["manifest_hash"],
            )
            for row in v2_templates
        }
        legacy_template_refs = [
            reference for reference in template_refs
            if (
                reference["template_id"],
                reference["version"],
                reference["manifest_hash"],
            ) not in v2_reference_keys
        ]
        parent_plan_id = package.content.frozen_plan.parent_plan_id
        if parent_plan_id and ir.get("template"):
            try:
                parent = self.packages.repo.get_plan(pid, str(parent_plan_id))
                before = {
                    task["task_id"]: task for task in parent["proposal"]["tasks"]
                }
                after = {
                    task.task_id: task.model_dump(mode="json")
                    for task in package.content.tasks
                }
                changed = sorted(
                    task_id for task_id in before.keys() | after.keys()
                    if before.get(task_id) != after.get(task_id)
                )
                ir["template"].update(
                    parent_workflow_id=str(parent_plan_id),
                    changed_tasks=changed,
                    reused_task_ids=sorted((set(before) & set(after)) - set(changed)),
                )
            except (ApiError, KeyError, TypeError, ValueError):
                pass
        tasks_by_id = {task.task_id: task for task in package.content.tasks}
        for node in ir["nodes"]:
            context = node.get("task_context")
            task = tasks_by_id.get(node.get("source_task_id"))
            if context is not None and task is not None:
                node_templates = (
                    template_projection.get("tasks", {})
                    .get(node["node_id"], {})
                    .get("template_refs", [])
                    if template_projection is not None else template_refs
                )
                if template_projection is not None:
                    node_templates = [
                        *node_templates,
                        *legacy_template_refs,
                    ]
                context["contract"] = compile_task_contract(
                    task.model_dump(mode="json"),
                    package.content.source_spec.content,
                    check=check,
                    verification_profile=resource.get("verification_profile_ref"),
                    canonical_vectors=configuration.get("canonical_vector_metadata", ()),
                    browser_profiles=configuration.get("browser_profile_metadata", ()),
                    template_packs=node_templates,
                )
        if normalized_vectors:
            artifact_targets = {
                port.get("target_path")
                for node in ir["nodes"]
                for port in node.get("output_ports", ())
                if port.get("target_path")
            }
            if any(row["target_path"] not in artifact_targets for row in normalized_vectors):
                raise ApiError(
                    "CANONICAL_VECTOR_TARGET_MISSING",
                    "canonical vectors 目标未匹配任何冻结产物路径", status=422,
                )
        if normalized_browsers:
            html_targets = {
                port.get("target_path")
                for node in ir["nodes"]
                for port in node.get("output_ports", ())
                if str(port.get("target_path", "")).casefold().endswith((".html", ".htm"))
            }
            if any(row["entry_path"] not in html_targets for row in normalized_browsers):
                raise ApiError(
                    "BROWSER_PROFILE_TARGET_MISSING",
                    "浏览器宿主 Profile 入口未匹配任何冻结 HTML 产物", status=422,
                )
        model_count = sum(node["kind"] in {"llm", "agent"} or node.get("review_mode") == "semantic" for node in ir["nodes"])
        if any(node["kind"] == "llm" or node.get("review_mode") == "semantic" for node in ir["nodes"]) and mode != "DEEPSEEK":
            raise ApiError("EXECUTION_MODEL_REQUIRED", "直接模型与语义评审节点需要启用真实模型模式", status=422)
        if mode == "DEEPSEEK" and model_count > MAX_DEEPSEEK_NODES:
            raise ApiError("EXECUTION_PLAN_LIMIT", f"真实执行最多支持 {MAX_DEEPSEEK_NODES} 个模型节点", status=422)
        if workflow is not None and workflow.delivery is not None:
            spec = package.content.source_spec.content.model_dump(mode="json")
            ir["delivery"] = delivery_profile.configure(ir, workflow.delivery, spec, enabled=self.delivery_enabled,
                                                        mode=mode, check=check)
            if _private(dump(ir["delivery"]), self.model_secret):
                raise ApiError("VALIDATION_FAILED", "构建验收数据不能包含密钥", status=422)
            configuration = {**configuration, "delivery_environment": delivery_build.profile_fingerprint(self.delivery_enabled)}
        if git_source is not None:
            snapshot = git_base.bind(self.git_repositories, git_source, ir, check, self.model_secret)
            configuration = {**configuration, "base_snapshot": snapshot}
        ir_hash, configuration_hash = digest(ir), digest(configuration)
        lookup = (pid, plan_id, ir_hash, configuration_hash)
        with self.store._write() as conn:
            self._require_current(conn, ir["source"])
            prior = conn.execute("""SELECT binding_json FROM execution_bindings WHERE project_id=? AND plan_revision_id=?
                                   AND ir_hash=? AND configuration_hash=?""", lookup).fetchone()
            if prior:
                return json.loads(prior["binding_json"])
            result = {"id": new_id(), "ir_hash": ir_hash, "ir": ir, "configuration": configuration,
                      "configuration_hash": configuration_hash, "created_at": timestamp(),
                      "signoff": {key: package.content.source_spec.signoff[key]
                                  for key in ("draft_id", "review_id", "content_hash", "confirmed_at")}}
            conn.execute("""INSERT INTO execution_bindings
                            (id,project_id,plan_revision_id,ir_hash,configuration_hash,binding_json) VALUES (?,?,?,?,?,?)""",
                         (result["id"], *lookup, dump(result)))
            return result

    def _validate_template_compatibility(self, template_refs, ir, check):
        language_by_suffix = {
            ".py": "python", ".js": "javascript", ".mjs": "javascript",
            ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript",
            ".tsx": "typescript", ".html": "html", ".htm": "html",
            ".css": "css",
        }
        languages = set()
        if isinstance(check, dict) and check.get("kind"):
            languages.add(str(check["kind"]).casefold())
        capabilities, formats = set(), set()
        for node in ir.get("nodes", ()):
            capability = (node.get("task_context") or {}).get("capability")
            if capability:
                capabilities.add(capability)
            for port in node.get("output_ports", ()):
                if port.get("format"):
                    formats.add(port["format"])
                suffix = Path(str(port.get("target_path") or "")).suffix.casefold()
                if suffix in language_by_suffix:
                    languages.add(language_by_suffix[suffix])
        for template_ref in template_refs:
            try:
                compatibility = self.templates.get(
                    template_ref["template_id"], template_ref["version"],
                )["compatibility"]
            except TemplateRegistryError:
                raise ApiError(
                    "TEMPLATE_INTEGRITY_CHANGED",
                    "宿主模板在绑定过程中发生变化，请重试",
                    status=409,
                ) from None
            for field, actual in (
                ("languages", languages),
                ("capabilities", capabilities),
                ("artifact_formats", formats),
            ):
                expected = set(compatibility.get(field) or ())
                if expected and actual.isdisjoint(expected):
                    raise ApiError(
                        "TEMPLATE_INCOMPATIBLE",
                        "宿主模板与冻结任务的语言、能力或工件格式不兼容",
                        status=422,
                    )

    def _require_binding_config(self, binding):
        stored = binding["configuration"]
        profile = stored["profile_revision"]
        if profile not in {PROFILE, DEEPSEEK_PROFILE, DELEGATION_PROFILE}:
            raise ApiError("EXECUTION_BINDING_CHANGED", "执行配置版本已停用，请重新绑定", status=409)
        mode = "FIXTURE" if profile == PROFILE else "DEEPSEEK"
        configuration, resource = self._profile(mode, stored.get("check"), profile == DELEGATION_PROFILE)
        if "token_budget_mode" in stored:
            configuration = {
                **configuration,
                "token_budget_mode": stored["token_budget_mode"],
            }
        ir = binding["ir"]
        if "delivery" in ir:
            configuration = {**configuration, "delivery_environment": delivery_build.profile_fingerprint(self.delivery_enabled)}
        if stored["base_snapshot"]["kind"] == "git":
            configuration = {**configuration, "base_snapshot": stored["base_snapshot"]}
        if stored.get("verification_profile") is not None:
            configuration = {**configuration, "verification_profile": stored["verification_profile"]}
        if stored.get("canonical_vectors"):
            if stored.get("canonical_profile_runs"):
                profiles = {
                    row["profile_id"]: row["profile"]
                    for row in stored["canonical_profile_runs"]
                }
                try:
                    normalized = canonical_vector_registry.validate_bindings(
                        stored["canonical_vectors"], profiles,
                    )
                except ExecutionFailure:
                    normalized = None
                metadata = stored.get("canonical_vector_metadata")
                runs = stored["canonical_profile_runs"]
            else:
                normalized, metadata, runs = self._bind_canonical_vectors(
                    stored["canonical_vectors"],
                )
                if metadata != stored.get("canonical_vector_metadata"):
                    normalized = None
            if normalized != stored["canonical_vectors"]:
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "canonical vectors 配置已失效，请重新绑定",
                    status=409,
                )
            configuration = {
                **configuration,
                "canonical_vectors": normalized,
                "canonical_vector_metadata": metadata,
                **(
                    {"canonical_profile_runs": runs}
                    if stored.get("canonical_profile_runs") is not None else {}
                ),
            }
        if stored.get("browser_profiles"):
            if stored.get("browser_profile_runs"):
                runs = stored["browser_profile_runs"]
                normalized, metadata = stored["browser_profiles"], stored.get(
                    "browser_profile_metadata",
                )
                try:
                    frozen_valid = all(
                        browser_gate.validate_profile(row["profile"])
                        == row["profile"]
                        for row in runs
                    )
                except ExecutionFailure:
                    frozen_valid = False
                if not frozen_valid:
                    normalized = None
            else:
                normalized, metadata, runs = self._bind_browser_profiles(
                    stored["browser_profiles"],
                )
                if metadata != stored.get("browser_profile_metadata"):
                    normalized = None
            if normalized != stored["browser_profiles"]:
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "浏览器宿主 Profile 配置已失效，请重新绑定",
                    status=409,
                )
            configuration = {
                **configuration,
                "browser_profiles": normalized,
                "browser_profile_metadata": metadata,
                **(
                    {"browser_profile_runs": runs}
                    if stored.get("browser_profile_runs") is not None else {}
                ),
            }
        if stored.get("template_binding_version") == 2:
            try:
                normalized_bindings = deepcopy(
                    stored.get("template_bindings", []),
                )
                for row in normalized_bindings:
                    row.pop("projection_digest", None)
                projection = template_binding.project(normalized_bindings, ir)
                profile_runs = deepcopy(
                    stored.get("template_verification_profiles", []),
                )
                for profile_run in profile_runs:
                    if profile_run.get("runner") == "browser" and (
                        browser_gate.validate_profile(profile_run["profile"])
                        != profile_run["profile"]
                    ):
                        raise ExecutionFailure(
                            "VERIFICATION_PROFILE_INVALID",
                        )
                projection["verification_profiles"] = [
                    {
                        key: profile[key]
                        for key in (
                            "profile_id", "version", "manifest_hash",
                            "runner",
                        )
                    } | (
                        {"entry_path": profile["entry_path"]}
                        if "entry_path" in profile else {}
                    )
                    for profile in profile_runs
                ]
                projection_digest = "sha256:" + digest(projection)
                projection["projection_digest"] = projection_digest
                template_cas.verify_binding_snapshot(
                    self.root, normalized_bindings,
                )
            except (
                ApiError, ExecutionFailure, TemplateRegistryError,
                template_binding.TemplateProjectionError,
                template_cas.TemplateAssetError,
            ):
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "宿主模板版本、变量、资产或验证 Profile 已变化，请重新绑定",
                    status=409,
                ) from None
            if (
                normalized_bindings != stored.get("template_bindings")
                or profile_runs != stored.get("template_verification_profiles")
                or projection_digest != stored.get("template_projection_digest")
            ):
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "宿主模板冻结内容已变化，请重新绑定",
                    status=409,
                )
            configuration = {
                **configuration,
                "template_refs": [
                    {
                        "template_id": row["template_id"],
                        "version": row["version"],
                        "manifest_hash": row["manifest_hash"],
                    }
                    for row in normalized_bindings
                ],
                "template_binding_version": 2,
                "template_bindings": normalized_bindings,
                "template_projection_digest": projection_digest,
                "template_verification_profiles": profile_runs,
            }
        elif stored.get("template_refs"):
            try:
                normalized_templates = self.templates.freeze([
                    {"template_id": row["template_id"], "version": row["version"]}
                    for row in stored["template_refs"]
                ])
            except (TemplateRegistryError, KeyError, TypeError):
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "宿主模板版本或摘要已变化，请重新绑定",
                    status=409,
                ) from None
            if normalized_templates != stored["template_refs"]:
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "宿主模板版本或摘要已变化，请重新绑定",
                    status=409,
                )
            configuration = {
                **configuration,
                "template_refs": normalized_templates,
            }
        if stored.get("delivery_profile") is not None:
            frozen_delivery = stored["delivery_profile"]
            try:
                resolved_delivery = delivery_policy.resolve(
                    [frozen_delivery["profile_id"]],
                    ir,
                    entry_path=frozen_delivery["entry_path"],
                )
            except (ExecutionFailure, KeyError, TypeError):
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "冻结交付策略已不可用，请重新绑定",
                    status=409,
                ) from None
            if (
                resolved_delivery != frozen_delivery
                or ir.get("delivery_profile") != frozen_delivery
            ):
                raise ApiError(
                    "EXECUTION_BINDING_CHANGED",
                    "冻结交付策略已经变化，请重新绑定",
                    status=409,
                )
            configuration = {
                **configuration,
                "delivery_profile": frozen_delivery,
            }
        if ir["source"]["workflow_revision_id"]:
            kinds = {node["kind"] for node in ir["nodes"]}
            valid_resources = ir["resource_bindings"] == workflow_resources(kinds, resource)
        else:
            valid_resources = ir["resource_bindings"] == [resource]
        if (configuration != stored or digest(stored) != binding["configuration_hash"]
                or not valid_resources or digest(ir) != binding["ir_hash"]):
            raise ApiError("EXECUTION_BINDING_CHANGED", "执行绑定完整性或本机配置发生变化，请重新绑定", status=409)

    def _git_baseline(self, configuration):
        snapshot = configuration["base_snapshot"]
        if snapshot["kind"] == "git":
            return git_base.verify(self.git_repositories, snapshot, self.model_secret)

    @staticmethod
    def _enqueued(conn, pid, binding_id, key):
        prior = conn.execute("SELECT * FROM execution_runs WHERE project_id=? AND idempotency_key=?",
                             (pid, key)).fetchone()
        if prior:
            if prior["binding_id"] != binding_id:
                raise ApiError("IDEMPOTENCY_CONFLICT", "此请求已绑定其他执行配置")
            return journal.snapshot(conn, prior)

    def enqueue(self, pid, binding_id, key, request_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            if prior := self._enqueued(conn, pid, binding_id, key):
                return prior
            binding = self._binding(conn, pid, binding_id)
        source = binding["ir"]["source"]
        if "package_hash" not in source:
            raise ApiError("EXECUTION_BINDING_CHANGED", "历史绑定只支持已有运行，请从交付包重新绑定", status=409)
        self._require_binding_config(binding)
        package = self.packages.get(pid, source["plan_revision_id"], request_id)
        if package.handoff.status != "AWAITING_EXECUTION_BINDING":
            raise ApiError("EXECUTION_SOURCE_NOT_CURRENT", "工程规划交付包的冻结来源已失效", status=409)
        if package.package_hash != source["package_hash"]:
            raise ApiError("EXECUTION_BINDING_CHANGED", "工程规划交付包摘要变化，请重新绑定", status=409)
        # Git 寄存库读取在 SQLite 写事务外完成，调度前还会重新核对。
        self._git_baseline(binding["configuration"])
        with self.store._write() as conn:
            if prior := self._enqueued(conn, pid, binding_id, key):
                return prior
            ir = binding["ir"]
            self._require_current(conn, ir["source"])
            pending = conn.execute("""SELECT COUNT(*) FROM execution_runs WHERE
                                    status IN ('QUEUED','RUNNING','PAUSING','PAUSED','WAITING_USER')""").fetchone()[0]
            if pending >= MAX_PENDING:
                raise ApiError("QUEUE_FULL", "当前执行队列已满")
            plan_id, run_id, now = ir["source"]["plan_revision_id"], new_id(), timestamp()
            self.services.execution.register_in(conn, {"id": run_id, "project_id": pid, "plan_revision_id": plan_id},
                                                request_id)
            conn.execute("""INSERT INTO execution_runs
                            (id,project_id,binding_id,plan_revision_id,idempotency_key,correlation_id,status,created_at,updated_at)
                            VALUES (?,?,?,?,?,?,'QUEUED',?,?)""", (run_id, pid, binding_id, plan_id, key, request_id, now, now))
            stages = {node_id: stage["stage_id"] for stage in ir["stages"] for node_id in stage["node_ids"]}
            conn.executemany("""INSERT INTO execution_nodes (run_id,node_id,stage_id,title,kind,status)
                                VALUES (?,?,?,?,?,'PENDING')""",
                             [(run_id, node["node_id"], stages[node["node_id"]], node["title"], node["kind"])
                              for node in ir["nodes"]])
            run = journal.require_run(conn, pid, run_id)
            journal.append(conn, run, "run.created",
                           {"status": "QUEUED", "binding_id": binding_id,
                            "profile": binding["configuration"]["profile_revision"]})
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def list(self, pid, limit):
        with self.store.connect() as conn:
            self.services.projects.require_in(conn, pid)
            rows = conn.execute(f"""SELECT {journal.RUN_SUMMARY} FROM execution_runs WHERE project_id=?
                                   ORDER BY created_at DESC,id DESC LIMIT ?""", (pid, limit))
            return {"enabled": self.enabled, "real_enabled": self.model is not None,
                    "delivery_enabled": self.delivery_enabled, "git_repositories": sorted(self.git_repositories),
                    "items": [dict(row) for row in rows]}

    def get(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            result = journal.snapshot(conn, run)
            result["delivery"] = self._delivery_summary(conn, run)
            return result

    def _cancel(self, conn, run):
        """先提交停止意图，空闲运行可直接结束，活动工具由执行线程负责停下。"""
        if run["status"] not in journal.ACTIVE or journal.cancel_requested(conn, run["id"]):
            return
        conn.execute("INSERT INTO execution_cancel_requests VALUES (?,?)", (run["id"], timestamp()))
        conn.execute("UPDATE execution_runs SET control_revision=control_revision+1 WHERE id=?", (run["id"],))
        journal.append(conn, run, "run.cancel_requested", {"status": run["status"]})
        if run["status"] in {"QUEUED", "PAUSED", "WAITING_USER"}:
            journal.mark_unfinished(conn, run, "INTERRUPTED", CANCELED)

    def _notify_cancel(self, run_id, snapshot):
        token = self._active.get(run_id)
        if token is not None and snapshot["cancel_requested"]:
            token.set()
        return snapshot

    def cancel(self, pid, run_id):
        with self._active_lock:
            with self.store._write() as conn:
                self._cancel(conn, journal.require_run(conn, pid, run_id))
                result = journal.snapshot(conn, journal.require_run(conn, pid, run_id))
            return self._notify_cancel(run_id, result)

    def command(self, pid, run_id, body):
        request_hash = digest(body)
        with self._active_lock:
            with self.store._write() as conn:
                run = journal.require_run(conn, pid, run_id)
                prior = conn.execute("""SELECT request_hash FROM execution_commands
                                      WHERE run_id=? AND command_id=?""", (run_id, body["command_id"])).fetchone()
                if prior:
                    if prior["request_hash"] != request_hash:
                        raise ApiError("IDEMPOTENCY_CONFLICT", "此命令编号已用于其他操作")
                else:
                    if body["expected_revision"] != run["control_revision"]:
                        raise ApiError("REVISION_CONFLICT", "运行控制状态已变化，请同步后再试")
                    self._apply_command(conn, run, body)
                    conn.execute("INSERT INTO execution_commands VALUES (?,?,?,?)",
                                 (run_id, body["command_id"], body["action"], request_hash))
                result = journal.snapshot(conn, journal.require_run(conn, pid, run_id))
            return self._notify_cancel(run_id, result)

    def _apply_command(self, conn, run, body):
        action, status = body["action"], run["status"]
        if action == "cancel" and status in journal.ACTIVE:
            self._cancel(conn, run)
            return
        if journal.cancel_requested(conn, run["id"]):
            raise ApiError("REVISION_CONFLICT", "运行已请求取消")
        if action == "pause" and status in {"QUEUED", "RUNNING", "WAITING_USER"}:
            journal.update_run(conn, run, "PAUSING" if status == "RUNNING" else "PAUSED")
        elif action == "resume" and status == "PAUSED":
            self._verify_binding(conn, run)
            journal.update_run(conn, run, "QUEUED", event_type="run.resumed")
        elif action == "retry" and status in {"FAILED", "INTERRUPTED"}:
            self._retry(conn, run, body["reconciled"])
        else:
            raise ApiError("REVISION_CONFLICT", "当前状态不能执行该操作")

    def _retry(self, conn, run, reconciled):
        binding = self._verify_binding(conn, run)
        retryable = (
            bool(binding["ir"]["source"]["workflow_revision_id"])
            or run["error_code"] in journal.RECOVERABLE_RETRY_ERRORS
        )
        if not retryable or run["error_code"] in journal.REBIND_REQUIRED_ERRORS:
            raise ApiError("EXECUTION_REBIND_REQUIRED", "请核对工作区并重新绑定工作流", status=409)
        run_id = run["id"]
        count = conn.execute("SELECT COUNT(*) FROM execution_commands WHERE run_id=? AND action='retry'",
                             (run_id,)).fetchone()[0]
        if count >= journal.MAX_RETRIES:
            raise ApiError("RETRY_LIMIT_REACHED", "本次运行的重试次数已用完", status=409)
        unknown = journal.unknown_intents(conn, run_id)
        if unknown and not reconciled:
            raise ApiError("EXECUTION_RECONCILIATION_REQUIRED", "需要核对未确认的工具副作用", status=409)
        if unknown:
            conn.execute("""UPDATE execution_tool_intents SET completion_status='RECONCILED'
                            WHERE run_id=? AND completion_status IS NULL""", (run_id,))
            journal.append(conn, run, "run.reconciled", {"activity_ids": [item["activity_id"] for item in unknown]})
        recovered = journal.release_settled_reservations(conn, run_id)
        if recovered["released_calls"]:
            journal.append(conn, run, "budget.recovered", recovered)
        pending = conn.execute("""UPDATE execution_nodes SET status='PENDING',error_code=NULL
                                WHERE run_id=? AND status IN ('FAILED','BLOCKED') AND outcome IS NULL
                                RETURNING *""", (run_id,)).fetchall()
        for node in pending:
            journal.append(conn, run, "node.retrying", {"status": "PENDING"}, node=node)
        journal.update_run(conn, run, "QUEUED", event_type="run.retry_requested")

    def _verify_binding(self, conn, run):
        binding = self._binding(conn, run["project_id"], run["binding_id"])
        self._require_binding_config(binding)
        self._require_current(conn, binding["ir"]["source"])
        return binding

    def resolve_approval(self, pid, run_id, approval_id, body):
        with self.store._write() as conn:
            run = journal.require_run(conn, pid, run_id)
            self._verify_binding(conn, run)
            controls.resolve(conn, run, approval_id, body["subject_hash"], body["decision"])
            return journal.snapshot(conn, journal.require_run(conn, pid, run_id))

    def instruction(self, pid, run_id, body):
        if self.model_secret and self.model_secret in body["text"]:
            raise ApiError("VALIDATION_FAILED", "指令不能包含模型凭据")
        with self.store._write() as conn:
            run = journal.require_run(conn, pid, run_id)
            binding = self._verify_binding(conn, run)
            if binding["configuration"]["profile_revision"] == PROFILE and body["kind"] == "guidance":
                raise ApiError("EXECUTION_GUIDANCE_UNAVAILABLE", "当前验证模式没有可接受指导的模型", status=409)
            controls.instruction(conn, run, body)
        if body["kind"] == "change_request":
            raise ApiError("EXECUTION_REBIND_REQUIRED", "请在上游确认规格并冻结新计划", status=409)
        return {"id": body["instruction_id"], "status": "RECEIVED"}

    def artifact(self, pid, run_id, artifact_id, *, at_seq=None, download=False):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            if at_seq is not None and not 1 <= at_seq <= run["seq"]:
                raise ApiError("VALIDATION_FAILED", "回放序号超出当前运行范围", status=422)
            row = conn.execute("SELECT * FROM execution_evidence WHERE run_id=? AND id=?", (run_id, artifact_id)).fetchone()
            registration = conn.execute("""SELECT json_extract(body_json,'$.payload.git_change') FROM run_events
                WHERE run_id=? AND seq<=? AND json_extract(body_json,'$.type')='artifact.registered'
                AND json_extract(body_json,'$.payload.artifact_id')=?""",
                                        (run_id, at_seq or run["seq"], artifact_id)).fetchone()
            if row is None or at_seq is not None and registration is None:
                raise ApiError("NOT_FOUND", "当前运行或回放位置没有此产物", status=404)
            artifact = dict(row)
            isolated = parallel_limit(self._binding(conn, pid, run["binding_id"])["ir"]) > 1
            if registration and registration[0]:
                artifact["git_change"] = json.loads(registration[0])
        if not download:
            return artifact, None
        try:
            return artifact, read_evidence(self.root / run_id, artifact, isolated=isolated)
        except ExecutionFailure:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "产物无法读取或文件摘要已经变化", status=409) from None

    def delivery(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            record = delivery_manifest.status(conn, run)
            release = release_manifest.for_run(
                conn, pid, run_id,
            )
            isolated = parallel_limit(self._binding(conn, pid, run["binding_id"])["ir"]) > 1
            if record["status"] == "AWAITING_ACCEPTANCE":
                try:
                    self._require_delivery_source(conn, pid, run)
                except ApiError as error:
                    record["acceptance_block"] = {"code": error.code, "message": error.message}
            if record["manifest"] is None:
                # 计划派生运行不产出 python.web.build 交付清单，但每个节点的产物都已登记；
                # 交付页需要同一份证据才能展示和下载它们。
                record["artifacts"] = journal.artifacts(conn, run_id)
                record["assembly"] = self._assembly(conn, run_id)
                record["verification"] = self._verification(conn, run_id)
                record["verification_agent"] = self._agent(conn, run_id)
                record["rework"] = self._rework(conn, run_id)
            record["release"] = release
            record["delivery_status"] = self._delivery_summary(
                conn, run, release=release,
            )["status"]
            record["delivery_stages"] = self._delivery_stages(
                conn, run, record, release,
            )
        if record["manifest"] is not None:
            try:
                for item in record["manifest"]["artifacts"]:
                    read_evidence(self.root / run_id, item, isolated=isolated)
            except ExecutionFailure:
                return {"status": "NOT_DELIVERED", "manifest": None, "manifest_hash": None,
                        "accepted_at": None, "reason": "ARTIFACT_INTEGRITY_FAILED"}
        return record

    @staticmethod
    def _delivery_stages(conn, run, record, release=None):
        """Expose the four independent release gates without changing legacy status strings."""
        artifacts = conn.execute(
            "SELECT COUNT(*) FROM execution_evidence WHERE run_id=?",
            (run["id"],),
        ).fetchone()[0]
        assembly = conn.execute(
            "SELECT status FROM execution_assemblies WHERE run_id=?",
            (run["id"],),
        ).fetchone()
        checks = [
            {"case_id": row["case_id"], "status": row["status"]}
            for row in conn.execute(
                "SELECT case_id,status FROM execution_verifications WHERE run_id=?",
                (run["id"],),
            )
        ]
        delivery_checks = (
            [item.get("status") for item in record["manifest"].get("checks", ())]
            if record.get("manifest") else []
        )
        verification_passed = bool(
            (delivery_checks and all(status == "PASS" for status in delivery_checks))
            or (assembly is not None and assembly["status"] == "PASSED")
            or (checks and all(row["status"] != "FAIL" for row in checks)
                and any(row["status"] == "PASS" for row in checks))
        )
        assembly_files = (record.get("assembly") or {}).get("files", ())
        roles = {row.get("role") for row in assembly_files if isinstance(row, dict)}
        host_contract = any(
            (
                assembly_verify.is_browser_check(row["case_id"])
                or row["case_id"].startswith("canonical:")
            )
            and row["status"] == "PASS"
            for row in checks
        )
        test_gate = any(
            row["case_id"] in {"unittest", "node-test"} and row["status"] == "PASS"
            for row in checks
        )
        web_entry = any(
            str(row.get("target_path", "")).replace("\\", "/").rsplit("/", 1)[-1].casefold() == "index.html"
            for row in assembly_files if isinstance(row, dict)
        )
        if web_entry and not host_contract and not delivery_checks:
            verification_passed = False
        if "CODE" in roles and not test_gate and not host_contract and not delivery_checks:
            verification_passed = False
        materialized = bool(
            record.get("manifest")
            or assembly is not None
            or artifacts
        )
        delivered = (
            release is not None
            or record.get("status") == "ACCEPTED"
        )
        values = [
            ("EXECUTION_SUCCEEDED", run["status"] == "SUCCEEDED"),
            ("ARTIFACTS_MATERIALIZED", materialized),
            ("VERIFICATION_PASSED", verification_passed),
            ("DELIVERED", delivered),
        ]
        return [{"stage": stage, "passed": passed} for stage, passed in values]

    @staticmethod
    def _delivery_summary(conn, run, *, release=None):
        """Project legacy execution evidence and generic Releases into one status."""
        if release is None:
            release = release_manifest.for_run(
                conn, run["project_id"], run["id"],
            )
        assembly = conn.execute(
            """SELECT status,entries_json,archive_sha256
               FROM execution_assemblies WHERE run_id=?""",
            (run["id"],),
        ).fetchone()
        binding = conn.execute(
            "SELECT binding_json FROM execution_bindings WHERE id=?",
            (run["binding_id"],),
        ).fetchone()
        configuration = (
            json.loads(binding["binding_json"]).get("configuration", {})
            if binding is not None else {}
        )
        policy = configuration.get("delivery_profile")
        if release is not None:
            status = "DELIVERED"
        elif run["status"] in {"QUEUED", "RUNNING", "PAUSING", "PAUSED", "WAITING_USER"}:
            status = "RUNNING" if run["status"] == "RUNNING" else run["status"]
        elif assembly is None:
            status = "EXECUTION_SUCCEEDED"
        elif assembly["status"] == "FAILED":
            status = "FAILED"
        elif run["status"] == "SUCCEEDED":
            status = (
                "RELEASE_FAILED"
                if (policy or {}).get("auto_release")
                else "VERIFIED"
            )
        else:
            status = "VERIFYING"
        checks = [
            {"case_id": row["case_id"], "status": row["status"]}
            for row in conn.execute(
                "SELECT case_id,status FROM execution_verifications WHERE run_id=?",
                (run["id"],),
            )
        ]
        files = json.loads(assembly["entries_json"]) if assembly is not None else []
        delivery = (
            release.get("delivery")
            if release is not None else policy
        ) or {}
        return {
            "status": status,
            "release": release,
            "entry_path": delivery.get("entry_path"),
            "runnable_root": delivery.get("runnable_root"),
            "files": [
                {
                    key: row[key]
                    for key in (
                        "node_id", "deliverable_id", "target_path",
                        "sha256", "size_bytes", "asset_origin",
                        "template_ref",
                    )
                    if key in row
                }
                for row in files
            ],
            "verification": {
                "passed": sum(row["status"] == "PASS" for row in checks),
                "failed": sum(row["status"] == "FAIL" for row in checks),
                "not_run": sum(row["status"] == "NOT_RUN" for row in checks),
            },
            "archive_sha256": (
                release.get("archive_sha256")
                if release is not None
                else assembly["archive_sha256"] if assembly is not None else None
            ),
            "rework_attempts": conn.execute(
                "SELECT COUNT(*) FROM execution_rework WHERE run_id=?",
                (run["id"],),
            ).fetchone()[0],
        }

    def _require_delivery_source(self, conn, pid, run):
        binding = self._binding(conn, pid, run["binding_id"])
        self._require_current(conn, binding["ir"]["source"])
        if run["status"] != "SUCCEEDED":
            raise ApiError("REVISION_CONFLICT", "当前运行暂无可验收的对应版本产物", status=409)

    @staticmethod
    def _assembly(conn, run_id):
        row = conn.execute("SELECT * FROM execution_assemblies WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        files = json.loads(row["entries_json"])
        roles = {}
        for item in files:
            # 旧记录没有 role：按文件名补算，交付页对新旧运行保持一致。
            item.setdefault("role", assembly.classify(item["target_path"]))
            roles.setdefault(item["node_id"], set()).add(item["role"])
        for item in files:
            item.setdefault("self_authored", item["role"] == "TEST" and bool(roles[item["node_id"]] - {"TEST"}))
        return {"status": row["status"], "files": files,
                "issues": json.loads(row["issues_json"]),
                "archive": row["archive_path"], "archive_sha256": row["archive_sha256"]}

    @staticmethod
    def _verification(conn, run_id):
        result = []
        for row in conn.execute(
            """SELECT * FROM execution_verifications WHERE run_id=?
               ORDER BY CASE case_id WHEN 'compile' THEN 0 WHEN 'unittest' THEN 1 WHEN 'entry' THEN 2
                                     WHEN 'agent:compile' THEN 3 WHEN 'agent:unittest' THEN 4
                                     WHEN 'cold:compile' THEN 5 WHEN 'cold:unittest' THEN 6
                                     WHEN 'cold:entry' THEN 7 WHEN 'cold:agent' THEN 8 ELSE 9 END""",
            (run_id,),
        ):
            try:
                evidence = json.loads(row["evidence_json"] or "{}")
            except (TypeError, ValueError):
                evidence = {}
            result.append({
                "case_id": row["case_id"], "status": row["status"],
                "exit_code": row["exit_code"], "duration_ms": row["duration_ms"],
                "stdout_tail": row["stdout_tail"], "stderr_tail": row["stderr_tail"],
                "origin": row["origin"],
                "evidence": evidence if isinstance(evidence, dict) else {},
            })
        return result

    @staticmethod
    def _agent(conn, run_id):
        row = conn.execute("SELECT * FROM execution_verification_agent WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        return {"status": row["status"], "route": row["route"], "attempts": row["attempts"],
                "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"],
                "files": json.loads(row["files_json"]), "message": row["message"]}

    @staticmethod
    def _rework(conn, run_id):
        """返工台账：每次尝试的状态、失败签名与影响节点，供交付页核对上限与熔断。"""
        return [{"attempt": row["attempt"], "status": row["status"], "signature": row["signature"],
                 "failures": json.loads(row["failures_json"]), "nodes": json.loads(row["nodes_json"]),
                 "created_at": row["created_at"]}
                for row in conn.execute("SELECT * FROM execution_rework WHERE run_id=? ORDER BY attempt", (run_id,))]

    def assembly_archive(self, pid, run_id):
        """下载组装包；摘要不符时拒绝返回内容。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            journal.require_run(conn, pid, run_id)
            row = conn.execute("SELECT archive_path,archive_sha256 FROM execution_assemblies WHERE run_id=?",
                               (run_id,)).fetchone()
        if row is None or not row["archive_path"]:
            raise ApiError("NOT_FOUND", "当前运行没有可下载的组装包", status=404)
        try:
            data = (self.root / run_id / row["archive_path"]).read_bytes()
        except OSError:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "组装包缺失", status=409) from None
        if sha256(data).hexdigest() != row["archive_sha256"]:
            raise ApiError("ARTIFACT_INTEGRITY_FAILED", "组装包摘要已变化", status=409)
        return data, row["archive_sha256"]

    def accept_delivery(self, pid, run_id, manifest_hash):
        with self.store._write() as conn:
            run = journal.require_run(conn, pid, run_id)
            self._require_delivery_source(conn, pid, run)
            isolated = parallel_limit(self._binding(conn, pid, run["binding_id"])["ir"]) > 1
            return delivery_manifest.accept(conn, run, manifest_hash,
                                            lambda item: read_evidence(self.root / run_id, item,
                                                                       isolated=isolated))

    def create_release(
        self, pid, sources, name, idempotency_key, request_id,
        *, allow_running=False,
    ):
        """Compose verified artifact sets into one immutable active release."""
        request_digest = release_manifest.request_hash(pid, sources, name)
        isolated_by_run = {}

        def read(run_id, artifact):
            if run_id not in isolated_by_run:
                with self.store.connect() as lookup:
                    lookup.execute("BEGIN")
                    row = lookup.execute(
                        "SELECT binding_json FROM execution_bindings WHERE id=("
                        "SELECT binding_id FROM execution_runs WHERE project_id=? AND id=?)",
                        (pid, run_id),
                    ).fetchone()
                    isolated_by_run[run_id] = (
                        parallel_limit(json.loads(row["binding_json"])["ir"]) > 1
                        if row is not None else False
                    )
            return read_evidence(
                self.root / run_id, artifact, isolated=isolated_by_run[run_id],
            )

        try:
            with self.store._write() as conn:
                self.services.projects.require_in(conn, pid)
                manifest = release_manifest.create(
                    conn, self.root, pid, sources,
                    idempotency_key=idempotency_key,
                    request_digest=request_digest,
                    name=name, read=read, request_id=request_id,
                    allow_running=allow_running,
                )
        except ExecutionFailure as error:
            messages = {
                "RELEASE_IDEMPOTENCY_CONFLICT": ("IDEMPOTENCY_CONFLICT", "幂等键已用于其他发布内容", 409),
                "RELEASE_RUN_NOT_FOUND": ("NOT_FOUND", "找不到发布引用的工程运行", 404),
                "RELEASE_EXECUTION_INCOMPLETE": ("RESULT_NOT_READY", "发布只能组合已成功的工程运行", 409),
                "RELEASE_FIXTURE_NOT_ALLOWED": ("RELEASE_FIXTURE_NOT_ALLOWED", "本地测试模型产物不能进入正式发布", 422),
                "RELEASE_VERIFICATION_REQUIRED": ("RELEASE_VERIFICATION_REQUIRED", "发布来源尚未通过宿主验证", 422),
                "RELEASE_VERIFICATION_FAILED": ("RELEASE_VERIFICATION_FAILED", "发布来源存在失败验证，不能发布", 409),
                "RELEASE_PATH_CONFLICT": ("RELEASE_PATH_CONFLICT", "不同来源包含同一路径的不同内容", 409),
                "RELEASE_PATH_INVALID": ("RELEASE_PATH_INVALID", "发布文件路径无效", 422),
                "RELEASE_PATH_RESERVED": ("RELEASE_PATH_RESERVED", "发布文件与保留清单名称冲突", 422),
                "RELEASE_DELIVERY_POLICY_CONFLICT": (
                    "RELEASE_DELIVERY_POLICY_CONFLICT",
                    "组合发布的运行使用了不同交付策略",
                    409,
                ),
                "RELEASE_ARTIFACT_REQUIRED": ("RESULT_NOT_READY", "所选来源没有可发布的已验证工件", 409),
                "RELEASE_ARTIFACT_UNAVAILABLE": ("ARTIFACT_INTEGRITY_FAILED", "发布来源工件缺失或无法读取", 409),
                "RELEASE_ARTIFACT_INTEGRITY": ("ARTIFACT_INTEGRITY_FAILED", "发布来源工件摘要已变化", 409),
                "RELEASE_LIMIT_EXCEEDED": ("RELEASE_LIMIT_EXCEEDED", "发布文件数量或总大小超过上限", 422),
                "RELEASE_SOURCE_REQUIRED": ("VALIDATION_FAILED", "发布至少需要一个来源运行", 422),
                "RELEASE_WRITE_FAILED": ("STORAGE_BUSY", "无法写入不可变发布目录", 409),
            }
            code, message, status = messages.get(
                error.code, ("RELEASE_FAILED", "发布组合未完成", 409),
            )
            raise ApiError(code, message, status=status) from None
        return {
            "id": manifest["release_id"],
            "status": manifest["status"],
            "manifest_hash": manifest["manifest_hash"],
            "manifest": manifest,
        }

    def _auto_release_run(self, run):
        """Publish one verified Run without rewriting its execution facts on failure."""
        try:
            released = self.create_release(
                run["project_id"],
                [{"run_id": run["id"]}],
                f"Run {run['id'][:8]}",
                run["id"],
                run["correlation_id"] or "auto-release",
                allow_running=True,
            )
        except (ApiError, ExecutionFailure) as error:
            code = getattr(error, "code", "AUTO_RELEASE_FAILED")
            logger.warning(
                "automatic release failed run_id=%s code=%s",
                run["id"], code,
            )
            try:
                with self.store._write() as conn:
                    current = journal.require_run(
                        conn, run["project_id"], run["id"],
                    )
                    journal.append(
                        conn, current, "delivery.auto_release.failed",
                        {"status": "FAILED", "code": code},
                    )
            except (ApiError, ExecutionFailure, StorageBusy):
                pass
            return None
        try:
            with self.store._write() as conn:
                current = journal.require_run(
                    conn, run["project_id"], run["id"],
                )
                journal.append(
                    conn, current, "delivery.released",
                    {
                        "status": "DELIVERED",
                        "release_id": released["id"],
                        "manifest_hash": released["manifest_hash"],
                    },
                )
        except (ApiError, ExecutionFailure, StorageBusy):
            logger.warning(
                "automatic release event deferred run_id=%s",
                run["id"],
            )
        return released

    def releases(self, pid, limit):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            return {"items": release_manifest.list_releases(conn, pid, limit)}

    def release(self, pid, release_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            try:
                return release_manifest.get_release(conn, pid, release_id)
            except ExecutionFailure as error:
                if error.code == "RELEASE_NOT_FOUND":
                    raise ApiError("NOT_FOUND", "找不到当前项目的正式发布", status=404) from None
                raise ApiError(
                    "ARTIFACT_INTEGRITY_FAILED", "正式发布清单摘要已变化", status=409,
                ) from None

    def release_archive(self, pid, release_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            try:
                return release_manifest.archive_bytes(conn, self.root, pid, release_id)
            except ExecutionFailure as error:
                if error.code == "RELEASE_NOT_FOUND":
                    raise ApiError("NOT_FOUND", "找不到当前项目的正式发布", status=404) from None
                raise ApiError(
                    "ARTIFACT_INTEGRITY_FAILED", "正式发布压缩包缺失或摘要已变化", status=409,
                ) from None

    def preview_status(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            journal.require_run(conn, pid, run_id)
        return self.previews.status(pid, run_id) or {"running": False}

    def start_preview(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            run = journal.require_run(conn, pid, run_id)
            release = release_manifest.for_run(conn, pid, run_id)
            if release is not None:
                record = release_manifest.get_release(
                    conn, pid, release["id"],
                )
                delivery = record["manifest"].get("delivery")
                source = self.root / "releases" / release["id"] / "generated_release"
                if not isinstance(delivery, dict):
                    raise ApiError(
                        "PREVIEW_UNAVAILABLE",
                        "当前正式发布没有冻结预览策略",
                        status=409,
                    )
                self._verify_preview_tree(source)
            else:
                binding = self._binding(conn, pid, run["binding_id"])
                delivery = binding["configuration"].get("delivery_profile")
                assembly_row = conn.execute(
                    "SELECT status,entries_json FROM execution_assemblies WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                if (
                    not isinstance(delivery, dict)
                    or assembly_row is None
                    or assembly_row["status"] != "PASSED"
                ):
                    raise ApiError(
                        "PREVIEW_UNAVAILABLE",
                        "只有通过验证且采用交付策略的运行可以启动预览",
                        status=409,
                    )
                source = self.root / run_id / assembly.ASSEMBLY_DIR
                if not source.is_dir():
                    raise ApiError(
                        "PREVIEW_UNAVAILABLE",
                        "运行组装目录不存在，请重新执行或发布",
                        status=409,
                    )
                try:
                    created_files = json.loads(assembly_row["entries_json"])
                except (TypeError, ValueError):
                    raise ApiError(
                        "PREVIEW_UNAVAILABLE",
                        "组装文件清单损坏，无法启动预览",
                        status=409,
                    ) from None
                for item in created_files:
                    target = (source / item["target_path"]).resolve()
                    try:
                        data = target.read_bytes()
                    except OSError:
                        raise ApiError(
                            "PREVIEW_UNAVAILABLE",
                            "组装目录文件缺失，无法启动预览",
                            status=409,
                        ) from None
                    if (
                        not target.is_relative_to(source.resolve())
                        or len(data) != item.get("size_bytes")
                        or sha256(data).hexdigest() != item.get("sha256")
                    ):
                        raise ApiError(
                            "PREVIEW_UNAVAILABLE",
                            "组装目录完整性已变化，无法启动预览",
                            status=409,
                        )
        try:
            return self.previews.start(
                pid,
                run_id,
                source,
                entry_path=delivery["entry_path"],
                runnable_root=delivery.get("runnable_root", "."),
                profile_id=(delivery.get("preview") or {}).get(
                    "profile_id", "static-http/v1",
                ),
            )
        except ExecutionFailure as error:
            raise ApiError(
                "PREVIEW_UNAVAILABLE",
                "预览入口不存在、越过可运行目录或目录完整性检查失败",
                status=409,
            ) from None

    def stop_preview(self, pid, run_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            journal.require_run(conn, pid, run_id)
        return self.previews.stop(pid, run_id)

    @staticmethod
    def _verify_preview_tree(root):
        base = Path(root).resolve()
        checksum_path = base / "SHA256SUMS"
        try:
            lines = checksum_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            raise ExecutionFailure("PREVIEW_INTEGRITY_FAILED") from None
        if not lines:
            raise ExecutionFailure("PREVIEW_INTEGRITY_FAILED")
        for line in lines:
            digest_value, separator, relative = line.partition("  ")
            normalized = PurePosixPath(relative)
            if (
                not separator
                or len(digest_value) != 64
                or normalized.is_absolute()
                or any(part in {"", ".", ".."} for part in normalized.parts)
            ):
                raise ExecutionFailure("PREVIEW_INTEGRITY_FAILED")
            target = base.joinpath(*normalized.parts)
            try:
                resolved = target.resolve(strict=True)
                data = resolved.read_bytes()
            except OSError:
                raise ExecutionFailure("PREVIEW_INTEGRITY_FAILED") from None
            if (
                not resolved.is_relative_to(base)
                or target.is_symlink()
                or sha256(data).hexdigest() != digest_value
            ):
                raise ExecutionFailure("PREVIEW_INTEGRITY_FAILED")

    def quality(self, pid):
        """Project-level quality view backed only by the execution journal."""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            self.services.projects.require_in(conn, pid)
            runs = conn.execute(
                """SELECT r.status,r.error_code,
                          json_extract(b.binding_json,'$.configuration.profile_revision') AS profile
                   FROM execution_runs r
                   JOIN execution_bindings b ON b.id=r.binding_id
                   WHERE r.project_id=?""",
                (pid,),
            ).fetchall()
            binding_rows = conn.execute(
                "SELECT binding_json FROM execution_bindings WHERE project_id=?",
                (pid,),
            ).fetchall()
            errors = Counter(row["error_code"] for row in runs if row["error_code"])
            fixture_runs = sum("fixture" in str(row["profile"]).casefold() for row in runs)
            node_rows = conn.execute(
                """SELECT n.outcome,n.status
                   FROM execution_nodes n JOIN execution_runs r ON r.id=n.run_id
                   WHERE r.project_id=?""",
                (pid,),
            ).fetchall()
            assemblies = conn.execute(
                """SELECT a.status FROM execution_assemblies a
                   JOIN execution_runs r ON r.id=a.run_id WHERE r.project_id=?""",
                (pid,),
            ).fetchall()
            verification = conn.execute(
                """SELECT v.status,COUNT(*) AS count FROM execution_verifications v
                   JOIN execution_runs r ON r.id=v.run_id
                   WHERE r.project_id=? GROUP BY v.status""",
                (pid,),
            ).fetchall()
            reuse_entries = conn.execute(
                """SELECT COUNT(*) FROM execution_node_cache c
                   JOIN execution_runs r ON r.id=c.source_run_id
                   WHERE c.project_id=? AND r.status='SUCCEEDED'
                     AND (
                       EXISTS(SELECT 1 FROM execution_assemblies a
                              WHERE a.run_id=r.id AND a.status='PASSED')
                       OR EXISTS(SELECT 1 FROM execution_deliveries d WHERE d.run_id=r.id)
                     )""",
                (pid,),
            ).fetchone()[0]
            node_cache_stats = node_cache.stats(conn, self.root, pid)
            reused = conn.execute(
                """SELECT COUNT(*) FROM run_events e
                   JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=? AND json_extract(e.body_json,'$.type')='task.reused'""",
                (pid,),
            ).fetchone()[0]
            repairs = conn.execute(
                """SELECT COUNT(*) FROM run_events e
                   JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=? AND json_extract(e.body_json,'$.type') IN
                     ('agent.repair.requested','rework.started')""",
                (pid,),
            ).fetchone()[0]
            usage = conn.execute(
                """SELECT COALESCE(SUM(s.total_tokens),0) AS tokens,
                          COALESCE(SUM(s.model_calls),0) AS model_calls,
                          COALESCE(SUM(s.tool_calls),0) AS tool_calls
                   FROM execution_agent_sessions s
                   JOIN execution_runs r ON r.id=s.run_id WHERE r.project_id=?""",
                (pid,),
            ).fetchone()
            recovered_budget = conn.execute(
                """SELECT COALESCE(SUM(json_extract(e.body_json,'$.payload.recovered_tokens')),0) AS tokens,
                          COALESCE(SUM(json_extract(e.body_json,'$.payload.released_calls')),0) AS calls
                   FROM run_events e JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=?
                     AND json_extract(e.body_json,'$.type')='budget.recovered'""",
                (pid,),
            ).fetchone()
            unknown_budget = conn.execute(
                """SELECT COUNT(*) AS calls,COALESCE(SUM(m.reservation_tokens),0) AS tokens
                   FROM execution_model_reservations m
                   JOIN execution_runs r ON r.id=m.run_id
                   WHERE r.project_id=? AND m.released=0 AND m.settled_tokens IS NULL""",
                (pid,),
            ).fetchone()
            soft_budget_events = conn.execute(
                """SELECT COUNT(*) FROM run_events e
                   JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=?
                     AND json_extract(e.body_json,'$.type')='node.budget.soft_exceeded'""",
                (pid,),
            ).fetchone()[0]
            releases = conn.execute(
                "SELECT COUNT(*) FROM execution_releases WHERE project_id=?",
                (pid,),
            ).fetchone()[0]
            verification_cache_entries = conn.execute(
                "SELECT COUNT(*) FROM execution_verification_cache WHERE project_id=?",
                (pid,),
            ).fetchone()[0]
            verification_cache_hits = conn.execute(
                """SELECT COUNT(*) FROM run_events e
                   JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=?
                     AND json_extract(e.body_json,'$.type')='verification.cache.hit'""",
                (pid,),
            ).fetchone()[0]
            verification_cache_misses = conn.execute(
                """SELECT COUNT(*) FROM run_events e
                   JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=?
                     AND json_extract(e.body_json,'$.type')='verification.cache.miss'""",
                (pid,),
            ).fetchone()[0]
            first_assemblies = conn.execute(
                """SELECT json_extract(e.body_json,'$.payload.status') AS status
                   FROM run_events e JOIN execution_runs r ON r.id=e.run_id
                   WHERE r.project_id=?
                     AND json_extract(e.body_json,'$.type')='assembly.created'
                     AND e.seq=(
                       SELECT MIN(e2.seq) FROM run_events e2
                       WHERE e2.run_id=e.run_id
                         AND json_extract(e2.body_json,'$.type')='assembly.created'
                     )""",
                (pid,),
            ).fetchall()
            assembly_entries = conn.execute(
                """SELECT a.entries_json
                   FROM execution_assemblies a
                   JOIN execution_runs r ON r.id=a.run_id
                   WHERE r.project_id=?""",
                (pid,),
            ).fetchall()
            release_manifests = conn.execute(
                """SELECT manifest_json FROM execution_releases
                   WHERE project_id=?""",
                (pid,),
            ).fetchall()
            delivered_runs = conn.execute(
                """SELECT COUNT(*) FROM execution_deliveries d
                   JOIN execution_runs r ON r.id=d.run_id WHERE r.project_id=?""",
                (pid,),
            ).fetchone()[0]
            plan_revisions = 0
            incremental_revisions = 0
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='planning_frozen_revisions'"
            ).fetchone():
                plan_revisions = conn.execute(
                    "SELECT COUNT(*) FROM planning_frozen_revisions WHERE project_id=?",
                    (pid,),
                ).fetchone()[0]
                incremental_revisions = conn.execute(
                    """SELECT COUNT(*) FROM planning_frozen_revisions
                       WHERE project_id=? AND json_extract(plan_json,'$.incremental_review') IS NOT NULL""",
                    (pid,),
                ).fetchone()[0]
        verified_assemblies = sum(row["status"] == "PASSED" for row in assemblies)
        first_total = len(first_assemblies) + delivered_runs
        first_passed = (
            sum(row["status"] == "PASSED" for row in first_assemblies)
            + delivered_runs
        )
        computed_nodes = sum(row["status"] == "SUCCEEDED" for row in node_rows)
        verification_counts = {row["status"]: row["count"] for row in verification}
        template_usage = Counter()
        template_bindings = 0
        template_baselines = 0
        for row in binding_rows:
            binding_json = json.loads(row["binding_json"])
            references = binding_json.get(
                "configuration", {},
            ).get("template_refs") or ()
            if references:
                template_bindings += 1
            tasks = (
                (binding_json.get("ir") or {}).get("template_projection") or {}
            ).get("tasks") or {}
            template_baselines += sum(
                len(task.get("baseline_files", ()))
                for task in tasks.values()
            )
            for reference in references:
                template_usage[(
                    reference.get("template_id"),
                    reference.get("version"),
                    reference.get("manifest_hash"),
                )] += 1
        file_origins = Counter()
        for row in assembly_entries:
            for item in json.loads(row["entries_json"]):
                file_origins[
                    item.get("asset_origin") or "MODEL_ARTIFACT"
                ] += 1
        rendered_documents = sum(
            len(json.loads(row["manifest_json"]).get("rendered_documents", ()))
            for row in release_manifests
        )
        return {
            "project_id": pid,
            "planning": {
                "revisions": plan_revisions,
                "incremental_revisions": incremental_revisions,
            },
            "execution": {
                "runs": len(runs),
                "succeeded": sum(row["status"] == "SUCCEEDED" for row in runs),
                "failed": sum(row["status"] == "FAILED" for row in runs),
                "fixture_runs": fixture_runs,
                "real_runs": len(runs) - fixture_runs,
                "error_codes": dict(errors.most_common()),
                "tokens": usage["tokens"],
                "model_calls": usage["model_calls"],
                "tool_calls": usage["tool_calls"],
                "automatic_repairs": repairs,
                "budget_recovered_tokens": recovered_budget["tokens"],
                "budget_released_calls": recovered_budget["calls"],
                "unknown_reserved_tokens": unknown_budget["tokens"],
                "budget_soft_exceeded": soft_budget_events,
            },
            "reuse": {
                "computed_nodes": computed_nodes,
                "reused_nodes": reused,
                "cache_entries": max(reuse_entries, node_cache_stats["entries"]),
                "cache_objects": node_cache_stats["objects"],
                "cache_bytes": node_cache_stats["bytes"],
                "cache_hit_rate": round(reused / computed_nodes, 4) if computed_nodes else 0,
            },
            "verification": {
                "assemblies": len(assemblies),
                "assemblies_passed": verified_assemblies,
                "first_pass_rate": (
                    round(first_passed / first_total, 4) if first_total else 0
                ),
                "cases": verification_counts,
                "cache": {
                    "entries": verification_cache_entries,
                    "hits": verification_cache_hits,
                    "misses": verification_cache_misses,
                    "hit_rate": round(
                        verification_cache_hits
                        / (verification_cache_hits + verification_cache_misses),
                        4,
                    ) if verification_cache_hits + verification_cache_misses else 0,
                },
            },
            "delivery": {
                "releases": releases,
                "delivered": releases,
            },
            "templates": {
                "bindings": template_bindings,
                "host_files": file_origins["HOST_TEMPLATE"],
                "baseline_files": template_baselines,
                "model_artifacts": file_origins["MODEL_ARTIFACT"],
                "rendered_documents": rendered_documents,
                "references": [
                    {
                        "template_id": template_id,
                        "version": version,
                        "manifest_hash": manifest_hash,
                        "bindings": count,
                    }
                    for (template_id, version, manifest_hash), count
                    in sorted(template_usage.items())
                ],
            },
            "tags": {
                "fixture": fixture_runs > 0,
                "real_model": len(runs) > fixture_runs,
                "verified": verified_assemblies > 0 or verification_counts.get("PASS", 0) > 0,
                "delivered": releases > 0,
            },
        }

    @staticmethod
    def _template_object_refs(conn):
        references = set()
        for row in conn.execute(
            "SELECT binding_json FROM execution_bindings",
        ).fetchall():
            configuration = json.loads(row["binding_json"]).get(
                "configuration", {},
            )
            for binding in configuration.get("template_bindings", ()):
                for item in [
                    *binding.get("files", ()),
                    *binding.get("documents", ()),
                ]:
                    if item.get("source") and item.get("sha256"):
                        references.add(item["sha256"])
        return references

    def collect_cache(self, pid, max_bytes=None):
        with self.store._write() as conn:
            self.services.projects.require_in(conn, pid)
            node_collected = node_cache.gc(
                conn, self.root, project_id=pid, max_bytes=max_bytes,
            )
            template_collected = template_cas.gc(
                self.root, self._template_object_refs(conn),
            )
            return {
                **node_collected,
                "template_cache": template_collected,
            }

    def agent(self, pid, run_id, agent_id):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            session = next((row for row in journal.snapshot(conn, run)["agents"] if row["id"] == agent_id), None)
            if session is None:
                raise ApiError("NOT_FOUND", "找不到当前运行的 Agent 会话", status=404)
            rows = conn.execute("""SELECT body_json FROM run_events WHERE run_id=?
                AND json_extract(body_json,'$.agent_id')=? ORDER BY seq""", (run_id, agent_id)).fetchall()
            return {"session": session, "events": [json.loads(row[0]) for row in rows]}

    def event_page(self, pid, run_id, after):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            run = journal.require_run(conn, pid, run_id)
            if after > run["seq"]:
                raise ApiError("INVALID_EVENT_CURSOR", "事件游标超出该运行的范围", status=422)
            return journal.events(conn, run_id, after), run["seq"], run["status"] not in journal.ACTIVE

    async def _work(self):
        """单实例仅有一个执行 worker，一次认领一个 Run。"""
        while not self.stopping:
            try:
                task = asyncio.create_task(asyncio.to_thread(self._process_next))
                while not task.done():
                    await asyncio.wait((task,), timeout=2)
                    if not task.done():
                        await asyncio.to_thread(self._heartbeat)
                if task.result():
                    continue
            except StorageBusy:
                logger.warning("Execution storage busy; will recover unfinished runs")
            except Exception:
                logger.exception("Execution worker failed")
            await asyncio.sleep(0.2)

    def _heartbeat(self):
        """活动时续写租约。应用实例锁确保恢复前旧 owner 已经退出。"""
        try:
            with self.store._write() as conn:
                conn.execute("UPDATE execution_leases SET heartbeat_at=? WHERE owner_id=?",
                             (timestamp(), self.owner_id))
        except StorageBusy:
            logger.warning("Could not renew execution heartbeat")

    def _recover(self, conn, *, startup=False):
        rows = conn.execute("""SELECT * FROM execution_runs WHERE status IN ('RUNNING','PAUSING')
                               OR (? AND status='QUEUED' AND control_revision=0)""", (startup,)).fetchall()
        for run in rows:
            run_id = run["id"]
            conn.execute("DELETE FROM execution_leases WHERE run_id=?", (run_id,))
            active = conn.execute("SELECT 1 FROM execution_attempts WHERE run_id=? AND status='RUNNING'",
                                  (run_id,)).fetchone()
            if journal.cancel_requested(conn, run_id):
                journal.mark_unfinished(conn, run, "INTERRUPTED", CANCELED if not active else "CANCEL_UNCONFIRMED")
            elif run["status"] == "QUEUED":
                binding = self._binding(conn, run["project_id"], run["binding_id"])
                # 显式工作流的队列是持久的，调度前仍会再次校验冻结来源和配置。
                if not binding["ir"]["source"]["workflow_revision_id"]:
                    journal.mark_unfinished(conn, run, "INTERRUPTED", "PROCESS_RESTARTED")
            elif active or journal.unknown_intents(conn, run_id):
                journal.mark_unfinished(conn, run, "INTERRUPTED",
                                        "PROCESS_RESTARTED" if startup else "UNCONFIRMED_EXECUTION")
            else:
                journal.update_run(conn, run, "PAUSED" if run["status"] == "PAUSING" else "QUEUED",
                                   event_type="run.checkpoint_restored")

    def _claim_next(self):
        with self.store.connect() as conn:
            work = conn.execute("""SELECT 1 FROM execution_runs r
                WHERE status IN ('QUEUED','RUNNING','PAUSING') OR (status='WAITING_USER' AND EXISTS (
                    SELECT 1 FROM execution_approvals a WHERE a.run_id=r.id AND a.status='PENDING' AND a.expires_at<=?
                )) LIMIT 1""", (timestamp(),)).fetchone()
        if work is None:
            return None, None
        with self.store._write() as conn:
            self._recover(conn)
            expired = conn.execute("""SELECT * FROM execution_runs r WHERE status='WAITING_USER' AND EXISTS (
                SELECT 1 FROM execution_approvals a WHERE a.run_id=r.id AND a.status='PENDING' AND a.expires_at<=?
            )""", (timestamp(),)).fetchall()
            for waiting in expired:
                journal.expire_approvals(conn, waiting)
                journal.update_run(conn, waiting, "QUEUED")
            run = conn.execute("SELECT * FROM execution_runs WHERE status='QUEUED' ORDER BY created_at,id LIMIT 1").fetchone()
            if run is None:
                return None, None
            try:
                binding = self._verify_binding(conn, run)
            except ApiError as error:
                journal.mark_unfinished(conn, run, "FAILED", error.code)
                return run, None
            conn.execute("INSERT INTO execution_leases VALUES (?,?,?)", (run["id"], self.owner_id, timestamp()))
            journal.update_run(conn, run, "RUNNING")
            return journal.require_run(conn, run["project_id"], run["id"]), binding

    def _process_next(self):
        if not self._dispatch_lock.acquire(blocking=False):
            return False
        try:
            return self._dispatch_next()
        finally:
            self._dispatch_lock.release()

    def _dispatch_next(self):
        token = Event()
        with self._active_lock:
            if self.stopping:
                return False
            run, binding = self._claim_next()
            if binding is None:
                return run is not None
            self._active[run["id"]] = token
        try:
            self._execute(run, binding, token)
        except (ApiError, ExecutionFailure) as error:
            self._fail(run, error.code)
        except Exception as error:
            logger.exception(
                "Native execution failed run_id=%s error_type=%s",
                run["id"], type(error).__name__,
            )
            self._fail(run, "EXECUTION_INTERNAL_ERROR")
        finally:
            with self._active_lock:
                self._active.pop(run["id"], None)
            with self.store._write() as conn:
                conn.execute("DELETE FROM execution_leases WHERE run_id=? AND owner_id=?", (run["id"], self.owner_id))
        return True

    def _fail(self, run, code):
        with self.store._write() as conn:
            run = journal.require_run(conn, run["project_id"], run["id"])
            if run["status"] not in journal.EXECUTING:
                return
            if journal.unknown_intents(conn, run["id"]):
                code = "UNCONFIRMED_EXECUTION"
            elif journal.cancel_requested(conn, run["id"]):
                code = CANCELED
            elif self.stopping and code == CANCELED:
                code = "PROCESS_RESTARTED"
            status = "INTERRUPTED" if code in {CANCELED, "UNCONFIRMED_EXECUTION", "PROCESS_RESTARTED"} else "FAILED"
            journal.mark_unfinished(conn, run, status, code)

    def _start_node(self, run, source, node_id, profile, budget, approved_subject):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            current = journal.require_run(conn, run["project_id"], run["id"])
            if current["status"] == "PAUSING":
                return controls.Deferred("PAUSED")
            node = conn.execute("SELECT * FROM execution_nodes WHERE run_id=? AND node_id=?",
                                (run["id"], node_id)).fetchone()
            if current["status"] != "RUNNING" or node["status"] != "PENDING":
                raise ExecutionFailure("NODE_NOT_READY")
            if approved_subject is not None:
                retry_generation = conn.execute("SELECT COUNT(*) FROM execution_commands WHERE run_id=? AND action='retry'",
                                                (run["id"],)).fetchone()[0]
                approved_subject = {**approved_subject, "retry_generation": retry_generation}
                if approved_subject["action"] == "python.web.build":
                    count = conn.execute("SELECT COUNT(*) FROM execution_attempts WHERE run_id=? AND node_id=?",
                                         (run["id"], node_id)).fetchone()[0]
                    approved_subject = {**approved_subject, "attempt_no": count + 1}
                waiting = controls.gate(conn, run, node, approved_subject)
                if waiting:
                    return waiting
            internal_agent = new_id()
            attempt = {"id": new_id(), "agent_id": internal_agent if node["kind"] == "agent" else None}
            journal.append(conn, run, "node.ready", {}, node=node)
            conn.execute("UPDATE execution_nodes SET status='RUNNING' WHERE run_id=? AND node_id=?", (run["id"], node_id))
            conn.execute("INSERT INTO execution_attempts (id,run_id,node_id,agent_id,status) VALUES (?,?,?,?,'RUNNING')",
                         (attempt["id"], run["id"], node_id, internal_agent))
            journal.append(conn, run, "node.started", {"status": "RUNNING"}, node=node, attempt=attempt)
            journal.append(conn, run, "attempt.started", {}, node=node, attempt=attempt)
            if node["kind"] == "agent" and profile == PROFILE:
                journal.append(conn, run, "agent.started", {"profile": profile}, node=node, attempt=attempt)
            elif node["kind"] == "agent":
                journal.agent_event(conn, run, node, attempt, agent_id=attempt["agent_id"], parent_agent_id=None,
                                    event_type="agent.started", payload={"profile": profile, "budget": budget})
            return node, attempt

    def _finish_node(self, run, node, attempt, evidence, source, profile, outcome, *, reused_from=None):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            journal.require_active_attempt(conn, run, node, attempt)
            for artifact in evidence:
                conn.execute("""INSERT INTO execution_evidence (id,run_id,node_id,deliverable_id,path,sha256,size_bytes)
                                VALUES (?,?,?,?,?,?,?)""", (artifact["id"], run["id"], node["node_id"],
                                                            artifact["deliverable_id"], artifact["path"],
                                                            artifact["sha256"], artifact["size_bytes"]))
                payload = {"artifact_id": artifact["id"], "deliverable_id": artifact["deliverable_id"]}
                if change := artifact.get("git_change"):
                    payload["git_change"] = change
                    preview = _clip(change["diff"], MAX_DIFF_BYTES)
                    journal.append(conn, run, "artifact.diff", {**payload, "git_change": {
                        key: value for key, value in change.items() if key != "diff"
                    }, "diff": preview, "sha256": artifact["sha256"], "truncated": preview != change["diff"]},
                                   node=node, attempt=attempt)
                journal.append(conn, run, "artifact.registered", payload, node=node, attempt=attempt)
            status = {"status": "SUCCEEDED"}
            artifact_ids = [item["id"] for item in evidence]
            if reused_from is not None:
                journal.append(conn, run, "task.reused", {
                    **reused_from,
                    "outcome": "reused",
                    "artifact_ids": artifact_ids,
                }, node=node, attempt=attempt)
            if node["kind"] == "agent" or artifact_ids:
                journal.append(conn, run, "verification.completed", {**status, "evidence_refs": artifact_ids},
                               node=node, attempt=attempt)
            conn.execute("UPDATE execution_attempts SET status='SUCCEEDED' WHERE id=?", (attempt["id"],))
            conn.execute("UPDATE execution_nodes SET status='SUCCEEDED',outcome=? WHERE run_id=? AND node_id=?",
                         (outcome, run["id"], node["node_id"]))
            if node["kind"] == "agent" and profile == PROFILE:
                journal.append(conn, run, "agent.completed", status, node=node, attempt=attempt)
            elif node["kind"] == "agent":
                journal.agent_event(conn, run, node, attempt, agent_id=attempt["agent_id"], parent_agent_id=None,
                                    event_type="agent.completed", payload=status)
            journal.append(conn, run, "attempt.completed", status, node=node, attempt=attempt)
            journal.append(conn, run, "node.succeeded", {**status, "artifact_ids": artifact_ids, "outcome": outcome},
                           node=node, attempt=attempt)

    def _skip_node(self, run, source, node_id):
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            current = journal.require_run(conn, run["project_id"], run["id"])
            if current["status"] not in journal.EXECUTING:
                raise ExecutionFailure("NODE_NOT_READY")
            node = conn.execute("""UPDATE execution_nodes SET status='BLOCKED',outcome='skipped'
                                   WHERE run_id=? AND node_id=? AND status='PENDING' RETURNING *""",
                                (run["id"], node_id)).fetchone()
            if node is None:
                raise ExecutionFailure("NODE_NOT_READY")
            journal.append(conn, run, "node.skipped", {"status": "SKIPPED", "code": "CONTROL_NOT_ACTIVATED"}, node=node)

    def _execute(self, run, binding, token):
        ir, configuration = binding["ir"], binding["configuration"]
        source = ir["source"]
        spec = self.services.specs.get(run["project_id"], source["spec_revision_id"])
        if content_hash(spec["content"]) != source["spec_hash"]:
            raise ApiError("EXECUTION_BINDING_CHANGED", "签收规格内容与绑定摘要不符")
        requirements = {item["id"]: item for item in spec["content"]["requirements"]}
        baseline = self._git_baseline(configuration)
        run_workspace, checkpoint = load_checkpoint(self.store, self.root, run, ir)
        nodes = {node["node_id"]: node for node in ir["nodes"]}
        resources = {item["binding_id"]: item for item in ir["resource_bindings"]}
        isolated = parallel_limit(ir) > 1
        abort = Event()
        # 返工是宿主的有界修复步骤：上限、失败证据与熔断都在 rework 模块里定义。
        attempts = rework.attempt_limit()
        failures = {}

        def cancelled():
            return token.is_set() or abort.is_set()

        def run_node(node_id, inputs):
            return self._execute_node(run, nodes[node_id], ir, resources, configuration, requirements,
                                      run_workspace, inputs, isolated=isolated, cancelled=cancelled,
                                      baseline=baseline, previous_failures=failures.get(node_id),
                                      rework_attempts=attempts, binding=binding)

        def pausing():
            with self.store.connect() as conn:
                return journal.require_run(conn, run["project_id"], run["id"])["status"] == "PAUSING"

        attempt = self._next_attempt(run["id"])
        final_outcome = None
        decision = None
        while attempt is not None:
            if attempt > attempts:
                with self.store._write() as conn:
                    conn.execute("""UPDATE execution_rework SET status='EXHAUSTED',updated_at=?
                                    WHERE run_id=? AND attempt=?""", (timestamp(), run["id"], attempt))
                break
            failures, checkpoint = self._prepare_attempt(run, ir, attempt, checkpoint, baseline)
            try:
                deferred = execute_graph(ir, run_node, lambda node_id: self._skip_node(run, source, node_id),
                                         cancelled=cancelled, abort=abort, checkpoint=checkpoint, pausing=pausing)
            except BaseException:
                # 节点硬失败时这一轮没有验证结论；台账要停在 FAILED，不能留一条 RUNNING。
                with self.store._write() as conn:
                    conn.execute("""UPDATE execution_rework SET status='FAILED',updated_at=?
                                    WHERE run_id=? AND attempt=? AND status='RUNNING'""",
                                 (timestamp(), run["id"], attempt))
                raise
            with self.store._write() as conn:
                self._require_not_canceled(conn, run["id"])
                self._require_current(conn, source)
                current = journal.require_run(conn, run["project_id"], run["id"])
                if current["status"] == "PAUSING":
                    journal.update_run(conn, current, "PAUSED")
                    return
                if deferred:
                    ids = {item.approval_id for item in deferred}
                    resolved = any(row["id"] in ids and row["status"] != "PENDING"
                                   for row in journal.approvals(conn, run["id"]))
                    journal.update_run(conn, current, "QUEUED" if resolved else "WAITING_USER")
                    return
                journal.close_instructions(conn, run)
            # 收尾要跑真实子进程，可能持续数分钟。先把节点事实提交，再按阶段写进度事件，
            # 界面才能在 Run 仍为 RUNNING 时看到组装与验证的推进，而不是只等最终结果。
            if "delivery" in ir:
                with self.store._write() as conn:
                    delivery_manifest.create(conn, run, binding, spec["content"],
                                             lambda item: read_evidence(run_workspace, item, isolated=isolated))
                break
            outcome = self._assemble_and_verify(run, binding, run_workspace, isolated)
            final_outcome = outcome
            decision = rework.decide(passed=outcome["status"] == "PASSED", attempt=attempt,
                                     attempts=attempts, current=outcome["signature"],
                                     previous=self._previous_signature(run["id"], attempt))
            if decision == "rework" and not (outcome["node_ids"]
                                            and any(item.get("status") == "FAIL" for item in outcome["checks"])):
                # 清单类问题、或只有 NOT_RUN（缺测试/缺入口）时重写节点不会改变结论。
                decision = "exhausted"
            with self.store._write() as conn:
                self._settle_rework(conn, run, attempt, rework.DECISION_STATUS[decision], outcome)
                journal.append(conn, run, "rework.completed",
                               {"attempt": attempt, "status": rework.DECISION_STATUS[decision],
                                "signature": outcome["signature"], "nodes": len(outcome["node_ids"])})
                if decision in {"stalled", "exhausted"}:
                    journal.append(conn, run, f"rework.{decision}", {"attempt": attempt})
            if decision != "rework":
                break
            attempt += 1
        node_checkpoint.cleanup(run_workspace)
        collected = None
        try:
            with self.store._write() as conn:
                collected = node_cache.gc(
                    conn, self.root, project_id=run["project_id"],
                    protected_run_ids=(run["id"],),
                )
        except StorageBusy:
            logger.warning("Execution cache collection deferred by storage contention")
        if (
            decision == "passed"
            and final_outcome is not None
            and final_outcome.get("status") == "PASSED"
            and (configuration.get("delivery_profile") or {}).get(
                "auto_release",
            )
        ):
            self._auto_release_run(run)
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._require_current(conn, source)
            if collected is not None and (
                    collected["entries_deleted"] or collected["objects_deleted"]):
                journal.append(conn, run, "cache.gc.completed", collected)
            journal.update_run(
                conn, journal.require_run(conn, run["project_id"], run["id"]),
                "SUCCEEDED",
            )

    def _assemble_and_verify(self, run, binding, run_workspace, isolated):
        """计划派生的收尾：按 target_path 组装，再在组装目录内独立执行检查。

        验证结论只影响交付资格与是否返工，不改变本次执行事实；返工重写产物，
        但 Run 的状态仍由节点执行本身决定。每个阶段各用一个短事务写进度，
        长任务期间事件立即可见。返回本轮结论（含失败签名），由调用方决定是否返工。
        """
        try:
            outcome = self._assemble_and_verify_strict(run, binding, run_workspace, isolated)
        except (ExecutionFailure, OSError) as error:
            # 宿主自身的组装或校验失败同样只影响交付资格，不回滚已完成的执行事实。
            code = getattr(error, "code", "ASSEMBLY_FAILED")
            with self.store._write() as conn:
                self._record_assembly(conn, run, "FAILED", [], [{"code": code}], None, None)
                journal.append(conn, run, "assembly.failed", {"code": code, "status": "FAILED"})
            outcome = {"status": "FAILED", "checks": [], "issues": [{"code": code}],
                       "node_ids": [], "agent": None}
        outcome["signature"] = rework.failure_signature(outcome.get("checks", ()), outcome.get("issues", ()),
                                                        outcome.get("agent"))
        return outcome

    def _settle_rework(self, conn, run, attempt, status, outcome=None):
        """记录一次尝试的结论；签名与失败证据是下一轮熔断和提示的唯一依据。"""
        self._record_rework(conn, run, attempt, status,
                            None if outcome is None else outcome.get("signature"),
                            [] if outcome is None else rework.evidence(outcome.get("checks", ()),
                                                                      outcome.get("issues", ()), attempt),
                            [] if outcome is None else outcome.get("node_ids", ()))

    @staticmethod
    def _record_rework(conn, run, attempt, status, signature, failures, nodes):
        now = timestamp()
        conn.execute("""INSERT INTO execution_rework
                        (run_id,attempt,status,signature,failures_json,nodes_json,created_at,updated_at)
                        VALUES (?,?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,attempt) DO UPDATE SET status=excluded.status,
                        signature=excluded.signature, failures_json=excluded.failures_json,
                        nodes_json=excluded.nodes_json, updated_at=excluded.updated_at""",
                     (run["id"], attempt, status, signature, dump(failures), dump(nodes), now, now))

    def _next_attempt(self, run_id):
        """下一轮编号：首轮从 1 开始，重启时接着未完成的尝试，终态后不再返工。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            rows = conn.execute("SELECT attempt,status FROM execution_rework WHERE run_id=? ORDER BY attempt",
                                (run_id,)).fetchall()
        if not rows:
            return 1
        last = rows[-1]
        if last["status"] in rework.TERMINAL:
            return None
        return last["attempt"] if last["status"] == "RUNNING" else last["attempt"] + 1

    def _previous_signature(self, run_id, attempt):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT signature FROM execution_rework WHERE run_id=? AND attempt=?",
                               (run_id, attempt - 1)).fetchone()
        return None if row is None else row["signature"]

    @staticmethod
    def _rework_scope(ir, node_ids):
        """返工范围：失败产物所在节点，加上全部下游——上游变了，下游旧证据不再可信。"""
        children = {}
        for edge in ir.get("control_edges", ()):
            children.setdefault(edge["from"], set()).add(edge["to"])
        for ref in ir.get("data_bindings", ()):
            if ref.get("type") == "artifact_ref":
                children.setdefault(ref["from_node"], set()).add(ref["to_node"])
        scope, stack = set(node_ids), list(node_ids)
        while stack:
            for child in children.get(stack.pop(), ()):
                if child not in scope:
                    scope.add(child)
                    stack.append(child)
        kinds = {node["node_id"]: node.get("kind") for node in ir["nodes"]}
        return sorted(node_id for node_id in scope if kinds.get(node_id) not in {"human", "build"})

    def _prepare_attempt(self, run, ir, attempt, checkpoint, baseline=None):
        """开始一轮尝试：首轮沿用检查点；返工轮先撤回目标节点的证据，再把失败证据交给它们。"""
        if attempt == 1:
            with self.store._write() as conn:
                self._settle_rework(conn, run, 1, "RUNNING")
            return {}, checkpoint
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT failures_json,nodes_json FROM execution_rework WHERE run_id=? AND attempt=?",
                               (run["id"], attempt - 1)).fetchone()
        previous = json.loads(row["nodes_json"]) if row is not None else []
        evidence = json.loads(row["failures_json"]) if row is not None else {}
        scope = self._rework_scope(ir, previous)
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._settle_rework(conn, run, attempt, "RUNNING")
            for node_id in scope:
                conn.execute("DELETE FROM execution_evidence WHERE run_id=? AND node_id=?", (run["id"], node_id))
                conn.execute("""UPDATE execution_nodes SET status='PENDING',outcome=NULL,error_code=NULL
                                WHERE run_id=? AND node_id=? AND status='SUCCEEDED'""", (run["id"], node_id))
            journal.append(conn, run, "rework.started", {"attempt": attempt, "nodes": len(scope)})
        workspace, checkpoint = load_checkpoint(self.store, self.root, run, ir)
        retract_outputs(workspace, {node["node_id"]: node for node in ir["nodes"]}, scope, baseline)
        return {node_id: evidence for node_id in scope}, checkpoint

    def _progress(self, run, event_type, payload):
        with self.store._write() as conn:
            journal.append(conn, run, event_type, payload)

    def _node_budget_history(self, project_id, node):
        identities = tuple(dict.fromkeys(
            value for value in (node.get("node_id"), node.get("source_task_id")) if value
        ))
        if not identities:
            return []
        placeholders = ",".join("?" for _ in identities)
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            rows = conn.execute(
                f"""SELECT n.status,n.outcome,n.error_code,r.error_code AS run_error
                    FROM execution_nodes n
                    JOIN execution_runs r ON r.id=n.run_id
                    WHERE r.project_id=? AND n.node_id IN ({placeholders})
                    ORDER BY r.created_at DESC,r.id DESC LIMIT 20""",
                (project_id, *identities),
            ).fetchall()
        return [
            {
                "status": row["status"],
                "outcome": row["outcome"],
                "error_code": row["error_code"] or (
                    row["run_error"] if row["status"] == "FAILED" else None
                ),
            }
            for row in reversed(rows)
        ]

    @staticmethod
    def _template_verification_material(configuration):
        if configuration.get("template_binding_version") != 2:
            return configuration.get("template_refs")
        return {
            "version": 2,
            "refs": configuration.get("template_refs", []),
            "bindings": [
                {
                    key: row[key]
                    for key in (
                        "template_id", "version", "manifest_hash",
                        "values_digest", "projection_digest",
                    )
                }
                for row in configuration.get("template_bindings", ())
            ],
            "projection_digest": configuration.get(
                "template_projection_digest",
            ),
            "profiles": [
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
                for row in configuration.get(
                    "template_verification_profiles", (),
                )
            ],
        }

    def _resolved_verification_profiles(self, configuration):
        canonical_runs = configuration.get("canonical_profile_runs")
        if canonical_runs is None and configuration.get("canonical_vectors"):
            canonical_runs = self._bind_canonical_vectors(
                configuration.get("canonical_vectors"),
            )[2]
        browser_runs = configuration.get("browser_profile_runs")
        if browser_runs is None and configuration.get("browser_profiles"):
            browser_runs = self._bind_browser_profiles(
                configuration.get("browser_profiles"),
            )[2]
        runs = [
            *configuration.get("template_verification_profiles", ()),
            *(browser_runs or ()),
        ]
        return {
            "runs": runs,
            "canonical": {
                row["profile_id"]: row["profile"]
                for row in (canonical_runs or ())
            },
            "browser_only": len(configuration.get(
                "template_verification_profiles", (),
            )) == 0 and browser_runs is None,
        }

    def _read_assembly_item(self, run_workspace, item, isolated):
        if item.get("asset_origin") == "HOST_TEMPLATE":
            try:
                return template_cas.read_object(
                    self.root, item["sha256"], item["size_bytes"],
                )
            except template_cas.TemplateAssetError:
                raise ExecutionFailure("TEMPLATE_SNAPSHOT_UNAVAILABLE") from None
        return read_evidence(run_workspace, item, isolated=isolated)

    @staticmethod
    def _annotate_template_entries(entries, ir):
        projection = ir.get("template_projection") or {}
        tasks = projection.get("tasks") or {}
        for item in entries:
            if item.get("asset_origin") != "MODEL_ARTIFACT":
                continue
            row = tasks.get(item.get("node_id"), {})
            references = row.get("template_refs", ())
            if references:
                item["template_refs"] = references
                item["template_ref"] = (
                    references[0]["template_id"] + "@" + references[0]["version"]
                )
        return entries

    @staticmethod
    def _failed_rework_nodes(entries, checks):
        """Map structured failure paths to owners; widen safely when evidence is partial."""
        all_nodes = sorted({
            entry["node_id"] for entry in entries
            if entry.get("node_id") is not None
        })
        owners = {
            entry["target_path"].replace("\\", "/").casefold(): entry["node_id"]
            for entry in entries
            if entry.get("node_id") is not None
        }
        mapped, unresolved = set(), False
        for check in checks:
            if check.get("status") == "PASS":
                continue
            paths = (check.get("evidence") or {}).get("affected_paths") or []
            if not paths:
                unresolved = True
                continue
            for path in paths:
                owner = owners.get(str(path).replace("\\", "/").casefold())
                if owner is None:
                    unresolved = True
                else:
                    mapped.add(owner)
        if unresolved or not mapped:
            return all_nodes
        return sorted(mapped)

    def _primary_verification(
        self, run, root, entries, profile=None, canonical=None,
        canonical_metadata=None, browsers=None, browser_metadata=None,
        templates=None, template_profiles=None, canonical_profiles=None,
    ):
        key, material = verification_cache.cache_key(
            entries, profile=profile,
            canonical=canonical_metadata if canonical_metadata is not None else canonical,
            browsers=browser_metadata if browser_metadata is not None else browsers,
            runtime=assembly_verify.runtime_fingerprint(),
            templates=templates,
        )
        try:
            with self.store.connect() as conn:
                cached = verification_cache.lookup(conn, run["project_id"], key)
        except Exception:
            cached = None
        if cached is not None:
            try:
                with self.store._write() as conn:
                    journal.append(conn, run, "verification.cache.hit", {
                        "cache_key": key,
                        "cases": len(cached),
                        "status": "PASSED" if all(
                            item["status"] == "PASS" for item in cached
                        ) else "FAILED",
                    })
            except StorageBusy:
                logger.warning("Verification cache hit event deferred by storage contention")
            return cached
        results = assembly_verify.run(
            root, profile, canonical, browsers, template_profiles,
            canonical_profiles,
        )
        try:
            with self.store._write() as conn:
                stored = verification_cache.store(
                    conn, run["project_id"], key, results, material,
                )
                journal.append(conn, run, "verification.cache.miss", {
                    "cache_key": key,
                    "cases": len(results),
                    "stored": stored,
                })
        except StorageBusy:
            logger.warning("Verification cache publication deferred by storage contention")
        return results

    def _assemble_and_verify_strict(self, run, binding, run_workspace, isolated):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            items = journal.artifacts(conn, run["id"])
        if not items:
            return {"status": "PASSED", "checks": [], "issues": [], "node_ids": [], "agent": None}
        projection = binding.get("ir", {}).get("template_projection") or {}
        entries, issues = assembly.plan(
            items, assembly.port_paths(binding), assembly.port_formats(binding),
            projection.get("host_files", ()),
        )
        entries = self._annotate_template_entries(
            entries, binding.get("ir", {}),
        )
        final_root = run_workspace / assembly.ASSEMBLY_DIR
        for stale in run_workspace.glob(assembly.ASSEMBLY_DIR + ".tmp-*"):
            shutil.rmtree(stale, ignore_errors=True)
        root = final_root.with_name(
            assembly.ASSEMBLY_DIR + ".tmp-" + new_id(),
        )
        if issues:
            with self.store._write() as conn:
                self._record_assembly(conn, run, "FAILED", [], issues, None, None)
                journal.append(conn, run, "assembly.failed", {"issues": issues[:10], "status": "FAILED"})
            return {"status": "FAILED", "checks": [], "issues": issues, "node_ids": [], "agent": None}
        self._progress(run, "assembly.started", {"files": len(entries)})
        # 组装目录必须是本次产物的完整快照，避免恢复运行时残留旧文件进入交付包。
        entries = assembly.materialize(
            root, entries,
            lambda item: self._read_assembly_item(
                run_workspace, item, isolated,
            ),
        )
        verification_profile = binding.get("configuration", {}).get("verification_profile")
        vector_bindings = binding.get("configuration", {}).get("canonical_vectors")
        vector_metadata = binding.get("configuration", {}).get("canonical_vector_metadata")
        browser_bindings = binding.get("configuration", {}).get("browser_profiles")
        browser_metadata = binding.get("configuration", {}).get("browser_profile_metadata")
        configuration = binding.get("configuration", {})
        template_material = self._template_verification_material(configuration)
        resolved_profiles = self._resolved_verification_profiles(configuration)
        template_profiles = resolved_profiles["runs"]
        if template_profiles:
            browser_bindings = None
        results = self._primary_verification(
            run, root, entries, verification_profile, vector_bindings,
            vector_metadata, browser_bindings, browser_metadata,
            template_material, template_profiles,
            resolved_profiles["canonical"],
        )
        host_passed = all(item["status"] == "PASS" for item in results)
        self._progress(run, "assembly.host.completed", _checklist(results))
        if verification_agent.enabled(os.getenv("FLOWSTUDIO_ENABLE_VERIFICATION_AGENT", "0"), self.model):
            self._progress(run, "assembly.agent.started", {})
        agent = self._agent_verification(binding, root, entries, run_workspace, isolated)
        if agent is not None:
            self._progress(run, "assembly.agent.completed", {
                "status": agent["status"], "attempts": agent["attempts"], "files": len(agent["files"]),
                "route": None if agent["status"] == "ERROR" else verification_agent.route(host_passed, agent),
                "code": agent["message"] if agent["status"] == "ERROR" else None})
        assembly_verify.cleanup(root)
        agent_passed = agent is None or agent["status"] == "PASSED"
        paths = [entry["target_path"] for entry in entries]
        if agent is not None and agent["status"] != "ERROR":
            paths.extend(item["path"] for item in agent["files"])
        archive, archive_sha = self._archive(root, paths)
        cold = self._cold_verify(
            run, archive, run_workspace, verification_profile,
            vector_bindings, browser_bindings, template_profiles,
            resolved_profiles["canonical"],
        ) if archive else []
        passed = host_passed and agent_passed and all(item["status"] == "PASS" for item in cold)
        if passed:
            if final_root.exists():
                shutil.rmtree(final_root)
            os.replace(root, final_root)
        else:
            shutil.rmtree(root, ignore_errors=True)
        with self.store._write() as conn:
            self._record_assembly(conn, run, "PASSED" if passed else "FAILED", entries, [], archive, archive_sha)
            for item in results:
                self._record_check(conn, run["id"], item, "HOST")
            if agent is not None:
                self._record_agent(conn, run, agent, host_passed)
                for item in agent["checks"]:
                    self._record_check(conn, run["id"], item, "AGENT")
            for item in cold:
                self._record_check(conn, run["id"], item, "COLD")
            journal.append(conn, run, "assembly.created", {
                "status": "PASSED" if passed else "FAILED", "files": len(entries),
                "checks": [{"case_id": item["case_id"], "status": item["status"]} for item in results],
                "independent": None if agent is None else {
                    "status": agent["status"], "route": verification_agent.route(host_passed, agent),
                    "files": len(agent["files"])},
                "cold": [{"case_id": item["case_id"], "status": item["status"]} for item in cold],
                "archive_sha256": archive_sha})
        checks = list(results)
        if agent is not None and agent["status"] != "ERROR":
            checks.extend(agent["checks"])
        checks.extend(cold)
        return {"status": "PASSED" if passed else "FAILED", "checks": checks, "issues": [],
                "node_ids": self._failed_rework_nodes(entries, checks),
                "agent": None if agent is None else agent["status"]}

    def _cold_verify(
        self, run, archive, run_workspace, profile=None, canonical=None,
        browsers=None, template_profiles=None, canonical_profiles=None,
    ):
        """把刚封好的 ZIP 解到干净目录重跑，证明交付包本身可复现。"""
        directory = run_workspace / "cold-verify"
        self._progress(run, "assembly.cold.started", {})
        try:
            results = assembly_verify.cold_run(
                run_workspace / archive, directory, profile, canonical, browsers,
                template_profiles, canonical_profiles,
            )
        except (ExecutionFailure, OSError) as error:
            results = [{"case_id": "cold:archive", "status": "FAIL", "exit_code": None, "duration_ms": 0,
                        "stdout_tail": "", "stderr_tail": getattr(error, "code", "COLD_VERIFY_FAILED")}]
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        self._progress(run, "assembly.cold.completed", _checklist(results))
        return results

    def _agent_verification(self, binding, root, entries, run_workspace, isolated):
        if not verification_agent.enabled(os.getenv("FLOWSTUDIO_ENABLE_VERIFICATION_AGENT", "0"), self.model):
            return None
        try:
            return verification_agent.execute(
                self.model, self.model_secret, root, entries, binding,
                lambda item: read_evidence(run_workspace, item, isolated=isolated))
        except Exception as error:  # 独立验证是附加证据，自身故障不能兜底成产物缺陷。
            logger.warning("verification_agent_failed error_type=%s", type(error).__name__)
            return {"status": "ERROR", "checks": [], "files": [],
                    "usage": {"input_tokens": 0, "output_tokens": 0}, "attempts": 0,
                    "message": "AGENT_INTERNAL_ERROR"}

    def _documentation_verification_summary(
        self, run, binding, ir, run_workspace, workspace, configuration, node,
    ):
        """Run the host gates once before a documentation node sees their results."""
        blockers = [
            row for row in ir["nodes"]
            if row["node_id"] != node["node_id"]
            and row.get("kind") == "agent"
            and (row.get("task_context") or {}).get("capability") != "engineering.documentation"
        ]
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            statuses = {
                row["node_id"]: (row["status"], row["outcome"])
                for row in conn.execute(
                    "SELECT node_id,status,outcome FROM execution_nodes WHERE run_id=?",
                    (run["id"],),
                )
            }
            items = journal.artifacts(conn, run["id"])
        if not blockers or any(
            statuses.get(row["node_id"], ("PENDING", None))[0] != "SUCCEEDED"
            and statuses.get(row["node_id"], ("PENDING", None))[1] != "skipped"
            for row in blockers
        ):
            return None
        entries, issues = assembly.plan(
            items, assembly.port_paths(binding), assembly.port_formats(binding),
            (ir.get("template_projection") or {}).get("host_files", ()),
        )
        entries = self._annotate_template_entries(entries, ir)
        if not entries:
            return None
        root = run_workspace / "pre-documentation-verification"
        if root.exists():
            shutil.rmtree(root)
        try:
            entries = assembly.materialize(
                root, entries,
                lambda item: self._read_assembly_item(
                    run_workspace, item, parallel_limit(ir) > 1,
                ),
            )
            profile = configuration.get("verification_profile")
            vectors = configuration.get("canonical_vectors")
            vector_metadata = configuration.get("canonical_vector_metadata")
            browsers = configuration.get("browser_profiles")
            browser_metadata = configuration.get("browser_profile_metadata")
            template_material = self._template_verification_material(
                configuration,
            )
            resolved_profiles = self._resolved_verification_profiles(
                configuration,
            )
            template_profiles = resolved_profiles["runs"]
            if template_profiles:
                browsers = None
            results = self._primary_verification(
                run, root, entries, profile, vectors, vector_metadata,
                browsers, browser_metadata, template_material,
                template_profiles, resolved_profiles["canonical"],
            )
        except (ExecutionFailure, OSError) as error:
            results = [{
                "case_id": "pre-documentation",
                "status": "FAIL",
                "exit_code": None,
                "duration_ms": 0,
                "stdout_tail": "",
                "stderr_tail": getattr(error, "code", "PRE_DOCUMENTATION_VERIFICATION_FAILED"),
            }]
        finally:
            shutil.rmtree(root, ignore_errors=True)
        summary = {
            "schema_version": "verification-manifest/v1",
            "run_id": run["id"],
            "generated_at": timestamp(),
            "status": "PASSED" if all(row["status"] == "PASS" for row in results) else "FAILED",
            "totals": {
                "passed": sum(row["status"] == "PASS" for row in results),
                "failed": sum(row["status"] == "FAIL" for row in results),
                "not_run": sum(row["status"] == "NOT_RUN" for row in results),
            },
            "checks": [
                {
                    key: row[key]
                    for key in ("case_id", "status", "exit_code", "duration_ms")
                }
                for row in results
            ],
            "issues": issues,
            "artifact_count": len(entries),
            "artifacts": [
                {
                    key: row[key]
                    for key in ("node_id", "deliverable_id", "target_path", "sha256", "size_bytes", "role")
                }
                for row in entries[:64]
            ],
            "artifacts_truncated": len(entries) > 64,
            "instruction": (
                "Use these host-observed counts and case results verbatim; never invent test totals. "
                "Release-bound documents may use placeholders {{manifest_hash}}, {{tests.passed}}, "
                "{{browser.passed}} and {{source_runs}} for final host rendering."
            ),
        }
        data = dump(summary).encode("utf-8")
        files = _Workspace(workspace)
        files.discard("verification-manifest.json")
        files.write("verification-manifest.json", data)
        artifact = {
            "id": new_id(),
            "node_id": "verification-manifest",
            "source_task_id": None,
            "input_port": "verification-manifest",
            "deliverable_id": "verification-manifest",
            "path": "verification-manifest.json",
            "size_bytes": len(data),
            "sha256": sha256(data).hexdigest(),
            "format": "bundle/json",
            "host_input": True,
        }
        return summary, artifact

    @staticmethod
    def _record_check(conn, run_id, item, origin):
        conn.execute("""INSERT INTO execution_verifications
            (run_id,case_id,status,exit_code,duration_ms,stdout_tail,stderr_tail,origin,evidence_json)
            VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id,case_id) DO UPDATE SET status=excluded.status, exit_code=excluded.exit_code,
            duration_ms=excluded.duration_ms, stdout_tail=excluded.stdout_tail, stderr_tail=excluded.stderr_tail,
            origin=excluded.origin, evidence_json=excluded.evidence_json""",
                     (run_id, item["case_id"], item["status"], item.get("exit_code"),
                      item.get("duration_ms"), item.get("stdout_tail", ""), item.get("stderr_tail", ""),
                      origin, dump(item.get("evidence") or {})))

    @staticmethod
    def _record_agent(conn, run, agent, host_passed):
        conn.execute("""INSERT INTO execution_verification_agent
            (run_id,status,route,attempts,input_tokens,output_tokens,files_json,checks_json,message,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id) DO UPDATE SET status=excluded.status, route=excluded.route,
            attempts=excluded.attempts, input_tokens=excluded.input_tokens,
            output_tokens=excluded.output_tokens, files_json=excluded.files_json,
            checks_json=excluded.checks_json, message=excluded.message, created_at=excluded.created_at""",
                     (run["id"], agent["status"], verification_agent.route(host_passed, agent),
                      agent["attempts"], agent["usage"]["input_tokens"], agent["usage"]["output_tokens"],
                      dump(agent["files"]), dump(agent["checks"]), agent["message"], timestamp()))

    @staticmethod
    def _record_assembly(conn, run, status, entries, issues, archive, archive_sha):
        files = [{"node_id": row["node_id"], "deliverable_id": row["deliverable_id"],
                  "target_path": row["target_path"], "sha256": row["sha256"], "size_bytes": row["size_bytes"],
                  "inferred": row.get("target_path_inferred", False),
                  "role": row.get("role", "CODE"), "self_authored": bool(row.get("self_authored")),
                  "asset_origin": row.get("asset_origin", "MODEL_ARTIFACT"),
                  **({"template_ref": row["template_ref"]} if row.get("template_ref") else {}),
                  **({"template_refs": row["template_refs"]} if row.get("template_refs") else {})}
                 for row in entries]
        conn.execute("""INSERT INTO execution_assemblies
            (run_id,status,entries_json,issues_json,archive_path,archive_sha256,created_at) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(run_id) DO UPDATE SET status=excluded.status, entries_json=excluded.entries_json,
            issues_json=excluded.issues_json, archive_path=excluded.archive_path,
            archive_sha256=excluded.archive_sha256, created_at=excluded.created_at""",
                     (run["id"], status, dump(files), dump(issues), archive, archive_sha, timestamp()))

    @staticmethod
    def _archive(root, paths):
        """只打包计划内条目与独立测试：验证过程产生的临时文件不得进入交付包。"""
        path = root.parent / "assembly.zip"
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            for item in sorted(set(paths)):
                info = ZipInfo(item, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                info.create_system = 0
                info.external_attr = 0o100644 << 16
                archive.writestr(info, (root / item).read_bytes())
        return path.name, sha256(path.read_bytes()).hexdigest()

    def _execute_node(self, run, ir_node, ir, resources, configuration, requirements, run_workspace, inputs, *,
                      isolated, cancelled, baseline=None, previous_failures=None, rework_attempts=1,
                      binding=None):
        source = ir["source"]
        node_id = ir_node["node_id"]
        template_baselines = (
            (ir.get("template_projection") or {})
            .get("tasks", {}).get(node_id, {})
            .get("baseline_files", [])
        )
        is_agent = ir_node["kind"] == "agent"
        artifact_formats = {
            (node["node_id"], port["id"]): port.get("format", "bundle/json")
            for node in ir["nodes"] for port in node.get("output_ports", ())
        }
        artifact_suffixes = {
            (node["node_id"], port["id"]): "." + port["target_path"].replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[-1]
            for node in ir["nodes"] for port in node.get("output_ports", ())
            if isinstance(port.get("target_path"), str)
            and "." in port["target_path"].replace("\\", "/").rsplit("/", 1)[-1]
        }
        inputs = [
            {
                **item,
                "format": artifact_formats.get(
                    (item.get("node_id"), item.get("deliverable_id")),
                    item.get("format", "bundle/json"),
                ),
                **({"suffix": artifact_suffixes[(item.get("node_id"), item.get("deliverable_id"))]}
                   if (item.get("node_id"), item.get("deliverable_id")) in artifact_suffixes else {}),
            }
            for item in inputs
        ]
        if cancelled():
            raise ExecutionFailure(CANCELED)
        resource = resources[ir_node["resource_binding_id"]]
        profile = resource["profile_revision"]
        static_budget = {
            **ir_node.get("model_budget", resource["budget"]),
            "token_budget_mode": configuration.get(
                "token_budget_mode",
                ir_node.get("model_budget", resource["budget"]).get(
                    "token_budget_mode", "soft",
                ),
            ),
        }
        budget = static_budget
        adaptation = {"reason": "BASE", "sample_size": 0}
        if profile != PROFILE and adaptive_budget.eligible(ir_node):
            adaptation = adaptive_budget.adapt(
                static_budget, ir_node,
                self._node_budget_history(run["project_id"], ir_node),
            )
            budget = adaptation["budget"]
        # 整轮上限由 IR 的节点预算派生，显式重试只追加本 attempt 的增量。
        run_limits = run_budget_limits(ir, rework_attempts)
        run_limits["model_calls"] += max(
            0, budget["model_calls"] - static_budget["model_calls"],
        )
        run_limits["total_tokens"] += max(
            0, budget["total_tokens"] - static_budget["total_tokens"],
        )
        base_files = baseline.files_for(node_id) if baseline else {}
        cache_material = (
            node_cache.material_key(
                ir_node, source, resource, configuration, inputs,
                template_version=(ir.get("template") or {}).get("template_version"),
                baseline_files=base_files,
                verification_digest=digest(ir.get("delivery")) if ir.get("delivery") else None,
            )
            if node_cache.eligible(ir_node, resource, configuration)
            else None
        )
        checkpoint_material = cache_material
        if checkpoint_material is None and is_agent and profile != PROFILE:
            checkpoint_material = node_cache.material_key(
                ir_node, source, resource, configuration, inputs,
                template_version=(ir.get("template") or {}).get("template_version"),
                baseline_files=base_files,
                verification_digest=digest(ir.get("delivery")) if ir.get("delivery") else None,
            )
        subject = None
        delivery = ir.get("delivery")
        is_build = delivery is not None and node_id == delivery["build_node_id"]
        if ir_node["kind"] == "human" or is_build:
            subject = {"action": "python.web.build" if is_build else "human_gate",
                       "title": ir_node["title"], "node_id": node_id,
                       "binding_id": run["binding_id"], "run_id": run["id"],
                       "inputs": [{"id": item["id"], "sha256": item["sha256"], "port": item["input_port"]}
                                  for item in inputs]}
            if is_build:
                subject["profile"] = delivery["profile"]
        claim = self._start_node(run, source, node_id, profile, budget, subject)
        if isinstance(claim, controls.Deferred):
            raise claim
        node, attempt = claim
        if adaptation["reason"] != "BASE":
            with self.store._write() as conn:
                journal.append(conn, run, "node.budget.adapted", {
                    "reason": adaptation["reason"],
                    "sample_size": adaptation["sample_size"],
                    "budget": budget,
                }, node=node, attempt=attempt)
        workspace = prepare_workspace(run_workspace / "nodes", attempt["id"]) if isolated else run_workspace
        if cache_material is not None:
            try:
                # Source bytes are verified again before a cached result may
                # substitute for the node.  This prevents reuse from masking a
                # tampered upstream artifact.
                for item in inputs:
                    read_evidence(run_workspace, item, isolated=isolated)
                with self.store.connect() as conn:
                    cached = node_cache.lookup(
                        conn, self.root, run["project_id"], cache_material["cache_key"],
                    )
            except Exception:
                # Cache I/O is an optimization boundary.  Regular execution
                # below re-validates inputs and will surface any real defect.
                cached = None
            if cached is not None:
                required = {
                    port["id"] for port in ir_node["output_ports"] if port.get("required")
                }
                cached_ids = [item["deliverable_id"] for item in cached["artifacts"]]
                if len(cached_ids) != len(set(cached_ids)) or set(cached_ids) != required:
                    cached = None
            if cached is not None:
                files = _Workspace(workspace)
                evidence = []
                for item in cached["artifacts"]:
                    suffix = (
                        item["suffix"]
                        if item["suffix"] in node_cache.ALLOWED_SUFFIXES
                        else ".bin"
                    )
                    name = f"{_candidate_stem(node_id, item['deliverable_id'])}.v1{suffix}"
                    files.write(name, item["data"])
                    evidence.append({
                        "id": new_id(),
                        "deliverable_id": item["deliverable_id"],
                        "path": f"nodes/{attempt['id']}/{name}" if isolated else name,
                        "sha256": item["sha256"],
                        "size_bytes": item["size_bytes"],
                    })
                if not matches_outputs(ir_node, evidence):
                    raise ExecutionFailure("VERIFICATION_MISSING_EVIDENCE")
                self._finish_node(
                    run, node, attempt, evidence, source, profile, "reused",
                    reused_from={
                        "cache_key": cached["cache_key"],
                        "source_run_id": cached["source_run_id"],
                        "source_node_id": cached["source_node_id"],
                        "source_attempt_id": cached["source_attempt_id"],
                    },
                )
                return evidence, "reused"
        checkpoint_store, checkpoint_state = None, None
        if is_agent and profile != PROFILE and checkpoint_material is not None:
            checkpoint_store = node_checkpoint.NodeCheckpoint(
                run_workspace, checkpoint_material["cache_key"],
            )
            try:
                checkpoint_state = checkpoint_store.load()
            except ExecutionFailure:
                checkpoint_store.path.unlink(missing_ok=True)
                with self.store._write() as conn:
                    journal.append(
                        conn, run, "node.checkpoint.invalid", {"status": "IGNORED"},
                        node=node, attempt=attempt,
                    )
            if checkpoint_state is not None:
                with self.store._write() as conn:
                    journal.append(conn, run, "node.checkpoint.restored", {
                        "candidates": len(checkpoint_state.get("candidates", {})),
                        "buffered_streams": len(checkpoint_state.get("streams", {})),
                        "buffered_bundles": len(checkpoint_state.get("bundles", {})),
                    }, node=node, attempt=attempt)
        if isolated:
            inputs = stage_inputs(run_workspace, workspace, inputs)
        template_inputs = []
        for baseline in template_baselines:
            try:
                data = template_cas.read_object(
                    self.root, baseline["sha256"], baseline["size_bytes"],
                )
            except template_cas.TemplateAssetError:
                raise ExecutionFailure("TEMPLATE_SNAPSHOT_UNAVAILABLE") from None
            suffix = Path(baseline["target_path"]).suffix.casefold()
            if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
                suffix = ".bin"
            stem = sha256(
                baseline["target_path"].encode("utf-8"),
            ).hexdigest()[:12]
            name = f"template-baseline-{stem}-{baseline['sha256'][:16]}{suffix}"
            files = _Workspace(workspace)
            files.discard(name)
            files.write(name, data)
            template_inputs.append({
                "id": new_id(),
                "node_id": "template-baseline",
                "source_task_id": None,
                "input_port": "template-baseline",
                "deliverable_id": "template-" + baseline["deliverable_id"],
                "path": name,
                "size_bytes": len(data),
                "sha256": baseline["sha256"],
                "format": "bundle/json",
                "suffix": suffix,
                "host_input": True,
                "template_ref": baseline.get("template_ref"),
                "template_refs": baseline.get("template_refs", []),
                "target_path": baseline["target_path"],
            })
        inputs = [*inputs, *template_inputs]
        if base_files:
            inputs = [*inputs, *baseline.stage(workspace, base_files)]

        def emit(event_type, payload, activity_id=None, *, child=None):
            with self.store._write() as conn:
                journal.require_active_attempt(conn, run, node, attempt)
                if event_type in {"tool.started", "model.started", "agent.spawned"}:
                    if cancelled():
                        raise ExecutionFailure(CANCELED)
                    self._require_not_canceled(conn, run["id"])
                    self._require_current(conn, source)
                if journal.repeated_completion(conn, run, attempt, event_type, activity_id, payload,
                                               child.id if child else attempt["agent_id"]):
                    return
                journal.track_intent(conn, run, attempt, event_type, payload, activity_id)
                journal.track_model_reservation(conn, run, event_type, payload, activity_id, run_limits)
                if not is_agent or profile == PROFILE:
                    journal.append(conn, run, event_type, payload, node=node, attempt=attempt,
                                   activity_id=activity_id)
                else:
                    parent_id = attempt["agent_id"]
                    journal.agent_event(conn, run, node, attempt, agent_id=child.id if child else parent_id,
                                        parent_agent_id=parent_id if child else None, event_type=event_type,
                                        payload=payload, activity_id=activity_id)

        def record_child(child, event_type, payload, activity_id=None):
            emit(event_type, payload, activity_id, child=child)

        def user_messages(child=None):
            with self.store._write() as conn:
                self._require_not_canceled(conn, run["id"])
                journal.require_active_attempt(conn, run, node, attempt)
                parent_id = attempt["agent_id"]
                return controls.take_instructions(conn, run, node, attempt, child.id if child else parent_id,
                                                   parent_id if child else None)

        if is_agent:
            requirement_ids = set(ir_node["requirement_refs"])
            requirement_ids.update(ref["requirement_id"] for ref in ir["data_bindings"]
                                   if ref["to_node"] == node_id and ref["type"] == "spec_ref")
            source_tasks = {row["node_id"]: row["source_task_id"] for row in ir["nodes"]}
            inputs = [{**entry, "source_task_id": source_tasks.get(entry.get("node_id"))} for entry in inputs]
            documentation, documentation_guidance = None, None
            if (profile != PROFILE
                    and (ir_node.get("task_context") or {}).get("capability") == "engineering.documentation"):
                documentation = self._documentation_verification_summary(
                    run, binding, ir, run_workspace, workspace,
                    configuration, ir_node,
                )
            execution_node = ir_node
            if template_baselines:
                context = dict(execution_node.get("task_context") or {})
                context["template_baseline_files"] = [
                    {
                        "deliverable_id": row["deliverable_id"],
                        "target_path": row["target_path"],
                        "sha256": row["sha256"],
                        "template_refs": row.get("template_refs", []),
                    }
                    for row in template_baselines
                ]
                execution_node = {**execution_node, "task_context": context}
            if previous_failures and ir_node.get("task_context"):
                context = dict(ir_node["task_context"])
                contract = dict(context.get("contract") or {})
                contract["repair_history"] = [
                    *contract.get("repair_history", ()),
                    {
                        "attempt": previous_failures.get("attempt"),
                        "code": "ASSEMBLY_VERIFICATION_FAILED",
                        "issues": [
                            *previous_failures.get("issues", ()),
                            *previous_failures.get("failures", ()),
                        ][-8:],
                    },
                ][-8:]
                context["contract"] = contract
                execution_node = {**ir_node, "task_context": context}
            arguments = {"node": execution_node, "source": source,
                         "requirements": {key: requirements[key] for key in sorted(requirement_ids)},
                         "input_artifacts": inputs, "emit": emit, "staged_inputs": isolated}
            if checkpoint_store is not None:
                arguments.update(
                    resume_state=checkpoint_state,
                    on_checkpoint=checkpoint_store.save,
                )
            if documentation is not None:
                summary, artifact = documentation
                with self.store._write() as conn:
                    journal.append(conn, run, "verification.manifest.created", {
                        "status": summary["status"],
                        "totals": summary["totals"],
                        "sha256": artifact["sha256"],
                    }, node=node, attempt=attempt)
                context = dict(execution_node.get("task_context") or {})
                context["verification_manifest"] = summary
                execution_node = {**execution_node, "task_context": context}
                arguments["node"] = execution_node
                arguments["input_artifacts"] = [*arguments["input_artifacts"], artifact]
                documentation_guidance = (
                    "Read the host verification-manifest input and copy its aggregate test and browser "
                    "counts into acceptance documentation verbatim, or use documented release placeholders; "
                    "do not invent or recompute totals."
                )
            if profile == PROFILE:
                evidence = execute_node(workspace, **arguments)
            else:
                guidance, checker, port_checks = None, None, None
                node_check = configuration["check"]
                if ((ir_node.get("task_context") or {}).get("capability") == "engineering.documentation"
                        and any(
                            str(port.get("target_path", "")).casefold().endswith(".json")
                            for port in ir_node.get("output_ports", ())
                        )):
                    node_check = {"kind": "json", "required_names": []}
                if base_files:
                    arguments["node"] = {**execution_node, "output_ports": [
                        {**port, "description": f"{port.get('description', '')} Git path: {base_files[port['id']]['path']}."}
                        if port["id"] in base_files else port for port in execution_node["output_ports"]
                    ]}
                    guidance = ("In workspace inputs, git-base identifies the original committed file for "
                                "the output with the same deliverable ID. Read it using read_content. "
                                "Write its full changed text to that output. The host verifies the original "
                                "digest and publishes the diff. Use null as expected_sha256 for your first candidate.")

                    def checker(artifacts):
                        return [{"deliverable_id": item["deliverable_id"], "code": "GIT_BASE_NO_CHANGE"}
                                for item in artifacts if item["deliverable_id"] in base_files
                                and item["sha256"] == base_files[item["deliverable_id"]]["sha256"]]
                if delivery is not None:
                    mapped_ports = {row["from_port"]: row["to_port"] for row in ir["data_bindings"]
                                    if row["to_node"] == delivery["check_node_id"] and row.get("from_node") == node_id}
                    if "frontend.html" in (delivery["sources"][name] for name in mapped_ports.values()):
                        node_check = {"kind": "html", "required_names": []}
                        guidance = (
                            "Return a complete self-contained HTML document, with inline CSS and JavaScript and a "
                            "registration form with id=app. Use existing POST /api/action for all data. Do not use "
                            "external assets. Read the frozen prior-frontend.html input if present and retain the "
                            "existing interface, accessibility and behavior while implementing the signed scope. "
                            "Use write_and_submit for the HTML deliverable."
                        )
                    elif mapped_ports:
                        entry_ports = sorted(port for port, name in mapped_ports.items()
                                             if delivery["sources"][name] == "logic.py")
                        helper_ports = sorted(set(mapped_ports) - set(entry_ports))
                        guidance = delivery_build.GUIDANCE
                        if entry_ports:
                            guidance += (" Entrypoint deliverables " + ", ".join(entry_ports) + ": "
                                         + delivery_build.HANDLER_CONTRACT)
                        if helper_ports:
                            guidance += (" Helper deliverables " + ", ".join(helper_ports)
                                         + " must supply reusable helpers and omit handle.")
                        port_checks = {port: ["handle", *configuration["check"]["required_names"]]
                                       if port in entry_ports else [] for port in mapped_ports}
                        checker = delivery_build.candidate_checker(workspace, delivery, mapped_ports, emit, cancelled,
                                                                   self.model_secret)
                    source_baselines = delivery.get("source_baselines") or {}
                    for name in mapped_ports.values():
                        output_file = delivery["sources"][name]
                        if output_file not in source_baselines:
                            continue
                        source_bytes = source_baselines[output_file].encode("utf-8")
                        filename = f"prior-{output_file}"
                        _Workspace(workspace).write(filename, source_bytes)
                        arguments["input_artifacts"].append({
                            "id": new_id(), "node_id": "source-baseline", "source_task_id": None,
                            "input_port": filename, "deliverable_id": filename,
                            "path": filename, "size_bytes": len(source_bytes), "sha256": sha256(source_bytes).hexdigest(),
                        })
                        guidance += " Read the frozen " + filename + " input and preserve its established behavior."
                if documentation_guidance:
                    guidance = f"{guidance} {documentation_guidance}" if guidance else documentation_guidance
                evidence = execute_real_node(workspace, **arguments, provider=self.model, budget=budget,
                                             profile_guidance=guidance, post_verify=checker, port_checks=port_checks,
                                             check=node_check, cancelled=cancelled,
                                             secret=self.model_secret, user_messages=user_messages,
                                             previous_failures=previous_failures,
                                             record_child=record_child if profile == DELEGATION_PROFILE else None)
            outcome = "success"
        elif ir_node["kind"] == "llm" or ir_node.get("review_mode") == "semantic":
            evidence, outcome = model_nodes.execute(workspace, ir_node, inputs, self.model, budget, emit, cancelled,
                                                    self.model_secret)
        elif is_build:
            evidence, outcome = delivery_build.execute_build(workspace, ir_node, inputs, delivery, emit, cancelled,
                                                             self.model_secret)
        elif delivery is not None and node_id == delivery["check_node_id"]:
            evidence, outcome = delivery_build.execute_check(workspace, ir_node, inputs, delivery, emit, cancelled,
                                                             self.model_secret)
        else:
            evidence, outcome = execute_builtin(workspace, node=ir_node, inputs=inputs, emit=emit,
                                                cancelled=cancelled, secret=self.model_secret)
        if not matches_outputs(ir_node, evidence):
            raise ExecutionFailure("VERIFICATION_MISSING_EVIDENCE")
        if cancelled():
            raise ExecutionFailure(CANCELED)
        if base_files:
            self._git_baseline(configuration)
            evidence = baseline.changes(workspace, base_files, evidence)
        if isolated:
            evidence = [{**item, "path": f"nodes/{attempt['id']}/{item['path']}"} for item in evidence]
        self._finish_node(run, node, attempt, evidence, source, profile, outcome)
        if cache_material is not None:
            try:
                with self.store._write() as conn:
                    node_cache.store(
                        conn, self.root, run, node, attempt, evidence, run_workspace,
                        cache_material, isolated=isolated,
                    )
            except StorageBusy:
                # Cache publication is best-effort after the verified node fact
                # has already committed; scheduling must not treat it as a node failure.
                logger.warning("Node cache publication deferred by storage contention")
        return evidence, outcome
