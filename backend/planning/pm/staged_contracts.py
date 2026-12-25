"""分阶段 PM 中间产物。最终任务仍使用共享 TaskProposal。"""

from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import Field

from backend.planning.se_contracts import TaskProposal, sha256_hex
from backend.planning.se_contracts.base import BodyText, Identifier, ShortText, StrictModel
from backend.planning.se_contracts.tasks import Deliverable

MAX_PACKAGES = 12
MAX_PACKAGE_TASKS = 18


class StageIssue(ValueError):
    """可安全返回给模型的本地诊断。"""


class OutputRef(StrictModel):
    package_id: Identifier
    output_id: Identifier


class WorkPackage(StrictModel):
    id: Identifier
    name: ShortText
    objective: BodyText
    design_module_ids: list[Identifier] = Field(default_factory=list, max_length=40)
    requirement_ids: list[Identifier] = Field(max_length=200)
    inputs: list[OutputRef] = Field(default_factory=list, max_length=24)
    outputs: list[Deliverable] = Field(min_length=1, max_length=20)
    interfaces: list[BodyText] = Field(default_factory=list, max_length=20)


class Milestones(StrictModel):
    integration: OutputRef
    verification: OutputRef
    delivery: OutputRef


class Understanding(StrictModel):
    project_kind: Literal["simple_application", "modular_system", "agent_application", "other"]
    summary: BodyText
    risks: list[BodyText] = Field(default_factory=list, max_length=12)


class Blueprint(StrictModel):
    understanding: Understanding
    packages: list[WorkPackage] = Field(max_length=MAX_PACKAGES)
    integration_strategy: BodyText | None = None
    delivery_strategy: BodyText | None = None
    milestones: Milestones | None = None
    blocking_questions: list[BodyText] = Field(default_factory=list, max_length=30)

    def check(self, requirement_ids, design_ids):
        if self.blocking_questions and not (self.packages or self.milestones):
            return
        if not (self.packages and self.milestones and self.integration_strategy and self.delivery_strategy):
            raise StageIssue("骨架必须包含工作包、集成与交付策略及验收里程碑")
        packages = {package.id: package for package in self.packages}
        if len(packages) != len(self.packages) or "blueprint" in packages:
            raise StageIssue("工作包 ID 重复或使用了保留 ID")
        outputs = {(package.id, item.id) for package in self.packages for item in package.outputs}
        if len(outputs) != sum(len(package.outputs) for package in self.packages):
            raise StageIssue("工作包内部产物 ID 重复")
        all_requirements = set()
        for package in self.packages:
            requirements = set(package.requirement_ids)
            designs = set(package.design_module_ids)
            if (requirements - requirement_ids or designs - design_ids
                    or len(requirements) != len(package.requirement_ids) or len(designs) != len(package.design_module_ids)):
                raise StageIssue("工作包包含未知或重复的签收需求或设计模块引用")
            all_requirements.update(requirements)
            inputs = {(item.package_id, item.output_id) for item in package.inputs}
            if (inputs - outputs or any(owner == package.id for owner, _ in inputs)
                    or len(inputs) != len(package.inputs)):
                raise StageIssue("工作包输入必须唯一且引用其他工作包声明的产物")
        if requirement_ids - all_requirements:
            raise StageIssue("骨架没有分配全部签收需求")
        for milestone in (self.milestones.integration, self.milestones.verification, self.milestones.delivery):
            if (milestone.package_id, milestone.output_id) not in outputs:
                raise StageIssue("里程碑无法定位到工作包声明的产物")
        try:
            tuple(TopologicalSorter({
                package.id: {item.package_id for item in package.inputs} for package in self.packages
            }).static_order())
        except CycleError:
            raise StageIssue("工作包产物依赖存在循环") from None


class PackageExport(StrictModel):
    output_id: Identifier
    task_id: Identifier
    deliverable_id: Identifier


class PackageImport(OutputRef):
    task_id: Identifier


class ModulePlan(StrictModel):
    proposal: TaskProposal
    exports: list[PackageExport] = Field(max_length=20)
    imports: list[PackageImport] = Field(default_factory=list, max_length=80)
    implementation_constraints: dict[Identifier, list[BodyText]] = Field(default_factory=dict, max_length=MAX_PACKAGE_TASKS)

    def check(self, package):
        tasks = {task.task_id: task for task in self.proposal.tasks}
        if not 0 < len(self.proposal.tasks) <= MAX_PACKAGE_TASKS or len(tasks) != len(self.proposal.tasks):
            raise StageIssue("模块任务为空、超出规模或任务 ID 重复")
        allowed = set(package.requirement_ids)
        covered = {rid for task in tasks.values() for rid in task.source_requirement_ids}
        if allowed != covered:
            raise StageIssue("任务必须完整覆盖本工作包的需求，保留原始 ID")
        expected_outputs = {item.id for item in package.outputs}
        targets: dict[str, set[tuple[str, str]]] = {}
        for item in self.exports:
            targets.setdefault(item.output_id, set()).add((item.task_id, item.deliverable_id))
        conflicting = {output_id: values for output_id, values in targets.items() if len(values) > 1}
        if conflicting:
            detail = "；".join(
                f"{output_id}：" + "、".join(f"{task_id}/{deliverable_id}" for task_id, deliverable_id in sorted(values)[:5])
                for output_id, values in sorted(conflicting.items())[:3])
            raise StageIssue("同一工作包输出只能映射到一项任务产物，exports 中每个 output_id 只能保留一条映射"
                             f"（冲突：{detail[:400]}）")
        outputs = set(targets)
        if outputs != expected_outputs:
            missing = "、".join(sorted(expected_outputs - outputs)) or "无"
            extra = "、".join(sorted(outputs - expected_outputs)) or "无"
            raise StageIssue(f"exports 的 output_id 必须覆盖本工作包 outputs 且不能多出（缺少：{missing}；多余：{extra}）")
        deliverables = {(task.task_id, item.id) for task in tasks.values() for item in task.deliverables}
        missing_refs = [f"{item.output_id} → {item.task_id}/{item.deliverable_id}"
                        for item in self.exports if (item.task_id, item.deliverable_id) not in deliverables]
        if missing_refs:
            raise StageIssue("exports 引用的任务或产物不存在：" + "；".join(missing_refs[:5]))
        imports = {(item.package_id, item.output_id) for item in self.imports}
        slots = {(item.task_id, item.package_id, item.output_id) for item in self.imports}
        if (imports != {(item.package_id, item.output_id) for item in package.inputs}
                or len(slots) != len(self.imports) or any(item.task_id not in tasks for item in self.imports)):
            raise StageIssue("每项上游产物必须绑定到有效的消费任务且不能重复")
        if any(len(values) > 12 for key, values in self.implementation_constraints.items() if key in tasks):
            raise StageIssue("每个任务的实施约束最多 12 项")


def qualified_id(package_id, local_id):
    digest = sha256_hex([package_id, local_id])[:18]
    return f"{local_id[:43]}-{digest}"
