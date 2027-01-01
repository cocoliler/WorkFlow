"""L2 安全基线：拦截密码等敏感凭据的明文存储与比较。

静态检查无法证明所有业务语义，但"直接保存密码明文并与输入比较"是可在源码
层面确定识别的缺陷：当交付源码处理密码字段却完全没有任何哈希/派生/恒定时间
比较手段时，宿主直接判定 L2 失败并要求修复，而不是等最终人工验收才发现。
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

SENSITIVE_KEYS = frozenset({
    "password", "passwd", "pwd", "passphrase", "user_password", "plain_password",
    "login_password", "password_plain", "raw_password",
})
_SENSITIVE_NAME = re.compile(r"(?:^|_)(password|passwd|pwd|passphrase)(?:_|$)", re.IGNORECASE)
_HASH_HINTS = (
    "hashlib", "pbkdf2", "scrypt", "bcrypt", "argon2", "passlib", "werkzeug.security",
    "sha256", "sha512", "sha1", "md5", "hmac", "compare_digest", "hash_password",
    "verify_password", "password_hash", "make_password", "check_password", "secrets.",
)
MAX_MESSAGE = 1200


def _is_sensitive_key(value):
    if not isinstance(value, str):
        return False
    return value.casefold() in SENSITIVE_KEYS or bool(_SENSITIVE_NAME.search(value))


def _sensitive_usage(text):
    """判断源码是否在业务意义上处理了密码字段/变量（忽略注释与普通文案）。"""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        # 语法错误由 L1 处理；这里用保守文本匹配避免漏报。
        return bool(re.search(r"(?i)['\"](?:password|passwd|pwd|passphrase)['\"]", text))
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _is_sensitive_key(getattr(node.slice, "value", None)):
            return True
        if isinstance(node, ast.Dict):
            if any(_is_sensitive_key(key.value) for key in node.keys
                   if isinstance(key, ast.Constant) and isinstance(key.value, str)):
                return True
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg and _is_sensitive_key(keyword.arg):
                    return True
            for argument in node.args:
                if isinstance(argument, ast.Constant) and _is_sensitive_key(argument.value):
                    return True
        if isinstance(node, ast.Constant) and _is_sensitive_key(node.value):
            # 仅作为下标/字典键/调用参数之外的独立字符串常量，避免命中普通提示文本。
            continue
        if isinstance(node, ast.Name) and _is_sensitive_key(node.id):
            return True
        if isinstance(node, ast.Attribute) and _is_sensitive_key(node.attr):
            return True
    return False


def _has_hashing(text):
    lowered = text.casefold()
    return any(hint in lowered for hint in _HASH_HINTS)


def _package_for(name, package_files):
    normalized = str(name).replace("\\", "/")
    for package_id, files in (package_files or {}).items():
        if any(str(item).replace("\\", "/") == normalized for item in files or ()):
            return package_id
    return None


def _source_texts(sources):
    for name, value in (sources or {}).items():
        raw = str(name).replace("\\", "/")
        if not raw.casefold().endswith(".py"):
            continue
        base = raw.rsplit("/", 1)[-1].casefold()
        if "test" in base or raw.casefold().startswith("verification/"):
            continue
        if isinstance(value, bytes):
            try:
                value = value.decode("utf-8")
            except UnicodeError:
                continue
        if isinstance(value, str):
            yield raw, value


def check_sources(sources, *, package_files=None, contract=None):
    """扫描交付源码，返回明文密码缺陷列表；没有缺陷返回空列表。"""
    texts = list(_source_texts(sources))
    if not texts:
        return []
    if any(_has_hashing(text) for _, text in texts):
        return []
    issues = []
    for name, text in texts:
        if not _sensitive_usage(text):
            continue
        package_id = _package_for(name, package_files)
        issues.append({
            "code": "SECURITY_PASSWORD_PLAINTEXT",
            "file": name,
            "module": package_id,
            "message": (f"{name} 直接存储或比较密码字段，但项目未使用哈希/加盐派生或恒定时间比较；"
                        "密码必须哈希后存储并使用安全比较"),
        })
    return issues


def check_dict(sources, *, package_files=None, contract=None):
    """把安全扫描结果压成统一检查项（case_id=security:password，归属 L2）。"""
    issues = check_sources(sources, package_files=package_files, contract=contract)
    if not issues:
        return {"case_id": "security:password", "status": "PASS", "exit_code": 0, "duration_ms": 0,
                "stdout_tail": "", "stderr_tail": "", "module": None, "codes": []}
    message = "\n".join(f"{item['file']}: {item['message']}" for item in issues[:8])
    return {"case_id": "security:password", "status": "FAIL", "exit_code": 1, "duration_ms": 0,
            "stdout_tail": json.dumps(issues[:12], ensure_ascii=False),
            "stderr_tail": message[-MAX_MESSAGE:], "code": issues[0]["code"],
            "module": issues[0].get("module")}


def check_root(root, entries, *, package_files=None, contract=None):
    root = Path(root)
    sources = {}
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("target_path") or "").replace("\\", "/")
        if not raw.casefold().endswith(".py"):
            continue
        path = root / raw
        if path.is_file():
            try:
                sources[raw] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
    return [check_dict(sources, package_files=package_files, contract=contract)]
