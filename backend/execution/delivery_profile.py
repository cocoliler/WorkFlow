"""登记的 Python Web 构建配置和冻结验收数据。"""
import re
import sys
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from backend.discussions.errors import ApiError
from backend.initial_drafts.delivery import delivery_values
from backend.planning.se_contracts.base import Identifier
from backend.platform.contracts import Contract
from .compiler import dump, invalid_graph
from . import frontend_e2e
from .frontend_project import FRONTEND_SOURCE_BYTES, is_companion_path

PROFILE_ID = "python-web/v1"
CHECK_TOOL = "python.web.test"
BUILD_TOOL = "python.web.build"
HTTP_CHECK_TOOL = "python.web.http"
REPRODUCE = ["python app.pyz --check verification-cases.json", "python app.pyz --serve --port 8765"]
SAFE_MODULE = re.compile(r"[a-z][a-z0-9_]{0,26}\.py\Z")
SAFE_E2E = re.compile(r"[a-z0-9_][a-z0-9_-]{0,40}(?:/[a-z0-9_][a-z0-9_-]{0,40})*\.e2e\.json\Z")


class CheckStep(Contract):
    request: dict[str, JsonValue] = Field(min_length=1, max_length=24)
    expected: JsonValue


class CheckCase(Contract):
    id: Identifier
    requirement_ids: list[Identifier] = Field(min_length=1, max_length=32)
    steps: list[CheckStep] = Field(min_length=1, max_length=8)


class DeliveryDefinition(Contract):
    profile: Literal["python-web/v1"]
    check_node_id: Identifier
    build_node_id: Identifier
    sources: dict[Identifier, str] = Field(min_length=1, max_length=8)
    cases: list[CheckCase] = Field(min_length=1, max_length=16)
    source_baselines: dict[str, str] | None = Field(default=None, max_length=8)

    @model_validator(mode="after")
    def validate_profile(self):
        filenames = self.sources.values()
        if "verification" in self.sources or "logic.py" not in filenames or any(
            not (name == "frontend.html" or is_companion_path(name) or SAFE_E2E.fullmatch(name) or (
                SAFE_MODULE.fullmatch(name) and name.split(".")[0] not in {"con", "prn", "aux", "nul"}
                and not re.fullmatch(r"(?:com|lpt)[0-9]\.py", name)))
            for name in filenames
        ):
            raise ValueError("源码映射只允许 Python 文件名、frontend.html、frontend/** 伴随文件及 *.e2e.json，需包含 logic.py")
        for name in filenames:
            if is_companion_path(name) and "frontend.html" not in filenames:
                raise ValueError("交付前端伴随文件时必须同时包含 frontend.html")
        if self.source_baselines and (set(self.source_baselines) - set(filenames)
                or any(not 0 < len(text.encode("utf-8")) <= (
                    frontend_e2e.MAX_SPEC_BYTES if frontend_e2e.is_spec_path(name) else
                    FRONTEND_SOURCE_BYTES if is_companion_path(name) or name == "frontend.html" else 16_384)
                       for name, text in self.source_baselines.items())):
            raise ValueError("源码基线必须对应交付文件，且符合单文件产物大小上限")
        if len(set(filenames)) != len(filenames):
            raise ValueError("交付源文件名必须唯一")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("验收用例编号必须唯一")
        if len(dump(self.model_dump()).encode("utf-8")) > 28_000:
            raise ValueError("构建与验收配置超出限制")
        return self


def configure(ir, definition, spec, *, enabled, mode, check):
    if not enabled or sys.implementation.name != "cpython" or sys.version_info < (3, 11):
        raise ApiError("DELIVERY_BUILD_UNAVAILABLE", "本机未启用受控 Python Web 构建", status=409)
    if mode != "DEEPSEEK" or check["kind"] != "python":
        raise ApiError("DELIVERY_BUILD_MODE", "软件构建需要真实模型模式和 Python 源码校验", status=422)
    signed = delivery_values("；".join(spec["delivery_requirements"]))
    runtime = delivery_values("；".join(spec["technical_constraints"] + spec["development_constraints"]))
    allowed = {"environment": r"离线(?:运行|使用)?|本机(?:离线)?|本地(?:离线)?|无需联网|断网可用",
               "stack": r"Python(?: 3(?:\.\d+)?)?(?: 标准库)?",
               "build": r"(?:Python(?: Web)? (?:ZIP|pyz)|Python 标准库|无需安装依赖)"}
    if any(key in runtime and not re.fullmatch(pattern, str(runtime[key]), re.I) for key, pattern in allowed.items()):
        raise ApiError("DELIVERY_TARGET_UNSUPPORTED", "签收规格的环境、技术栈或构建约束与已登记配置不符",
                       status=422)
    if (str(signed.get("platform", "")).casefold() not in {"web", "网页"}
            or not re.fullmatch(r"可部署(?:的)?\s*(?:Web|网页)\s*应用", str(signed.get("artifact", "")), re.I)):
        raise ApiError("DELIVERY_TARGET_UNSUPPORTED", "签收规格的目标平台及交付形式与 Python Web 构建不符",
                       status=422)
    ids = {row["id"] for row in spec["requirements"]}
    required = {row["id"] for row in spec["requirements"] if row["priority"] == "must"}
    covered = {key for case in definition.cases for key in case.requirement_ids}
    if covered - ids or required - covered:
        raise ApiError("DELIVERY_TEST_COVERAGE", "验收用例须引用签收需求并覆盖全部必需需求", status=422)

    nodes = {node["node_id"]: node for node in ir["nodes"]}
    check_node, build = definition.check_node_id, definition.build_node_id
    if nodes.get(check_node, {}).get("kind") != "tool" or nodes.get(build, {}).get("kind") != "build":
        raise invalid_graph("交付必须指定已声明的测试节点和构建节点")
    bindings = ir["data_bindings"]
    aligned = []
    for node_id in (check_node, build):
        incoming = {binding["to_port"]: (binding.get("from_node"), binding.get("from_port"))
                    for binding in bindings if binding["to_node"] == node_id}
        if node_id == build and incoming.pop("verification", None) != (check_node, "report"):
            raise invalid_graph("正式构建必须绑定注册测试输出的报告")
        if incoming.keys() != definition.sources.keys() or any(
            nodes.get(producer, {}).get("kind") != "agent" for producer, _ in incoming.values()
        ):
            raise invalid_graph("测试与构建节点须绑定配置中的所有 Agent 源码端口")
        aligned.append(incoming)
    if aligned[0] != aligned[1]:
        raise invalid_graph("测试与构建必须消费同一批已验证源码")
    if len(set(aligned[0].values())) != len(aligned[0]):
        raise invalid_graph("每个源文件端口须引用不同的 Agent 产物")
    contract_projection = next(
        (node.get("task_context", {}).get("engineering_contract") for node in ir["nodes"]
         if isinstance(node.get("task_context"), dict)
         and isinstance(node["task_context"].get("engineering_contract"), dict)), None)
    package_files = {}
    if isinstance(contract_projection, dict):
        for port, name in definition.sources.items():
            if not name.endswith(".py") or port not in aligned[0]:
                continue
            producer, _ = aligned[0][port]
            package_id = (nodes.get(producer, {}).get("task_context") or {}).get("package_id")
            if isinstance(package_id, str):
                package_files.setdefault(package_id, []).append(name)
    frontend_nodes = {aligned[0][port][0] for port, name in definition.sources.items()
                      if name == "frontend.html"}
    for node_id in frontend_nodes:
        mapped_ports = {port for port, (producer, _) in aligned[0].items() if producer == node_id}
        outputs = {port["id"] for port in nodes[node_id].get("output_ports") or ()}
        if mapped_ports != outputs or any(
                not (definition.sources[port] == "frontend.html" or is_companion_path(definition.sources[port]))
                for port in mapped_ports):
            raise invalid_graph("前端节点须独立提交 frontend.html 及其 frontend/** 伴随文件，不能混入其他源码")
    for port, name in definition.sources.items():
        if is_companion_path(name) and aligned[0][port][0] not in frontend_nodes:
            raise invalid_graph("前端伴随文件必须与 frontend.html 由同一前端节点交付")
    result = {**definition.model_dump(mode="json", exclude_none=True),
              "runtime": f"CPython {sys.version_info.major}.{sys.version_info.minor}"}
    if isinstance(contract_projection, dict) and package_files:
        result["interface_contract"] = {"projection": contract_projection,
                                        "package_files": {key: sorted(set(value))
                                                          for key, value in package_files.items()}}
    capabilities = set()
    for node in ir["nodes"]:
        context = node.get("task_context") if isinstance(node.get("task_context"), dict) else {}
        ui_design = context.get("ui_design") if isinstance(context.get("ui_design"), dict) else {}
        capabilities.update(item.get("id") for item in ui_design.get("capabilities") or ()
                            if isinstance(item, dict) and isinstance(item.get("id"), str))
    if capabilities:
        result["ui_capabilities"] = sorted(capabilities)
    return result
