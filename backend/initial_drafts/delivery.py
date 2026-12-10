"""Conservative extraction of explicit delivery evidence into existing hard constraints."""

import re

from .contracts import HardConstraint


DELIVERY_LABELS = {
    "software": "软件类型",
    "platform": "目标平台",
    "artifact": "交付形式",
    "environment": "运行环境",
    "stack": "技术栈",
    "build": "构建约束",
}
_PREFIX = "delivery-"
_PLATFORM = r"(?:\bWindows\b|\bAndroid\b|安卓|\bWeb\b|网页|\biOS\b|\bmacOS\b|\bLinux\b)"
_ARTIFACT = r"(?:\.?\bEXE\b|\.?\bAPK\b|可部署(?:的)?\s*(?:Web|网页)\s*应用)"
_LABELS = {
    "software": r"软件类型|应用类型",
    "platform": r"(?:目标|运行|交付)平台|平台",
    "artifact": r"交付形式|交付物|最终成果",
    "environment": r"运行环境|网络要求|联网要求",
    "stack": r"技术栈|指定技术",
    "build": r"构建(?:约束|要求)|部署(?:约束|要求)",
}
_UNDECIDED = re.compile(r"暂未确定|尚未确定|待确认|待定|先讨论|由\s*Agent\s*推荐|\bTBD\b", re.I)
_EXPLORATORY = re.compile(r"比较|还是|或者|二选一|可否|是否|能否|考虑|例如|比如|推荐|建议|也许|不确定|不需要|不要|不想|\b(?:or|compare|maybe)\b|[？?]", re.I)
_NATURAL = {
    "platform": re.compile(
        rf"{_PLATFORM}(?:\s*(?:[/、+]|和|及|与)\s*{_PLATFORM})*(?=\s*(?:桌面|手机|端|上|平台|版|[\u3400-\u9fff]{{0,12}}(?:应用|程序|软件)))"
        rf"|(?<=改为){_PLATFORM}(?:应用|软件)?|(?<=改成){_PLATFORM}(?:应用|软件)?", re.I),
    "artifact": re.compile(rf"(?:希望得到|交付|打包(?:成|为)?|输出|生成|提供|得到|最终要)\s*(?:一个\s*)?({_ARTIFACT})", re.I),
    "environment": re.compile(r"离线运行|离线使用|无需联网|断网可用|必须联网|仅(?:限)?内网运行"),
    "stack": re.compile(r"^(?:首版)?(?:必须|指定|要求)?\s*(?:使用|采用|用)\s*([A-Za-z][A-Za-z0-9+#./ \-]{0,79}?)\s*(?:开发|实现|编写)$", re.I),
}


def delivery_kind(identifier: str) -> str | None:
    kind = identifier.removeprefix(_PREFIX)
    return kind if identifier.startswith(_PREFIX) and kind in DELIVERY_LABELS else None


def conflicting_network_requirements(text: str) -> bool:
    """只捕捉同一输入中互斥的明确联网要求，探索性文字交现有讨论处理。"""
    clauses = [clause for clause in re.split(r"[。；;！!，,\n]", text) if not _EXPLORATORY.search(clause)]
    offline = any(re.search(r"必须离线|仅可离线|不得联网|禁止联网", clause) for clause in clauses)
    online = any(re.search(r"必须联网|禁止离线|不得离线", clause) for clause in clauses)
    return offline and online


def delivery_values(text: str) -> dict[str, str | None]:
    """Return verbatim values. A labelled undecided answer retires an earlier value."""
    values = {}
    for raw in re.split(r"[。；;！!，,\n]", text):
        clause = re.sub(r"^\s*回答\s*[:：]\s*", "", raw).strip()
        if not clause:
            continue
        for kind, pattern in _LABELS.items():
            match = re.fullmatch(rf"(?:{pattern})\s*[:：]\s*(.+)", clause, re.I)
            if match:
                value = match[1].strip()
                if _UNDECIDED.search(value):
                    values[kind] = None
                elif not _EXPLORATORY.search(value) and len(value) <= 100:
                    values[kind] = value
                break
        else:
            if _EXPLORATORY.search(clause):
                continue
            clause = re.split(r"替换为|修改为|调整为|改为|改成", clause)[-1].strip()
            for kind, pattern in _NATURAL.items():
                match = pattern.search(clause)
                if match:
                    values[kind] = match[1] if match.lastindex else match[0]
    return values


def merge_delivery_constraints(messages, constraints) -> tuple[HardConstraint, ...]:
    merged = {item.id: item for item in constraints}
    for message in messages:
        for kind, value in delivery_values(message.text).items():
            key = f"{_PREFIX}{kind}"
            existing = merged.get(key)
            if existing and max(existing.source_seqs, default=0) > message.seq:
                continue
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = HardConstraint(id=key, text=value, origin="user", source_seqs=(message.seq,))
    return tuple(merged.values())


def candidate_delivery_fields(content: dict, constraints) -> dict:
    """Project the scoped working-draft values into the unmodified v1.0 schema."""
    additions = {}
    for entry in constraints:
        kind = delivery_kind(entry.target_id)
        if not kind:
            continue
        field = "delivery_requirements" if kind in {"software", "platform", "artifact"} else "technical_constraints"
        additions.setdefault(field, {})[DELIVERY_LABELS[kind]] = entry.content["text"]
    result = dict(content)
    for field, values in additions.items():
        result[field] = replace_delivery_lines(content.get(field, ()), values)
    return result


def replace_delivery_lines(previous, updates):
    unchanged = [item for item in previous if re.split("[:：]", item, maxsplit=1)[0] not in updates]
    return [*(f"{label}：{value}" for label, value in updates.items()), *unchanged]
