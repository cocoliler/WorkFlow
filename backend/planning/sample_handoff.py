"""Inject a signed one-stage handoff directly into a project.

This module exists only to test the planning and execution stages without
running the discussion. It writes the same immutable records a successful
discussion sign-off and engineering handoff would produce, using the same
services and hash algorithms, and validates the result through the normal
``SpecHandoffService.planning_source`` path before returning.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Header, Request

from backend.discussions.errors import ApiError
from backend.platform.contracts import Contract, timestamp
from spec_handoff import SpecHandoff, check_export, content_hash, export_handoff_bundle

from .se_contracts import DesignSpecContent

SAMPLE_DIR = Path(__file__).with_name("samples")
#: name -> (spec file, design package template). The design file may be omitted for a
#: SPEC_ONLY handoff; when present the package is stored and drives DESIGN_PACKAGE planning.
SAMPLE_NAMES = {
    "e2e": ("e2e-handoff.spec.json", "e2e-handoff.design.json"),
    "campus": ("campus.spec.json", "campus.design.json"),
    "ledger": ("ledger.spec.json", "ledger.design.json"),
    "spec-only": ("e2e-handoff.spec.json", None),
}


class SampleHandoffRequest(Contract):
    sample: str = "e2e"


def available_samples():
    return sorted(SAMPLE_NAMES)


def load_sample(name: str):
    if name not in SAMPLE_NAMES:
        raise ApiError("NOT_FOUND", "未知测试样例", status=404,
                       detail={"available": available_samples()})
    spec_file, design_file = SAMPLE_NAMES[name]
    spec = json.loads((SAMPLE_DIR / spec_file).read_text(encoding="utf-8"))
    design = (json.loads((SAMPLE_DIR / design_file).read_text(encoding="utf-8"))
              if design_file else None)
    return spec, design


class SampleHandoffService:
    """Create the persisted output of discussion sign-off and engineering handoff."""

    def __init__(self, store, services, spec_handoff, discussion_repository):
        self.store = store
        self.services = services
        self.spec_handoff = spec_handoff
        self.discussion = discussion_repository

    def install(self, project_id, name, request_id):
        content, design_template = load_sample(name)
        try:
            model = DesignSpecContent.model_validate(content)
        except ValueError as error:
            raise ApiError("VALIDATION_FAILED", "测试样例规格不符合契约", status=422,
                           issues=[{"path": "/sample", "message": str(error)}]) from None
        if check_export(content):
            raise ApiError("VALIDATION_FAILED", "测试样例规格不符合导出契约", status=422)
        digest = content_hash(content)

        with self.store._write() as conn:
            self.services.projects.require_in(conn, project_id)
            existing = conn.execute(
                "SELECT id FROM project_spec_revisions WHERE project_id=? AND content_hash=?",
                (project_id, digest),
            ).fetchone()
            if existing:
                revision = self.services.specs.get(project_id, existing["id"])
            else:
                session_id = str(uuid4())
                draft_id, review_id = f"sample-{name}-v1", f"sample-{name}-review"
                now = timestamp()
                signoff = SpecHandoff(session_id, project_id, draft_id, 1, review_id, 1,
                                      model.model_dump(mode="json"), digest, now)
                record = {
                    **signoff.as_dict(),
                    "content_json": json.dumps(model.model_dump(mode="json"), ensure_ascii=False),
                }
                self.discussion.write_test_handoff(conn, project_id, session_id, draft_id, review_id, now, digest, record)
                revision = self.services.specs.register_signed(conn, project_id, session_id, record, request_id)

                requirement_sources = {item.id: [1] for item in model.requirements}
                manifest = {
                    "bundle_id": str(uuid4()),
                    "project_id": project_id,
                    "discussion_id": session_id,
                    "draft_id": draft_id,
                    "draft_version": 1,
                    "input_version": 1,
                    "review_id": review_id,
                    "signed_at": now,
                    "created_at": now,
                    "spec_schema_version": content["schema_version"],
                    "content_hash": digest,
                    "engineering_context_hash": content_hash({}),
                    "check_report_id": f"sample-{name}-check",
                    "checked_content_hash": digest,
                    "requirement_sources": requirement_sources,
                }
                context = {
                    "interface_refs": [{"spec_pointer": "/technical_constraints/0", "source_seqs": [1]}],
                }
                if design_template is not None:
                    package = self._design_package(design_template, model, project_id, session_id,
                                                   draft_id, now, review_id)
                    self._write_design_package(conn, session_id, draft_id, package)
                    manifest["design_package_hash"] = content_hash(package)
                    context["design_package"] = {key: value for key, value in package.items() if key != "spec"}
                manifest["engineering_context_hash"] = content_hash(context)
                bundle = export_handoff_bundle(signoff, engineering_context=context, manifest=manifest)
                submission_id = str(uuid4())
                receipt = {
                    "submission_id": submission_id,
                    "draft_id": draft_id,
                    "bundle_id": manifest["bundle_id"],
                    "report_id": manifest["check_report_id"],
                    "project_id": project_id,
                    "expected_revision": 0,
                    "content_hash": digest,
                    "status": "SUCCEEDED",
                    "created_at": now,
                    "completed_at": now,
                    "attempts": [],
                    "error_code": None,
                    "spec_revision_id": revision["id"],
                    "spec_revision": revision["revision"],
                    "spec_hash": digest,
                    "planning": {},
                }
                conn.execute(
                    "INSERT INTO engineering_handoff_bundles VALUES (?,?,?)",
                    (session_id, draft_id, bundle),
                )
                conn.execute(
                    """INSERT INTO engineering_handoff_submissions
                       (submission_id,session_id,draft_id,destination,project_id,expected_revision,record)
                       VALUES (?,?,?,?,?,?,?)""",
                    (submission_id, session_id, draft_id, "sample-local", project_id, 0,
                     json.dumps(receipt, ensure_ascii=False)),
                )

        source = self.spec_handoff.planning_source(project_id, revision["id"])
        return {
            "sample": name,
            "spec_revision": revision,
            "planning_context": source.provenance,
            "planning_input": f"/api/v1/projects/{project_id}/spec-revisions/{revision['id']}/planning-input",
        }

    @staticmethod
    def _design_package(template, model, project_id, session_id, draft_id, now, review_id):
        """Merge the fixed template with the signed spec and its identity.

        Mirrors `backend.discussions.project_design.assemble` output so the normal
        `read_frozen` / `PlanningContext` path validates it unchanged.
        """
        package = {
            **template,
            "spec": model.model_dump(mode="json"),
            "source": {
                "project_id": project_id,
                "session_id": session_id,
                "draft_id": draft_id,
                "draft_version": 1,
                "input_version": 1,
                "parent_draft_id": None,
                "working_draft_id": None,
                "working_revision": None,
                "signed_at": now,
            },
            "review": {**template["review"], "id": review_id},
        }
        return package

    @staticmethod
    def _write_design_package(conn, session_id, draft_id, package):
        conn.execute(
            "INSERT INTO project_design_packages VALUES (?,?,?,?)",
            (session_id, draft_id, json.dumps(package, ensure_ascii=False), content_hash(package)),
        )


def create_router(service):
    router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["planning-samples"])

    @router.get("/planning-samples")
    def list_samples(project_id: str, request: Request):
        request.state.project_id = project_id
        return {"samples": available_samples()}

    @router.post("/planning-samples")
    def install(project_id: str, body: SampleHandoffRequest, request: Request,
                key: str | None = Header(alias="Idempotency-Key", default=None)):
        request.state.project_id = project_id
        if key is None:
            raise ApiError("VALIDATION_FAILED", "写命令需要 UUID Idempotency-Key")
        return service.install(project_id, body.sample, request.state.request_id)

    return router
