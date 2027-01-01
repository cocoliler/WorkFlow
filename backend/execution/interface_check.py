"""L2 验收：真实导入模块并核对运行时接口。

L1 的 compileall 只能证明语法正确；模块之间导入断链、导出符号缺失或运行期
签名与冻结契约不一致，只有真正 import 并读取运行期对象才能发现。检测在独立
子进程中执行，模块导入失败、超时或接口不匹配都作为宿主失败证据返回。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import contract_verify
from .assembly_verify import MAX_TAIL, _execute, registered_interpreter

IMPORT_TIMEOUT = 30
_SERVICE_HINTS = ("server.py", "app.py", "web.py", "wsgi.py", "asgi.py")


def _python_paths(entries, *, skip_paths=()):
    skip = {str(item).replace("\\", "/") for item in skip_paths or ()}
    paths = []
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("target_path") or "").replace("\\", "/")
        if not raw.casefold().endswith(".py"):
            continue
        name = raw.rsplit("/", 1)[-1].casefold()
        if "test" in name or raw.casefold().startswith("verification/") or raw in skip:
            continue
        paths.append(raw)
    return sorted(dict.fromkeys(paths))


def _skip_service_entries(paths):
    skipped = []
    for path in paths:
        name = path.rsplit("/", 1)[-1].casefold()
        if name in _SERVICE_HINTS:
            skipped.append(path)
    return skipped


_CHECKER = r'''
import importlib.util
import inspect
import json
import sys
import traceback
from pathlib import Path

root = Path.cwd().resolve()
sys.path.insert(0, str(root))
modules = __MODULES__
specs = __SPECS__
errors = []
loaded = {}

for raw in modules:
    target = (root / raw).resolve()
    try:
        if not target.is_relative_to(root):
            raise ValueError("path escapes workspace")
        name = "fs_import_" + raw.replace("/", "_").replace("\\", "_").replace(".", "_").replace("-", "_")
        spec = importlib.util.spec_from_file_location(name, target)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load module spec")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        loaded[raw] = module
    except BaseException as error:
        errors.append({"code": "IMPORT_FAILED", "file": raw,
                       "message": f"{raw} 无法导入：{type(error).__name__}: {error}",
                       "trace": traceback.format_exc()[-600:]})

for item in specs:
    package = item["package"]
    files = [raw for raw in item["files"] if raw in loaded]
    present = [raw for raw in item["files"] if raw not in loaded]
    if not files:
        if present:
            continue
        errors.append({"code": "INTERFACE_MODULE_MISSING", "package": package,
                       "message": f"模块 {package} 没有可导入的 Python 文件"})
        continue
    for export in item["exports"]:
        name, kind = export["name"], export.get("kind", "function")
        if kind == "module":
            continue
        owners = [raw for raw in files if hasattr(loaded[raw], name)]
        if len(owners) != 1:
            errors.append({"code": "INTERFACE_EXPORT_MISSING" if not owners else "INTERFACE_EXPORT_DUPLICATE",
                           "package": package,
                           "message": (f"模块 {package} 的导出符号 {name} 必须在所属文件中定义且只能定义一次，"
                                       f"实际可导入定义 {len(owners)} 处")})
            continue
        value = getattr(loaded[owners[0]], name)
        if kind == "function":
            if not callable(value):
                errors.append({"code": "INTERFACE_KIND_MISMATCH", "package": package,
                               "message": f"模块 {package} 的导出符号 {name} 必须是可调用函数"})
                continue
            expected = export.get("parameters") or []
            try:
                actual = list(inspect.signature(value).parameters)
            except (TypeError, ValueError):
                continue
            if expected and actual[:len(expected)] != expected:
                errors.append({"code": "INTERFACE_SIGNATURE_MISMATCH", "package": package,
                               "message": (f"模块 {package} 的导出函数 {name} 运行期参数名/顺序必须符合契约："
                                           f"期望 {expected}，实际 {actual}")})
        elif kind == "class" and not isinstance(value, type):
            errors.append({"code": "INTERFACE_KIND_MISMATCH", "package": package,
                           "message": f"模块 {package} 的导出符号 {name} 必须是类"})

print(json.dumps({"errors": errors, "imported": sorted(loaded)}, ensure_ascii=False))
'''


def _contract_specs(root, binding, contract, package_files):
    projection = contract
    if projection is None and isinstance(binding, dict):
        projection, discovered = contract_verify._split_inputs(root, binding)
        package_files = package_files or discovered
    if projection is None:
        return []
    files_map = package_files
    if not files_map:
        files_map = {}
        for node in (binding or {}).get("ir", {}).get("nodes", []) if isinstance(binding, dict) else []:
            if not isinstance(node, dict):
                continue
            context = node.get("task_context") if isinstance(node.get("task_context"), dict) else {}
            package_id = context.get("package_id")
            if not isinstance(package_id, str):
                continue
            for port in node.get("output_ports") or ():
                path = str((port or {}).get("target_path") or "").replace("\\", "/")
                if path.casefold().endswith(".py"):
                    files_map.setdefault(package_id, []).append(path)
    return contract_verify.specification(projection, files_map)


def _failed(case_id, code, message, *, module=None, stdout="", timer=None):
    return {"case_id": case_id, "status": "FAIL", "exit_code": 1, "duration_ms": timer or 0,
            "stdout_tail": (stdout or "")[-MAX_TAIL:], "stderr_tail": (message or code)[-MAX_TAIL:],
            "code": code, **({"module": module} if module else {})}


def check_imports(root, entries, *, binding=None, contract=None, package_files=None, skip_paths=()):
    """返回 L2 导入与运行期接口检查项列表；无 Python 模块时返回空列表。"""
    root = Path(root)
    paths = _python_paths(entries, skip_paths=skip_paths)
    if not paths:
        return []
    specs = _contract_specs(root, binding, contract, package_files)
    # 规格中的文件也只保留实际存在且属于本次组装产物的 Python 文件。
    available = set(paths)
    specs = [{**item, "files": [raw for raw in item["files"] if raw in available]}
             for item in specs]
    specs = [item for item in specs if item["files"]]
    code = _CHECKER.replace("__MODULES__", repr(paths)).replace("__SPECS__", repr(specs))
    outcome = _execute(root, [str(registered_interpreter()), "-c", code], IMPORT_TIMEOUT)
    raw = outcome.get("stdout_tail") or ""
    try:
        data = json.loads(raw)
        errors = data.get("errors") if isinstance(data, dict) else None
    except (ValueError, TypeError):
        errors = None
    if errors is None:
        code_name = "IMPORT_TIMEOUT" if outcome.get("exit_code") is None else "IMPORT_CHECK_PROCESS_FAILED"
        if outcome.get("status") == "PASS":
            detailed = (outcome.get("stderr_tail") or "")[-MAX_TAIL:]
            return [{"case_id": "imports", "status": "PASS", "exit_code": 0,
                     "duration_ms": outcome.get("duration_ms", 0), "stdout_tail": "", "stderr_tail": "",
                     "module": None, "codes": [], **({"detail": detailed} if detailed else {})}]
        return [_failed("imports", code_name,
                        f"模块导入检查异常退出：{outcome.get('stderr_tail') or code_name}",
                        stdout=raw, timer=outcome.get("duration_ms"))]
    if errors:
        first = errors[0]
        summary = "\n".join(f"{item.get('code')}: {item.get('message')}" for item in errors[:8])
        return [_failed("imports", first.get("code") or "IMPORT_FAILED", summary,
                        module=first.get("package"), stdout=json.dumps(data, ensure_ascii=False),
                        timer=outcome.get("duration_ms"))]
    return [{"case_id": "imports", "status": "PASS", "exit_code": 0,
             "duration_ms": outcome.get("duration_ms", 0), "stdout_tail": "", "stderr_tail": "",
             "module": None, "codes": []}]


def check_contract_rules(root, *, contract=None, package_files=None):
    """在组装后的真实源码上复跑工程契约约束（建表归属、模块复用、时间格式）。

    节点提交时已经拦截过一次；组装阶段再核对一遍，避免任何绕过提交检查的产物
    把重复建表、重复实现其他模块符号等问题带进最终交付。
    """
    from . import contract_check

    if not contract:
        return []
    root = Path(root)
    issues = []
    for package_id, files in sorted((package_files or {}).items()):
        for raw in files:
            name = str(raw).replace("\\", "/")
            if not name.casefold().endswith(".py"):
                continue
            path = root / name
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            for issue in contract_check.all_violations(text, {"kind": "python"}, contract, package_id):
                issues.append({**issue, "package": package_id, "file": name})
    if not issues:
        return [{"case_id": "contract:rules", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                 "stdout_tail": "", "stderr_tail": "", "module": None, "codes": []}]
    message = "\n".join(
        f"模块 {item['package']} 的 {item['file']}: {item['code']}: {item['message']}" for item in issues[:8])
    return [{"case_id": "contract:rules", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
             "stdout_tail": json.dumps(issues[:12], ensure_ascii=False),
             "stderr_tail": message[-MAX_TAIL:], "code": issues[0]["code"],
             "module": issues[0].get("package")}]


def service_entry_paths(entries):
    """识别不应在导入检查中直接执行的脚本入口，供 L4 服务启动验收处理。"""
    paths = []
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("target_path") or "").replace("\\", "/")
        if not raw.casefold().endswith(".py"):
            continue
        name = raw.rsplit("/", 1)[-1].casefold()
        if name in _SERVICE_HINTS:
            paths.append(raw)
    return paths
