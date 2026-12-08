"""实际验证并构建登记的 Python Web 制品。"""
import ast
import builtins
from hashlib import sha256
from io import BytesIO
import json
import sys
from pathlib import Path
from tokenize import detect_encoding
from zipfile import ZipFile

from backend.platform.contracts import new_id
from . import delivery_process
from .compiler import digest
from .delivery_profile import BUILD_TOOL, CHECK_TOOL, REPRODUCE
from .real_runtime import _private
from .runtime import ExecutionFailure, _Workspace, _file_name, _json_bytes, prepare_workspace
from .workflow_operations import _read_input, _save, _zip_member

MAX_SOURCE_BYTES = 48 * 1024
ALLOWED = {
    ast.Module, ast.FunctionDef, ast.Lambda, ast.arguments, ast.arg, ast.Expr, ast.Assign, ast.AugAssign, ast.Return,
    ast.If, ast.IfExp, ast.For, ast.Break, ast.Continue, ast.Pass, ast.Raise,
    ast.List, ast.Tuple, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp,
    ast.comprehension, ast.Constant, ast.Subscript, ast.Slice, ast.Name, ast.Load, ast.Store,
    ast.BoolOp, ast.And, ast.Or, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
    ast.In, ast.NotIn, ast.Is, ast.IsNot, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd, ast.BinOp, ast.Add,
    ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Call, ast.keyword, ast.Attribute,
}
BUILTINS = set("""abs all any bool dict enumerate float int isinstance len list max min range reversed round
                 set sorted str sum tuple zip ValueError KeyError TypeError IndexError""".split())
DENIED_NAMES = set(dir(builtins)) - BUILTINS
METHODS = set("""append clear copy count extend get index insert items keys lower pop remove replace reverse
                setdefault sort split startswith endswith strip upper update values join""".split())
CHECK_SCHEMA = "native-python-check/v1"
GUIDANCE = (
    "Implement restricted pure Python functions. All inputs are JSON. "
    "Only top-level functions and optional docstrings, no imports, globals, decorators, defaults, "
    "annotations, dunder or private names, classes, or externally visible side effects. "
    "Use simple conditions, for loops, standard JSON types and common list/dict/string operations. "
    "Keep source succinct. For a single deliverable you can write and submit with one write_and_submit call. "
    "The host runs immutable functional cases; fix the exact test failures without changing their assertions."
)


def profile_fingerprint(enabled):
    source = Path(__file__).with_name("web_entry.py").read_bytes()
    try:
        with delivery_process.registered_interpreter().open("rb") as interpreter:
            executable_sha256 = sha256(interpreter.read()).hexdigest()
    except OSError:
        raise ExecutionFailure("DELIVERY_BUILD_UNAVAILABLE") from None
    return {"enabled": enabled, "entrypoint_sha256": sha256(source).hexdigest(), "executable_sha256": executable_sha256,
            "runtime": sys.implementation.name + " " + ".".join(map(str, sys.version_info[:3]))}


def validate_sources(files):
    """检查只消费 JSON 的逻辑函数，可用的名称和方法受显式白名单约束。"""
    if sum(len(data) for data in files.values()) > MAX_SOURCE_BYTES:
        raise ExecutionFailure("PYTHON_SOURCE_POLICY")
    sources = []
    try:
        for name, data in sorted(files.items()):
            if detect_encoding(BytesIO(data).readline)[0] != "utf-8":
                raise ValueError
            text = data.decode("utf-8")
            tree = compile(data, name, "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
            sources.append((tree, text))
        functions = [fn for tree, _ in sources for fn in tree.body if isinstance(fn, ast.FunctionDef)]
        names = {fn.name for fn in functions}
        if len(names) != len(functions) or not any(
            fn.name == "handle" and len(fn.args.args) == 2 for fn in functions
        ):
            raise ValueError
        for tree, _ in sources:
            if any(not isinstance(item, ast.FunctionDef) and not (
                isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str)
            ) for item in tree.body):
                raise ValueError
        for fn in functions:
            _validate_function(fn, names)
        combined = "\n\n".join(text for _, text in sources)
        bundled = combined.encode("utf-8")
        compile(bundled, "logic.py", "exec", dont_inherit=True)
        return bundled
    except (UnicodeError, SyntaxError, ValueError, TypeError, RecursionError):
        raise ExecutionFailure("PYTHON_SOURCE_POLICY") from None


def _validate_function(fn, names):
    args = fn.args
    if (fn.name.startswith("_") or fn.name in DENIED_NAMES or fn.decorator_list or fn.returns or getattr(fn, "type_params", None)
            or args.defaults or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg
            or any(arg.annotation or arg.arg.startswith("_") or arg.arg in DENIED_NAMES for arg in args.args)):
        raise ValueError
    nodes = list(ast.walk(fn))
    locals_ = {arg.arg for arg in args.args} | {node.id for node in nodes
                                              if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    for node in nodes:
        if isinstance(node, ast.Lambda):
            nested = node.args
            if nested.defaults or nested.posonlyargs or nested.kwonlyargs or nested.vararg or nested.kwarg:
                raise ValueError
            locals_.update(arg.arg for arg in nested.args)
    for node in nodes:
        if type(node) not in ALLOWED or (isinstance(node, ast.FunctionDef) and node is not fn):
            raise ValueError
        if isinstance(node, ast.Name) and (node.id.startswith("_") or node.id in DENIED_NAMES or node.id not in names | locals_ | BUILTINS):
            raise ValueError
        if isinstance(node, ast.Attribute) and (node.attr not in METHODS or not isinstance(node.ctx, ast.Load)):
            raise ValueError
        if isinstance(node, ast.Call) and not (
            isinstance(node.func, ast.Name) and node.func.id in names | BUILTINS
            or isinstance(node.func, ast.Attribute) and node.func.attr in METHODS
        ):
            raise ValueError


def _archive(entries):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in sorted(entries.items()):
            _zip_member(archive, name, data)
    return output.getvalue()


def _app(sources):
    logic = validate_sources(sources)
    launcher = Path(__file__).with_name("web_entry.py").read_bytes()
    return _archive({"__main__.py": launcher, "logic.py": logic})


def _evidence_source(files, mapping, inputs, secret):
    sources, bindings, handled = {}, [], set()
    for item in inputs:
        input_port = item["input_port"]
        if input_port not in mapping:
            continue
        name = mapping[input_port]
        data, _ = _read_input(files, item, secret)
        if input_port in handled or (name in sources and data != sources[name]):
            raise ExecutionFailure("INTEGRATION_SOURCE_CONFLICT")
        sources[name] = data
        bindings.append({"name": name, "port": input_port, "id": item["id"], "sha256": item["sha256"]})
        handled.add(input_port)
    if handled != mapping.keys():
        raise ExecutionFailure("EXECUTION_REQUIRED_INPUT_UNAVAILABLE")
    return sources, sorted(bindings, key=lambda item: item["port"])


def _run(workspace, tool, app, cases, emit, canceled, secret):
    smoke = tool == BUILD_TOOL
    identity = {"tool": tool, "operation": "smoke" if smoke else "check"}
    activity = new_id()
    emit("tool.started", identity, activity)

    def publish_progress(frame):
        if not _private(frame["text"], secret):
            emit("tool.output.delta", {**identity, **frame}, activity)

    try:
        scratch = _Workspace(prepare_workspace(workspace / "verification", activity))
        scratch.write("app.pyz", app)
        scratch.write("verification-cases.json", _json_bytes(cases))
        code, output, duration = delivery_process.run(scratch.root, "--smoke" if smoke else "--check",
                                                      cancelled=canceled, on_progress=publish_progress)
        try:
            content = output.decode("utf-8")
            if _private(content, secret):
                raise ExecutionFailure("CREDENTIAL_MATERIAL_DETECTED")
            report = json.loads(content)
        except (ValueError, UnicodeError, RecursionError):
            raise ExecutionFailure("PYTHON_VERIFICATION_PROCESS_FAILED") from None
        if not isinstance(report, dict):
            raise ExecutionFailure("PYTHON_VERIFICATION_PROCESS_FAILED")
    except ExecutionFailure as error:
        emit("tool.completed", {**identity, "status": "FAILED", "code": error.code}, activity)
        raise
    emit("tool.completed", {**identity, "status": "SUCCEEDED" if code == 0 else "FAILED",
                           "exit_code": code, "duration_ms": duration}, activity)
    return report, code


def candidate_checker(workspace, delivery, mapped_ports, emit, canceled, secret):
    """复杂集成前允许对同一个完整候选运行冻结用例，失败结果回送 Agent。"""
    if set(mapped_ports.values()) != set(delivery["sources"]):
        return None

    def check(candidates):
        available = {item["deliverable_id"]: item for item in candidates}
        try:
            staged = [{**available[port], "input_port": name, "node_id": "candidate"}
                      for port, name in mapped_ports.items()]
            sources, _ = _evidence_source(_Workspace(workspace), delivery["sources"], staged, secret)
            result, code = _run(workspace, CHECK_TOOL, _app(sources), delivery["cases"], emit, canceled, secret)
        except ExecutionFailure as error:
            if error.code in {"PYTHON_SOURCE_POLICY", "INTEGRATION_SOURCE_CONFLICT"}:
                return [{"code": error.code, "message": "Use only accepted pure Python functions and the specified API."}]
            raise
        return [row["failure"] | {"case_id": row["case_id"]} for row in result["checks"] if "failure" in row] if code else []
    return check


def execute_check(workspace, node, inputs, config, emit, canceled, secret):
    files = _Workspace(workspace)
    sources, bindings = _evidence_source(files, config["sources"], inputs, secret)
    app = _app(sources)
    results, status = _run(workspace, CHECK_TOOL, app, config["cases"], emit, canceled, secret)
    if status or not _valid_checks(results.get("checks"), config):
        raise ExecutionFailure("PYTHON_FUNCTIONAL_TEST_FAILED")
    record = {"schema_version": CHECK_SCHEMA, "sources": bindings, "cases": results["checks"],
              "suite_hash": digest(config["cases"]), "tested_app_sha256": sha256(app).hexdigest(),
              "runtime": profile_fingerprint(True)["runtime"]}
    return [_save(files, _file_name("builtin-report", node["node_id"]), "report", _json_bytes(record),
                  lambda: _guard(canceled))], "success"


def _valid_checks(checks, config):
    return (isinstance(checks, list)
            and checks == [{"case_id": case["id"], "steps": len(case["steps"]), "status": "PASS"}
                           for case in config["cases"]])


def _guard(canceled):
    if canceled():
        raise ExecutionFailure("EXECUTION_CANCELED")


def execute_build(workspace, node, inputs, config, emit, canceled, secret):
    files = _Workspace(workspace)
    sources, bindings = _evidence_source(files, config["sources"], inputs, secret)
    reports = [item for item in inputs if item["input_port"] == "verification"]
    if len(reports) != 1:
        raise ExecutionFailure("DELIVERY_VERIFICATION_MISSING")
    _, text = _read_input(files, reports[0], secret)
    try:
        verification = json.loads(text)
    except (ValueError, RecursionError):
        raise ExecutionFailure("DELIVERY_VERIFICATION_INVALID") from None
    app = _app(sources)
    if (not isinstance(verification, dict) or verification.get("schema_version") != CHECK_SCHEMA
            or verification.get("sources") != bindings or not _valid_checks(verification.get("cases"), config)
            or verification.get("suite_hash") != digest(config["cases"])
            or verification.get("tested_app_sha256") != sha256(app).hexdigest()
            or verification.get("runtime") != profile_fingerprint(True)["runtime"]):
        raise ExecutionFailure("DELIVERY_VERIFICATION_INVALID")

    smoke_case = config["cases"][0]
    smoke, exit_code = _run(workspace, BUILD_TOOL, app, [smoke_case], emit, canceled, secret)
    expected_smoke = {"smoke": "PASS", "health": 200, "homepage": 200,
                      "case_id": smoke_case["id"], "http_steps": len(smoke_case["steps"]), "state_persisted": True}
    if exit_code or smoke != expected_smoke:
        raise ExecutionFailure("DELIVERY_BUILD_FAILED")
    record = {**verification, "smoke": smoke, "profile": config["profile"],
              "app_sha256": sha256(app).hexdigest(), "app_size_bytes": len(app)}
    emit("delivery.verification.completed", {"status": "PASS", "app_sha256": record["app_sha256"]}, None)
    readme = (
        "# WorkFlow Python Web 应用\n\n"
        "需要 CPython 3.11 或以上。解压后在该目录执行下列命令。\n\n"
        f"测试 {REPRODUCE[0]}\n\n启动 {REPRODUCE[1]}\n\n"
        "打开 http://127.0.0.1:8765/。按 verification-cases.json 中的格式提交操作。\n"
        "状态写入启动目录下的 state.json。源码位于 source/，应用侦听本机环回地址。\n"
    ).encode("utf-8")
    bundle = _archive({"app.pyz": app, "README.md": readme, "verification.json": _json_bytes(record),
                       "verification-cases.json": _json_bytes(config["cases"]),
                       **{"source/" + name: data for name, data in sources.items()}})
    return [_save(files, _file_name("delivery-package", node["node_id"]).removesuffix(".json") + ".zip",
                  "package", bundle, lambda: _guard(canceled))], "success"
