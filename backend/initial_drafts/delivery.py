"""Conservative extraction of explicit delivery evidence into existing hard constraints."""

import re

from discussion_orchestration.delivery_constraints import DELIVERY_LABELS

from .contracts import HardConstraint

_PREFIX = "delivery-"


def identifier(tokens):
    return rf"(?<![A-Za-z0-9_])(?:{tokens})(?![A-Za-z0-9_])"


PLATFORMS = {
    "windows": identifier("Windows"), "android": identifier("Android") + "|安卓",
    "web": identifier("Web") + "|网页|浏览器", "ios": identifier("iOS|iPhone"),
    "macos": identifier("macOS"), "linux": identifier("Linux"),
}
ARTIFACTS = {
    "windows": identifier("EXE|MSI"), "android": identifier("APK|AAB"),
    "web": r"可部署(?:的)?\s*(?:Web|网页)\s*应用|deployable web",
}
_PLATFORM = "(?:" + "|".join(PLATFORMS.values()) + ")"
_ARTIFACT = r"\.?(?:" + "|".join(ARTIFACTS.values()) + ")"
_LABELS = {
    "software": r"软件类型|应用类型",
    "platform": r"(?:目标|运行|交付)平台|平台",
    "artifact": r"交付形式|交付物|最终成果",
    "environment": r"运行环境|网络要求|联网要求",
    "stack": r"技术栈|指定技术",
    "build": r"构建(?:约束|要求)|部署(?:约束|要求)",
}
_UNDECIDED = re.compile(r"暂未确定|未确定|未指定|尚不明确|待确认|待定|先讨论|由\s*Agent\s*推荐|(?<![A-Za-z0-9_])TBD(?![A-Za-z0-9_])", re.I)
_EXPLORATORY = re.compile(r"比较|还是|或者|二选一|可否|是否|能否|考虑|例如|比如|推荐|建议|也许|不确定|不需要|不要|不想|\b(?:or|compare|maybe)\b|[？?]", re.I)
_NEGATED = re.compile(r"(?:不|不得|禁止|无需|避免|没有|非)(?:再|需要)?\s*(?:生成|输出|提供|交付|支持|选择|使用|开发|采用|打包|导出|包含|是|做|要|用)|(?:不|非|无需|排除)\s*(?=[A-Za-z])|(?<![a-z])(?:no|not|without|never)(?![a-z])", re.I)


# Keep the premise with its consequences. Commas alone do not end a condition.
_CONTEXT = re.compile(
    r"备选|候选方案|不打算|不排除|不计划|(?:要求|需求|已)(?:取消|撤销|作废)|(?:确认|批准|同意|通过)(?:之)?后|"
    r"如果|假如|若|除非|只有|除[^，。；\n]{1,40}外|(?:当|在)[^，。；\n]{1,30}时|才(?:能|可|允许)|"
    r"未来|后续|以后|下一版|二期|届时|原(?:先|计划)|曾经|之前|将来|"
    r"并非|不是不|不(?:能|删除|新增|修改|变更|要求|强制|一定|必|考虑)|没有确定|(?:^|[：:，,])\s*(?:它|该项|前者|后者|上述|这项)|"
    r"\b(?:if|unless|only when|later|previously|might|could|would|optional)\b", re.I)
_CURRENT = re.compile(r"^(?:现在|目前|当前|本版|首版|最终)(?:明确|决定)?(?:改为|改成|调整为|只|仅|必须|确定)")
_PROHIBITION = re.compile(r"^(?:首版|本版)?(?:禁止|不得|严禁)(?!不|禁止)[^，,。；;！!？?]+")


def needs_context(text):
    return bool(_CONTEXT.search(text) or _EXPLORATORY.search(text) or _UNDECIDED.search(text))


def scoped_sentences(text):
    alternative = False
    for sentence in re.split(r"[。；;！!\n]", text):
        sentence = sentence.strip()
        if _CURRENT.match(sentence):
            alternative = False
        if re.search(r"以下.*(?:备选|候选)|(?:备选|候选)方案\s*[:：]?$", sentence):
            alternative = True
        yield sentence, alternative


def outside_alternatives(text):
    """Mask optional sentences while keeping offsets, delimiters and original evidence intact."""
    result = list(text)
    offset = 0
    for sentence, alternative in scoped_sentences(text):
        if not sentence:
            continue
        start = text.index(sentence, offset)
        offset = start + len(sentence)
        if alternative:
            result[start:offset] = " " * len(sentence)
    return "".join(result)


def current_clauses(text):
    for sentence, alternative in scoped_sentences(text):
        if alternative or re.search(r"(?:取消|撤销|作废)\s*$", sentence):
            continue
        pending = False
        for part in re.split(r"[，,]|但(?:是)?|而是", sentence):
            part = part.strip()
            if _CURRENT.match(part) and not re.search(r"如果|假如|若|除非|只有", sentence):
                pending = False
            pending |= bool(_CONTEXT.search(part) or _EXPLORATORY.search(part) and not _NEGATED.search(part))
            if part and not pending:
                yield part


def positive_delivery_clauses(lines):
    for line in lines:
        for part in current_clauses(line):
            if not needs_context(part) and not _NEGATED.search(part):
                yield _REVISION.split(part)[-1].strip()


def explicit_constraint(text):
    """Never promote a stripped fragment of a conditional or negative sentence."""
    return bool(text and not needs_context(text) and not _REVISION.search(text)
                and (not _NEGATED.search(text) or _PROHIBITION.fullmatch(text)))


def explicit_prohibitions(text):
    for sentence, alternative in scoped_sentences(text):
        if alternative or needs_context(sentence) or _REVISION.search(sentence):
            continue
        parts = re.split("[，,]", sentence)
        if len(parts) == 2 and _NATURAL["exclusive_stack"].fullmatch(parts[0].strip()):
            parts = parts[1:]
        if len(parts) == 1 and _PROHIBITION.fullmatch(parts[0].strip()):
            yield parts[0].strip()


def quoted_mandate(quote, source):
    return any(sentence.strip() == quote.strip("。；;！! ") and explicit_constraint(sentence.strip())
               and re.search(r"必须|禁止|不得|仅限|只允许|\bmust\b", sentence, re.I)
               for sentence, alternative in scoped_sentences(source) if not alternative)


def contextual_quote(quote, source):
    if not quote or quote not in source:
        return False
    if not delivery_values(quote):
        return True
    # The source index includes sentence terminators. scoped_sentences removes them.
    # Strip only those delimiters, after requiring a verbatim match in the raw source.
    clause = quote.rstrip("。；;！!\n").strip()
    return any(not alternative and clause in sentence and delivery_values(quote).items() <= delivery_values(sentence).items()
               for sentence, alternative in scoped_sentences(source))


NETWORK_CLARIFICATION = "首版运行应强制离线，还是必须联网？"
DELIVERY_CLARIFICATION = "首版唯一的交付形式应是哪一种？请填写「交付形式：…」。"
_REVISION = re.compile(r"替换为|修改为|调整为|改为|改成")
_COMPONENT_NETWORK = re.compile(
    r"(?:客户端|服务端|服务器|后端|同步|功能|模块|导入|导出|任务|阶段)(?:时|期间|的?时候|(?:运行)?(?:必须|禁止|不得|仅))"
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
    "exclusive_stack": re.compile(r"^(?:首版|本版)?(?:只|仅)(?:允许)?(?:采用|使用)\s*([A-Za-z][A-Za-z0-9+#./ \-]{0,70}(?:标准库|框架|语言)?)$"),
    "stack": re.compile(r"^(?:首版)?(?:必须|指定|要求)?\s*(?:使用|采用|用)\s*([A-Za-z][A-Za-z0-9+#./ \-]{0,79}?)\s*(?:开发|实现|编写)$", re.I),
}


def delivery_kind(identifier: str) -> str | None:
    kind = identifier.removeprefix(_PREFIX)
    return kind if identifier.startswith(_PREFIX) and kind in DELIVERY_LABELS else None


def global_network_clauses(lines):
    return [part for part in positive_delivery_clauses(lines) if not _COMPONENT_NETWORK.search(part)]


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
        for clause in current_clauses(message.text):
            if needs_context(clause) or _COMPONENT_NETWORK.search(clause) or _NEGATED.search(clause):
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


_EXCLUSIVE = r"仅(?:限|交付|提供)?|只(?:能|交付|提供)"
_ARTIFACT_CLAIM = re.compile(
    rf"(?:{_LABELS['artifact']})\s*(?P<separator>[:：]|{_REVISION.pattern})\s*"
    rf"(?P<exclusive>{_EXCLUSIVE})?\s*(?P<artifact>{_ARTIFACT})", re.I,
)


def _artifact_key(value):
    """Compare concrete formats without changing the user's original wording."""
    match = re.fullmatch(rf"(?:{_EXCLUSIVE})?\s*({_ARTIFACT})", value, re.I)
    name = (match[1] if match else value).casefold().lstrip(".")
    return "deployable web" if re.fullmatch(ARTIFACTS["web"], name, re.I) else name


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
        for clause in current_clauses(message.text):
            match = _ARTIFACT_CLAIM.fullmatch(clause)
            if not match:
                continue
            correction = clarified or match["separator"] not in (":", "：")
            if match["exclusive"] or correction:
                exclusive.add(_artifact_key(match["artifact"]))
                decided |= correction
        retired = withdrawn_artifacts(message.text)
        active.difference_update(retired)
        exclusive.difference_update(retired)
        if decided and len(exclusive) == 1:
            active = exclusive
        else:
            active.update(exclusive)
    return len(active) > 1


def withdrawn_artifacts(text):
    """Only an explicit, unconditional withdrawal can retire a named artifact."""
    retired = set()
    for sentence, alternative in scoped_sentences(text):
        if alternative:
            continue
        if match := _WITHDRAW.fullmatch(sentence):
            retired.add(_artifact_key(match[1]))
        elif retired:
            for part in positive_delivery_clauses([sentence]):
                if match := _ARTIFACT_CLAIM.fullmatch(part):
                    retired.discard(_artifact_key(match["artifact"]))
                elif match := _NATURAL["artifact"].search(part):
                    retired.discard(_artifact_key(match[1]))
    return retired


def standalone_artifact(text):
    match = re.fullmatch(rf"(?:必须)?(?:生成|交付|输出|提供)\s*({_ARTIFACT})", text, re.I)
    return _artifact_key(match[1]) if match else None


def delivery_values(text: str, *, conflicts=None) -> dict[str, str | None]:
    """Return verbatim values. A labelled undecided answer retires an earlier value."""
    values = {}
    ambiguous = set()

    def record(kind, value, revision=False):
        if revision or value is None:
            ambiguous.discard(kind)
        elif values.get(kind) and values[kind].casefold() != value.casefold():
            ambiguous.add(kind)
        values[kind] = value

    for raw in current_clauses(text):
        clause = re.sub(r"^\s*回答\s*[:：]\s*", "", raw).strip()
        if not clause:
            continue
        for kind, pattern in _LABELS.items():
            match = re.fullmatch(rf"(?:{pattern})\s*[:：]\s*(.+)", clause, re.I)
            if match:
                value = match[1].strip()
                if _UNDECIDED.search(value):
                    record(kind, None)
                elif (not _EXPLORATORY.search(value) and len(value) <= 100
                      and not _NEGATED.search(value) and not (kind == "environment" and _COMPONENT_NETWORK.search(value))):
                    record(kind, value)
                break
        else:
            if _EXPLORATORY.search(clause) or _UNDECIDED.search(clause):
                continue
            if _NEGATED.search(clause):
                continue
            revision = bool(_REVISION.search(clause))
            clause = _REVISION.split(clause)[-1].strip()
            for kind, pattern in _NATURAL.items():
                if kind == "environment" and _COMPONENT_NETWORK.search(clause):
                    continue
                match = pattern.search(clause)
                if match:
                    record(kind.removeprefix("exclusive_"), match[1] if match.lastindex else match[0], revision)
    if values.get("artifact") and _artifact_key(values["artifact"]) in withdrawn_artifacts(text):
        del values["artifact"]
    if conflicts is not None:
        conflicts.update(ambiguous)
    return {key: value for key, value in values.items() if key not in ambiguous}


_WITHDRAW = re.compile(
    rf"(?:生成|交付|提供|输出|打包)\s*({_ARTIFACT})\s*(?:的)?(?:要求|需求)?(?:已经|已)?(?:取消|撤销|作废)", re.I)


def merge_delivery_constraints(messages, constraints, *, network_correction_seq=None) -> tuple[HardConstraint, ...]:
    def still_active(item):
        if not network_correction_seq or item.origin != "user" or max(item.source_seqs) >= network_correction_seq:
            return True
        text = re.sub(r"^(?:首版(?:软件|应用|系统)?|软件|应用|系统)\s*", "", item.text.removesuffix("运行")).strip()
        return not any(pattern.fullmatch(text) for pattern in _NETWORK.values())

    merged = {item.id: item for item in constraints if still_active(item)}
    for message in messages:
        values = delivery_values(message.text)
        retired = withdrawn_artifacts(message.text)
        if retired:
            for key, item in list(merged.items()):
                if item.origin != "user" or not item.source_seqs or message.seq < max(item.source_seqs):
                    continue
                artifact = _artifact_key(item.text) if key == "delivery-artifact" else standalone_artifact(item.text)
                if artifact in retired:
                    del merged[key]
        for kind, value in values.items():
            key = f"{_PREFIX}{kind}"
            existing = merged.get(key)
            if existing and max(existing.source_seqs, default=0) > message.seq:
                continue
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = HardConstraint(id=key, text=value, origin="user", source_seqs=(message.seq,))
    return tuple(merged.values())


def _cited_delivery_detail(label, detail, source):
    """Match whole clauses in order, including a joined restriction from the same sentence."""
    # A paraphrase must not gain authority by matching part of a negated clause.
    original = [part.strip() for part in re.split(r"[，,]", detail)]
    for sentence, alternative in scoped_sentences(source):
        if alternative:
            continue
        clauses = list(current_clauses(sentence))
        if not clauses or re.sub(rf"^{label}\s*[:：]\s*", "", clauses[0]) != original[0]:
            continue
        if clauses[1:len(original)] == original[1:]:
            return True
        # A final restriction may be joined to the preceding clause with 且.
        head, sep, tail = original[-1].partition("且")
        if sep and head and clauses[1:len(original)] == [*original[1:-1], head]:
            restriction = re.sub(r"^(?:页面|应用|系统)(?=不|不得|禁止)", "", tail)
            if restriction.startswith(("不", "禁止")) and restriction in clauses[len(original):]:
                return True
    return False


def _runtime_details(constraints, sources):
    """Recover a literal environment list without assigning a new delivery constraint."""
    entries = [item for item in constraints if item.target_id == "delivery-environment"]
    if (len(entries) != 1 or len(sources) != 1 or any(c.target_id == "delivery-stack" for c in constraints)):
        return ()
    entry = entries[0].content
    seq, text = next(iter(sources.items()))
    if set(entry.get("source_seqs", ())) != {seq} or re.search(r"改用|改为|撤销|作废|不再", text):
        return ()
    matches = []
    for sentence, alternative in scoped_sentences(text):
        if alternative or not explicit_constraint(sentence):
            continue
        m = re.fullmatch(rf"运行环境\s*[:：]\s*{re.escape(entry['text'])}\s*[，,](.+)", sentence)
        if m:
            terms = [term.strip() for term in re.split("[，,]", m[1])]
            if all(re.fullmatch(r"[\w .+#()/-]{1,80}", term) and re.search("[A-Za-z]", term)
                   and not re.search("允许|可选|可用|可使用|可采用|或|不|禁止|无需", term) for term in terms):
                matches.append(tuple(terms))
    return matches[0] if len(matches) == 1 else ()


def _runtime_restatements(lines, base, terms):
    """Recognise only a complete, ordered restatement, never a subset or a version change."""
    def parts(value):
        return [part.strip() for part in re.split(r"[，,、]|\s+和\s+", value)]

    expected = parts("，".join(terms))
    if not all(re.search("[a-zA-Z]", part) for part in expected):
        return set()
    grouped = {}
    for line in lines:
        match = re.fullmatch(r"(技术栈|运行环境)\s*[:：]\s*(.+)", line.strip().removesuffix("。"))
        if match and match[2] != base:
            grouped.setdefault(match[1], []).append((line, parts(match[2])))
    duplicates = set()
    for group in grouped.values():
        actual = [part for _, values in group for part in values]
        if actual in (expected, [base, *expected]):
            duplicates.update(line for line, _ in group)
    return duplicates


def candidate_delivery_fields(content: dict, constraints, messages=(), *, initial_contract=False) -> dict:
    """Project the scoped working-draft values into the unmodified v1.0 schema."""
    additions = {}
    sources = {m.seq: m.text for m in messages if m.role == "user"}
    result = dict(content)
    for entry in constraints:
        kind = delivery_kind(entry.target_id)
        if not kind:
            continue
        field = "delivery_requirements" if kind in {"software", "platform", "artifact"} else "technical_constraints"
        label, value = DELIVERY_LABELS[kind], entry.content["text"]
        additions.setdefault(field, {})[label] = value
        # A repeated label in the other section may include verbatim user detail.
        # Preserve that detail as prose; never treat a prefix alone as approval.
        other = "technical_constraints" if field == "delivery_requirements" else "delivery_requirements"
        for index, line in enumerate(result.get(other, ())):
            if not isinstance(line, str):
                continue
            match = re.fullmatch(rf"{label}\s*[:：]\s*({re.escape(value)}[，,][^；;。]+)。?", line.strip())
            if match and any(_cited_delivery_detail(label, match[1], sources.get(seq, ""))
                             for seq in entry.content.get("source_seqs", ())):
                result[other] = list(result[other])
                result[other][index] = label + "为" + match[1] + "。"
    for field, values in additions.items():
        result[field] = replace_delivery_lines(result.get(field, ()), values)
    if initial_contract and (terms := _runtime_details(constraints, sources)):
        # Only exact, whole terms can be returned to the original environment list.
        # An unapproved technology, partial version or compound assertion still fails validation.
        base = additions["technical_constraints"]["运行环境"]
        suffix = "，".join(terms)
        detail = "运行环境补充：" + suffix
        redundant = {base, *terms, suffix, "运行环境为" + base + "，" + suffix}

        def duplicate(line):
            literal = line.strip().removesuffix("。")
            stack = re.fullmatch(r"技术栈\s*[:：]\s*(.+)", literal)
            return literal in redundant or (stack and stack[1] in terms)

        for field in ("delivery_requirements", "technical_constraints"):
            if field in result:
                repeated = _runtime_restatements(result[field], base, terms)
                result[field] = [line for line in result[field] if line not in repeated and not duplicate(line)]
        if detail not in result["technical_constraints"]:
            result["technical_constraints"].append(detail)
    return result


# Only a positive, standalone deliverable assertion can override missing labels.
_WEB_DELIVERY = re.compile(
    r"(?:交付|提供|提交)(?:为|一个|一份)?\s*(?:(?:[^，。；]{1,36}的|可(?:直接)?(?:运行|部署))\s*)?"
    r"(?:单页|静态)?\s*(?:Web\s*应用|网页(?:应用|文件)?)", re.I)


# A named app can carry scope and feature requirements. Recognize it as evidence
# without allowing replace_delivery_lines to drop that text on platform changes.
_NAMED_WEB_APP = re.compile(
    r"(?:交付|提供|提交)(?:为)?\s*"
    r"(?:(?!取消|放弃|改成|而非|并非|不再|无需|或|替代)[\u3400-\u9fffA-Za-z0-9 ·-]){1,64}"
    r"(?:Web|网页)\s*应用", re.I)


def explicit_web_delivery(lines):
    return any(_WEB_DELIVERY.fullmatch(clause) or _NAMED_WEB_APP.fullmatch(clause)
               for clause in positive_delivery_clauses(lines))


def delivery_conflict(lines):
    """Only compare affirmative artifacts against explicitly labelled platform(s)."""
    positive = tuple(positive_delivery_clauses(lines))
    labels = [line for line in positive if re.match(r"^(?:目标|运行)平台\s*[:：]", line)]
    platforms = {k for k, pattern in PLATFORMS.items() if any(re.search(pattern, s, re.I) for s in labels)}
    products = {k for k, pattern in ARTIFACTS.items() if any(re.search(pattern, s, re.I) for s in positive)}
    if explicit_web_delivery(lines):
        products.add("web")
    return bool(platforms and products - platforms)


def replace_delivery_lines(previous, updates, *, migration=False):
    unchanged = [item for item in previous if re.split("[:：]", item, maxsplit=1)[0].strip() not in updates]
    if migration and "目标平台" in updates and "交付形式" in updates and not re.search(
            PLATFORMS["web"], updates["目标平台"], re.I):
        # Explicit platform switch only. Never discard compound lines containing other constraints.
        unchanged = [line for line in unchanged if not _WEB_DELIVERY.fullmatch(line.strip(" 。"))]
    return [*(f"{label}：{value}" for label, value in updates.items()), *unchanged]
