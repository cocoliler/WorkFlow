"""Candidate consolidation. Keep uncertain matches for explicit human approval."""
from collections import Counter, defaultdict
from hashlib import sha256
import re
import unicodedata

from .errors import ApiError


def tentative(item):
    return bool(item.get("source_seqs") and re.match(
        r"^(?:【(?:待验证|暂定|待确认|备选策略|未确认)[^】]*】|(?:暂定策略|待验证策略|待确认策略)[：:])",
        item["text"].strip()))


def features(text):
    text = unicodedata.normalize("NFKC", text).lower()
    for alias, canonical in (("断网", "离线"), ("恢复网络", "联网"), ("网络恢复", "联网"),
                             ("添加", "新增"), ("创建", "新增"), ("相同标题", "同名"),
                             ("自动上传", "自动同步"), ("不能", "不得"), ("禁止", "不得")):
        text = text.replace(alias, canonical)
    text = re.sub(r"[^\w]", "", text)
    return {text[i:i+2] for i in range(len(text)-1)}


def suggestions(rows):
    # Compare across all modules and pages. Never merge a suggestion automatically.
    index = defaultdict(list)
    sizes = {}
    result = []
    for item in rows:
        rid = item["id"]
        if tentative(item):
            result.append({"id": rid, "target": None})
            continue
        grams = features(item["text"])
        if len(grams) < 4:
            continue
        counts = Counter(key for gram in grams for key in index[item.get("kind"), gram])
        score, target = max(((2*n / (len(grams)+sizes[key]), key) for key, n in counts.items()),
                            default=(0, ""))
        if score >= .48:
            result.append({"id": rid, "target": target})
        else:
            sizes[rid] = len(grams)
            for gram in grams:
                index[item.get("kind"), gram].append(rid)
    return result


def behavior_key(item):
    # Retain case, numbers, operators and negation. Fuzzy matches need confirmation.
    text = item["text"].strip().rstrip("。")
    for variant, canonical in (("断网时", "离线时"), ("恢复网络后", "网络恢复后"),
                               ("不允许", "不得"), ("不能", "不得")):
        text = text.replace(variant, canonical)
    return item.get("kind"), item.get("priority"), text


def automatic(rows, prior):
    seen, choices = {}, {}
    for item in sorted(rows, key=lambda row: row["id"] not in prior):
        rid = item["id"]
        if tentative(item):
            choices[rid] = None
            continue
        key = behavior_key(item)
        target = seen.setdefault(key, rid)
        # Existing IDs require an explicit merge decision and lineage.
        if target != rid and rid not in prior:
            choices[rid] = target
    return choices


def consolidate(content, prior, choices, *, revision=False):
    rows = {row["id"]: dict(row) for row in content["requirements"]}
    if not choices or len(rows) != len(content["requirements"]) or len(rows) == len(choices):
        return content
    decisions = list(content.get("design_decisions", ()))
    changes = [] if revision else list(content.get("requirement_changes", ()))
    lineage = {row["previous_id"]: dict(row) for row in changes}
    for rid, target in choices.items():
        source = rows.pop(rid)
        if target is None:
            key = "POL-" + sha256((rid + source["text"]).encode()).hexdigest()[:16]
            if not any(d["id"] == key for d in decisions):
                decisions.append(dict(id=key, topic=f"待裁决策略 · {rid}", conclusion=source["text"],
                                      rationale="尚未确认，不作为正式验收条件。", status="deferred",
                                      tradeoffs=source.get("acceptance_criteria", []),
                                      module_ids=source.get("module_ids", []), requirement_ids=[],
                                      source_seqs=source["source_seqs"]))
            reason = f"转为待裁决策略 {key}"
        else:
            keep = rows[target]
            for field in ("source_seqs", "acceptance_criteria", "covers", "constraint_ids", "module_ids"):
                if field in keep or field in source:
                    keep[field] = list(dict.fromkeys([*keep.get(field, ()), *source.get(field, ())]))
            if keep.get("module_ids"):
                keep["scope"] = "modules"
            reason = f"合并至 {target}，保留来源和验收条件"
        if rid in prior:
            lineage[rid] = {"previous_id": rid, "replacement_ids": [target] if target else [], "reason": reason}

    def remap(ids):
        return list(dict.fromkeys(choices.get(key, key) for key in ids if choices.get(key, key)))
    for change in lineage.values():
        change["replacement_ids"] = remap(change["replacement_ids"])
    result = {**content, "requirements": list(rows.values()), "requirement_changes": list(lineage.values()),
              "removed_requirement_ids": sorted(prior - rows.keys()),
              "design_decisions": [{**d, "requirement_ids": remap(d.get("requirement_ids", ()))} for d in decisions]}
    return result


def selected(content, ids):
    rows = content["requirements"]
    options = {x["id"]: x["target"] for x in suggestions(rows)}
    if (not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in options for i in ids)
            or len(set(ids)) != len(ids) or len(ids) >= len(rows)):
        raise ApiError("VALIDATION_FAILED", "请重新核对整理项，并至少保留一条正式需求", status=422)
    return consolidate(content, {i["id"] for i in rows}, {i: options[i] for i in ids}, revision=True)
