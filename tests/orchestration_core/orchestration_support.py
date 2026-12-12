"""SE-lib orchestration test fixtures."""

from __future__ import annotations

from pathlib import Path
from backend.planning.se_contracts import TaskProposal
from backend.planning.se_contracts.workflow import PlanDerivation

from backend.planning.se_contracts import (  # noqa: E402  (路径引导之后再导入)
    AssumptionImpact,
    DesignSpecContent,
    Requirement,
    RequirementKind,
    RequirementPriority,
    Task,
    TaskPriority,
)
from backend.planning.se_contracts.planning import PlanningPolicy, StageEdge  # noqa: E402
from backend.planning.se_contracts.tasks import (  # noqa: E402
    Deliverable,
    SpecInput,
    TaskAssumption,
    TaskInput,
)


def requirement(
    requirement_id: str,
    priority: RequirementPriority = RequirementPriority.MUST,
) -> Requirement:
    return Requirement(
        id=requirement_id,
        kind=RequirementKind.FUNCTIONAL,
        text=f"实现 {requirement_id}",
        priority=priority,
        acceptance_criteria=[f"{requirement_id} 可被观察验收"],
    )


def spec(*requirements: str | Requirement) -> DesignSpecContent:
    items = [requirement(item) if isinstance(item, str) else item for item in requirements]
    return DesignSpecContent(
        schema_version="1.0",
        product_name="编排测试产品",
        background="仅用于编排单元测试的最小规格。",
        goals=["验证确定性编排"],
        target_users=["开发者"],
        requirements=items or [requirement("R-01")],
        technical_constraints=[],
        development_constraints=[],
        delivery_requirements=["可运行原型"],
        acceptance_criteria=["流程可演示"],
        supplemental_text="",
        confirmed_assumptions=[],
    )


def task(
    task_id: str,
    *,
    stage: str = "build",
    category: str = "build",
    role: str = "developer",
    dependencies: tuple[str, ...] = (),
    requirements: tuple[str, ...] = (),
    deliverables: list[Deliverable] | None = None,
    inputs: tuple[SpecInput | TaskInput, ...] = (),
    assumptions: tuple[TaskAssumption, ...] = (),
    name: str | None = None,
    rationale: str = "依据规格安排",
) -> Task:
    return Task(
        task_id=task_id,
        name=name or f"任务 {task_id}",
        description=f"{task_id} 的描述",
        category=category,
        stage=stage,
        priority=TaskPriority.MEDIUM,
        assigned_role=role,
        dependencies=list(dependencies),
        inputs=list(inputs),
        deliverables=(
            list(deliverables)
            if deliverables is not None
            else [Deliverable(id=f"D-{task_id}", text=f"{task_id} 的交付")]
        ),
        acceptance_criteria=[f"{task_id} 可验收"],
        source_requirement_ids=list(requirements),
        rationale=rationale,
        assumptions=list(assumptions),
        estimated_effort=None,
    )


def unvalidated(task_object: Task, **overrides: object) -> Task:
    """绕过契约校验构造非法 fixture（如重复依赖），用于验证引擎的防御性检查。"""
    return task_object.model_copy(update=overrides)


def task_input(task_id: str, deliverable_id: str) -> TaskInput:
    return TaskInput(kind="task", task_id=task_id, deliverable_id=deliverable_id)


def spec_input(requirement_id: str) -> SpecInput:
    return SpecInput(kind="spec", requirement_id=requirement_id)


def assumption(
    assumption_id: str,
    *,
    impact: AssumptionImpact = AssumptionImpact.LOW,
    text: str | None = None,
) -> TaskAssumption:
    return TaskAssumption(
        id=assumption_id,
        text=text or f"假设 {assumption_id}",
        impact=impact,
    )


def policy(
    *,
    stages: list[str] | None = None,
    roles: list[str] | None = None,
    categories: list[str] | None = None,
    stage_edges: list[StageEdge] | None = None,
    required: tuple[str, ...] = (),
) -> PlanningPolicy:
    return PlanningPolicy(
        schema_version="1.0",
        rules_version="1.0",
        allowed_stages=stages,
        allowed_roles=roles,
        allowed_categories=categories,
        allowed_stage_edges=stage_edges,
        required_categories=list(required),
    )


def stage_edge(from_stage: str, to_stage: str) -> StageEdge:
    return StageEdge.model_validate({"from": from_stage, "to": to_stage})


__all__ = [
    "assumption",
    "policy",
    "requirement",
    "spec",
    "spec_input",
    "stage_edge",
    "task",
    "task_input",
    "unvalidated",
]

def sample_design_spec():
    return DesignSpecContent.model_validate_json((Path(__file__).parents[1] / "pm_core/examples/design-spec.json").read_text(encoding="utf-8"))


def sample_tasks():
    return TaskProposal.model_validate_json((Path(__file__).parents[1] / "pm_core/examples/task-proposal.json").read_text(encoding="utf-8")).tasks


def sample_derivation():
    return PlanDerivation.model_validate_json(Path(__file__).with_name("plan-derivation.json").read_text(encoding="utf-8"))
