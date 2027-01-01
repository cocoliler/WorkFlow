"""执行节点的冻结工程契约静态检查。

宿主在节点提交候选时检查本地产物是否违反统一契约（例如重复建表、重复定义
其他模块导出的业务符号、时间格式不一致），把问题直接返回给节点修复，而不
是等到组装后才发现跨模块口径冲突。
"""

from __future__ import annotations

import ast
import re

_CREATE_TABLE = re.compile(
    r"CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+[`\"\[]?([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_FORMAT_CALLS = {"strftime", "strptime"}
#: 会绕过参数绑定并隐式提交当前事务的调用：在共享事务里调用会让外层事务提前提交、破坏原子性。
_TRANSACTION_SCRIPT_CALLS = {"executescript"}


def _definition(projection):
    if isinstance(projection, dict) and isinstance(projection.get("definition"), dict):
        return projection["definition"]
    return projection if isinstance(projection, dict) else {}


def _python_tree(content):
    try:
        return ast.parse(content)
    except (SyntaxError, ValueError, RecursionError):
        return None


def _violations(content, check_kind, projection, package_id):
    definition = _definition(projection)
    issues, seen = [], set()

    def add(code, message):
        key = (code, message)
        if key not in seen:
            seen.add(key)
            issues.append({"code": code, "message": message})

    tree = _python_tree(content) if check_kind == "python" else None
    # 0) 事务边界：executescript 会隐式提交当前事务；共享连接上调用会让外层事务提前提交，
    # 使归属模块的提交/回滚失效。无论契约是否已冻结，都必须在节点提交时拦截。
    if tree is not None:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else func.id if isinstance(func, ast.Name) else None)
            if name in _TRANSACTION_SCRIPT_CALLS:
                add("CONTRACT_TRANSACTION_SCRIPT",
                    f"调用 {name} 会隐式提交当前数据库事务并破坏外层事务原子性；"
                    "模块内必须使用参数化的 execute/executemany，事务边界由数据表归属模块统一管理")
    if not definition:
        return issues
    # 1) 数据库归属：任何模块都不能重新创建其他模块拥有的表，也不能创建契约外的新表。
    models = definition.get("data_models") or []
    owners = {}
    for model in models:
        if isinstance(model, dict) and isinstance(model.get("name"), str):
            owners[model["name"].casefold()] = model.get("owner_package")
    if owners:
        if tree is not None:
            texts = [node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        else:
            texts = [content]
        for text in texts:
            for match in _CREATE_TABLE.finditer(text):
                table = match.group(1).casefold()
                owner = owners.get(table)
                if owner is None:
                    add("CONTRACT_TABLE_UNREGISTERED",
                        f"表 {match.group(1)} 未在冻结工程契约中登记，必须由契约声明的归属模块统一建表")
                elif owner != package_id:
                    add("CONTRACT_TABLE_OWNERSHIP",
                        f"表 {match.group(1)} 由模块 {owner} 定义，当前模块 {package_id} 必须复用该模块，不能重复建表")

    # 2) 模块接口复用：其他模块导出的业务符号不能在当前模块重新定义一份。
    if tree is not None:
        interfaces = definition.get("module_interfaces") or []
        foreign = {}
        for item in interfaces:
            if not isinstance(item, dict) or item.get("package_id") == package_id:
                continue
            for symbol in item.get("exports") or ():
                if isinstance(symbol, str):
                    foreign[symbol] = item.get("package_id")
        if foreign:
            declared = [node.name for node in tree.body
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            for name in dict.fromkeys(declared):
                if name in foreign:
                    add("CONTRACT_INTERFACE_DUPLICATE",
                        f"符号 {name} 由模块 {foreign[name]} 导出，当前模块 {package_id} 必须导入复用而不是重复实现")

        # 2b) 本模块导出的函数必须遵守 export_contracts 声明的参数名与顺序。
        own = next((item for item in interfaces
                    if isinstance(item, dict) and item.get("package_id") == package_id), {})
        declarations = {node.name: node for node in tree.body
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        for contract in own.get("export_contracts") or ():
            if not isinstance(contract, dict) or not isinstance(contract.get("name"), str):
                continue
            node = declarations.get(contract["name"])
            if node is None:
                continue
            kind = contract.get("kind", "function")
            if kind == "module":
                continue
            if kind == "function" and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add("CONTRACT_INTERFACE_SIGNATURE",
                    f"模块 {package_id} 的导出符号 {contract['name']} 在契约中声明为函数，但实现不是函数")
                continue
            if kind == "class" and not isinstance(node, ast.ClassDef):
                add("CONTRACT_INTERFACE_SIGNATURE",
                    f"模块 {package_id} 的导出符号 {contract['name']} 在契约中声明为类，但实现不是类")
                continue
            if kind == "function":
                expected = [field["name"] for field in contract.get("parameters") or ()
                            if isinstance(field, dict) and isinstance(field.get("name"), str)]
                actual = [argument.arg for argument in node.args.args]
                if expected and actual[:len(expected)] != expected:
                    add("CONTRACT_INTERFACE_SIGNATURE",
                        f"模块 {package_id} 的导出函数 {contract['name']} 参数名必须与接口契约一致："
                        f"期望 {expected}，实际 {actual}")

    # 3) 时间格式统一：代码里的 strftime/strptime 必须使用契约声明的格式。
    expected_format = ((definition.get("conventions") or {}).get("datetime_format")
                       if isinstance(definition.get("conventions"), dict) else None)
    if tree is not None and isinstance(expected_format, str) and expected_format:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None)
            if name not in _FORMAT_CALLS or not node.args:
                continue
            first = node.args[0]
            if (isinstance(first, ast.Constant) and isinstance(first.value, str)
                    and first.value != expected_format):
                add("CONTRACT_DATETIME_FORMAT",
                    f"{name} 使用了 {first.value!r}，冻结工程契约要求统一使用 {expected_format!r}")
    return issues


def violations(content, check, projection, package_id):
    """返回候选正文违反冻结工程契约的第一条问题；无问题返回 None。"""
    if not projection or check.get("kind") not in {"python", "json"}:
        return None
    issues = _violations(content, check["kind"], projection, package_id)
    return issues[0] if issues else None


def all_violations(content, check, projection, package_id):
    if not projection or check.get("kind") not in {"python", "json"}:
        return []
    return _violations(content, check["kind"], projection, package_id)
