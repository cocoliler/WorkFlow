"""Shared evidence boundaries for the frozen review and the handoff check."""
import re

from backend.initial_drafts.delivery import contextual_quote


FAILURE_EVENT = re.compile(r"写入.{0,6}(?:失败|拒绝)|保存失败|错误发生时|失败当下")
RELOAD_EVENT = re.compile(r"刷新|重新(?:打开|加载)|重启后")
PRIOR_FAILURE = re.compile(r"(?:上一步|之前|先前|上次|此前)的?(?:保存|写入)失败")
READ_EVENT = re.compile(r"读(?:取|回)(?:失败|异常)")


def different_events(left, right):
    """An explicit change of trigger can invalidate a comparison, never prove agreement."""
    def triggers(text):
        current = PRIOR_FAILURE.sub("", text)
        return {pattern for pattern in (FAILURE_EVENT, RELOAD_EVENT, READ_EVENT) if pattern.search(current)}

    a, b = triggers(left), triggers(right)
    return bool(a and b and a.isdisjoint(b))


def whole_clause(quote, source):
    """A substring starting midway through a condition or negation is not evidence."""
    if not quote or not source or not quote.rstrip("。；;！？").strip() or not contextual_quote(quote, source):
        return False
    return bool(re.search(r"(?:^|[。；;！？\n])\s*" + re.escape(quote.rstrip("。；;！？")) +
                          r"(?=\s*(?:[。；;！？\n]|$))", source))


def numbered_sources(sources):
    """Every character stays visible once. A citation binds a sentence to its message."""
    rows = []
    for row in sources:
        parts = re.split(r"(?<=[。；;！？\n])(?=[^。；;！？\n])", row["text"])
        rows.append({"seq": row["seq"], "sentences": {
            f"U{row['seq']}-{i}": text for i, text in enumerate(parts, 1)}})
    return rows


def user_quotes(messages):
    sources = ({"seq": m.seq, "text": m.text} for m in messages if m.role == "user")
    return {key: (row["seq"], text.strip()) for row in numbered_sources(sources)
            for key, text in row["sentences"].items() if text.strip()}


def user_catalog(messages):
    return {key: text for key, (_, text) in user_quotes(messages).items()}
