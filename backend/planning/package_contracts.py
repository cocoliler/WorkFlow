"""Public Engineering Plan Package contract for the planning-to-execution boundary."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue

from backend.platform.contracts import Contract
from .pm.staged_contracts import EngineeringContract, Milestones, OutputRef, Understanding
from .se_contracts.base import Identifier, Sha256Hex
from .se_contracts.generated import WorkflowDefinition
from .se_contracts.spec import DesignSpecContent
from .se_contracts.tasks import Deliverable, Task
from .se_contracts.workflow import PlanDerivation


class SourceSpec(Contract):
    revision_id: UUID
    revision: int = Field(ge=1)
    content_hash: Sha256Hex
    bundle_id: UUID
    engineering_context_hash: Sha256Hex
    design_package_hash: Sha256Hex | None
    signoff: dict[str, JsonValue]
    requirement_sources: dict[Identifier, list[int]]
    content: DesignSpecContent


class IncrementalReview(Contract):
    parent_plan_id: UUID
    parent_plan_hash: Sha256Hex
    diff_hash: Sha256Hex


class FrozenPlanIdentity(Contract):
    revision_id: UUID
    revision: int = Field(ge=1)
    content_hash: Sha256Hex
    run_id: UUID
    origin_mode: Literal["REAL", "TEST"]
    frozen_at: datetime
    parent_plan_id: UUID | None
    incremental_review: IncrementalReview | None


class ImplementationBlueprint(Contract):
    basis: Literal["DIRECT", "STAGED"]
    understanding: Understanding | None = None
    integration_strategy: str | None = None
    delivery_strategy: str | None = None
    milestones: Milestones | None = None


class EngineeringContractProjection(Contract):
    """已冻结的统一工程契约投影，内容摘要覆盖定义全文。"""

    schema_version: Literal["1.0"]
    content_hash: Sha256Hex
    definition: EngineeringContract


class EngineeringModule(Contract):
    id: Identifier
    name: str
    kind: Literal["WORK_PACKAGE", "DESIGN_MODULE"]
    objective: str | None
    design_module_ids: list[Identifier]
    requirement_ids: list[Identifier]
    task_ids: list[Identifier]
    inputs: list[OutputRef] = Field(default_factory=list)
    outputs: list[Deliverable] = Field(default_factory=list)
    interfaces: list[str] = Field(default_factory=list)
    local_constraints: list[str] = Field(default_factory=list)


class WorkPackageArtifact(Contract):
    package_id: Identifier
    output_id: Identifier
    task_id: Identifier
    deliverable_id: Identifier


class GraphProjection(Contract):
    content_hash: Sha256Hex
    definition: WorkflowDefinition


class ProjectionIssue(Contract):
    code: str
    path: str
    message: str


class RuntimeProjection(Contract):
    flow_id: Identifier
    name: str
    status: Literal["PROJECTED", "UNDECLARED", "INVALID"]
    workflow: GraphProjection | None
    issues: list[ProjectionIssue] = Field(default_factory=list)


class TaskCapability(Contract):
    task_id: Identifier
    capability: Literal["engineering.implementation", "engineering.design", "engineering.review",
                        "engineering.verification", "engineering.integration", "engineering.documentation",
                        "engineering.packaging", "engineering.release", "engineering.task"]


class RuntimeCapability(Contract):
    flow_id: Identifier
    node_id: Identifier
    capability: Literal["runtime.model", "runtime.tool", "runtime.agent", "runtime.knowledge",
                        "runtime.code", "runtime.http", "runtime.human"]
    resource_ref: Identifier | None


class CapabilityRequirements(Contract):
    engineering: list[TaskCapability]
    runtime: list[RuntimeCapability]


class PackageLayer(Contract):
    id: Literal["structure", "engineering_semantics", "engineering_contract", "delivery"]
    status: Literal["passed", "warnings", "pending", "blocked"]
    issues: list[dict[str, JsonValue]]


class PackageValidation(Contract):
    version: Literal["planning-validation-1"]
    layers: list[PackageLayer]


class EngineeringPlanContent(Contract):
    schema_version: Literal["1.0"]
    project_id: UUID
    source_spec: SourceSpec
    frozen_plan: FrozenPlanIdentity
    blueprint: ImplementationBlueprint
    engineering_contract: EngineeringContractProjection | None = None
    modules: list[EngineeringModule]
    tasks: list[Task]
    derivation: PlanDerivation
    planning_constraints: list[str]
    implementation_constraints: dict[Identifier, list[str]]
    work_package_artifacts: list[WorkPackageArtifact]
    engineering_workflow: GraphProjection | None
    runtime_workflows: list[RuntimeProjection]
    runtime_design_issues: list[ProjectionIssue]
    capability_requirements: CapabilityRequirements
    validation: PackageValidation
    confirmed_assumption_ids: list[Identifier]


class PackageHandoff(Contract):
    status: Literal["PREVIEW_ONLY", "BLOCKED", "AWAITING_EXECUTION_BINDING"]
    reasons: list[Literal["TEST_PLAN", "STALE_SPEC", "SUPERSEDED_PLAN", "ARCHIVED_PROJECT", "VALIDATION_BLOCKED"]]
    registered: bool
    execution_ready: Literal[False] = False
    execution_binding: None = None
    execution_preparation_path: str


class EngineeringPlanPackage(Contract):
    package_hash: Sha256Hex
    content: EngineeringPlanContent
    handoff: PackageHandoff


class RegisterPackage(Contract):
    expected_package_hash: Sha256Hex
