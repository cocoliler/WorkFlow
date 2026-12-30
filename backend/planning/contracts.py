"""Executable contract projections derived from signed specifications and tasks.

The planning contracts intentionally stay pure: callers pass JSON-shaped
specification and task data, and receive a deterministic JSON-compatible
projection.  Nothing here calls a model, reads the database, or mutates the
immutable planning records.
"""

from __future__ import annotations

import re
from collections import Counter

from .se_contracts import canonical_json, sha256_hex


CONTRACT_VERSION = "1.0"
MAX_CONTRACT_BYTES = 65_536

_VERIFICATION_TYPES = {
    "pure-function": re.compile(
        r"函数|接口|返回|计算|换算|解析|序列化|校验|API\b|export|handler", re.I,
    ),
    "state-sequence": re.compile(
        r"状态|队列|序列|之后|随后|恢复|重试|暂停|继续|边界|拒绝|接受|转换|步骤", re.I,
    ),
    "dom-state": re.compile(
        r"\bDOM\b|元素|属性|显示|隐藏|禁用|文本|按钮|页面.*(?:显示|展示)|class|hidden", re.I,
    ),
    "browser-interaction": re.compile(
        r"点击|键盘|按键|输入|滑动|拖动|触摸|pointer|focus|开始|暂停|重开", re.I,
    ),
    "network-log": re.compile(
        r"请求|响应|HTTP|状态码|日志|控制台|网络|外部请求|console", re.I,
    ),
    "accessibility-responsive": re.compile(
        r"无障碍|ARIA|aria-|焦点|focus-visible|响应式|屏幕|视口|宽度|320\s*px|reduced-motion", re.I,
    ),
}
_VAGUE_ACCEPTANCE = re.compile(
    r"^(?:完成|通过|正常|可用|好用|友好|稳定|流畅|尽快|按(?:照)?要求实现|满足需求|"
    r"works?|done|ok|normal|usable|friendly)[。.!！\s]*$",
    re.I,
)
_BOUNDARY_WORDS = re.compile(r"边界|阈值|最多|最少|至少|至多|不超过|大于|小于|>=|<=|>|<", re.I)
_NUMERIC_VECTOR = re.compile(
    r"\d+(?:\.\d+)?\s*(?:ms|毫秒|秒|s\b|px|次|个|分|元|%|°)?\s*(?:/|、|,|，|->|→|到|至)\s*\d+",
    re.I,
)
_TIME_UNITLESS = re.compile(
    r"\b(?:dt|interval(?:_?ms)?|timeout|duration|delay|deadline|period)"
    r"\s*[=:：]\s*\d+(?:\.\d+)?\b(?!\s*(?:ms|毫秒|s|秒))",
    re.I,
)
_AMBIENT_TIME_UNIT = re.compile(r"\d+(?:\.\d+)?\s*(?:ms|毫秒|s\b|秒)", re.I)
_CREDENTIAL = re.compile(
    r"(?i)\bsk-[a-z0-9_-]{16,}|\bbearer\s+[a-z0-9_.-]{20,}|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"
)
_FORBIDDEN = re.compile(r"禁止|不得|不能|不允许|must not|forbidden|never", re.I)


def _dump(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True)
    return value


def _one_line(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def _issue(code, path, message, *, severity="warning", suggestion="", requirement_id=None):
    return {
        "code": code,
        "path": path,
        "message": message,
        "severity": severity,
        "suggestion": suggestion,
        **({"requirement_id": requirement_id} if requirement_id else {}),
    }


def _criteria(spec):
    rows = []
    for index, requirement in enumerate(spec.get("requirements", ())):
        for position, text in enumerate(requirement.get("acceptance_criteria", ())):
            rows.append((f"/requirements/{index}/acceptance_criteria/{position}",
                         requirement.get("id"), _one_line(text)))
    for index, text in enumerate(spec.get("acceptance_criteria", ())):
        rows.append((f"/acceptance_criteria/{index}", None, _one_line(text)))
    return rows


def verification_types(text):
    """Return stable verification mechanisms that can prove an acceptance clause."""
    return sorted(name for name, pattern in _VERIFICATION_TYPES.items() if pattern.search(text))


def verify_spec(spec):
    """Check whether a signed specification is concrete enough to plan and test.

    The gate blocks only clearly non-observable criteria.  Cross-cutting risks
    such as missing units or boundary vectors are warnings so they can be
    reviewed without turning ordinary, well-understood specs into false
    negatives.
    """
    content = _dump(spec)
    issues = []
    mechanisms = Counter()
    criteria = _criteria(content)
    if not criteria:
        issues.append(_issue(
            "ACCEPTANCE_MISSING", "/acceptance_criteria",
            "规格没有可枚举的验收条款，无法建立验证契约。",
            severity="error", suggestion="为每条需求补充至少一条可观察的验收结果。",
        ))

    all_text = "\n".join(
        [str(content.get("background", "")), str(content.get("supplemental_text", "")),
         *[str(value) for value in content.get("goals", ())],
         *[text for _, _, text in criteria]]
    )
    for path, requirement_id, text in criteria:
        types = verification_types(text)
        mechanisms.update(types)
        if not types:
            issues.append(_issue(
                "UNVERIFIABLE_ACCEPTANCE", path,
                "验收条款未说明可观察结果或对应验证方式。",
                suggestion="写成纯函数样例、状态序列、DOM/浏览器步骤、网络日志或可访问性检查。",
                requirement_id=requirement_id,
            ))
        if _VAGUE_ACCEPTANCE.fullmatch(text):
            issues.append(_issue(
                "VAGUE_ACCEPTANCE", path,
                f"验收条款“{text}”无法通过固定步骤判定通过或失败。",
                severity="error",
                suggestion="替换为输入、操作、预期输出或边界条件。",
                requirement_id=requirement_id,
            ))
        if _TIME_UNITLESS.search(text) and not _AMBIENT_TIME_UNIT.search(text):
            issues.append(_issue(
                "UNIT_AMBIGUOUS", path,
                "时间类数值未带单位，不同实现可能把毫秒与秒混用。",
                suggestion="明确写出 ms/毫秒或 s/秒，并给出边界样例。",
                requirement_id=requirement_id,
            ))
        if _BOUNDARY_WORDS.search(text) and not _NUMERIC_VECTOR.search(text):
            issues.append(_issue(
                "BOUNDARY_VECTOR_MISSING", path,
                "边界规则缺少成对的正反例或阈值两侧样例。",
                suggestion="补充如 159/160、24/16 与 24/17 的固定输入及预期结果。",
                requirement_id=requirement_id,
            ))

    if "帧回调" in all_text and "移动节拍" in all_text:
        issues.append(_issue(
            "TERM_AMBIGUOUS", "/",
            "同时出现“帧回调”和“移动节拍”，需明确二者是否为同一状态转换基准。",
            suggestion="选定唯一术语，并在时间语义处写明比较基准。",
        ))

    # Unitless examples are more dangerous when the document also declares a
    # related time rule.  Keep one consolidated warning instead of repeating it
    # for every requirement.
    if any(item["code"] == "UNIT_AMBIGUOUS" for item in issues):
        issues.append(_issue(
            "CANONICAL_VECTOR_MISSING", "/",
            "规格含时间规则，但未形成完整的机器可执行 canonical vectors。",
            suggestion="把关键阈值和状态转换写成固定输入/预期输出向量。",
        ))

    blocked = any(item["severity"] == "error" for item in issues)
    return {
        "schema_version": "spec-verifiability/v1",
        "status": "blocked" if blocked else "warnings" if issues else "passed",
        "blocked": blocked,
        "requirement_count": len(content.get("requirements", ())),
        "criterion_count": len(criteria),
        "verification_types": dict(sorted(mechanisms.items())),
        "canonical_vector_count": sum(bool(_NUMERIC_VECTOR.search(text)) for _, _, text in criteria),
        "issues": issues,
    }


def artifact_format(deliverable):
    """Return the transport format declared by a frozen deliverable."""
    text = (
        f"{deliverable.get('id', '')} {deliverable.get('text', '')} "
        f"{deliverable.get('target_path') or ''}"
    )
    if re.search(r"bundle/tar|多文件|文件包|归档包", text, re.I):
        return "bundle/tar"
    path = str(deliverable.get("target_path") or "").replace("\\", "/").casefold()
    textual = path.endswith((".md", ".txt", ".rst"))
    if textual:
        return "artifact/stream"
    return "bundle/json"


def _task_formats(task):
    formats = []
    for item in task.get("deliverables", ()):
        fmt = artifact_format(item)
        if fmt not in formats:
            formats.append(fmt)
    return formats


def _repair_history(rows):
    """Normalize prior failures without allowing paths or unknown payloads into prompts."""
    history = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        issues = []
        source_rows = row.get("issues") or row.get("failures") or row.get("checks") or ()
        for item in source_rows:
            if not isinstance(item, dict):
                continue
            issues.append({
                key: item[key]
                for key in ("code", "message", "path", "deliverable_id", "case_id", "status")
                if isinstance(item.get(key), (str, int, float, bool))
            })
        history.append({
            "attempt": row.get("attempt"),
            "code": row.get("code") or row.get("signature"),
            "issues": issues[:12],
        })
    return history[-8:]


def compile_task_contract(
    task, spec, *, check=None, verification_profile=None,
    canonical_vectors=(), browser_profiles=(), template_packs=(), repair_history=(),
):
    """Compile a frozen task into the current, prompt-safe executable contract."""
    task = _dump(task)
    spec = _dump(spec)
    requirement_map = {row["id"]: row for row in spec.get("requirements", ())}
    referenced = []
    for requirement_id in task.get("source_requirement_ids", ()):
        row = requirement_map.get(requirement_id)
        if row:
            referenced.append(row)
    invariants = list(dict.fromkeys([
        *task.get("acceptance_criteria", ()),
        *[text for row in referenced for text in row.get("acceptance_criteria", ())],
    ]))
    forbidden = [text for text in invariants if _FORBIDDEN.search(text)]
    fixtures = [
        {"source": row.get("id"), "criterion": text}
        for row in referenced
        for text in row.get("acceptance_criteria", ())
        if _NUMERIC_VECTOR.search(text) or re.search(r"输入|给定|示例|步骤|点击|请求|状态", text, re.I)
    ][:16]
    exports = sorted({
        name for name in (check or {}).get("required_names", ())
        if isinstance(name, str) and name
    })
    if task.get("deliverables") and verification_profile is None:
        verification_profile = "static-source/v1"
    formats = _task_formats(task)
    total_artifact_bytes = sum(
        65_536
        if artifact_format(item) == "bundle/tar"
        else 131_072
        if artifact_format(item) == "artifact/stream"
        else 16_384
        for item in task.get("deliverables", ())
    )
    contract = {
        "contract_version": CONTRACT_VERSION,
        "task_id": task.get("task_id"),
        "description_digest": sha256_hex(task.get("description", "")),
        "artifacts": {
            "formats": formats,
            "max_total_bytes": total_artifact_bytes,
            "deliverables": [
                {"id": item.get("id"), "description": item.get("text", ""),
                 **({"target_path": item["target_path"]} if item.get("target_path") else {})}
                for item in task.get("deliverables", ())
            ],
        },
        "api": {"exports": exports},
        "constants": {},
        "invariants": invariants,
        "fixtures": fixtures,
        "forbidden": forbidden,
        "canonical_vectors": list(canonical_vectors),
        "browser_profiles": list(browser_profiles),
        "verification": {
            "profile": verification_profile or "static-source/v1",
            "check": _dump(check) if check else None,
            "min_tests": 1 if check else 0,
        },
        "spec_refs": sorted(task.get("source_requirement_ids", ())),
    }
    if template_packs:
        contract["template_packs"] = list(template_packs)
    contract_hash = sha256_hex(contract)
    result = {
        **contract,
        "contract_hash": contract_hash,
        "spec_refs_digest": sha256_hex([
            {"id": row.get("id"), "text": row.get("text"),
             "acceptance_criteria": row.get("acceptance_criteria", ())}
            for row in referenced
        ]),
        "repair_history": _repair_history(repair_history),
    }
    # The task contract is bounded independently of the model context budget.
    encoded = canonical_json(result).encode("utf-8")
    if len(encoded) > MAX_CONTRACT_BYTES:
        result["fixtures"] = result["fixtures"][:4]
        result["invariants"] = result["invariants"][:12]
        result["repair_history"] = result["repair_history"][-3:]
    return result


def spec_refs_digest(spec, requirement_ids):
    rows = {row["id"]: row for row in _dump(spec).get("requirements", ())}
    return sha256_hex([
        {"id": requirement_id, **rows.get(requirement_id, {})}
        for requirement_id in sorted(requirement_ids)
    ])


def change_classification(parent, current, parent_spec, current_spec):
    """Classify a plan revision so callers can scope re-execution precisely."""
    before = {row["task_id"]: row for row in _dump(parent).get("tasks", ())}
    after = {row["task_id"]: row for row in _dump(current).get("tasks", ())}
    changed = sorted(task_id for task_id in before.keys() | after.keys() if before.get(task_id) != after.get(task_id))
    spec_changed = _dump(parent_spec) != _dump(current_spec)
    verification_changed = any(
        before.get(task_id, {}).get("acceptance_criteria") != after.get(task_id, {}).get("acceptance_criteria")
        for task_id in changed
    )
    documentation_only = bool(changed) and not spec_changed and all(
        any(word in str(after.get(task_id, {}).get("category", "")).casefold()
            for word in ("doc", "documentation", "docs"))
        or any(word in str(after.get(task_id, {}).get("name", "")).casefold()
               for word in ("文档", "说明", "readme"))
        for task_id in changed
    )
    template_changed = any(
        {key: before.get(task_id, {}).get(key) for key in ("dependencies", "assigned_role", "stage", "category")}
        != {key: after.get(task_id, {}).get(key) for key in ("dependencies", "assigned_role", "stage", "category")}
        for task_id in changed
    )
    return {
        "spec_changed": spec_changed,
        "contract_changed": bool(changed),
        "verification_changed": verification_changed,
        "template_changed": template_changed,
        "documentation_only": documentation_only,
        "changed_tasks": changed,
        "affected_tasks": changed,
        "reuse_candidates": sorted(set(before) - set(changed)),
    }


__all__ = [
    "CONTRACT_VERSION",
    "artifact_format",
    "change_classification",
    "compile_task_contract",
    "spec_refs_digest",
    "verification_types",
    "verify_spec",
]
