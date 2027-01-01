"""Content-aware token estimation, in-run calibration, and cost accounting.

The previous runtime estimated prompt cost as ``bytes / 3`` regardless of what
the bytes contained: Chinese-heavy prompts and JSON tool schemas have very
different token density, so a node could either burn budget on a generous
estimate or overrun the real context window.  This module provides:

* ``estimate_text_tokens`` / ``estimate_prompt_tokens`` -- deterministic,
  content-aware heuristic (CJK ~1 token/char, ASCII words ~4 chars/token,
  digits ~3 chars/token) with a per-model calibration factor learned online
  from actual API usage (``update_calibration``);
* ``estimate_cost_usd`` and ``summarize_usage`` -- estimated cost from
  configurable per-model rates (USD per 1M tokens), used for receipts and the
  run usage/cost panel.

Rates are deliberately configurable (env ``FLOWSTUDIO_PRICE_INPUT_PER_MILLION``
/ ``FLOWSTUDIO_PRICE_OUTPUT_PER_MILLION`` or ``FLOWSTUDIO_MODEL_RATES`` JSON) so
the estimate reflects the operator's actual billing instead of a hardcoded
price list.
"""

from __future__ import annotations

import json
import math
import os
import re

MIN_CALIBRATION = 0.4
MAX_CALIBRATION = 3.0
_DEFAULT_RATES = {"input": 0.50, "output": 1.50, "cache_hit_input": 0.15}
_MODEL_RATES = {
    "deepseek-chat": {"input": 0.27, "output": 1.10, "cache_hit_input": 0.07},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19, "cache_hit_input": 0.14},
}
_CHUNK = re.compile(r"[A-Za-z]+|[0-9]+|\s+|.", re.DOTALL)


def estimate_text_tokens(text) -> int:
    """Estimate tokens for a text using content classes (conservative heuristic)."""
    if not text:
        return 0
    value = str(text)
    total = 0
    for match in _CHUNK.finditer(value):
        chunk = match.group(0)
        first = chunk[0]
        if first.isascii() and first.isalpha():
            total += (len(chunk) + 3) // 4
        elif first.isascii() and first.isdigit():
            total += (len(chunk) + 2) // 3
        elif first.isspace():
            # Whitespace is usually merged into the next word; count conservatively by runs of 4.
            total += (len(chunk) + 3) // 4
        else:
            # CJK ideographs/kana/hangul and punctuation: roughly one token per character.
            total += 1
    return total


def _json_text(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


def estimate_messages_tokens(messages, tools=None) -> int:
    """Estimate prompt tokens for chat messages plus optional tool schemas."""
    total = 0
    for message in messages or ():
        if not isinstance(message, dict):
            total += estimate_text_tokens(message)
            continue
        total += 4  # role / message envelope
        content = message.get("content")
        if isinstance(content, str):
            total += estimate_text_tokens(content)
        elif content is not None:
            total += estimate_text_tokens(_json_text(content))
        for call in message.get("tool_calls") or ():
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict):
                continue
            total += 4 + estimate_text_tokens(function.get("name"))
            arguments = function.get("arguments")
            total += estimate_text_tokens(arguments if isinstance(arguments, str) else _json_text(arguments))
    tool_list = list(tools or ())
    if tool_list:
        total += 8 * len(tool_list)
        for tool in tool_list:
            function = tool.get("function") if isinstance(tool, dict) and isinstance(tool.get("function"), dict) else tool
            total += estimate_text_tokens(_json_text(function))
    return max(1, total)


def clamp_calibration(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(number):
        return 1.0
    return max(MIN_CALIBRATION, min(MAX_CALIBRATION, number))


def estimate_prompt_tokens(messages, tools=None, *, model=None, calibration=1.0) -> int:
    """Estimated prompt tokens with optional per-model calibration factor."""
    del model  # 预留：校准系数按模型持久化/传入，避免与具体模型名硬绑定
    base = estimate_messages_tokens(messages, tools)
    return max(1, int(math.ceil(base * clamp_calibration(calibration))))


def update_calibration(current, samples, estimated, actual):
    """EWMA校准：用真实输入 token / 估算 token 修正后续估算，结果限定在安全区间。"""
    try:
        estimated = float(estimated)
        actual = float(actual)
    except (TypeError, ValueError):
        return clamp_calibration(current), samples
    if estimated <= 0 or actual <= 0:
        return clamp_calibration(current), samples
    observed = max(MIN_CALIBRATION, min(MAX_CALIBRATION, actual / estimated))
    if not samples:
        return round(observed, 4), 1
    prior = clamp_calibration(current)
    return round(prior * 0.65 + observed * 0.35, 4), samples + 1


def rates_for(model):
    """按模型名解析费率（USD / 1M tokens）；环境变量可整体覆盖。"""
    override = os.getenv("FLOWSTUDIO_MODEL_RATES", "").strip()
    if override:
        try:
            data = json.loads(override)
            if isinstance(data, dict):
                name = str(model or "")
                for key, rates in data.items():
                    if key.casefold() in name.casefold() and isinstance(rates, dict):
                        return _normalize_rates(rates)
        except (ValueError, TypeError):
            pass
    rates = dict(_DEFAULT_RATES)
    name = str(model or "").casefold()
    for key, value in _MODEL_RATES.items():
        if key in name:
            rates = dict(value)
            break
    try:
        input_rate = float(os.getenv("FLOWSTUDIO_PRICE_INPUT_PER_MILLION", ""))
        if input_rate >= 0:
            rates["input"] = input_rate
    except (TypeError, ValueError):
        pass
    try:
        output_rate = float(os.getenv("FLOWSTUDIO_PRICE_OUTPUT_PER_MILLION", ""))
        if output_rate >= 0:
            rates["output"] = output_rate
    except (TypeError, ValueError):
        pass
    return rates


def _normalize_rates(rates):
    result = dict(_DEFAULT_RATES)
    for key in ("input", "output", "cache_hit_input"):
        try:
            value = float(rates.get(key))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value >= 0:
            result[key] = value
    return result


def estimate_cost_usd(model, input_tokens, output_tokens, cache_hit_tokens=0):
    """按费率估算单次调用成本（美元）；cache 命中部分按更低费率计费。"""
    try:
        input_tokens = max(0, int(input_tokens or 0))
        output_tokens = max(0, int(output_tokens or 0))
        cache_hit_tokens = max(0, int(cache_hit_tokens or 0))
    except (TypeError, ValueError):
        return 0.0
    rates = rates_for(model)
    cached = min(cache_hit_tokens, input_tokens)
    normal = input_tokens - cached
    cost = (normal * rates["input"] + cached * rates.get("cache_hit_input", rates["input"])
            + output_tokens * rates["output"]) / 1_000_000
    return round(cost, 6)


def summarize_usage(payloads):
    """把多条 model.completed 载荷汇总为运行级用量与成本概览。"""
    summary = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
               "estimated_cost_usd": 0.0, "models": {}}
    for payload in payloads or ():
        if not isinstance(payload, dict):
            continue
        if payload.get("status") not in (None, "SUCCEEDED"):
            continue
        try:
            input_tokens = max(0, int(payload.get("input_tokens") or 0))
            output_tokens = max(0, int(payload.get("output_tokens") or 0))
            total_tokens = max(0, int(payload.get("total_tokens") or 0))
        except (TypeError, ValueError):
            continue
        if total_tokens != input_tokens + output_tokens:
            continue
        model = str(payload.get("model") or "unknown")
        cost = payload.get("estimated_cost_usd")
        if not isinstance(cost, (int, float)):
            cost = estimate_cost_usd(model, input_tokens, output_tokens,
                                     payload.get("cache_hit_tokens") or 0)
        cost = round(max(0.0, float(cost)), 6)
        summary["model_calls"] += 1
        summary["input_tokens"] += input_tokens
        summary["output_tokens"] += output_tokens
        summary["total_tokens"] += total_tokens
        summary["estimated_cost_usd"] = round(summary["estimated_cost_usd"] + cost, 6)
        slot = summary["models"].setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                                     "total_tokens": 0, "estimated_cost_usd": 0.0})
        slot["calls"] += 1
        slot["input_tokens"] += input_tokens
        slot["output_tokens"] += output_tokens
        slot["total_tokens"] += total_tokens
        slot["estimated_cost_usd"] = round(slot["estimated_cost_usd"] + cost, 6)
    return summary
