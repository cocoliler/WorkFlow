"""Shared evidence boundaries for the frozen review and the handoff check."""
import re

from backend.initial_drafts.delivery import contextual_quote


def whole_clause(quote, source):
    """A substring starting midway through a condition or negation is not evidence."""
    if not quote or not source or not quote.rstrip("。；;！？").strip() or not contextual_quote(quote, source):
        return False
    return bool(re.search(r"(?:^|[。；;！？\n])\s*" + re.escape(quote.rstrip("。；;！？")) +
                          r"(?=\s*(?:[。；;！？\n]|$))", source))
