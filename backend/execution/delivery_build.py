"""实际验证并构建登记的 Python Web 制品。"""
import ast
import builtins
from hashlib import sha256
from io import BytesIO
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from tokenize import detect_encoding
from zipfile import ZipFile

from backend.platform.contracts import new_id
from . import acceptance, delivery_process, security_check
from .compiler import digest
from .delivery_profile import BUILD_TOOL, CHECK_TOOL, HTTP_CHECK_TOOL, REPRODUCE
from . import browser_verify, frontend_e2e
from .frontend_project import FRONTEND_ENTRY, is_companion_path
from .real_runtime import _private
from .runtime import ExecutionFailure, _Workspace, _file_name, _json_bytes, prepare_workspace
from .workflow_operations import _read_input, _save, _zip_member

MAX_SOURCE_BYTES = 48 * 1024
FRONTEND_LAUNCHER = b"""import sys
import web_runtime
from ui_page import PAGE


class FrontendHandler(web_runtime.Handler):
    def end_headers(self):
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src data:; form-action 'self'; base-uri 'none'",
        )
        super().end_headers()


web_runtime.PAGE = PAGE
web_runtime.Handler = FrontendHandler
sys.exit(web_runtime.main())
"""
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
    "Use pure top-level Python functions with JSON data, conditions, for loops and common list/dict/string operations. "
    "No imports, globals, classes, try/except, annotations, private names, decorators, defaults, or external effects. "
    "Use one concise write_and_submit call for single-output work. The host runs frozen cases on each submission."
)
HANDLER_CONTRACT = (
    'Define handle(state, request). Both arguments are dictionaries. For every request, '
    'return {"state": state, "result": result} with exactly those keys, a dictionary state and a JSON-serializable '
    'result. The host starts state at {} and persists it after each successful request.'
)


class _SourcePolicyViolation(ExecutionFailure):
    def __init__(self, filename, node, message):
        super().__init__("PYTHON_SOURCE_POLICY")
        self.issue = {"code": self.code, "file": filename, "construct": type(node).__name__, "message": message}
        if hasattr(node, "lineno"):
            self.issue["line"] = node.lineno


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
            sources.append((name, tree, text))
        functions = [fn for _, tree, _ in sources for fn in tree.body if isinstance(fn, ast.FunctionDef)]
        names = {fn.name for fn in functions}
        if len(names) != len(functions) or not any(
            fn.name == "handle" and len(fn.args.args) == 2 for fn in functions
        ):
            raise ValueError
        for name, tree, _ in sources:
            for item in tree.body:
                if isinstance(item, ast.FunctionDef):
                    _validate_function(item, names, name)
                elif not (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant)
                          and isinstance(item.value.value, str)):
                    raise _SourcePolicyViolation(name, item, "Only top-level functions and docstrings are allowed.")
        combined = "\n\n".join(text for _, _, text in sources)
        bundled = combined.encode("utf-8")
        compile(bundled, "logic.py", "exec", dont_inherit=True)
        return bundled
    except (UnicodeError, SyntaxError, ValueError, TypeError, RecursionError):
        raise ExecutionFailure("PYTHON_SOURCE_POLICY") from None


def _validate_function(fn, names, filename):
    args = fn.args
    if (fn.name.startswith("_") or fn.name in DENIED_NAMES or fn.decorator_list or fn.returns or getattr(fn, "type_params", None)
            or args.defaults or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg
            or any(arg.annotation or arg.arg.startswith("_") or arg.arg in DENIED_NAMES for arg in args.args)):
        raise _SourcePolicyViolation(filename, fn, "Use public function and argument names without annotations or defaults.")
    nodes = list(ast.walk(fn))
    locals_ = {arg.arg for arg in args.args} | {node.id for node in nodes
                                              if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    for node in nodes:
        if isinstance(node, ast.Lambda):
            nested = node.args
            if nested.defaults or nested.posonlyargs or nested.kwonlyargs or nested.vararg or nested.kwarg:
                raise _SourcePolicyViolation(filename, node, "Lambda arguments must be positional without defaults.")
            locals_.update(arg.arg for arg in nested.args)
    for node in nodes:
        if type(node) not in ALLOWED or (isinstance(node, ast.FunctionDef) and node is not fn):
            raise _SourcePolicyViolation(filename, node, "Use only supported pure Python constructs in function bodies.")
        if isinstance(node, ast.Name) and (node.id.startswith("_") or node.id in DENIED_NAMES or node.id not in names | locals_ | BUILTINS):
            raise _SourcePolicyViolation(filename, node, "Use a public local name, allowed builtin or declared helper.")
        if isinstance(node, ast.Attribute) and (node.attr not in METHODS or not isinstance(node.ctx, ast.Load)):
            raise _SourcePolicyViolation(filename, node, "Use an allowed list, dictionary or string method.")
        if isinstance(node, ast.Call) and not (
            isinstance(node.func, ast.Name) and node.func.id in names | BUILTINS
            or isinstance(node.func, ast.Attribute) and node.func.attr in METHODS
        ):
            raise _SourcePolicyViolation(filename, node, "Call an allowed builtin, declared helper or allowed method.")


def _archive(entries):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in sorted(entries.items()):
            _zip_member(archive, name, data)
    return output.getvalue()


def _browser_verification(sources, config):
    """运行真实无头浏览器验收；返回 (issues, state, reason)。

    state 为 passed/failed/skipped/not_applicable：skipped 表示环境确实不可用，
    必须显式记录为未验证而不是伪装通过；not_applicable 表示没有前端页面。
    """
    frontend_files = {}
    for name, data in sources.items():
        if name == FRONTEND_ENTRY or is_companion_path(name):
            try:
                frontend_files[name] = data.decode("utf-8")
            except UnicodeError:
                return [{"code": "DELIVERY_FRONTEND_INVALID", "message": f"{name} 不是 UTF-8 文本"}], "failed", None
    if FRONTEND_ENTRY not in frontend_files:
        return [], "not_applicable", None
    e2e_documents = {}
    for name, data in sources.items():
        if frontend_e2e.is_spec_path(name):
            try:
                e2e_documents[name] = data.decode("utf-8")
            except UnicodeError:
                return [{"code": "FRONTEND_E2E_SCHEMA", "message": f"{name} 不是 UTF-8 JSON"}], "failed", None
    capabilities = config.get("ui_capabilities") if isinstance(config, dict) else ()
    outcome = browser_verify.verify_project(frontend_files, contract=_contract_projection(config),
                                            capabilities=capabilities or (), e2e_documents=e2e_documents)
    status = outcome.get("status")
    if status == "passed":
        return [], "passed", None
    if status == "skipped":
        return [], "skipped", outcome.get("reason") or "browser_unavailable"
    failures = outcome.get("failures") or []
    return ([{"code": item.get("code", "FRONTEND_BROWSER_VERIFICATION_FAILED"),
              "message": item.get("message", "无头浏览器验收未通过")} for item in failures[:8]], "failed", None)


def _browser_issues(sources, config):
    """对前端交付包运行真实无头浏览器验收；不可用时跳过，静态与契约门禁仍生效。"""
    return _browser_verification(sources, config)[0]


def _contract_projection(config):
    contract = config.get("interface_contract") if isinstance(config, dict) else None
    return contract.get("projection") if isinstance(contract, dict) else None


def _security_issues(sources, config):
    contract = config.get("interface_contract") if isinstance(config, dict) else None
    package_files = contract.get("package_files") if isinstance(contract, dict) else None
    return security_check.check_sources(sources, package_files=package_files,
                                        contract=_contract_projection(config))


def _check_failures(result):
    return [row["failure"] | {"case_id": row["case_id"]} for row in (result or {}).get("checks") or ()
            if isinstance(row, dict) and "failure" in row]


def _app(sources, *, contract=None):
    frontend_names = {name for name in sources if name == FRONTEND_ENTRY or is_companion_path(name)}
    frontend_files = {}
    for name in frontend_names:
        try:
            frontend_files[name] = sources[name].decode("utf-8")
        except UnicodeError:
            raise ExecutionFailure("DELIVERY_FRONTEND_INVALID") from None
    e2e_names = {name for name in sources if frontend_e2e.is_spec_path(name)}
    logic = validate_sources({name: data for name, data in sources.items()
                              if name not in frontend_names and name not in e2e_names})
    launcher = Path(__file__).with_name("web_entry.py").read_bytes()
    entries = {"__main__.py": launcher, "logic.py": logic}
    if frontend_files:
        from .frontend_lint import check_html
        from .frontend_project import bundle_from_files
        from .frontend_source import inspect_html
        if FRONTEND_ENTRY not in frontend_files:
            raise ExecutionFailure("DELIVERY_FRONTEND_INVALID")
        bundle = bundle_from_files(frontend_files, contract=contract)
        if bundle is None or bundle["issues"]:
            raise ExecutionFailure("DELIVERY_FRONTEND_INVALID")
        page = bundle["html"]
        if inspect_html(page) or check_html(page):
            raise ExecutionFailure("DELIVERY_FRONTEND_INVALID")
        entries.update({
            "__main__.py": FRONTEND_LAUNCHER,
            "web_runtime.py": launcher,
            "ui_page.py": ("PAGE = " + repr(page) + "\n").encode("utf-8"),
        })
    return _archive(entries)


def _evidence_source(files, mapping, inputs, secret):
    sources, bindings, handled = {}, [], set()
    for item in inputs:
        input_port = item["input_port"]
        if input_port not in mapping:
            continue
        name = mapping[input_port]
        data, _ = _read_input(files, item, secret,
                              html=name == "frontend.html" or is_companion_path(name))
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
    http = tool == HTTP_CHECK_TOOL
    mode = "--smoke" if smoke else "--http-check" if http else "--check"
    identity = {"tool": tool, "operation": mode.lstrip("-")}
    activity = new_id()
    emit("tool.started", identity, activity)

    def publish_progress(frame):
        if not _private(frame["text"], secret):
            emit("tool.output.delta", {**identity, **frame}, activity)

    try:
        scratch = _Workspace(prepare_workspace(workspace / "verification", activity))
        scratch.write("app.pyz", app)
        scratch.write("verification-cases.json", _json_bytes(cases))
        code, output, duration = delivery_process.run(scratch.root, mode,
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


def _contract_issues(workspace, sources, config):
    """在交付检查/构建前执行冻结工程契约生成的跨模块接口测试。"""
    contract = config.get("interface_contract") if isinstance(config, dict) else None
    if not isinstance(contract, dict) or not isinstance(contract.get("projection"), dict):
        return []
    package_files = contract.get("package_files") or {}
    available = {package: [name for name in names if name in sources]
                 for package, names in package_files.items()}
    available = {package: names for package, names in available.items() if names}
    if not available:
        return []
    from . import contract_check, contract_verify
    with TemporaryDirectory(dir=workspace) as directory:
        root = Path(directory)
        for name, data in sources.items():
            if "/" in name or "\\" in name or name in {".", ".."}:
                continue
            (root / name).write_bytes(data)
        checks, _ = contract_verify.verify_sources(root, contract["projection"], available)
    if checks and checks[0]["status"] != "PASS":
        tail = ((checks[0].get("stderr_tail") or "") + (checks[0].get("stdout_tail") or ""))[-1200:]
        return [{"code": "CONTRACT_TESTS_FAILED",
                 "message": "跨模块接口契约测试未通过，请按契约修正导出符号、归属或函数参数：\n" + tail}]
    rule_issues = []
    for package_id, names in sorted(package_files.items()):
        for name in names:
            if name not in sources or not str(name).casefold().endswith(".py"):
                continue
            try:
                text = sources[name].decode("utf-8")
            except UnicodeError:
                continue
            for issue in contract_check.all_violations(text, {"kind": "python"}, contract["projection"], package_id):
                rule_issues.append({"code": issue["code"],
                                    "message": f"模块 {package_id} 的 {name}: {issue['message']}"})
    if rule_issues:
        return rule_issues[:8]
    return []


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
            if security := _security_issues(sources, delivery):
                return security
            if contract := _contract_issues(workspace, sources, delivery):
                return contract
            if browser := _browser_issues(sources, delivery):
                return browser
            result, code = _run(workspace, CHECK_TOOL, _app(sources, contract=_contract_projection(delivery)),
                                delivery["cases"], emit, canceled, secret)
        except _SourcePolicyViolation as error:
            return [error.issue]
        except ExecutionFailure as error:
            if error.code in {"PYTHON_SOURCE_POLICY", "INTEGRATION_SOURCE_CONFLICT"}:
                return [{"code": error.code, "message": "Use only accepted pure Python functions and the specified API."}]
            raise
        if not code:
            http_result, http_code = _run(workspace, HTTP_CHECK_TOOL, _app(sources, contract=_contract_projection(delivery)),
                                          delivery["cases"], emit, canceled, secret)
            if not http_code:
                return []
            return _check_failure_issues(http_result, sources)
        return _check_failure_issues(result, sources)
    return check


def _check_failure_issues(result, sources):
    issues = [row["failure"] | {"case_id": row["case_id"]} for row in result["checks"] if "failure" in row]
    if any(issue["code"] == "ValueError" for issue in issues) and (line := _invalid_handler_return(sources)):
        for issue in issues:
            if issue["code"] == "ValueError":
                issue.update(code="PYTHON_HANDLER_OUTPUT", file="logic.py", line=line, message=HANDLER_CONTRACT)
    return issues


def _invalid_handler_return(sources):
    # 只在测试失败后提示明确的返回形状错误。保持冻结的 Web 启动器与交付摘要稳定。
    tree = ast.parse(sources["logic.py"])
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name != "handle":
            continue
        returns = [node for node in ast.walk(fn) if isinstance(node, ast.Return)]
        if len(returns) == 1 and (returns[0].value is None or isinstance(
            returns[0].value, (ast.Tuple, ast.List, ast.Set, ast.Constant, ast.ListComp, ast.SetComp, ast.GeneratorExp),
        )):
            return returns[0].lineno
    return None


def _delivery_acceptance(config, sources, *, browser_state, browser_reason, http_cases):
    """汇总交付检查节点的五层验收结果：L1 语法、L2 接口、L3 功能、L4 真实 HTTP、L5 浏览器。"""
    security = _security_issues(sources, config)
    items = [
        {"case_id": "L1:source", "status": "PASS", "exit_code": 0, "duration_ms": 0,
         "stdout_tail": "", "stderr_tail": ""},
        {"case_id": "contract:module" if _contract_projection(config) else "imports",
         "status": "PASS", "exit_code": 0, "duration_ms": 0, "stdout_tail": "", "stderr_tail": ""},
        {"case_id": "security:password", "status": "PASS" if not security else "FAIL",
         "exit_code": 0 if not security else 1, "duration_ms": 0,
         "stdout_tail": "", "stderr_tail": "\n".join(item["message"] for item in security[:6]),
         **({"code": security[0]["code"], "module": security[0].get("module")} if security else {})},
        {"case_id": "L3:functional", "status": "PASS", "exit_code": 0, "duration_ms": 0,
         "stdout_tail": "", "stderr_tail": ""},
        {"case_id": "L4:http", "status": "PASS" if all(item.get("status") == "PASS" for item in http_cases) else "FAIL",
         "exit_code": 0, "duration_ms": 0, "stdout_tail": json.dumps(http_cases, ensure_ascii=False)[:1000],
         "stderr_tail": ""},
    ]
    if browser_state == "passed":
        items.append({"case_id": "L5:browser", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                      "stdout_tail": "", "stderr_tail": ""})
    entries = [{"target_path": name} for name in sources]
    return acceptance.assess(items, entries, delivery=True, browser_state=browser_state if browser_state == "skipped" else None,
                             browser_reason=browser_reason)


def execute_check(workspace, node, inputs, config, emit, canceled, secret):
    files = _Workspace(workspace)
    sources, bindings = _evidence_source(files, config["sources"], inputs, secret)
    if security := _security_issues(sources, config):
        raise ExecutionFailure("PYTHON_SECURITY_FAILED", {"issues": security})
    if contract := _contract_issues(workspace, sources, config):
        raise ExecutionFailure("CONTRACT_TESTS_FAILED", {"issues": contract})
    browser_issues, browser_state, browser_reason = _browser_verification(sources, config)
    if browser_issues:
        raise ExecutionFailure("FRONTEND_BROWSER_VERIFICATION_FAILED", {"issues": browser_issues})
    app = _app(sources, contract=_contract_projection(config))
    results, status = _run(workspace, CHECK_TOOL, app, config["cases"], emit, canceled, secret)
    if status or not _valid_checks(results.get("checks"), config):
        raise ExecutionFailure("PYTHON_FUNCTIONAL_TEST_FAILED", {"checks": _check_failures(results)})
    http_results, http_status = _run(workspace, HTTP_CHECK_TOOL, app, config["cases"], emit, canceled, secret)
    if http_status or not _valid_checks(http_results.get("checks"), config):
        raise ExecutionFailure("PYTHON_HTTP_TEST_FAILED", {"checks": _check_failures(http_results)})
    http_cases = http_results.get("checks") or []
    report = _delivery_acceptance(config, sources, browser_state=browser_state, browser_reason=browser_reason,
                                  http_cases=http_cases)
    if not acceptance.passed(report):
        raise ExecutionFailure("PYTHON_ACCEPTANCE_FAILED", {
            "issues": [{"code": "PYTHON_ACCEPTANCE_FAILED", "message": "; ".join(
                f"{layer.get('id')}:{layer.get('status')}" for layer in report.get("layers") or ()
                if layer.get("status") not in {"PASS", "N/A", "SKIPPED"})}],
            "failed_layers": report.get("failed_layers", [])})
    record = {"schema_version": CHECK_SCHEMA, "sources": bindings, "cases": results["checks"],
              "suite_hash": digest(config["cases"]), "tested_app_sha256": sha256(app).hexdigest(),
              "runtime": profile_fingerprint(True)["runtime"],
              "transport": "http", "http_cases": http_cases, "acceptance": report}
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
    if security := _security_issues(sources, config):
        raise ExecutionFailure("PYTHON_SECURITY_FAILED", {"issues": security})
    if contract_issues := _contract_issues(workspace, sources, config):
        raise ExecutionFailure("CONTRACT_TESTS_FAILED", {"issues": contract_issues})
    if browser_issues := _browser_issues(sources, config):
        raise ExecutionFailure("FRONTEND_BROWSER_VERIFICATION_FAILED", {"issues": browser_issues})
    app = _app(sources, contract=_contract_projection(config))
    if (not isinstance(verification, dict) or verification.get("schema_version") != CHECK_SCHEMA
            or verification.get("sources") != bindings or not _valid_checks(verification.get("cases"), config)
            or verification.get("suite_hash") != digest(config["cases"])
            or verification.get("tested_app_sha256") != sha256(app).hexdigest()
            or verification.get("runtime") != profile_fingerprint(True)["runtime"]):
        raise ExecutionFailure("DELIVERY_VERIFICATION_INVALID")
    acceptance_report = verification.get("acceptance")
    if (not isinstance(acceptance_report, dict) or acceptance_report.get("schema_version") != acceptance.SCHEMA
            or acceptance_report.get("status") != "PASSED" or acceptance_report.get("failed_layers")
            or "L4" not in acceptance.layer_statuses(acceptance_report)
            or acceptance.layer_statuses(acceptance_report).get("L4") != "PASS"):
        raise ExecutionFailure("DELIVERY_ACCEPTANCE_INCOMPLETE")
    if not isinstance(verification.get("http_cases"), list) or not _valid_checks(verification["cases"], config):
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
        "打开 http://127.0.0.1:8765/ 使用应用。\n"
        "状态写入启动目录下的 state.json。源码位于 source/，应用侦听本机环回地址。\n"
    ).encode("utf-8")
    bundle = _archive({"app.pyz": app, "README.md": readme, "verification.json": _json_bytes(record),
                       "verification-cases.json": _json_bytes(config["cases"]),
                       **{"source/" + name: data for name, data in sources.items()}})
    return [_save(files, _file_name("delivery-package", node["node_id"]).removesuffix(".json") + ".zip",
                  "package", bundle, lambda: _guard(canceled))], "success"
