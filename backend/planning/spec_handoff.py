"""Build planning input from the existing signed revision and frozen engineering evidence."""
from collections.abc import Callable
import json

from pydantic import ValidationError

from backend.discussions.errors import ApiError
from backend.planning.se_contracts.base import content_hash as se_content_hash
from backend.planning.se_contracts.spec import DesignSpecContent
from spec_handoff import content_hash
from .context import PlanningContext


def _pointer(parts):
    return "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _changed_paths(original, normalized, path=()):
    if isinstance(original, dict):
        for key, value in original.items():
            yield from _changed_paths(value, normalized[key], (*path, key))
    elif isinstance(original, list):
        for index, value in enumerate(original):
            yield from _changed_paths(value, normalized[index], (*path, index))
    elif original != normalized:
        yield _pointer(path)


def validate_content(content, signed_hash):
    try:
        model = DesignSpecContent.model_validate(content)
    except ValidationError as error:
        issues = [{"path": _pointer(item["loc"]), "message": item["msg"]}
                  for item in error.errors(include_input=False, include_url=False)]
        raise ApiError("PLANNING_SPEC_INCOMPATIBLE", "签收规格未通过 SE-lib 契约校验",
                       status=422, issues=issues) from None
    if se_content_hash(model) != signed_hash:
        paths = list(_changed_paths(content, model.model_dump(mode="json"))) or ["/"]
        raise ApiError("PLANNING_SPEC_HASH_MISMATCH", "规格规范化会改变签收摘要",
                       status=422, issues=[{"path": path, "message": "需要签收新的兼容版本"} for path in paths])
    return model


class SpecHandoffService:
    def __init__(self, specs, evidence: Callable, frozen_design: Callable):
        self.specs = specs
        self.evidence = evidence
        self.frozen_design = frozen_design

    def prepare(self, project_id, revision_id):
        revision = self.specs.get(project_id, revision_id)
        return self.prepare_revision(revision, self.evidence)

    @staticmethod
    def prepare_revision(revision, evidence):
        project_id = revision["project_id"]
        content = revision["content"]
        digest = revision["content_hash"]
        if content_hash(content) != digest:
            raise ApiError("REVISION_CONFLICT", "已签收正文与存储摘要不一致")
        model = validate_content(content, digest)
        _, frozen, receipts = evidence(revision["session_id"], revision["draft_id"])
        if not frozen:
            raise ApiError("ENGINEERING_NOT_READY", "规格需要通过现有工程门禁并生成交接包", status=409)
        try:
            bundle = json.loads(frozen)
            manifest, handoff, context = (bundle[key] for key in ("manifest", "handoff", "engineering_context"))
            if not all(isinstance(item, dict) for item in (manifest, handoff, context)):
                raise ValueError
        except (TypeError, ValueError, KeyError):
            raise ApiError("REVISION_CONFLICT", "工程交接包格式或摘要不一致", status=409) from None
        expected = {"project_id": project_id, "draft_id": revision["draft_id"],
                    "review_id": revision["review_id"], "content_hash": digest}
        if (any(manifest.get(key) != value or handoff.get(key) != value for key, value in expected.items())
                or manifest.get("discussion_id") != revision["session_id"]
                or handoff.get("session_id") != revision["session_id"]
                or handoff.get("confirmed_at") != revision["confirmed_at"]
                or manifest.get("signed_at") != revision["confirmed_at"]
                or manifest.get("draft_version") != handoff.get("draft_version")
                or manifest.get("input_version") != handoff.get("input_version")
                or bundle.get("spec_content") != content
                or content_hash(context) != manifest.get("engineering_context_hash")):
            raise ApiError("REVISION_CONFLICT", "交接包与已签收版本不一致")
        if "design_package" in context or "design_package_hash" in manifest:
            design = context.get("design_package")
            if not isinstance(design, dict) or content_hash({**design, "spec": content}) != manifest.get("design_package_hash"):
                raise ApiError("REVISION_CONFLICT", "工程包的设计内容摘要不一致")
        sources = manifest.get("requirement_sources", {})
        if not isinstance(sources, dict) or set(sources) != set(model.requirement_ids):
            raise ApiError("REVISION_CONFLICT", "工程包需求来源与签收需求 ID 不一致")
        return {"revision": revision, "signoff": handoff, "manifest": manifest,
                "requirement_sources": sources, "engineering_context": context}, receipts

    def read(self, project_id, revision_id):
        prepared, receipts = self.prepare(project_id, revision_id)
        return self.validate_receipts(prepared, receipts)

    @staticmethod
    def validate_receipts(prepared, receipts):
        revision = prepared["revision"]
        project_id, revision_id = revision["project_id"], revision["id"]
        local_path = f"/api/v1/projects/{project_id}/spec-revisions/{revision_id}/planning-input"
        for receipt in receipts:
            paths = receipt.get("planning", {})
            if (receipt["status"] == "SUCCEEDED" and receipt["project_id"] == project_id
                    and receipt["spec_revision_id"] == revision_id
                    and receipt.get("spec_hash") == revision["content_hash"]
                    and receipt.get("spec_revision") == revision["revision"]
                    and receipt["bundle_id"] == prepared["manifest"]["bundle_id"]
                    and all(paths.get(key) in (None, local_path) for key in ("api_path", "input_path"))):
                return {**prepared, "submission": receipt}
        raise ApiError("PLANNING_HANDOFF_REQUIRED", "规格尚未交接到项目规划", status=409)

    def planning_source(self, project_id, revision_id) -> PlanningContext:
        prepared = self.read(project_id, revision_id)
        revision = prepared["revision"]
        package = self.frozen_design(revision["session_id"], revision["draft_id"])
        return self.validate_design(prepared, package)

    @staticmethod
    def validate_design(prepared, package):
        revision = prepared["revision"]
        project_id = revision["project_id"]
        expected_hash = prepared["manifest"].get("design_package_hash")
        package_hash = content_hash(package) if package is not None else None
        if (expected_hash and expected_hash != package_hash) or (package and (
                package["source"]["project_id"] != project_id
                or content_hash(package["spec"]) != revision["content_hash"]
                or any(item["source_seqs"] != prepared["requirement_sources"].get(key)
                       for key, item in package["traceability"]["requirements"].items())
                or set(package["traceability"]["requirements"]) != set(prepared["requirement_sources"]))):
            raise ApiError("REVISION_CONFLICT", "设计包与规划规格版本不一致", status=409)
        return PlanningContext(prepared, package, package_hash)
