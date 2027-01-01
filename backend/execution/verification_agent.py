"""独立验证代理：在全新模型会话里为组装好的产物编写测试，由宿主执行。

与实现节点共享上下文会让测试继承同一套假设，所以这里只拿规格验收条件和
组装后的源码，不读实现过程的对话；写出的测试先经语法检查，再由宿主在
组装目录内真实运行，失败原因原样交回。
"""

from __future__ import annotations

from hashlib import sha256
import json
import re
import shutil
from time import monotonic

from .assembly_verify import _execute, registered_interpreter
from .real_runtime import _private
from .runtime import ExecutionFailure

MAX_CONTEXT_BYTES = 48_000
MAX_FILE_BYTES = 9_000
MAX_FILES = 8
MAX_TEST_FILES = 6
MAX_TEST_BYTES = 12_000
MAX_CRITERIA_BYTES = 8_000
REQUEST_TIMEOUT_SECONDS = 90
TEST_TIMEOUT_SECONDS = 120
MAX_TOKENS = 8_192
_TEST_PATH = re.compile(r"^verification/test_[a-z0-9_]{1,40}\.py$")


_HIGH_RISK = re.compile(
    r"密码|明文|权限|角色|授权|认证|登录|注册|支付|退款|金额|价格|库存|订单|并发|事务|安全|审计|隐私|"
    r"password|passwd|secret|permission|role|auth|login|register|payment|refund|order|inventory|"
    r"transaction|concurren|security|audit|privacy",
    re.IGNORECASE,
)


def high_risk(binding):
    """验收条件涉及安全/权限/资金/订单边界时，默认需要独立验证代理补测。"""
    if not isinstance(binding, dict):
        return False
    text = criteria(binding)
    return bool(_HIGH_RISK.search(text))


def enabled(flag, provider, binding=None):
    """flag 显式 1 强制开启、0 强制关闭；未设置时对高风险验收条件自动开启。"""
    if provider is None:
        return False
    normalized = str(flag or "").strip().casefold()
    if normalized == "1":
        return True
    if normalized == "0":
        return False
    return high_risk(binding)


def context(entries, read):
    """组装后的源码快照：只收 Python 文件，按字节上限截断。"""
    files, total = [], 0
    for entry in entries:
        if entry.get("role") != "CODE" or not entry["target_path"].endswith(".py"):
            continue
        if len(files) >= MAX_FILES:
            break
        try:
            text = read(entry).decode("utf-8", errors="replace")
        except ExecutionFailure:
            continue
        text = text[:MAX_FILE_BYTES]
        if total + len(text) > MAX_CONTEXT_BYTES:
            break
        total += len(text)
        files.append(f"### {entry['target_path']}\n{text}")
    return "\n\n".join(files)


def criteria(binding):
    """验收条件来自冻结计划，而不是执行过程的自我描述。"""
    lines = []
    for node in binding["ir"]["nodes"]:
        lines.append(f"- {node['node_id']}: {node.get('objective', '')}")
        lines.extend(f"  - {item}" for item in node.get("acceptance_criteria") or ())
    return "\n".join(lines)[:MAX_CRITERIA_BYTES]


def messages(sources, requirements, feedback=None):
    system = ("You are an independent verifier for a delivered Python project. Write black-box unittest tests "
              "that check the delivered behavior against the acceptance criteria. Return one JSON object: "
              '{"tests":[{"path":"verification/test_<name>.py","content":"..."}]}. '
              "Rules: use only the Python standard library and the delivered modules; name files exactly as "
              "verification/test_<lowercase_ascii>.py; 1-4 files; each under 12000 bytes; never modify delivered "
              "files, never use the network, never read absolute paths, and never rely on locale or Chinese "
              "collation order. Assert concrete behavior, not merely that calls do not raise.")
    user = [f"Acceptance criteria:\n{requirements}", f"Delivered sources:\n{sources}"]
    if feedback:
        user.append(f"Feedback on your previous attempt:\n{feedback}")
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user)}]


def _parse(reply, secret):
    text = reply.text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        payload = json.loads(text)
    except ValueError:
        raise ExecutionFailure("AGENT_OUTPUT_INVALID") from None
    tests = payload.get("tests") if isinstance(payload, dict) else None
    if not isinstance(tests, list) or not 1 <= len(tests) <= MAX_TEST_FILES:
        raise ExecutionFailure("AGENT_OUTPUT_INVALID")
    parsed, seen = [], set()
    for item in tests:
        path, content = (item.get("path"), item.get("content")) if isinstance(item, dict) else (None, None)
        if not isinstance(path, str) or not _TEST_PATH.fullmatch(path) or path in seen:
            raise ExecutionFailure("AGENT_TEST_INVALID")
        if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > MAX_TEST_BYTES:
            raise ExecutionFailure("AGENT_TEST_INVALID")
        if _private(content, secret):
            raise ExecutionFailure("CREDENTIAL_MATERIAL_DETECTED")
        try:
            compile(content, path, "exec")
        except SyntaxError:
            raise ExecutionFailure("AGENT_TEST_INVALID") from None
        seen.add(path)
        parsed.append({"path": path, "content": content})
    return parsed


def _write(root, tests):
    directory = root / "verification"
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    for item in tests:
        (root / item["path"]).write_text(item["content"], encoding="utf-8")


def run(root, tests, usage):
    """写入并真实执行独立测试；编译失败与断言失败分别记录。"""
    _write(root, tests)
    python = str(registered_interpreter())
    checks = []
    compiled = _execute(root, [python, "-m", "compileall", "-q", "verification"], 30)
    checks.append({"case_id": "agent:compile", **compiled})
    if compiled["status"] != "PASS":
        return {"status": "FAILED", "checks": checks, "usage": usage,
                "files": [{"path": item["path"], "sha256": sha256(item["content"].encode()).hexdigest(),
                           "size_bytes": len(item["content"].encode())} for item in tests]}
    outcome = _execute(root, [python, "-m", "unittest", "discover", "-s", "verification", "-p", "test_*.py"],
                       TEST_TIMEOUT_SECONDS)
    checks.append({"case_id": "agent:unittest", **outcome})
    return {"status": "PASSED" if outcome["status"] == "PASS" else "FAILED", "checks": checks, "usage": usage,
            "files": [{"path": item["path"], "sha256": sha256(item["content"].encode()).hexdigest(),
                       "size_bytes": len(item["content"].encode())} for item in tests]}


def execute(provider, secret, root, entries, binding, read, *, cancelled=lambda: False):
    """生成 → 写入 → 运行；格式或编译问题只重试一次，避免把模型抖动算成产物缺陷。"""
    sources = context(entries, read)
    requirements = criteria(binding)
    usage = {"input_tokens": 0, "output_tokens": 0}
    feedback = None
    files = []
    for attempt in (1, 2):
        try:
            reply = provider.complete(messages(sources, requirements, feedback), [], max_tokens=MAX_TOKENS,
                                      deadline=monotonic() + REQUEST_TIMEOUT_SECONDS, cancelled=cancelled)
        except ExecutionFailure as error:
            return {"status": "ERROR", "checks": [], "files": files, "usage": usage, "attempts": attempt,
                    "message": error.code}
        usage["input_tokens"] += reply.input_tokens
        usage["output_tokens"] += reply.output_tokens
        try:
            tests = _parse(reply, secret)
        except ExecutionFailure as error:
            feedback = f"The reply was rejected with {error.code}. Return JSON with a tests array only."
            continue
        result = run(root, tests, usage)
        files = result["files"]
        if any(item["case_id"] == "agent:compile" and item["status"] != "PASS" for item in result["checks"]):
            feedback = ("The generated tests failed to compile:\n"
                        + (result["checks"][0]["stderr_tail"] or "")[-1_200:])
            continue
        return {**result, "attempts": attempt, "message": ""}
    return {"status": "ERROR", "checks": [], "files": files, "usage": usage, "attempts": 2,
            "message": "AGENT_TESTS_INVALID"}


def route(host_passed, agent):
    """把两套测试的结论转成可读归因，供交付页与后续返工使用。"""
    if agent is None:
        return None
    if agent["status"] == "ERROR":
        return "AGENT_ERROR"
    if agent["status"] == "PASSED":
        return "PASSED" if host_passed else "SELF_TEST_DEFECT"
    return "TEST_DEFECT" if host_passed else "IMPLEMENTATION_DEFECT"
