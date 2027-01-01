"""根据冻结工程契约生成跨模块接口契约测试并由宿主执行。

接口契约（export_contracts）只有名称没有验证就会退化成文档。这里在组装完成后
生成独立的 unittest 文件，静态解析每个工作包交付的 Python 文件，验证：

- 声明的导出符号确实存在于所属工作包，且只定义一次；
- 函数导出符号的参数名与顺序符合冻结契约；
- 导出符号在全部工作包之间全局唯一。

生成的文件进入组装归档与冷启动复验，失败证据直接进入返工闭环。
"""

from __future__ import annotations

from pathlib import Path
import re

from .assembly_verify import _execute, registered_interpreter

TEST_FILE = "verification/test_module_contracts.py"
CONTRACT_TEST_TIMEOUT = 60
_TEST_PATTERN = "test_module_contracts.py"


def _definition(projection):
    if isinstance(projection, dict) and isinstance(projection.get("definition"), dict):
        return projection["definition"]
    return projection if isinstance(projection, dict) else {}


def specification(projection, package_files):
    """把工程契约与各工作包实际交付文件压成稳定的测试规格。"""
    definition = _definition(projection)
    interfaces = {item.get("package_id"): item for item in definition.get("module_interfaces") or ()
                  if isinstance(item, dict) and isinstance(item.get("package_id"), str)}
    specs = []
    for package_id in sorted(package_files):
        files = sorted({path.replace("\\", "/") for path in package_files[package_id]
                        if isinstance(path, str) and path.casefold().endswith(".py")})
        item = interfaces.get(package_id)
        if not files or not isinstance(item, dict):
            continue
        contracts = {contract.get("name"): contract for contract in item.get("export_contracts") or ()
                     if isinstance(contract, dict) and isinstance(contract.get("name"), str)}
        exports = []
        for name in item.get("exports") or ():
            if not isinstance(name, str):
                continue
            contract = contracts.get(name) or {}
            parameters = [field.get("name") for field in contract.get("parameters") or ()
                          if isinstance(field, dict) and isinstance(field.get("name"), str)]
            exports.append({"name": name, "kind": contract.get("kind", "function"), "parameters": parameters})
        if exports:
            specs.append({"package": package_id, "files": files, "exports": exports})
    return specs


def render(specs, content_hash=""):
    """生成确定性契约测试源码；规格以 Python 字面量嵌入，避免运行期依赖契约服务。"""
    return f'''"""Auto-generated module interface contract tests. Do not edit by hand."""
# contract_hash: {content_hash}
import ast
from pathlib import Path
import unittest

SPEC = {specs!r}


def _declarations(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"), filename=path)
    found = {{}}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[node.name] = ("function", [argument.arg for argument in node.args.args])
        elif isinstance(node, ast.ClassDef):
            found[node.name] = ("class", [])
    return found


class ModuleInterfaceContractTests(unittest.TestCase):
    def test_module_files_exist(self):
        for item in SPEC:
            for path in item["files"]:
                self.assertTrue(Path(path).is_file(), f"模块 {{item['package']}} 的输出文件不存在：{{path}}")

    def test_exported_symbols_exist_once_in_owning_module(self):
        declarations = {{}}
        for item in SPEC:
            merged = {{}}
            for path in item["files"]:
                for name, info in _declarations(path).items():
                    merged.setdefault(name, []).append((path, info))
            declarations[item["package"]] = merged
        for item in SPEC:
            for export in item["exports"]:
                if export["kind"] == "module":
                    continue
                entries = declarations[item["package"]].get(export["name"], [])
                self.assertEqual(
                    len(entries), 1,
                    f"模块 {{item['package']}} 的导出符号 {{export['name']}} 必须在所属文件中定义且只能定义一次，"
                    f"实际定义 {{len(entries)}} 处")
                actual_kind, parameters = entries[0][1]
                if export["kind"] == "function":
                    self.assertEqual(actual_kind, "function",
                                     f"模块 {{item['package']}} 的导出符号 {{export['name']}} 必须是函数")
                    expected = export["parameters"]
                    if expected:
                        self.assertEqual(
                            parameters[:len(expected)], expected,
                            f"模块 {{item['package']}} 的导出函数 {{export['name']}} 参数名/顺序必须符合契约："
                            f"期望 {{expected}}，实际 {{parameters}}")
                elif export["kind"] == "class":
                    self.assertEqual(actual_kind, "class",
                                     f"模块 {{item['package']}} 的导出符号 {{export['name']}} 必须是类")

    def test_exported_symbols_are_globally_unique(self):
        owners = {{}}
        for item in SPEC:
            for export in item["exports"]:
                if export["kind"] == "module":
                    continue
                name = export["name"]
                self.assertNotIn(name, owners,
                                 f"导出符号 {{name}} 同时由工作包 {{owners.get(name)}} 与 {{item['package']}} 声明")
                owners[name] = item["package"]


if __name__ == "__main__":
    unittest.main()
'''


def _split_inputs(root, binding):
    projection, package_files = None, {}
    if not isinstance(binding, dict):
        return None, {}
    ir = binding.get("ir") if isinstance(binding.get("ir"), dict) else {}
    for node in ir.get("nodes") or ():
        if not isinstance(node, dict):
            continue
        context = node.get("task_context")
        if not isinstance(context, dict):
            continue
        if projection is None and isinstance(context.get("engineering_contract"), dict):
            projection = context["engineering_contract"]
        package_id = context.get("package_id")
        if not isinstance(package_id, str):
            continue
        for port in node.get("output_ports") or ():
            if not isinstance(port, dict) or not isinstance(port.get("target_path"), str):
                continue
            path = port["target_path"].replace("\\", "/")
            if (not path.casefold().endswith(".py") or path.startswith("/") or ".." in path.split("/")
                    or not (root / path).is_file()):
                continue
            package_files.setdefault(package_id, []).append(path)
    return projection, package_files


def generate(root, projection, package_files):
    """生成契约测试文件并返回相对路径；没有可验证规格时返回 None。"""
    specs = specification(projection, package_files)
    if not specs:
        return None
    definition = _definition(projection)
    try:
        from backend.planning.se_contracts import sha256_hex
        content_hash = sha256_hex(definition)
    except Exception:
        content_hash = ""
    target = root / TEST_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(specs, content_hash), encoding="utf-8")
    return TEST_FILE


def verify_sources(root, projection, package_files):
    """在已有文件目录上生成并执行契约测试；供交付构建与绑定验证复用。"""
    root = Path(root)
    relative = generate(root, projection, package_files)
    if relative is None:
        return [], None
    outcome = _execute(root, [str(registered_interpreter()), "-m", "unittest", "discover", "-s", "verification",
                              "-p", _TEST_PATTERN], CONTRACT_TEST_TIMEOUT)
    return [{"case_id": "contract:module", **outcome}], relative


def _package_nodes(binding):
    nodes = {}
    if not isinstance(binding, dict):
        return nodes
    ir = binding.get("ir") if isinstance(binding.get("ir"), dict) else {}
    for node in ir.get("nodes") or ():
        if not isinstance(node, dict):
            continue
        context = node.get("task_context") if isinstance(node.get("task_context"), dict) else {}
        package_id = context.get("package_id")
        if isinstance(package_id, str) and isinstance(node.get("node_id"), str):
            nodes.setdefault(package_id, set()).add(node["node_id"])
    return nodes


def verify(root, binding):
    """生成并运行契约测试；返回(检查结果列表, 归档相对路径或 None)。"""
    root = Path(root)
    projection, package_files = _split_inputs(root, binding)
    if not projection:
        return [], None
    specs = specification(projection, package_files)
    checks, relative = verify_sources(root, projection, package_files)
    if checks and checks[0].get("status") == "FAIL":
        output = (checks[0].get("stderr_tail") or "") + (checks[0].get("stdout_tail") or "")
        known = {item["package"] for item in specs}
        packages = sorted({name for name in re.findall(r"(?:模块|工作包)\s+([A-Za-z][A-Za-z0-9_-]*)", output)
                           if name in known})
        mapping = _package_nodes(binding)
        nodes = sorted({node for package in packages for node in mapping.get(package, ())})
        if nodes:
            checks[0]["node_ids"] = nodes
    return checks, relative
