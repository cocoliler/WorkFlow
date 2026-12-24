"""Version-bound delivery constraint projection for signed designs and references."""

import re
import unicodedata

DELIVERY_LABELS = {
    "software": "软件类型",
    "platform": "目标平台",
    "artifact": "交付形式",
    "environment": "运行环境",
    "stack": "技术栈",
    "build": "构建约束",
}

_LABEL_SEPARATOR = re.compile(r"[；;]\s*(?=(?:" + "|".join(map(re.escape, DELIVERY_LABELS.values())) + r")\s*[:：])")


def normalized_delivery_value(value):
    # A Chinese sentence terminator is prose punctuation. Keep dots in versions and file names.
    return " ".join(unicodedata.normalize("NFKC", value).split()).removesuffix("。").rstrip().casefold()


def delivery_lines(content):
    labels = {label: kind for kind, label in DELIVERY_LABELS.items()}
    for field in ("delivery_requirements", "technical_constraints"):
        for index, line in enumerate(content.get(field, ())):
            # Multiple explicit labels can share a line and its evidence pointer.
            if re.split("[:：]", line, maxsplit=1)[0].strip() not in labels:
                continue
            for clause in _LABEL_SEPARATOR.split(line):
                parts = re.split("[:：]", clause, maxsplit=1)
                if len(parts) == 2 and (kind := labels.get(parts[0].strip())):
                    yield kind, field, index, parts[1].strip()


def _invalid_delivery(kind):
    return ValueError(f"{DELIVERY_LABELS[kind]}（delivery-{kind}）与有效约束或批准来源不一致")


def _apply_delivery(rows, content, patch, approved):
    values = {}
    for kind, field, _, value in delivery_lines(content):
        if kind in values and normalized_delivery_value(values[kind][1]) != normalized_delivery_value(value):
            raise _invalid_delivery(kind)
        values[kind] = (field, value)
    for kind in DELIVERY_LABELS:
        key = f"delivery-{kind}"
        prior = rows.get(key)
        field, value = values.get(kind, ("delivery_requirements" if kind in {"software", "platform", "artifact"}
                                         else "technical_constraints", None))
        if not prior and value is None:
            continue
        if prior and value and normalized_delivery_value(prior["text"]) == normalized_delivery_value(value):
            rows[key] = {**prior, "text": value}
            continue
        seq = patch.get("user_approval_seq")
        if (field not in patch.get("review_focus", ()) or not approved
                or prior and prior["origin"] == "enterprise" or value == ""):
            raise _invalid_delivery(kind)
        if value is None:
            del rows[key]
        else:
            rows[key] = {"id": key, "text": value, "origin": "user", "rule_ref": None, "source_seqs": [seq]}


def validate_candidate_delivery(content, constraints):
    """Use the signing rules before review, with no patch approvals."""
    rows = {item["id"]: item for item in constraints}
    _apply_delivery(rows, content, {}, False)


def effective_constraints(session, draft, constraints):
    """Apply only evidenced field changes along this candidate's patch ancestry."""
    rows = {item["id"]: item for item in constraints}
    if len(rows) != len(constraints):
        raise ValueError("工作稿包含重复约束 ID")
    parents = {item.draft_id: item for item in session.drafts}
    chain = [draft]
    while chain[-1].patch_metadata:
        child = chain[-1]
        parent = parents.get(child.parent_id)
        if not parent or parent.version >= child.version or parent.based_on_working_draft_id != child.based_on_working_draft_id:
            raise ValueError("交付目标的候选版本来源无效")
        chain.append(parent)
    approvals = {(m.seq, ref) for m in session.messages if m.role.value == "user" and m.kind.value == "decision"
                 for ref in m.item_refs}
    for version in reversed(chain):
        patch = version.patch_metadata or {}
        approved = bool(patch) and (patch.get("user_approval_seq"), version.draft_id) in approvals
        _apply_delivery(rows, version.content, patch, approved)
    return list(rows.values())
