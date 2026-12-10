"""Observe individual provider exchanges without retaining provider inputs or outputs."""

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from .telemetry import USAGE_FIELDS

_observer = ContextVar("design_room_model_observer", default=None)
_logger = logging.getLogger(__name__)


@contextmanager
def observe_provider(write, *, admit=None, **references):
    parent = _observer.get()
    if parent:
        write, outer, inherited = parent
        admit = inherited if inherited is not None else admit
        references = {**references, **outer}
    token = _observer.set((write, references, admit))
    try:
        yield
    finally:
        _observer.reset(token)


def may_send_model_call():
    active = _observer.get()
    return active is None or active[2] is None or active[2]()


async def observe_exchange(send, *, model, output_budget):
    active = _observer.get()
    if active is None:
        return await send()
    write, references, _ = active
    call_id = str(uuid4())
    common = {**references, "call_id": call_id, "model": model,
              "output_budget": output_budget, "execution_mode": "real"}

    def record(phase, **data):
        try:
            write(call_id, phase, datetime.now(timezone.utc).isoformat(timespec="milliseconds"), {**common, **data})
        except Exception:
            _logger.warning("Failed to persist model observation (%s)", phase)

    record("started")
    start = perf_counter()
    usage = None
    status = "succeeded"
    code = None
    try:
        response = await send()
        usage = response.usage
        return response
    except asyncio.CancelledError:
        status, code = "unknown", "interrupted"
        raise
    except Exception as error:
        status, code = "failed", getattr(error, "code", "internal_error")
        usage = getattr(error, "usage", None)
        raise
    finally:
        counts = {key: usage[key] for key in USAGE_FIELDS if isinstance(usage, dict)
                  and type(usage.get(key)) is int and usage[key] >= 0}
        record("result", status=status, error_code=code, elapsed_seconds=perf_counter() - start,
               **counts)
