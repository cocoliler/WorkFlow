"""分阶段 PM 中间产物。最终任务仍使用共享 TaskProposal。"""

from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import Field

from backend.planning.se_contracts import TaskProposal, canonical_json, sha256_hex
from backend.planning.se_contracts.base import BodyText, Identifier, ShortText, StrictModel
from backend.planning.se_contracts.tasks import Deliverable

MAX_PACKAGES = 12
MAX_PACKAGE_TASKS = 18
MAX_CONTRACT_BYTES = 16_000
CONTRACT_SCHEMA_VERSION = "1.0"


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
        if self.blocking_questions:
            if self.packages or self.milestones:
                raise StageIssue("需要补充信息时，暂不提交骨架工作包和里程碑")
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


class ContractConventions(StrictModel):
    """跨模块统一的时间与格式约定；datetime_format 使用 Python strftime 语法。"""

    datetime_format: ShortText
    timezone: ShortText
    notes: list[ShortText] = Field(default_factory=list, max_length=12)


class DataField(StrictModel):
    name: Identifier
    type: ShortText
    description: ShortText


class DataModel(StrictModel):
    """统一数据库表/实体；owner_package 是唯一允许建表和写该表的模块。"""

    name: Identifier
    owner_package: Identifier
    description: ShortText
    fields: list[DataField] = Field(min_length=1, max_length=20)


class ApiEndpoint(StrictModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: ShortText
    owner_package: Identifier
    description: ShortText
    request_fields: list[ShortText] = Field(default_factory=list, max_length=20)
    response_fields: list[ShortText] = Field(default_factory=list, max_length=20)


class StatusEnum(StrictModel):
    name: Identifier
    owner_package: Identifier
    description: ShortText
    values: list[ShortText] = Field(min_length=1, max_length=16)


class ModuleInterface(StrictModel):
    package_id: Identifier
    responsibility: ShortText
    exports: list[Identifier] = Field(min_length=1, max_length=20)
    depends_on: list[Identifier] = Field(default_factory=list, max_length=12)


class EngineeringContract(StrictModel):
    """需求签收后、任务规划前冻结的统一工程契约。

    所有工作包与执行节点都必须以此为唯一数据/接口/状态/时间口径，不能再各自
    定义表结构、状态值或重复实现其他模块的业务逻辑。
    """

    schema_version: Literal["1.0"] = CONTRACT_SCHEMA_VERSION
    architecture: BodyText
    conventions: ContractConventions
    data_models: list[DataModel] = Field(default_factory=list, max_length=24)
    api_endpoints: list[ApiEndpoint] = Field(default_factory=list, max_length=32)
    status_enums: list[StatusEnum] = Field(default_factory=list, max_length=16)
    module_interfaces: list[ModuleInterface] = Field(min_length=1, max_length=12)

    def check(self, packages):
        """包集合为工作包 ID -> WorkPackage/含 inputs 的映射/对象。"""
        if not packages:
            raise StageIssue("工程契约必须对应至少一个工作包")
        sizes = len(canonical_json(self.model_dump(mode="json")).encode("utf-8"))
        if sizes > MAX_CONTRACT_BYTES:
            raise StageIssue(f"工程契约过大（{sizes} 字节），请精简到 {MAX_CONTRACT_BYTES} 字节以内")
        inputs = {}
        for package_id, package in packages.items():
            raw = package.get("inputs", []) if isinstance(package, dict) else getattr(package, "inputs", [])
            inputs[package_id] = {item.get("package_id") if isinstance(item, dict) else item.package_id for item in raw}
        interfaces = {item.package_id: item for item in self.module_interfaces}
        if len(interfaces) != len(self.module_interfaces):
            raise StageIssue("module_interfaces 存在重复的工作包")
        if set(interfaces) != set(packages):
            raise StageIssue("module_interfaces 必须恰好覆盖全部工作包")
        for package_id, item in interfaces.items():
            if len(set(item.exports)) != len(item.exports):
                raise StageIssue(f"工作包 {package_id} 的导出符号存在重复")
            if item.package_id in item.depends_on or len(set(item.depends_on)) != len(item.depends_on):
                raise StageIssue(f"工作包 {package_id} 的依赖包含自身或重复项")
            if set(item.depends_on) != inputs[package_id]:
                raise StageIssue(f"工作包 {package_id} 的接口依赖必须与工作包输入依赖一致")
        try:
            tuple(TopologicalSorter({
                item.package_id: set(item.depends_on) for item in self.module_interfaces
            }).static_order())
        except CycleError:
            raise StageIssue("模块接口依赖存在循环") from None

        names = [item.name.casefold() for item in self.data_models]
        if len(names) != len(set(names)):
            raise StageIssue("data_models 表/实体名称重复")
        for item in self.data_models:
            if item.owner_package not in packages:
                raise StageIssue(f"数据模型 {item.name} 引用了未知工作包 {item.owner_package}")
            fields = [field.name.casefold() for field in item.fields]
            if len(fields) != len(set(fields)):
                raise StageIssue(f"数据模型 {item.name} 的字段名重复")

        endpoints = set()
        for item in self.api_endpoints:
            if item.owner_package not in packages:
                raise StageIssue(f"API {item.method} {item.path} 引用了未知工作包 {item.owner_package}")
            if not item.path.startswith("/") or any(char.isspace() for char in item.path):
                raise StageIssue(f"API 路径 {item.path} 必须是以 / 开头且不含空白的路径")
            key = (item.method, item.path.casefold())
            if key in endpoints:
                raise StageIssue(f"API 契约重复声明 {item.method} {item.path}")
            endpoints.add(key)

        enums = [item.name.casefold() for item in self.status_enums]
        if len(enums) != len(set(enums)):
            raise StageIssue("status_enums 名称重复")
        for item in self.status_enums:
            if item.owner_package not in packages:
                raise StageIssue(f"状态枚举 {item.name} 引用了未知工作包 {item.owner_package}")
            values = [value.casefold() for value in item.values]
            if len(values) != len(set(values)):
                raise StageIssue(f"状态枚举 {item.name} 的值重复")

        if "%" not in self.conventions.datetime_format:
            raise StageIssue("conventions.datetime_format 必须使用 Python strftime 格式（包含 % 占位符）")


def contract_projection(contract: EngineeringContract) -> dict:
    """冻结工程契约的公开投影：摘要覆盖定义全文，供计划/包/执行共享。"""
    definition = contract.model_dump(mode="json")
    return {"schema_version": CONTRACT_SCHEMA_VERSION,
            "content_hash": sha256_hex(definition), "definition": definition}


_ARCHITECTURE_PREVIEW_BYTES = 800


def _clip_utf8(value, limit):
    if not isinstance(value, str):
        return value
    data = value.encode("utf-8")
    if len(data) <= limit:
        return value
    return data[:limit].decode("utf-8", errors="ignore") + "…"


def scoped_contract(projection, package_id):
    """把冻结工程契约裁剪为某个工作包提示词可见的视图。

    完整契约仍由宿主保留并在提交时做所有权/接口/时间格式校验；模型每次调用
    只需要知道本包拥有的表与接口、直接上游模块的接口摘要、全局状态枚举和
    全部模块的导出符号（避免重复实现其他模块的业务）。这样既减少每个节点
    重复携带的契约体积，也保留了跨模块共享的工程知识。
    """
    if not isinstance(projection, dict):
        return None
    definition = projection.get("definition") if isinstance(projection.get("definition"), dict) else projection
    if not isinstance(definition, dict):
        return None
    interfaces = [item for item in definition.get("module_interfaces") or () if isinstance(item, dict)]
    own = next((item for item in interfaces if item.get("package_id") == package_id), None)
    upstream = sorted(set(own.get("depends_on") or ())) if own is not None else []

    data_models = []
    for item in definition.get("data_models") or ():
        if not isinstance(item, dict):
            continue
        if item.get("owner_package") == package_id:
            data_models.append(dict(item))
        else:
            data_models.append({
                "name": item.get("name"),
                "owner_package": item.get("owner_package"),
                "fields": [{"name": field.get("name"), "type": field.get("type")}
                           for field in item.get("fields") or () if isinstance(field, dict)],
            })

    endpoints = [dict(item) for item in definition.get("api_endpoints") or () if isinstance(item, dict)]
    enums = [{**item, "description": _clip_utf8(item.get("description", ""), 160)}
             for item in definition.get("status_enums") or () if isinstance(item, dict)]
    modules = []
    for item in interfaces:
        identifier = item.get("package_id")
        if identifier == package_id or identifier in upstream:
            modules.append(dict(item))
        else:
            # 其他模块只保留导出符号：节点必须避免重复定义这些符号，但无需读其职责全文。
            modules.append({"package_id": identifier, "exports": list(item.get("exports") or ())})
    return {
        "schema_version": definition.get("schema_version", CONTRACT_SCHEMA_VERSION),
        "content_hash": projection.get("content_hash"),
        "scope": {
            "package_id": package_id,
            "upstream_packages": upstream,
            "note": "本视图仅列出当前工作包相关的冻结契约项，未列出的职责与实现归对应模块所有。",
        },
        "architecture": _clip_utf8(definition.get("architecture", ""), _ARCHITECTURE_PREVIEW_BYTES),
        "conventions": definition.get("conventions") or {},
        "data_models": data_models,
        "api_endpoints": endpoints,
        "status_enums": enums,
        "module_interfaces": modules,
    }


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
        if self.proposal.is_blocked:
            return
        tasks = {task.task_id: task for task in self.proposal.tasks}
        if not 0 < len(self.proposal.tasks) <= MAX_PACKAGE_TASKS or len(tasks) != len(self.proposal.tasks):
            raise StageIssue("模块任务为空、超出规模或任务 ID 重复")
        allowed = set(package.requirement_ids)
        covered = {rid for task in tasks.values() for rid in task.source_requirement_ids}
        if allowed != covered:
            raise StageIssue("任务必须完整覆盖本工作包的需求，保留原始 ID")
        outputs = {item.output_id for item in self.exports}
        if outputs != {item.id for item in package.outputs} or len(outputs) != len(self.exports):
            raise StageIssue("每个工作包输出必须映射到一项实际任务产物")
        deliverables = {(task.task_id, item.id) for task in tasks.values() for item in task.deliverables}
        if any((item.task_id, item.deliverable_id) not in deliverables for item in self.exports):
            raise StageIssue("工作包输出引用的生产任务或产物不存在")
        imports = {(item.package_id, item.output_id) for item in self.imports}
        slots = {(item.task_id, item.package_id, item.output_id) for item in self.imports}
        if (imports != {(item.package_id, item.output_id) for item in package.inputs}
                or len(slots) != len(self.imports) or any(item.task_id not in tasks for item in self.imports)):
            raise StageIssue("每项上游产物必须绑定到有效的消费任务且不能重复")
        if any(key not in tasks or len(values) > 12 for key, values in self.implementation_constraints.items()):
            raise StageIssue("实施约束必须引用本模块任务，每个任务最多 12 项")


def qualified_id(package_id, local_id):
    digest = sha256_hex([package_id, local_id])[:18]
    return f"{local_id[:43]}-{digest}"
