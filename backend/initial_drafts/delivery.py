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
NETWORK_CLARIFICATION = "首版运行应强制离线，还是必须联网？"
DELIVERY_CLARIFICATION = "首版唯一的交付形式应是哪一种？请填写「交付形式：…」。"
_REVISION = re.compile(r"替换为|修改为|调整为|改为|改成")
_COMPONENT_NETWORK = re.compile(
    r"(?:客户端|服务端|服务器|后端|同步|模块|导入|导出|任务|阶段)(?:时|期间|的?时候|(?:运行)?(?:必须|禁止|不得|仅))"
    r"|(?:登录|认证|离线作业|连接恢复)(?:时|期间|的?时候)"
)
_NETWORK = {
    "offline": re.compile(r"必须离线|仅(?:可|能)?离线|不得联网|禁止联网|\b(?:must be offline|offline only|must not (?:go online|connect to the internet))\b", re.I),
    "online": re.compile(r"必须联网|禁止离线|不得离线|\b(?:must be online|online only|must connect to the internet)\b", re.I),
}
_NATURAL = {
    "platform": re.compile(
        rf"{_PLATFORM}(?:\s*(?:[/、+]|和|及|与)\s*{_PLATFORM})*(?=\s*(?:桌面|手机|端|上|平台|版|[\u3400-\u9fff]{{0,12}}(?:应用|程序|软件)))"
        rf"|(?<=改为){_PLATFORM}(?:应用|软件)?|(?<=改成){_PLATFORM}(?:应用|软件)?", re.I),
    "artifact": re.compile(rf"(?:希望得到|交付|打包(?:成|为)?|输出|生成|提供|得到|最终要)\s*(?:一个\s*)?({_ARTIFACT})", re.I),
    "environment": re.compile(r"必须离线|仅(?:可|能)?离线|离线运行|离线使用|无需联网|断网可用|不得联网|禁止联网|必须联网|仅(?:限)?内网运行"),
    "stack": re.compile(r"^(?:首版)?(?:必须|指定|要求)?\s*(?:使用|采用|用)\s*([A-Za-z][A-Za-z0-9+#./ \-]{0,79}?)\s*(?:开发|实现|编写)$", re.I),
}


def delivery_kind(identifier: str) -> str | None:
    kind = identifier.removeprefix(_PREFIX)
    return kind if identifier.startswith(_PREFIX) and kind in DELIVERY_LABELS else None


def network_requirements(messages) -> tuple[bool, int | None]:
    """识别明确的全局联网冲突与用户裁决，具体场景由讨论与复核判断。"""
    replaced = {message.replaces_answer_seq for message in messages}
    network_questions = {message.seq for message in messages if NETWORK_CLARIFICATION in message.clarification_questions}
    active_modes = set()
    correction_seq = None
    for message in messages:
        if message.kind.value != "user_input" or not message.substantive or message.seq in replaced:
            continue
        modes = set()
        correction = False
        for clause in re.split(r"[。；;！!，,\n]", message.text):
            if _EXPLORATORY.search(clause) or _COMPONENT_NETWORK.search(clause):
                continue
            parts = _REVISION.split(clause)
            choices = {mode for mode, pattern in _NETWORK.items() if pattern.search(parts[-1])}
            modes.update(choices)
            correction |= bool(choices and len(parts) > 1)
        if len(modes) == 1 and (correction or message.reply_to_seq in network_questions):
            active_modes = modes
            correction_seq = message.seq
        else:
            active_modes.update(modes)
    return len(active_modes) > 1, correction_seq


def conflicting_delivery_formats(messages) -> bool:
    """识别首版只允许一种交付形式却明确指定多个不同形式的情况。"""
    replaced = {message.replaces_answer_seq for message in messages}
    questions = {message.seq for message in messages if DELIVERY_CLARIFICATION in message.clarification_questions}
    active = set()
    for message in messages:
        if message.kind.value != "user_input" or not message.substantive or message.seq in replaced:
            continue
        exclusive = set()
        clarified = message.reply_to_seq in questions
        decided = False
        for clause in re.split(r"[。；;！!，,\n]", message.text):
            if _EXPLORATORY.search(clause):
                continue
            match = re.fullmatch(
                rf"\s*(?:{_LABELS['artifact']})\s*(?P<separator>[:：]|{_REVISION.pattern})\s*"
                rf"(?P<exclusive>仅(?:限|交付|提供)?|只(?:能|交付|提供))?\s*(?P<artifact>{_ARTIFACT})\s*",
                clause, re.I,
            )
            if not match:
                continue
            correction = clarified or match["separator"] not in (":", "：")
            if match["exclusive"] or correction:
                artifact = match["artifact"].casefold().strip(".")
                exclusive.add("web" if artifact not in {"exe", "apk"} else artifact)
                decided |= correction
        if decided and len(exclusive) == 1:
            active = exclusive
        else:
            active.update(exclusive)
    return len(active) > 1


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
            clause = _REVISION.split(clause)[-1].strip()
            for kind, pattern in _NATURAL.items():
                if kind == "environment" and _COMPONENT_NETWORK.search(clause):
                    continue
                match = pattern.search(clause)
                if match:
                    values[kind] = match[1] if match.lastindex else match[0]
    return values


def merge_delivery_constraints(messages, constraints, *, network_correction_seq=None) -> tuple[HardConstraint, ...]:
    def still_active(item):
        if not network_correction_seq or item.origin != "user" or max(item.source_seqs) >= network_correction_seq:
            return True
        text = re.sub(r"^(?:首版(?:软件|应用|系统)?|软件|应用|系统)\s*", "", item.text.removesuffix("运行")).strip()
        return not any(pattern.fullmatch(text) for pattern in _NETWORK.values())

    merged = {item.id: item for item in constraints if still_active(item)}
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
