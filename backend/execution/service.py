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
from . import (acceptance, adaptive_budget, artifact_cache, assembly, assembly_verify, browser_gate, browser_verify,
               canonical_vectors as canonical_vector_registry, contract_verify, controls, delivery_build,
               delivery_manifest, delivery_policy, delivery_profile, frontend_e2e, frontend_project, git_base,
               interface_check, journal, model_nodes, node_cache, node_checkpoint, preview, profile_pack, release_manifest,
               repair, rework, security_check, service_probe, test_consistency, verification_agent, verification_cache)
from . import delivery_profile as _delivery_profile_module
from .frontend_design import FRONTEND_ARTIFACT_BYTES, frontend_design_guidance
from .migrations import initialize
from .compiler import (DEEPSEEK_PROFILE, DELEGATION_PROFILE, PROFILE, RESOURCE, capability_issues, compile_package, deepseek_resource,
                       digest, dump, run_budget_limits, validate_executor)
from .evidence import (load_checkpoint, matches_outputs, read_evidence, restore_stashed,
                       retract_outputs, stage_inputs)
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
WORKFLOW_RETRYABLE_CODES = frozenset({
    "CONTRACT_TESTS_FAILED", "FRONTEND_BROWSER_VERIFICATION_FAILED", "PYTHON_FUNCTIONAL_TEST_FAILED",
    "PYTHON_HTTP_TEST_FAILED", "PYTHON_ACCEPTANCE_FAILED", "PYTHON_SECURITY_FAILED",
})
_WORKFLOW_FAILURE_LAYERS = {
    "CONTRACT_TESTS_FAILED": "L2", "PYTHON_SECURITY_FAILED": "L2",
    "PYTHON_FUNCTIONAL_TEST_FAILED": "L3", "PYTHON_HTTP_TEST_FAILED": "L4",
    "PYTHON_ACCEPTANCE_FAILED": "L4", "FRONTEND_BROWSER_VERIFICATION_FAILED": "L5",
}


def _checklist(results):
    """把一轮检查压成进度事件载荷：界面只需要用例名与通过与否。"""
    return {"status": "PASSED" if all(item["status"] == "PASS" for item in results) else "FAILED",
            "checks": [{"case_id": item["case_id"], "status": item["status"]} for item in results]}


def _current_cycle(conn, run_id):
    """当前重试周期：首次执行为 1，每次人工/程序显式重试开启新的返工预算周期。"""
    row = conn.execute("SELECT MAX(cycle) AS cycle FROM execution_retry_cycles WHERE run_id=?",
                       (run_id,)).fetchone()
    return int(row["cycle"]) if row is not None and row["cycle"] is not None else 1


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
            ir["delivery"] = _delivery_profile_module.configure(ir, workflow.delivery, spec, enabled=self.delivery_enabled,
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
                current_run = journal.require_run(conn, pid, run_id)
                result = journal.snapshot(conn, current_run)
                result["delivery"] = self._delivery_summary(conn, current_run)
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
                current_run = journal.require_run(conn, pid, run_id)
                result = journal.snapshot(conn, current_run)
                result["delivery"] = self._delivery_summary(conn, current_run)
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
        cycle = _current_cycle(conn, run_id)
        conn.execute("""INSERT INTO execution_retry_cycles (run_id,cycle,created_at) VALUES (?,?,?)
                        ON CONFLICT(run_id,cycle) DO UPDATE SET created_at=excluded.created_at""",
                     (run_id, cycle + 1, timestamp()))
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
            record["acceptance"] = journal.acceptance_record(conn, run_id)
            record["repair_tasks"] = journal.repair_task_records(conn, run_id)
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

    @staticmethod
    def _hard_failure_outcome(code, failures, running_ids):
        """把节点硬失败（预算耗尽、工具错误等）也记成可返工证据，避免下一轮范围为空。"""
        items = [item for item in failures if isinstance(item, dict) and item.get("node_id")]
        if not items:
            items = [{"node_id": node_id, "code": code, "detail": None} for node_id in running_ids]
        checks = []
        for item in items:
            detail = item.get("detail")
            failure_code = item.get("code") or code
            message = failure_code
            if isinstance(detail, dict):
                lines = []
                for issue in detail.get("issues") or ():
                    if isinstance(issue, dict):
                        lines.append(f"{issue.get('code') or failure_code}: {issue.get('message') or ''}")
                for row in detail.get("checks") or ():
                    if isinstance(row, dict):
                        lines.append(f"{row.get('case_id')}: 第 {row.get('step')} 步失败（{row.get('code')}）")
                message = "\n".join(lines) or json.dumps(detail, ensure_ascii=False)[:1200]
            checks.append({
                "case_id": f"node:{item['node_id']}", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                "stdout_tail": json.dumps(detail, ensure_ascii=False)[:2000] if isinstance(detail, dict) else "",
                "stderr_tail": str(message)[:2000], "code": failure_code,
                "node_ids": [item["node_id"]],
            })
        node_ids = sorted({item["node_id"] for item in items})
        return {
            "status": "FAILED", "checks": checks, "issues": [], "node_ids": node_ids,
            "agent": None, "acceptance": None, "entries": [],
            "signature": rework.failure_signature(checks, [], None),
        }, node_ids

    def _record_hard_failure(self, run, attempt, code, failures):
        """在抛出硬失败前落库失败节点与证据，供重试/返工准确恢复。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            running_ids = [row["node_id"] for row in conn.execute(
                "SELECT node_id FROM execution_nodes WHERE run_id=? AND status='RUNNING'", (run["id"],))]
        outcome, node_ids = self._hard_failure_outcome(code, failures, running_ids)
        with self.store._write() as conn:
            self._settle_rework(conn, run, attempt, "FAILED", outcome)
        return node_ids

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
            # 新证据提交即完成对返工前旧证据的取代，归档快照不再可用于回滚。
            conn.execute("DELETE FROM execution_rework_archive WHERE run_id=? AND node_id=?",
                         (run["id"], node["node_id"]))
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
        last_outcome = None
        completed = False
        terminal_code = None
        fixture_profile = configuration.get("profile_revision") == PROFILE
        if attempt is None:
            terminal_code = "REWORK_EXHAUSTED"
        while attempt is not None:
            round_no = self._attempt_round(run["id"], attempt)
            if round_no > attempts:
                # 同一重试周期内的返工预算已经用尽：明确落一条耗尽记录并失败，绝不空转跳过循环。
                with self.store._write() as conn:
                    self._record_rework(conn, run, attempt, "EXHAUSTED", None, [], [])
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                terminal_code = "REWORK_EXHAUSTED"
                break
            failures, checkpoint = self._prepare_attempt(run, ir, attempt, checkpoint, baseline)
            if attempt > 1:
                self._progress(run, "regression.started", {"attempt": attempt, "scope": "full",
                                                            "layers": list(acceptance.LAYER_IDS)})
            node_failures = []

            def attempt_node(node_id, inputs, _failures=node_failures):
                try:
                    return run_node(node_id, inputs)
                except ExecutionFailure as error:
                    _failures.append({"node_id": node_id, "code": error.code,
                                      "detail": getattr(error, "detail", None)})
                    raise

            try:
                deferred = execute_graph(ir, attempt_node, lambda node_id: self._skip_node(run, source, node_id),
                                         cancelled=cancelled, abort=abort, checkpoint=checkpoint, pausing=pausing)
            except ExecutionFailure as error:
                recoverable = [item for item in node_failures if item["code"] in WORKFLOW_RETRYABLE_CODES]
                already_recorded = False
                if error.code in WORKFLOW_RETRYABLE_CODES and recoverable:
                    decision = self._recover_workflow_failure(
                        run, binding, ir, attempt, round_no, attempts, recoverable, error)
                    already_recorded = True
                    if decision == "rework":
                        abort.clear()
                        attempt += 1
                        continue
                # 返工轮硬失败/取消：恢复尚未被新证据取代的上一轮有效证据，成功产物不因返工启动而消失。
                self._rollback_retracted(run, run_workspace)
                # 节点硬失败时这一轮没有验证结论；先记录失败节点与证据，再把台账停在 FAILED。
                if not already_recorded:
                    self._record_hard_failure(run, attempt, error.code, node_failures)
                with self.store._write() as conn:
                    conn.execute("""UPDATE execution_rework SET status='FAILED',updated_at=?
                                    WHERE run_id=? AND attempt=? AND status='RUNNING'""",
                                 (timestamp(), run["id"], attempt))
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                raise
            except BaseException as error:
                # 未捕获异常/取消同样恢复上一轮有效证据，避免返工把一个已成功项目清空。
                self._rollback_retracted(run, run_workspace)
                # 节点硬失败时这一轮没有验证结论；先记录失败节点与证据，再把台账停在 FAILED。
                self._record_hard_failure(run, attempt, getattr(error, "code", type(error).__name__), node_failures)
                with self.store._write() as conn:
                    conn.execute("""UPDATE execution_rework SET status='FAILED',updated_at=?
                                    WHERE run_id=? AND attempt=? AND status='RUNNING'""",
                                 (timestamp(), run["id"], attempt))
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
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
                try:
                    with self.store._write() as conn:
                        manifest = delivery_manifest.create(conn, run, binding, spec["content"],
                                                            lambda item: read_evidence(run_workspace, item,
                                                                                       isolated=isolated))
                        report = manifest.get("acceptance") if isinstance(manifest, dict) else None
                        valid_report = (isinstance(report, dict)
                                        and report.get("schema_version") == acceptance.SCHEMA
                                        and isinstance(report.get("status"), str))
                        if not valid_report:
                            # 交付清单缺少验收报告时不能臆造 PASS；没有真实验收结论就不得成功。
                            report = acceptance.failure_report(
                                "ACCEPTANCE_REPORT_MISSING", "交付清单缺少有效的五层验收报告")
                        passed_report = valid_report and acceptance.passed(report)
                        targets = [] if passed_report else self._repair_targets_from_report(report, binding)
                        self._record_acceptance(conn, run, attempt, report)
                        journal.append(conn, run, "acceptance.completed",
                                       {**acceptance.progress_payload(report), "attempt": attempt})
                        outcome = {"status": "PASSED" if passed_report else "FAILED", "checks": [],
                                   "issues": [], "node_ids": targets, "agent": None, "acceptance": report,
                                   "entries": [],
                                   "signature": f"delivery-acceptance:{report.get('failed_layer')}"}
                        self._settle_rework(conn, run, attempt,
                                            "PASSED" if passed_report else "FAILED", outcome)
                        if attempt > 1:
                            journal.append(conn, run, "regression.completed", {
                                "attempt": attempt, "status": "PASSED" if passed_report else "FAILED",
                                "full": True, "layers": acceptance.layer_statuses(report),
                                "failed_layer": report.get("failed_layer")})
                        if passed_report:
                            self._update_repair_tasks(conn, run["id"], attempt, "RESOLVED")
                        else:
                            # P1-11：交付验收失败同样要留下失败的修复任务与定向返工节点，
                            # 返工结束后不能存在"没有修复任务/没有返工目标"的悬空验收失败。
                            self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                            self._record_unresolved_tasks(conn, run, attempt, report, binding, targets, outcome)
                except ExecutionFailure as error:
                    # 清单/验收未通过时同样要留下与运行失败一致的验收结论和台账，
                    # 否则历史 PASSED/FAILED 记录会与本次失败互相矛盾，且再次重试无法正确编号。
                    report = acceptance.failure_report(error.code, str(error))
                    targets = self._repair_targets_from_report(report, binding)
                    outcome = {"status": "FAILED", "checks": [{
                        "case_id": "delivery:manifest", "status": "FAIL", "code": error.code,
                        "stderr_tail": error.code}], "issues": [], "node_ids": targets, "agent": None,
                        "acceptance": report, "entries": []}
                    outcome["signature"] = rework.failure_signature(outcome["checks"], [], None)
                    with self.store._write() as conn:
                        self._record_acceptance(conn, run, attempt, report)
                        journal.append(conn, run, "acceptance.completed",
                                       {**acceptance.progress_payload(report), "attempt": attempt})
                        self._settle_rework(conn, run, attempt, "FAILED", outcome)
                        self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                        self._record_unresolved_tasks(conn, run, attempt, report, binding, targets, outcome)
                    raise
                last_outcome = {"status": "PASSED" if passed_report else "FAILED", "acceptance": report}
                completed = passed_report
                if not passed_report:
                    terminal_code = "ACCEPTANCE_FAILED"
                break
            outcome = self._assemble_and_verify(run, binding, run_workspace, isolated, attempt=attempt)
            last_outcome = outcome
            report = outcome.get("acceptance")
            decision = rework.decide(passed=outcome["status"] == "PASSED", attempt=round_no,
                                     attempts=attempts, current=outcome["signature"],
                                     previous=self._previous_signature(run["id"], attempt))
            if decision == "rework" and not (outcome["node_ids"]
                                            and (any(item.get("status") == "FAIL" for item in outcome["checks"])
                                                 or bool((report or {}).get("failed_layers")))):
                # 只有没有任何可行动失败项时重写节点才不会改变结论。
                decision = "exhausted"
            with self.store._write() as conn:
                self._settle_rework(conn, run, attempt, rework.DECISION_STATUS[decision], outcome)
                journal.append(conn, run, "rework.completed",
                               {"attempt": attempt, "status": rework.DECISION_STATUS[decision],
                                "signature": outcome["signature"], "nodes": len(outcome["node_ids"])})
                if decision in {"stalled", "exhausted"}:
                    journal.append(conn, run, f"rework.{decision}", {"attempt": attempt})
                if report is not None:
                    self._record_acceptance(conn, run, attempt, report)
                    journal.append(conn, run, "acceptance.completed",
                                   {**acceptance.progress_payload(report), "attempt": attempt})
                if attempt > 1:
                    journal.append(conn, run, "regression.completed", {
                        "attempt": attempt, "status": outcome["status"], "full": True,
                        "layers": acceptance.layer_statuses(report) if report is not None else {},
                        "failed_layer": (report or {}).get("failed_layer")})
                fallback_nodes = list(outcome.get("node_ids") or ()) or sorted(
                    {entry["node_id"] for entry in outcome.get("entries", ())})
                contract = self._contract(binding)
                if decision == "passed":
                    self._update_repair_tasks(conn, run["id"], attempt, "RESOLVED")
                elif decision == "rework":
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                    tasks = repair.build_tasks(
                        attempt + 1, outcome.get("checks", ()), outcome.get("entries", ()),
                        binding=binding, contract=contract, fallback_nodes=fallback_nodes,
                        acceptance_report=report)
                    self._record_repair_tasks(conn, run, tasks)
                    journal.append(conn, run, "repair.diagnosed", {
                        "attempt": attempt, "target_attempt": attempt + 1, "task_count": len(tasks),
                        "failed_layers": (report or {}).get("failed_layers", []),
                        "failed_modules": (report or {}).get("failed_modules", [])})
                    for task in tasks:
                        journal.append(conn, run, "repair.task.created", repair.task_summary(task))
                else:
                    self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                    existing = self._repair_tasks(conn, run["id"])
                    if not any(row["attempt"] == attempt for row in existing) and (outcome.get("checks") or report):
                        tasks = repair.build_tasks(
                            attempt, outcome.get("checks", ()), outcome.get("entries", ()),
                            binding=binding, contract=contract, fallback_nodes=fallback_nodes,
                            acceptance_report=report)
                        self._record_repair_tasks(conn, run, tasks, status="FAILED")
                        for task in tasks:
                            journal.append(conn, run, "repair.task.created", repair.task_summary(task))
            if decision != "rework":
                completed = decision == "passed"
                if not completed:
                    terminal_code = "ACCEPTANCE_FAILED"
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
            completed
            and last_outcome is not None
            and last_outcome.get("status") == "PASSED"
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
            current = journal.require_run(conn, run["project_id"], run["id"])
            if completed or (fixture_profile and (last_outcome or {}).get("status") == "PASSED"):
                issues = self._completion_issues(conn, run, binding, fixture_profile=fixture_profile,
                                                 include_tasks=False)
                if issues:
                    code = ("ACCEPTANCE_FAILED"
                            if any(str(item.get("code", "")).startswith("ACCEPTANCE") for item in issues)
                            else "EXECUTION_INCOMPLETE")
                    journal.append(conn, run, "run.completeness_failed",
                                   {"code": code, "attempt": attempt or 1, "issues": issues[:20]})
                    journal.update_run(conn, current, "FAILED", code)
                else:
                    self._resolve_repair_tasks(conn, run, attempt or 1)
                    residual = self._completion_issues(conn, run, binding, fixture_profile=fixture_profile)
                    if residual:
                        code = ("ACCEPTANCE_FAILED"
                                if any(str(item.get("code", "")).startswith("ACCEPTANCE") for item in residual)
                                else "EXECUTION_INCOMPLETE")
                        journal.append(conn, run, "run.completeness_failed",
                                       {"code": code, "attempt": attempt or 1, "issues": residual[:20]})
                        journal.update_run(conn, current, "FAILED", code)
                    else:
                        journal.update_run(conn, current, "SUCCEEDED")
            elif last_outcome is not None and last_outcome.get("status") != "PASSED":
                self._close_unresolved_repairs(conn, run, binding, attempt, last_outcome.get("acceptance"))
                journal.update_run(conn, current, "FAILED", "ACCEPTANCE_FAILED")
            else:
                self._close_unresolved_repairs(conn, run, binding, attempt, None)
                journal.update_run(conn, current, "FAILED", terminal_code or "REWORK_EXHAUSTED")

    @staticmethod
    def _completion_issues(conn, run, binding, *, fixture_profile=False, include_tasks=True):
        """项目成功前的完整性校验：节点、DAG 结束、交付物、验收结论与修复任务必须全部自洽。"""
        ir = binding.get("ir") or {}
        nodes = {node["node_id"]: node for node in ir.get("nodes") or ()
                 if isinstance(node, dict) and node.get("node_id")}
        rows = {row["node_id"]: row for row in conn.execute(
            "SELECT node_id,status,outcome,error_code FROM execution_nodes WHERE run_id=?", (run["id"],))}
        issues = []
        for node_id, node in nodes.items():
            row = rows.get(node_id)
            status = row["status"] if row is not None else "MISSING"
            if node.get("kind") == "end":
                if status != "SUCCEEDED":
                    issues.append({"code": "END_NODE_INCOMPLETE", "node_id": node_id, "status": status,
                                   "message": f"DAG 结束节点 {node_id} 未完成（{status}）"})
                continue
            if status == "SUCCEEDED":
                continue
            if status == "BLOCKED" and str(row["outcome"] or "") == "skipped":
                # 控制边未激活而合法跳过的分支不属于必须执行节点。
                continue
            issues.append({"code": "NODE_NOT_COMPLETED", "node_id": node_id, "status": status,
                           "message": f"必须执行的节点 {node_id} 未完成（{status}）"})
        stray = sorted(node_id for node_id in rows if node_id not in nodes)
        if stray:
            issues.append({"code": "NODE_UNKNOWN", "node_ids": stray,
                           "message": f"运行记录包含当前工作流不存在的节点：{', '.join(stray[:8])}"})
        running = sorted({row["node_id"] for row in conn.execute(
            "SELECT node_id FROM execution_attempts WHERE run_id=? AND status='RUNNING'", (run["id"],))})
        if running:
            issues.append({"code": "ATTEMPT_STILL_RUNNING", "node_ids": running,
                           "message": f"仍有节点尝试处于 RUNNING：{', '.join(running[:8])}"})
        evidence = [dict(row) for row in conn.execute(
            "SELECT node_id,deliverable_id FROM execution_evidence WHERE run_id=?", (run["id"],))]
        delivered = {(item["node_id"], item["deliverable_id"]) for item in evidence}
        ports = {node_id: [port for port in (node.get("output_ports") or ()) if isinstance(port, dict)]
                 for node_id, node in nodes.items()}
        for item in evidence:
            node_id, deliverable_id = item["node_id"], item["deliverable_id"]
            if node_id not in nodes:
                issues.append({"code": "EVIDENCE_UNKNOWN_NODE", "node_id": node_id,
                               "deliverable_id": deliverable_id,
                               "message": f"交付物 {deliverable_id} 属于不存在或已失效的节点 {node_id}"})
                continue
            row = rows.get(node_id)
            if row is None or row["status"] != "SUCCEEDED":
                issues.append({"code": "EVIDENCE_INACTIVE_NODE", "node_id": node_id,
                               "deliverable_id": deliverable_id,
                               "message": f"交付物 {deliverable_id} 的产出节点 {node_id} 不是成功状态"})
            known = {str(port.get("id")) for port in ports.get(node_id, ()) if port.get("id")}
            if known and deliverable_id not in known:
                issues.append({"code": "EVIDENCE_UNKNOWN_DELIVERABLE", "node_id": node_id,
                               "deliverable_id": deliverable_id,
                               "message": f"节点 {node_id} 登记的交付物 {deliverable_id} 不在当前输出端口定义中"})
        for node_id, node in nodes.items():
            row = rows.get(node_id)
            if row is None or row["status"] != "SUCCEEDED":
                continue
            for port in ports.get(node_id, ()):
                if port.get("required", True) is False:
                    continue
                port_id = port.get("id")
                if port_id and (node_id, str(port_id)) not in delivered:
                    issues.append({"code": "DELIVERABLE_MISSING", "node_id": node_id,
                                   "deliverable_id": str(port_id),
                                   "message": f"节点 {node_id} 缺少必需交付物 {port_id}"})
        if fixture_profile:
            return issues
        assembly = conn.execute("SELECT status FROM execution_assemblies WHERE run_id=?",
                                (run["id"],)).fetchone()
        if assembly is not None and assembly["status"] != "PASSED":
            issues.append({"code": "ASSEMBLY_FAILED", "status": assembly["status"],
                           "message": f"组装与校验状态为 {assembly['status']}，不是 PASSED"})
        acceptance_row = conn.execute(
            "SELECT attempt,status,report_json FROM execution_acceptance WHERE run_id=?", (run["id"],)).fetchone()
        requires_acceptance = (any(node.get("kind") in {"agent", "llm", "tool", "build", "review"}
                                   for node in nodes.values())
                               or "delivery" in ir
                               or any(ports.values()))
        if requires_acceptance:
            if acceptance_row is None:
                issues.append({"code": "ACCEPTANCE_MISSING", "message": "缺少最终五层验收结论"})
            else:
                try:
                    report = json.loads(acceptance_row["report_json"])
                except (TypeError, ValueError):
                    report = None
                if (acceptance_row["status"] != "PASSED" or not isinstance(report, dict)
                        or report.get("status") != "PASSED" or report.get("failed_layers")
                        or report.get("failed_layer")):
                    issues.append({"code": "ACCEPTANCE_FAILED", "status": acceptance_row["status"],
                                   "message": "最终验收结论不是 PASSED，存在未消除的失败层"})
        latest_row = conn.execute("SELECT MAX(attempt) AS attempt FROM execution_rework WHERE run_id=?",
                                  (run["id"],)).fetchone()
        latest = latest_row["attempt"] if latest_row is not None else None
        if (acceptance_row is not None and isinstance(latest, int)
                and acceptance_row["attempt"] != latest):
            issues.append({"code": "ACCEPTANCE_STALE", "acceptance_attempt": acceptance_row["attempt"],
                           "attempt": latest,
                           "message": f"验收结论来自第 {acceptance_row['attempt']} 轮，落后于当前第 {latest} 轮"})
        if include_tasks:
            unresolved = [dict(row) for row in conn.execute(
                """SELECT task_id,attempt,layer,node_id,module,status,code FROM execution_repair_tasks
                   WHERE run_id=? AND status IN ('OPEN','RUNNING','FAILED') ORDER BY task_id""", (run["id"],))]
            if unresolved:
                issues.append({"code": "REPAIR_TASKS_UNRESOLVED", "tasks": unresolved[:20],
                               "message": "仍有未解决的自动修复任务：" + ", ".join(
                                   f"{item['task_id']}({item['status']})" for item in unresolved[:6])})
        return issues

    @staticmethod
    def _repair_targets_from_report(report, binding):
        """从验收报告失败模块/节点推导定向返工节点；无归属时回退到实现类 Agent 节点。"""
        ir = (binding or {}).get("ir") or {}
        nodes = {node.get("node_id"): node for node in ir.get("nodes") or ()
                 if isinstance(node, dict) and node.get("node_id")}
        targets = {node for node in (report or {}).get("failed_nodes") or ()
                   if isinstance(node, str) and node in nodes}
        _, package_nodes = repair.node_context(binding)
        for module in (report or {}).get("failed_modules") or ():
            targets |= set(package_nodes.get(module, ()))
        if not targets:
            targets = {node_id for node_id, node in nodes.items() if node.get("kind") in {"agent", "llm"}}
        return sorted(targets)

    def _record_unresolved_tasks(self, conn, run, attempt, report, binding, fallback_nodes, outcome):
        """P1-11：为仍未消除的验收失败落库 FAILED 修复任务与诊断事件（同轮已有任务不重复创建）。"""
        existing = {row["task_id"] for row in self._repair_tasks(conn, run["id"])}
        tasks = repair.build_tasks(attempt, list(outcome.get("checks") or ()), list(outcome.get("entries") or ()),
                                   binding=binding, contract=self._contract(binding),
                                   fallback_nodes=fallback_nodes, acceptance_report=report)
        if not tasks:
            layers = (report or {}).get("failed_layers") or [(report or {}).get("failed_layer") or "L1"]
            tasks = [{"task_id": f"repair-{attempt}-{index}", "attempt": attempt, "layer": layer,
                      "node_id": fallback_nodes[0] if len(fallback_nodes) == 1 else None,
                      "module": None, "code": f"{str(layer).replace(':', '_')}_UNRESOLVED",
                      "codes": [f"{str(layer).replace(':', '_')}_UNRESOLVED"],
                      "reason": "验收未通过且无法定位到具体失败检查项", "failures": []}
                     for index, layer in enumerate(layers, 1)]
        fresh = [task for task in tasks if task["task_id"] not in existing]
        if not fresh:
            return []
        self._record_repair_tasks(conn, run, fresh, status="FAILED")
        journal.append(conn, run, "repair.diagnosed", {
            "attempt": attempt, "target_attempt": attempt, "task_count": len(fresh),
            "failed_layers": (report or {}).get("failed_layers", []),
            "failed_modules": (report or {}).get("failed_modules", [])})
        for task in fresh:
            journal.append(conn, run, "repair.task.created", repair.task_summary(task))
        return fresh

    def _close_unresolved_repairs(self, conn, run, binding, attempt, report):
        """失败终态收口：未决修复任务统一落 FAILED，并保证最后失败轮有可追溯的失败修复任务。"""
        conn.execute("""UPDATE execution_repair_tasks SET status='FAILED',updated_at=?
                        WHERE run_id=? AND status IN ('OPEN','RUNNING')""", (timestamp(), run["id"]))
        if not isinstance(report, dict) or acceptance.passed(report) or attempt is None:
            return
        targets = self._repair_targets_from_report(report, binding)
        self._record_unresolved_tasks(conn, run, attempt, report, binding, targets, {"checks": [], "entries": []})

    @staticmethod
    def _resolve_repair_tasks(conn, run, attempt):
        """最终完整性校验通过后，把历史轮次遗留的修复任务统一标记为已解决。"""
        rows = conn.execute(
            """UPDATE execution_repair_tasks SET status='RESOLVED',updated_at=?
               WHERE run_id=? AND status IN ('OPEN','RUNNING','FAILED')
               RETURNING task_id,attempt""", (timestamp(), run["id"])).fetchall()
        if rows:
            journal.append(conn, run, "repair.resolved", {
                "attempt": attempt, "task_ids": [row["task_id"] for row in rows]})

    @staticmethod
    def _failure_summary(code, detail):
        if not isinstance(detail, dict):
            return code
        lines = []
        for item in detail.get("issues") or ():
            if isinstance(item, dict):
                lines.append(f"{item.get('code') or code}: {str(item.get('message') or '').strip()}")
        for item in detail.get("checks") or ():
            if isinstance(item, dict):
                text = f"{item.get('case_id')}: 第 {item.get('step')} 步失败（{item.get('code')}）"
                if "expected" in item:
                    text += f"；期望 {json.dumps(item.get('expected'), ensure_ascii=False)[:180]}"
                if "actual" in item:
                    text += f"；实际 {json.dumps(item.get('actual'), ensure_ascii=False)[:180]}"
                lines.append(text)
        if not lines and detail:
            lines.append(json.dumps(detail, ensure_ascii=False)[:600])
        return ("\n".join(lines) or code)[:2000]

    @staticmethod
    def _workflow_repair_targets(binding, failed_ids, detail):
        """把显式工作流检查失败定位到产出源码的 Agent 节点与所属工作包。"""
        ir = binding.get("ir") or {}
        nodes = {node.get("node_id"): node for node in ir.get("nodes") or () if isinstance(node, dict)}
        delivery = ir.get("delivery") if isinstance(ir.get("delivery"), dict) else {}
        check_node = delivery.get("check_node_id")
        source_map = {}
        for ref in ir.get("data_bindings") or ():
            if not isinstance(ref, dict) or ref.get("type") != "artifact_ref":
                continue
            if check_node and ref.get("to_node") != check_node:
                continue
            producer = ref.get("from_node")
            if not producer or nodes.get(producer, {}).get("kind") != "agent":
                continue
            port = ref.get("to_port")
            aliases = source_map.setdefault(producer, set())
            if isinstance(port, str):
                aliases.add(port)
                filename = (delivery.get("sources") or {}).get(port)
                if isinstance(filename, str):
                    aliases.add(filename)
                    aliases.add(filename.rsplit("/", 1)[-1])
        if not source_map:
            # 通用显式工作流：回溯失败节点的上游 Agent 节点。
            parents = {}
            for edge in ir.get("control_edges") or ():
                if isinstance(edge, dict):
                    parents.setdefault(edge.get("to"), set()).add(edge.get("from"))
            for ref in ir.get("data_bindings") or ():
                if isinstance(ref, dict) and ref.get("type") == "artifact_ref":
                    parents.setdefault(ref.get("to_node"), set()).add(ref.get("from_node"))
            seen, stack = set(), list(failed_ids)
            while stack:
                current = stack.pop()
                for parent in parents.get(current, ()):
                    if parent in seen:
                        continue
                    seen.add(parent)
                    stack.append(parent)
                    if nodes.get(parent, {}).get("kind") == "agent":
                        source_map.setdefault(parent, set())
        all_sources = sorted(source_map)
        text = json.dumps(detail, ensure_ascii=False) if detail else ""
        joined = "\n".join(str(item.get("message") or "") for item in (detail or {}).get("issues") or ()
                            if isinstance(item, dict)) or text
        matched = set()
        for node_id, aliases in source_map.items():
            for alias in aliases:
                if not alias:
                    continue
                if re.search(r"(?<![A-Za-z0-9_./-])" + re.escape(alias) + r"(?![A-Za-z0-9_./-])", joined):
                    matched.add(node_id)
                    break
            context = nodes.get(node_id, {}).get("task_context") if isinstance(nodes.get(node_id), dict) else None
            package = context.get("package_id") if isinstance(context, dict) else None
            if isinstance(package, str) and package and re.search(
                    r"(?:模块|工作包)\s+" + re.escape(package) + r"\b", joined):
                matched.add(node_id)
        sources = sorted(matched) or all_sources or sorted(failed_ids)
        modules = set()
        for node_id in sources:
            context = nodes.get(node_id, {}).get("task_context") if isinstance(nodes.get(node_id), dict) else None
            if isinstance(context, dict) and isinstance(context.get("package_id"), str):
                modules.add(context["package_id"])
        for issue in (detail or {}).get("issues") or ():
            if isinstance(issue, dict) and isinstance(issue.get("module"), str) and issue["module"]:
                modules.add(issue["module"])
        return sources, sorted(modules)

    def _recover_workflow_failure(self, run, binding, ir, attempt, round_no, attempts, failures, error):
        """显式工作流检查节点失败后的自动修复：定位源码节点、生成任务并返回是否继续返工。"""
        primary = failures[0]
        failed_ids = sorted({item["node_id"] for item in failures if item.get("node_id")})
        detail = primary.get("detail") if isinstance(primary.get("detail"), dict) else {}
        sources, modules = self._workflow_repair_targets(binding, failed_ids, detail)
        layer = _WORKFLOW_FAILURE_LAYERS.get(error.code, "L4")
        message = self._failure_summary(primary["code"], detail)
        module = None
        for item in detail.get("issues") or ():
            if isinstance(item, dict) and isinstance(item.get("module"), str) and item["module"]:
                module = item["module"]
                break
        nodes = {node.get("node_id"): node for node in ir.get("nodes") or () if isinstance(node, dict)}
        if module is None:
            for node_id in sources:
                context = nodes.get(node_id, {}).get("task_context") if isinstance(nodes.get(node_id), dict) else None
                if isinstance(context, dict) and isinstance(context.get("package_id"), str):
                    module = context["package_id"]
                    break
        check = {
            "case_id": f"workflow:{error.code.casefold()}", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
            "stdout_tail": json.dumps(detail, ensure_ascii=False)[:2000] if detail else "",
            "stderr_tail": message, "code": error.code, "layer": layer,
            "node_ids": sources or failed_ids, **({"module": module} if module else {}),
        }
        return self._workflow_retry_response(
            run, binding, check, layer, message, sources, failed_ids, modules, attempt, round_no, attempts)

    def _workflow_retry_response(self, run, binding, check, layer, message, sources, failed_ids, modules,
                                 attempt, round_no, attempts):
        report = acceptance.failure_report(check["code"], message, layer=layer)
        report["failed_nodes"] = sorted(sources)
        report["failed_modules"] = sorted(modules)
        signature = rework.failure_signature([check], [], None)
        decision = rework.decide(passed=False, attempt=round_no, attempts=attempts, current=signature,
                                 previous=self._previous_signature(run["id"], attempt))
        nodes_to_reset = sorted(set(sources) | set(failed_ids))
        outcome = {
            "status": "FAILED", "checks": [check], "issues": [], "node_ids": nodes_to_reset,
            "agent": None, "acceptance": report, "entries": [], "signature": signature,
        }
        with self.store._write() as conn:
            self._settle_rework(conn, run, attempt, rework.DECISION_STATUS[decision], outcome)
            # 节点失败时不会走到 _finish_node，先把仍处于 RUNNING 的节点/尝试收尾为可重新调度。
            running_attempts = conn.execute(
                """SELECT id,node_id FROM execution_attempts WHERE run_id=? AND status='RUNNING'""",
                (run["id"],)).fetchall()
            for row in running_attempts:
                conn.execute("UPDATE execution_attempts SET status='FAILED' WHERE id=?", (row["id"],))
            conn.execute("""UPDATE execution_nodes SET status='PENDING',outcome=NULL,error_code=NULL
                            WHERE run_id=? AND status='RUNNING'""", (run["id"],))
            journal.append(conn, run, "rework.completed",
                           {"attempt": attempt, "status": rework.DECISION_STATUS[decision],
                            "signature": signature, "nodes": len(nodes_to_reset)})
            if decision in {"stalled", "exhausted"}:
                journal.append(conn, run, f"rework.{decision}", {"attempt": attempt})
            self._record_acceptance(conn, run, attempt, report)
            journal.append(conn, run, "acceptance.completed",
                           {**acceptance.progress_payload(report), "attempt": attempt})
            fallback = sorted(set(sources) | set(failed_ids)) or failed_ids
            contract = self._contract(binding)
            if decision == "rework":
                self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                tasks = repair.build_tasks(
                    attempt + 1, [check], [], binding=binding, contract=contract,
                    fallback_nodes=fallback)
                self._record_repair_tasks(conn, run, tasks)
                journal.append(conn, run, "repair.diagnosed", {
                    "attempt": attempt, "target_attempt": attempt + 1, "task_count": len(tasks),
                    "failed_layers": [layer], "failed_modules": modules})
                for task in tasks:
                    journal.append(conn, run, "repair.task.created", repair.task_summary(task))
            else:
                self._update_repair_tasks(conn, run["id"], attempt, "FAILED")
                tasks = repair.build_tasks(
                    attempt, [check], [], binding=binding, contract=contract,
                    fallback_nodes=fallback)
                self._record_repair_tasks(conn, run, tasks, status="FAILED")
                for task in tasks:
                    journal.append(conn, run, "repair.task.created", repair.task_summary(task))
        return decision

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
        cycle = _current_cycle(conn, run["id"])
        conn.execute("""INSERT INTO execution_rework
                        (run_id,attempt,status,signature,failures_json,nodes_json,cycle,created_at,updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,attempt) DO UPDATE SET status=excluded.status,
                        signature=excluded.signature, failures_json=excluded.failures_json,
                        nodes_json=excluded.nodes_json, cycle=excluded.cycle, updated_at=excluded.updated_at""",
                     (run["id"], attempt, status, signature, dump(failures), dump(nodes), cycle, now, now))

    def _next_attempt(self, run_id):
        """下一轮编号：每个重试周期独立计算。

        首轮从 1 开始；本轮周期内的自动返工终态后不再自动递增；但用户/程序
        显式发起 retry 会在 `execution_retry_cycles` 写入新周期，从而重新获得
        完整的返工预算并继续全局递增的 attempt 编号（历史记录不丢失）。
        """
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            cycle = _current_cycle(conn, run_id)
            rows = conn.execute("SELECT attempt,status,cycle FROM execution_rework WHERE run_id=? ORDER BY attempt",
                                (run_id,)).fetchall()
        if not rows:
            return 1
        current = [row for row in rows if row["cycle"] == cycle]
        if not current:
            return rows[-1]["attempt"] + 1
        last = current[-1]
        if last["status"] in rework.TERMINAL:
            return None
        return last["attempt"] if last["status"] == "RUNNING" else last["attempt"] + 1

    def _attempt_round(self, run_id, attempt):
        """attempt 在所属重试周期内的轮次（1 起），用于判断返工预算与熔断。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            cycle = _current_cycle(conn, run_id)
            row = conn.execute("SELECT MIN(attempt) AS first FROM execution_rework WHERE run_id=? AND cycle=?",
                               (run_id, cycle)).fetchone()
        first = row["first"] if row is not None else None
        return 1 if first is None else max(1, attempt - first + 1)

    def _previous_signature(self, run_id, attempt):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            cycle = _current_cycle(conn, run_id)
            row = conn.execute("SELECT signature,cycle FROM execution_rework WHERE run_id=? AND attempt=?",
                               (run_id, attempt - 1)).fetchone()
        if row is None or row["cycle"] != cycle:
            return None
        return row["signature"]

    @staticmethod
    def _rework_scope(ir, node_ids, completed=None):
        """返工范围：失败节点 + 真正消费其产物的下游 + 尚未完成的下游。

        - ``artifact_ref`` 下游：会消费上游产物，上游改写后必须重新生成（或由
          artifact_cache 在输入未变时命中复用）。
        - ``control_edges`` 下游：只表达执行顺序；若该节点上一轮已 SUCCEEDED
          （``completed`` 包含它）则没有理由重写——测试断言/解析模块失败不应
          牵连同一条顺序链上的无关前端或其他后端任务。未完成的下游（被阻塞、
          未执行）仍需进入本轮范围恢复执行。
        ``completed=None`` 时保持旧语义（所有控制下游都纳入），供兼容调用。
        """
        data_children, control_children = {}, {}
        for ref in ir.get("data_bindings", ()):
            if ref.get("type") == "artifact_ref" and ref.get("from_node") and ref.get("to_node"):
                data_children.setdefault(ref["from_node"], set()).add(ref["to_node"])
        for edge in ir.get("control_edges", ()) or ():
            if edge.get("from") and edge.get("to"):
                control_children.setdefault(edge["from"], set()).add(edge["to"])
        scope, stack = set(node_ids), list(node_ids)
        finished = set(completed or ())
        while stack:
            current = stack.pop()
            for child in data_children.get(current, ()):
                if child not in scope:
                    scope.add(child)
                    stack.append(child)
            if completed is None:
                for child in control_children.get(current, ()):
                    if child not in scope:
                        scope.add(child)
                        stack.append(child)
            else:
                for child in control_children.get(current, ()):
                    if child not in scope and child not in finished:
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
            current_row = conn.execute("SELECT status FROM execution_rework WHERE run_id=? AND attempt=?",
                                       (run["id"], attempt)).fetchone()
            completed = {item["node_id"] for item in conn.execute(
                "SELECT node_id FROM execution_nodes WHERE run_id=? AND status='SUCCEEDED'", (run["id"],))}
        previous = json.loads(row["nodes_json"]) if row is not None else []
        evidence = json.loads(row["failures_json"]) if row is not None else {}
        if not isinstance(previous, list):
            previous = []
        if not isinstance(evidence, dict):
            evidence = {}
        scope = self._rework_scope(ir, previous, completed)
        if current_row is not None and current_row["status"] == "RUNNING":
            # 同一轮尝试因等待审批/暂停后恢复执行：不得再次撤回已在本轮成功替换的节点，
            # 直接沿用已有检查点（包含本轮已成功节点）与失败证据继续未完成部分。
            if not scope:
                scope = self._rework_scope(ir, previous, None)
            previous_set = {item for item in previous if isinstance(item, str)}
            return ({node_id: {**evidence, "rework_target": node_id in previous_set}
                     for node_id in scope}, checkpoint)
        if not scope:
            # 兼容历史遗留在返工行里空节点列表的情况：从当前未完成节点推导可重跑范围；
            # 仍为空则明确失败，绝不发出 nodes=0 的空返工。
            with self.store.connect() as conn:
                conn.execute("BEGIN")
                rows = conn.execute("""SELECT node_id FROM execution_nodes
                                       WHERE run_id=? AND kind IN ('agent','llm','tool')
                                         AND status IN ('PENDING','FAILED','BLOCKED')""",
                                    (run["id"],)).fetchall()
            seeds = sorted({row["node_id"] for row in rows if row["node_id"] in {node["node_id"] for node in ir["nodes"]}})
            scope = self._rework_scope(ir, seeds)
            if scope:
                previous = sorted(set(previous) | set(seeds))
            else:
                seeds = [node["node_id"] for node in ir["nodes"] if node.get("kind") in {"agent", "llm", "tool"}]
                scope = self._rework_scope(ir, seeds)
            if not scope:
                raise ExecutionFailure("REWORK_SCOPE_EMPTY")
        now = timestamp()
        preserved = []
        with self.store._write() as conn:
            self._require_not_canceled(conn, run["id"])
            self._settle_rework(conn, run, attempt, "RUNNING")
            for node_id in scope:
                node_row = conn.execute(
                    "SELECT status,outcome,error_code FROM execution_nodes WHERE run_id=? AND node_id=?",
                    (run["id"], node_id)).fetchone()
                evidence_rows = [dict(row) for row in conn.execute(
                    """SELECT id,deliverable_id,path,sha256,size_bytes FROM execution_evidence
                       WHERE run_id=? AND node_id=? ORDER BY deliverable_id""", (run["id"], node_id))]
                if node_row is not None and node_row["status"] == "SUCCEEDED":
                    # 先归档旧证据与节点状态，而不是直接销毁：仅当新证据提交成功才真正取代；
                    # 本轮失败/取消/验证不通过时由 _rollback_retracted 原样恢复。
                    conn.execute("""INSERT INTO execution_rework_archive
                        (run_id,node_id,attempt,node_status,node_outcome,node_error_code,evidence_json,
                         stashed_files_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,node_id) DO UPDATE SET attempt=excluded.attempt,
                        node_status=excluded.node_status,node_outcome=excluded.node_outcome,
                        node_error_code=excluded.node_error_code,evidence_json=excluded.evidence_json,
                        stashed_files_json='[]',created_at=excluded.created_at""",
                                 (run["id"], node_id, attempt, node_row["status"], node_row["outcome"],
                                  node_row["error_code"], dump(evidence_rows), "[]", now))
                    preserved.append(node_id)
                conn.execute("DELETE FROM execution_evidence WHERE run_id=? AND node_id=?", (run["id"], node_id))
                conn.execute("""UPDATE execution_nodes SET status='PENDING',outcome=NULL,error_code=NULL
                                WHERE run_id=? AND node_id=? AND status='SUCCEEDED'""", (run["id"], node_id))
            running = conn.execute("""UPDATE execution_repair_tasks SET status='RUNNING',updated_at=?
                                      WHERE run_id=? AND attempt=? AND status='OPEN'""",
                                   (now, run["id"], attempt)).rowcount
            if running:
                tasks = [dict(row) for row in conn.execute(
                    """SELECT task_id,layer,node_id,module,code FROM execution_repair_tasks
                       WHERE run_id=? AND attempt=? ORDER BY task_id""", (run["id"], attempt))]
                journal.append(conn, run, "repair.started", {"attempt": attempt, "tasks": tasks})
            journal.append(conn, run, "rework.started", {
                "attempt": attempt, "nodes": len(scope), "scope": list(scope),
                "preserved_evidence": len(preserved)})
        workspace, checkpoint = load_checkpoint(self.store, self.root, run, ir)
        stashed = retract_outputs(workspace, {node["node_id"]: node for node in ir["nodes"]}, scope, baseline,
                                  stash_dir=workspace / ".rework-stash" / str(attempt))
        if stashed:
            with self.store._write() as conn:
                for node_id, names in stashed.items():
                    conn.execute("""UPDATE execution_rework_archive SET stashed_files_json=?
                                    WHERE run_id=? AND node_id=?""", (dump(names), run["id"], node_id))
        previous_set = {item for item in previous if isinstance(item, str)}
        # 标记真正被返工的失败节点：它们必须重跑模型（不能命中旧缓存），下游节点若输入未变可复用缓存。
        return {node_id: {**evidence, "rework_target": node_id in previous_set} for node_id in scope}, checkpoint

    def _rollback_retracted(self, run, workspace=None):
        """把本轮尚未被新证据取代的返工前证据与工作区文件恢复原状（失败/取消兜底）。"""
        restored, stash_items = [], []
        with self.store._write() as conn:
            rows = conn.execute("SELECT * FROM execution_rework_archive WHERE run_id=? ORDER BY node_id",
                                (run["id"],)).fetchall()
            for row in rows:
                current = conn.execute("SELECT status FROM execution_nodes WHERE run_id=? AND node_id=?",
                                       (run["id"], row["node_id"])).fetchone()
                if current is not None and current["status"] == "SUCCEEDED":
                    conn.execute("DELETE FROM execution_rework_archive WHERE run_id=? AND node_id=?",
                                 (run["id"], row["node_id"]))
                    continue
                for item in json.loads(row["evidence_json"] or "[]"):
                    conn.execute("""INSERT INTO execution_evidence
                        (id,run_id,node_id,deliverable_id,path,sha256,size_bytes) VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(run_id,node_id,deliverable_id) DO UPDATE SET id=excluded.id,
                        path=excluded.path,sha256=excluded.sha256,size_bytes=excluded.size_bytes""",
                                 (item["id"], run["id"], row["node_id"], item["deliverable_id"], item["path"],
                                  item["sha256"], item["size_bytes"]))
                conn.execute("""UPDATE execution_nodes SET status=?,outcome=?,error_code=?
                                WHERE run_id=? AND node_id=?""",
                             (row["node_status"], row["node_outcome"], row["node_error_code"],
                              run["id"], row["node_id"]))
                names = json.loads(row["stashed_files_json"] or "[]")
                if names:
                    stash_items.append((int(row["attempt"]), names))
                conn.execute("DELETE FROM execution_rework_archive WHERE run_id=? AND node_id=?",
                             (run["id"], row["node_id"]))
                restored.append(row["node_id"])
            if restored:
                journal.append(conn, run, "rework.rolled_back", {
                    "nodes": sorted(restored), "restored_evidence": len(restored)})
        if restored:
            root = workspace or (self.root / run["id"])
            for attempt, names in stash_items:
                restore_stashed(root, root / ".rework-stash" / str(attempt), names)
        return restored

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


    def _assemble_and_verify(self, run, binding, run_workspace, isolated, attempt=1):
        """计划派生的收尾：按 target_path 组装，再在组装目录内独立执行五层验收。

        验证结论只影响交付资格与是否返工，不改变节点执行事实；但执行是否最终
        成功由五层验收决定：验收失败且返工无法消除时，Run 以 ACCEPTANCE_FAILED
        结束，不再把仅通过静态检查的执行标成成功。
        """
        try:
            outcome = self._assemble_and_verify_strict(run, binding, run_workspace, isolated, attempt=attempt)
        except (ExecutionFailure, OSError) as error:
            # 宿主自身的组装或校验失败同样只影响交付资格，不回滚已完成的执行事实。
            code = getattr(error, "code", "ASSEMBLY_FAILED")
            report = acceptance.failure_report(code, str(error))
            with self.store._write() as conn:
                self._record_assembly(conn, run, "FAILED", [], [{"code": code}], None, None)
                journal.append(conn, run, "assembly.failed", {"code": code, "status": "FAILED"})
            outcome = {"status": "FAILED", "checks": [], "issues": [{"code": code}],
                       "node_ids": [], "agent": None, "acceptance": report, "entries": []}
        outcome["signature"] = rework.failure_signature(outcome.get("checks", ()), outcome.get("issues", ()),
                                                        outcome.get("agent"))
        return outcome

    @staticmethod
    def _contract(binding):
        for node in (binding.get("ir") or {}).get("nodes") or ():
            context = node.get("task_context") if isinstance(node, dict) else None
            if isinstance(context, dict) and isinstance(context.get("engineering_contract"), dict):
                return context["engineering_contract"]
        return None

    def _artifact_cache(self):
        return artifact_cache.ArtifactCache(self.root)

    @staticmethod
    def _cache_eligible(base_files, profile):
        if base_files or profile not in {DEEPSEEK_PROFILE, DELEGATION_PROFILE}:
            return False
        return os.getenv("FLOWSTUDIO_DISABLE_ARTIFACT_CACHE", "").strip().casefold() not in {"1", "true", "yes"}

    @staticmethod
    def _cache_rework_target(previous_failures):
        return bool(isinstance(previous_failures, dict) and previous_failures.get("rework_target"))

    def _materialize_cached_artifacts(self, workspace, node, check, cached):
        """把校验通过的缓存产物写入当前节点工作区（沿用候选命名规则），失败返回 None。"""
        from pathlib import Path

        from .real_runtime import CHECK_EXTENSIONS, _candidate_stem

        by_id = {item["deliverable_id"]: item for item in cached or ()}
        ports = node.get("output_ports") or []
        if not ports or any(port.get("id") not in by_id for port in ports):
            return None
        extension = CHECK_EXTENSIONS.get(check.get("kind"), "json")
        files = _Workspace(workspace)
        planned = [(f"{_candidate_stem(node['node_id'], port['id'])}.v1.{extension}", by_id[port["id"]], port["id"])
                   for port in ports]
        if any((Path(workspace) / filename).exists() for filename, _, _ in planned):
            return None
        written, evidence = [], []
        try:
            for filename, entry, deliverable in planned:
                data = Path(entry["path"]).read_bytes()
                if len(data) != entry["size_bytes"] or sha256(data).hexdigest() != entry["sha256"]:
                    raise ExecutionFailure("CACHE_ENTRY_INVALID")
                files.write(filename, data)
                written.append(filename)
                evidence.append({"id": new_id(), "deliverable_id": deliverable, "path": filename,
                                 "sha256": entry["sha256"], "size_bytes": entry["size_bytes"]})
        except (ExecutionFailure, OSError, ValueError, KeyError):
            for name in written:
                try:
                    files.discard(name)
                except Exception:
                    pass
            return None
        return evidence

    def _store_cached_artifacts(self, cache_key, workspace, evidence, node, emit):
        """节点成功后把已验证产物写入跨 Run 内容寻址缓存；缓存写入失败不影响本次执行。"""
        try:
            files = _Workspace(workspace)
            entries = []
            for item in evidence:
                data = files.read(item["path"])
                entries.append({"deliverable_id": item["deliverable_id"], "sha256": item["sha256"],
                                "size_bytes": item["size_bytes"], "content": data})
            if not entries or len(entries) != len(node.get("output_ports") or []):
                return
            self._artifact_cache().store(cache_key, entries)
            emit("artifact.cache.stored", {"fingerprint": cache_key[:16], "artifacts": len(entries)})
        except Exception:
            return

    @staticmethod
    def _record_acceptance(conn, run, attempt, report):
        conn.execute("""INSERT INTO execution_acceptance (run_id,attempt,status,report_json,updated_at)
                        VALUES (?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET attempt=excluded.attempt,
                        status=excluded.status, report_json=excluded.report_json, updated_at=excluded.updated_at""",
                     (run["id"], attempt, report.get("status", "FAILED"), dump(report), timestamp()))

    @staticmethod
    def _record_repair_tasks(conn, run, tasks, status="OPEN"):
        now = timestamp()
        for task in tasks:
            conn.execute("""INSERT INTO execution_repair_tasks
                (run_id,task_id,attempt,layer,node_id,module,status,code,reason,failures_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(run_id,task_id) DO UPDATE SET layer=excluded.layer, node_id=excluded.node_id,
                module=excluded.module, status=excluded.status, code=excluded.code, reason=excluded.reason,
                failures_json=excluded.failures_json, updated_at=excluded.updated_at""",
                     (run["id"], task["task_id"], task.get("attempt", 1), task.get("layer", "L1"),
                      task.get("node_id"), task.get("module"), status, task.get("code"), task.get("reason", ""),
                      dump(task.get("failures", [])), now, now))

    @staticmethod
    def _update_repair_tasks(conn, run_id, attempt, status):
        return conn.execute("UPDATE execution_repair_tasks SET status=?,updated_at=? WHERE run_id=? AND attempt=?",
                            (status, timestamp(), run_id, attempt)).rowcount

    @staticmethod
    def _repair_tasks(conn, run_id):
        return journal.repair_task_records(conn, run_id)

    def _run_unittest(self, root, checks, python):
        """L3：发现并执行全部已交付单元测试（不依赖测试是否位于根目录）。"""
        directories = sorted({
            path.parent.relative_to(root) for path in root.rglob("*test*.py")
            if path.is_file() and "verification" not in path.relative_to(root).parts
        }, key=lambda value: (len(value.parts), str(value)))
        # 若父目录本身可独立发现测试，则不再重复执行子目录。
        chosen = []
        for directory in directories:
            relative = str(directory).replace(".", "") if str(directory) == "." else str(directory).replace("\\", "/")
            if any(parent == relative or relative.startswith(parent.rstrip("/") + "/") for parent in chosen):
                continue
            chosen.append(relative)
        if not chosen:
            checks.append({"case_id": "unittest", "status": "NOT_RUN", "exit_code": None, "duration_ms": 0,
                           "stdout_tail": "", "stderr_tail": "NO_TEST_FILES"})
            return
        passed_all, failures, tails, duration = True, 0, [], 0
        for directory in chosen:
            target = "." if directory == "." else directory
            outcome = assembly_verify._execute(
                root, [python, "-m", "unittest", "discover", "-s", target, "-p", "*test*.py"], 120)
            duration += outcome.get("duration_ms") or 0
            if outcome.get("status") != "PASS":
                passed_all = False
                failures += 1
                tail = ((outcome.get("stderr_tail") or "") + "\n" + (outcome.get("stdout_tail") or "")).strip()
                tails.append(f"[{target}] {tail[-1200:]}")
        checks.append({"case_id": "unittest", "status": "PASS" if passed_all else "FAIL",
                       "exit_code": 0 if passed_all else 1, "duration_ms": duration,
                       "stdout_tail": "\n".join(tails)[-assembly_verify.MAX_TAIL:] if not passed_all else "",
                       "stderr_tail": ("\n".join(tails)[-assembly_verify.MAX_TAIL:] if not passed_all
                                       else f"{len(chosen)} 组单元测试通过")})

    def _assemble_and_verify_strict(self, run, binding, run_workspace, isolated, attempt=1):
        with self.store.connect() as conn:
            conn.execute("BEGIN")
            items = journal.artifacts(conn, run["id"])
        if not items:
            return {"status": "PASSED", "checks": [], "issues": [], "node_ids": [], "agent": None,
                    "acceptance": None, "entries": []}
        projection = binding.get("ir", {}).get("template_projection") or {}
        entries, issues = assembly.plan(
            items, assembly.port_paths(binding), assembly.port_formats(binding),
            projection.get("host_files", ()),
        )
        entries = self._annotate_template_entries(entries, binding.get("ir", {}))
        root = run_workspace / assembly.ASSEMBLY_DIR
        if issues:
            with self.store._write() as conn:
                self._record_assembly(conn, run, "FAILED", [], issues, None, None)
                journal.append(conn, run, "assembly.failed", {"issues": issues[:10], "status": "FAILED"})
            report = acceptance.failure_report(issues[0].get("code", "ASSEMBLY_FAILED"),
                                               str(issues[0].get("message", "")))
            return {"status": "FAILED", "checks": [], "issues": issues, "node_ids": [], "agent": None,
                    "acceptance": report, "entries": entries}
        self._progress(run, "assembly.started", {"files": len(entries)})
        # 组装目录必须是本次产物的完整快照，避免恢复运行时残留旧文件进入交付包。
        if root.exists():
            shutil.rmtree(root)
        assembly.materialize(root, entries, lambda item: read_evidence(run_workspace, item, isolated=isolated))
        contract = self._contract(binding)
        fixture = (binding.get("configuration") or {}).get("profile_revision") == PROFILE
        entries_for_acceptance = (
            [{**entry, "target_path": "artifact.json"} for entry in entries] if fixture else entries)
        service_entries = [] if fixture else service_probe.detect_service_entries(root, entries)
        service_paths = [item["path"] for item in service_entries]
        python = str(assembly_verify.registered_interpreter())

        # L1：语法检查；L3：单元测试；entry 作为脚本入口由 L4 归类。
        checks = [{"case_id": "compile", **assembly_verify._execute(
            root, [python, "-m", "compileall", "-q", "."], 30)}]
        self._run_unittest(root, checks, python)
        entry_name = assembly_verify.entry_file(root)
        if entry_name and entry_name in service_paths:
            entry_name = None
        if entry_name is None:
            checks.append({"case_id": "entry", "status": "NOT_RUN", "exit_code": None, "duration_ms": 0,
                           "stdout_tail": "", "stderr_tail": "SERVICE_ENTRY_DEFERRED" if service_entries
                           else "NO_ENTRY_FILE"})
        else:
            checks.append({"case_id": "entry", **assembly_verify._execute(root, [python, entry_name], 60)})
        host_checks = list(checks)
        self._progress(run, "assembly.host.completed", _checklist(host_checks))
        if verification_agent.enabled(os.getenv("FLOWSTUDIO_ENABLE_VERIFICATION_AGENT", ""), self.model, binding):
            self._progress(run, "assembly.agent.started", {})
        agent = self._agent_verification(binding, root, entries, run_workspace, isolated)

        # L2：真实导入模块 + 运行期接口匹配，以及冻结契约的静态接口测试。
        package_files = None
        try:
            _, package_files = contract_verify._split_inputs(root, binding)
        except Exception:
            package_files = None
        security_checks = []
        if not fixture and any(str(entry.get("target_path", "")).casefold().endswith(".py") for entry in entries):
            security_checks = security_check.check_root(root, entries, package_files=package_files, contract=contract)
            if security_checks:
                checks.extend(security_checks)
                self._progress(run, "assembly.security.completed", _checklist(security_checks))
        imports_checks = [] if fixture else interface_check.check_imports(
            root, entries, binding=binding, contract=contract, package_files=package_files,
            skip_paths=service_paths)
        if not fixture and not imports_checks and any(
                str(entry.get("target_path", "")).casefold().endswith(".py") for entry in entries):
            imports_checks = [{"case_id": "imports", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                               "stdout_tail": "", "stderr_tail": "SERVICE_ENTRY_ONLY"}]
        if imports_checks:
            checks.extend(imports_checks)
            self._progress(run, "assembly.imports.completed", _checklist(imports_checks))
        # 契约测试在独立验证代理写入测试之后生成，避免其清理 verification 目录时被删除。
        contract_checks, contract_file = ([], None) if fixture else contract_verify.verify(root, binding)
        if not fixture and contract and package_files:
            contract_checks = interface_check.check_contract_rules(
                root, contract=contract, package_files=package_files) + contract_checks
        if contract_checks:
            checks.extend(contract_checks)
            self._progress(run, "assembly.contract.completed", _checklist(contract_checks))
        consistency_checks = [] if fixture else test_consistency.check_root(
            root, entries, package_files=package_files)
        if consistency_checks:
            checks.extend(consistency_checks)
            self._progress(run, "assembly.tests.completed", _checklist(consistency_checks))

        # L4：真实启动本机服务并通过 HTTP 探测首页、健康检查与契约 API。
        service_checks = service_probe.probe_service(root, entries, contract=contract) if service_entries else []
        if service_checks:
            checks.extend(service_checks)
            self._progress(run, "assembly.service.completed", _checklist(service_checks))

        # L5：真实无头浏览器与 E2E 场景。
        browser_checks, _browser_outcome = self._browser_verification(binding, root, entries)
        if browser_checks:
            checks.extend(browser_checks)
            self._progress(run, "assembly.browser.completed", _checklist(browser_checks))
        if agent is not None:
            if agent["status"] == "FAILED" or (agent["status"] != "PASSED"
                                               and not any(item.get("status") == "FAIL" for item in agent["checks"])):
                checks.append({"case_id": "agent:verification", "status": "FAIL", "exit_code": 1,
                               "duration_ms": 0, "stdout_tail": "",
                               "stderr_tail": str(agent.get("message") or f"VERIFICATION_AGENT_{agent['status']}")})
            elif agent["status"] == "PASSED":
                checks.append({"case_id": "agent:verification", "status": "PASS", "exit_code": 0,
                               "duration_ms": 0, "stdout_tail": "", "stderr_tail": ""})
        host_passed = all(item.get("status") == "PASS" for item in checks if item.get("status") != "NOT_RUN")
        if agent is not None:
            self._progress(run, "assembly.agent.completed", {
                "status": agent["status"], "attempts": agent["attempts"], "files": len(agent["files"]),
                "route": None if agent["status"] == "ERROR" else verification_agent.route(host_passed, agent),
                "code": agent["message"] if agent["status"] == "ERROR" else None})
        assembly_verify.cleanup(root)
        paths = [entry["target_path"] for entry in entries]
        if agent is not None and agent["status"] != "ERROR":
            paths.extend(item["path"] for item in agent["files"])
        if contract_file is not None:
            paths.append(contract_file)
        archive, archive_sha = self._archive(root, paths)
        cold = self._cold_verify(run, archive, run_workspace) if archive else []

        has_frontend = any(
            str(entry.get("target_path", "")).replace("\\", "/").casefold() in {"frontend.html"}
            or str(entry.get("target_path", "")).replace("\\", "/").casefold().startswith("frontend/")
            for entry in entries)
        browser_state, browser_reason = None, None
        if has_frontend and not browser_checks:
            browser_state = "skipped"
            browser_reason = browser_verify.unavailable_reason() or "browser_verification_skipped"
        all_checks = list(checks)
        if agent is not None and agent["status"] != "ERROR":
            all_checks.extend(agent["checks"])
        all_checks.extend(cold)
        report = acceptance.assess(all_checks, entries_for_acceptance, delivery=False, contract=contract,
                                   service_entry=bool(service_entries), browser_state=browser_state,
                                   browser_reason=browser_reason)
        # 缺失层（例如没有单元测试）在验收报告里是失败项，也必须进入返工证据与修复任务。
        reported = {(item.get("case_id"), str(item.get("code") or ""))
                    for item in all_checks if item.get("status") == "FAIL"}
        synthetic = []
        for failure in acceptance.failure_checks(report):
            key = (failure.get("case_id"), str(failure.get("code") or ""))
            if key in reported:
                continue
            reported.add(key)
            synthetic.append({**failure, "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                              "stderr_tail": failure.get("message") or failure.get("code") or "",
                              "stdout_tail": ""})
        outcome_checks = all_checks + synthetic
        agent_passed = agent is None or agent["status"] in {"PASSED", "ERROR"}
        passed = acceptance.passed(report) and agent_passed
        with self.store._write() as conn:
            self._record_assembly(conn, run, "PASSED" if passed else "FAILED", entries, [], archive, archive_sha)
            for item in host_checks:
                self._record_check(conn, run["id"], item, "HOST")
            for item in security_checks + imports_checks + contract_checks + consistency_checks + service_checks + browser_checks:
                origin = "CONTRACT" if item.get("case_id", "").startswith("contract:") else (
                    "BROWSER" if item.get("case_id", "").startswith("browser") else "HOST")
                self._record_check(conn, run["id"], item, origin)
            if agent is not None:
                if agent["status"] != "ERROR":
                    self._record_agent(conn, run, agent, host_passed)
                for item in agent["checks"]:
                    self._record_check(conn, run["id"], item, "AGENT")
            for item in cold:
                self._record_check(conn, run["id"], item, "COLD")
            journal.append(conn, run, "assembly.created", {
                "status": "PASSED" if passed else "FAILED", "files": len(entries),
                "checks": [{"case_id": item["case_id"], "status": item["status"]} for item in host_checks],
                "independent": None if agent is None else {
                    "status": agent["status"], "route": verification_agent.route(host_passed, agent),
                    "files": len(agent["files"])},
                "contract": [{"case_id": item["case_id"], "status": item["status"]} for item in contract_checks],
                "browser": [{"case_id": item["case_id"], "status": item["status"]} for item in browser_checks],
                "cold": [{"case_id": item["case_id"], "status": item["status"]} for item in cold],
                "acceptance": acceptance.progress_payload(report),
                "archive_sha256": archive_sha})
        node_package, package_nodes = repair.node_context(binding)
        mapped = {node for node in report.get("failed_nodes") or () if isinstance(node, str)}
        for module in report.get("failed_modules") or ():
            mapped |= set(package_nodes.get(module, ()))
        failing = [item for item in outcome_checks if item.get("status") == "FAIL"]
        if failing:
            mapped |= set(rework.failure_nodes(failing, entries))
            # 只命中测试文件时，用静态 import 找出被测实现节点，避免把无关任务全部返工。
            mapped |= set(rework.imported_nodes(root, entries, failing))
            if not mapped:
                mapped = set(rework.fallback_nodes(entries, failing))
        node_ids = sorted(mapped) if mapped else rework.fallback_nodes(entries, [])
        return {"status": "PASSED" if passed else "FAILED", "checks": outcome_checks, "issues": [],
                "node_ids": node_ids, "agent": None if agent is None else agent["status"],
                "acceptance": report, "entries": entries}

    @staticmethod
    def _browser_verification(binding, root, entries):
        """对组装后的前端页面执行真实无头浏览器验收；不可用时返回空列表（静态门禁仍生效）。"""
        frontend_files, e2e_documents = {}, {}
        frontend_nodes, e2e_nodes = set(), set()
        for entry in entries:
            path = str(entry.get("target_path") or "").replace("\\", "/")
            source = root / path
            if not source.is_file():
                continue
            node_id = entry.get("node_id")
            if path == frontend_project.FRONTEND_ENTRY or frontend_project.is_companion_path(path):
                try:
                    frontend_files[path] = source.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                             "stdout_tail": "", "stderr_tail": "FRONTEND_SOURCE_UNREADABLE",
                             "node_ids": [node_id] if node_id else []}], None
                if node_id:
                    frontend_nodes.add(node_id)
            elif frontend_e2e.is_spec_path(path):
                try:
                    e2e_documents[path] = source.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                             "stdout_tail": "", "stderr_tail": "FRONTEND_E2E_UNREADABLE",
                             "node_ids": [node_id] if node_id else []}], None
                if node_id:
                    e2e_nodes.add(node_id)
        if frontend_project.FRONTEND_ENTRY not in frontend_files:
            return [], None
        projection, capabilities = None, set()
        for node in (binding.get("ir") or {}).get("nodes") or ():
            context = node.get("task_context") if isinstance(node, dict) else None
            if not isinstance(context, dict):
                continue
            if projection is None and isinstance(context.get("engineering_contract"), dict):
                projection = context["engineering_contract"]
            ui_design = context.get("ui_design") if isinstance(context.get("ui_design"), dict) else {}
            capabilities.update(item.get("id") for item in ui_design.get("capabilities") or ()
                                if isinstance(item, dict) and isinstance(item.get("id"), str))
        try:
            outcome = browser_verify.verify_project(
                frontend_files, contract=projection, capabilities=sorted(capabilities),
                e2e_documents=e2e_documents)
        except Exception as error:  # 浏览器探针属于附加宿主验收，环境异常不能伪装成通过
            return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                     "stdout_tail": "", "stderr_tail": f"BROWSER_VERIFY_ERROR: {type(error).__name__}",
                     "node_ids": sorted(frontend_nodes)}], None
        status = outcome.get("status")
        if status == "skipped":
            return [], None
        if status == "passed":
            return [{"case_id": "browser:frontend", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                     "stdout_tail": "", "stderr_tail": "", "node_ids": []}], outcome
        failures = outcome.get("failures") or []
        categories = {item.get("category") for item in failures}
        nodes = set(frontend_nodes)
        if "e2e" in categories:
            nodes |= e2e_nodes
        message = "；".join(f"{item.get('code')}: {item.get('message')}" for item in failures[:6])[:2000]
        return [{"case_id": "browser:frontend", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
                 "stdout_tail": "", "stderr_tail": message or "BROWSER_VERIFY_FAILED",
                 "node_ids": sorted(node for node in nodes if node)}], outcome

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
        if not verification_agent.enabled(os.getenv("FLOWSTUDIO_ENABLE_VERIFICATION_AGENT", ""), self.model, binding):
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
        cache_disabled = os.getenv("FLOWSTUDIO_DISABLE_ARTIFACT_CACHE", "").strip().casefold() in {"1", "true", "yes"}
        cache_material = (
            node_cache.material_key(
                ir_node, source, resource, configuration, inputs,
                template_version=(ir.get("template") or {}).get("template_version"),
                baseline_files=base_files,
                verification_digest=digest(ir.get("delivery")) if ir.get("delivery") else None,
            )
            if (not cache_disabled and node_cache.eligible(ir_node, resource, configuration))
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
                with self.store._write() as conn:
                    journal.append(conn, run, "artifact.cache.hit", {
                        "fingerprint": str(cached["cache_key"])[:16],
                        "deliverables": sorted(item["deliverable_id"] for item in evidence),
                    }, node=node, attempt=attempt)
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
        cache_key, cache_hit = None, False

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

                node_context = ir_node.get("task_context") if isinstance(ir_node.get("task_context"), dict) else {}
                ui_design = node_context.get("ui_design") if isinstance(node_context.get("ui_design"), dict) else {}
                ui_capabilities = [item.get("id") for item in ui_design.get("capabilities", [])
                                   if isinstance(item, dict) and item.get("id")]
                html_guidance = frontend_design_guidance(ui_design)

                def html_check():
                    return {"kind": "html", "required_names": [], "max_bytes": FRONTEND_ARTIFACT_BYTES,
                            "capabilities": ui_capabilities,
                            "host_integration": bool((ui_design.get("host_integration") or {}).get("required"))}

                e2e_output = any(
                    frontend_e2e.is_spec_path(str(port.get("target_path") or "").replace("\\", "/"))
                    for port in ir_node["output_ports"])
                frontend_output = any(
                    str(port.get("target_path") or "").replace("\\", "/").casefold() == "frontend.html"
                    for port in ir_node["output_ports"])
                if e2e_output:
                    node_check = {"kind": "json", "required_names": [], "max_bytes": frontend_e2e.MAX_SPEC_BYTES}
                    guidance = frontend_e2e.GUIDANCE
                elif frontend_output:
                    node_check = html_check()
                    guidance = html_guidance
                if base_files:
                    arguments["node"] = {**execution_node, "output_ports": [
                        {**port, "description": f"{port.get('description', '')} Git path: {base_files[port['id']]['path']}."}
                        if port["id"] in base_files else port for port in execution_node["output_ports"]
                    ]}
                    guidance = ((html_guidance + " ") if frontend_output else "") + (
                        "In workspace inputs, git-base identifies the original committed file for "
                        "the output with the same deliverable ID. Read it using read_content. "
                        "Write its full changed text to that output. The host verifies the original "
                        "digest and publishes the diff. Use null as expected_sha256 for your first candidate.")

                    def checker(artifacts):
                        return [{"deliverable_id": item["deliverable_id"], "code": "GIT_BASE_NO_CHANGE"}
                                for item in artifacts if item["deliverable_id"] in base_files
                                and item["sha256"] == base_files[item["deliverable_id"]]["sha256"]]
                host_context = baseline.context() if baseline else []
                if host_context:
                    # 宿主项目上下文：把既有角色/权限/模型/约定片段交给节点，避免另起一套与宿主冲突的权限体系。
                    node_context_now = (arguments["node"].get("task_context")
                                        if isinstance(arguments["node"].get("task_context"), dict) else {})
                    arguments["node"] = {**arguments["node"], "task_context": {
                        **node_context_now,
                        "host_project": {"repository_id": baseline.snapshot.get("repository_id"),
                                         "context": host_context},
                    }}
                if delivery is not None:
                    mapped_ports = {row["from_port"]: row["to_port"] for row in ir["data_bindings"]
                                    if row["to_node"] == delivery["check_node_id"] and row.get("from_node") == node_id}
                    if e2e_output:
                        pass
                    elif "frontend.html" in (delivery["sources"][name] for name in mapped_ports.values()):
                        node_check = html_check()
                        guidance = html_guidance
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
                cached_evidence = None
                if self._cache_eligible(base_files, profile):
                    cache_key = artifact_cache.fingerprint(
                        project_id=run["project_id"], node=arguments["node"], source=source,
                        requirements=arguments["requirements"], input_artifacts=arguments["input_artifacts"],
                        check=node_check, model_ref=resource.get("model_ref"), profile=profile)
                    # 返工目标节点必须重新生成，避免命中旧失败产物；下游节点输入未变时允许复用。
                    if not self._cache_rework_target(previous_failures):
                        cached_evidence = self._materialize_cached_artifacts(
                            workspace, ir_node, node_check, self._artifact_cache().lookup(cache_key))
                if cached_evidence is not None:
                    evidence, outcome, cache_hit = cached_evidence, "success", True
                    emit("artifact.cache.hit", {"fingerprint": cache_key[:16],
                                                "deliverables": sorted(item["deliverable_id"] for item in evidence)})
                else:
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
        if cache_key is not None and not cache_hit:
            self._store_cached_artifacts(cache_key, workspace, evidence, ir_node, emit)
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
