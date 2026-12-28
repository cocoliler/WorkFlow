"""Content-free prompt measurements and optional versioned tariff estimates."""

from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from os.path import commonprefix

from .prompt_builder import PROMPT_VERSION, SCHEMA_VERSION, policy_version


USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens",
                "prompt_cache_miss_tokens", "reasoning_tokens")
MAX_PREFIX_BYTES = 262144


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class PromptMeter:
    """Compare successive requests for the same role, task kind and model in one session."""

    def __init__(self):
        self._previous = {}

    def measure(self, request, model, prompt, system_sizes):
        data = json.loads(prompt[1]["content"])
        wire = _json_bytes(prompt)
        sizes = {**system_sizes, "retry_diagnostic": sum(
            len(_json_bytes(item["content"])) - 2 for item in prompt[2:]
        )}
        quoted = set()

        def collect_sources(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "source_seqs" and isinstance(child, list):
                        quoted.update(seq for seq in child if type(seq) is int)
                    else:
                        collect_sources(child)
            elif isinstance(value, list):
                for child in value:
                    collect_sources(child)

        collect_sources({key: value for key, value in data.items() if key != "messages"})
        for item in data.get("messages", []):
            collect_sources((item.get("analysis") or {}))

        def add(category, value):
            # The user payload is itself a JSON string in the messages envelope.
            size = len(_json_bytes(_json_bytes(value).decode())) - 2
            sizes[category] = sizes.get(category, 0) + size

        def add_constraints(items):
            for item in items:
                origin = (item.get("content") or item).get("origin")
                add("enterprise_constraints" if origin == "enterprise" else "user_constraints", item)

        categories = dict(user_input="user_input", topic="current_issues", issues="current_issues",
                          draft="frozen_draft", draft_excerpt="frozen_draft", initial_outline="working_draft",
                          working_review="working_draft", focus="current_issues", consensus="history_analysis")
        for key, value in data.items():
            if key == "messages":
                for item in value:
                    add("evidence" if item["seq"] in quoted else "history_messages", item["text"])
                    if "analysis" in item:
                        add("history_analysis", item["analysis"])
                    add("task_parameters", {field: field_value for field, field_value in item.items()
                                            if field not in {"text", "analysis"}})
            elif key == "working_review":
                add("working_draft", {field: item for field, item in value.items() if field != "constraints"})
                if "constraints" in value:
                    add_constraints(value["constraints"])
            elif key == "initial_task" and "evidence" in value:
                evidence = value["evidence"]
                add("task_parameters", {**value, "evidence": {
                    field: item for field, item in evidence.items() if field != "required_constraints"
                }})
                if "required_constraints" in evidence:
                    add_constraints(evidence["required_constraints"])
            else:
                add(categories.get(key, "task_parameters"), value)
        sizes["framing"] = len(wire) - sum(sizes.values())
        cohort = (request.session_id, request.role, request.kind, model)
        prefix = wire[:MAX_PREFIX_BYTES]
        previous = self._previous.get(cohort)
        common_bytes = len(commonprefix((previous, prefix))) if previous is not None else None
        self._previous[cohort] = prefix
        return {
            "estimator": "json-utf8-bytes-div-4/v1",
            "prompt_version": PROMPT_VERSION,
            "schema_version": prompt[0]["content"].partition(" | Schema ")[2].partition(" | ")[0] or SCHEMA_VERSION,
            "policy_version": policy_version(request),
            "prefix_hash": sha256(prompt[0]["content"].encode("utf-8")).hexdigest(),
            "message_bytes": len(wire),
            "estimated_prompt_tokens": (len(wire) + 3) // 4,
            "components": {key: {"bytes": size, "estimated_tokens": (size + 3) // 4}
                           for key, size in sizes.items()},
            "common_prefix_bytes": common_bytes,
            "prefix_limit_bytes": MAX_PREFIX_BYTES,
        }


class PriceBook:
    """Explicit USD tariff snapshot with no built-in provider rates."""

    def __init__(self, value=None):
        value = {} if value is None else value
        if not isinstance(value, dict):
            raise ValueError("price book must be a JSON object")
        self.version = value.get("version")
        self.rates = {}
        models = value.get("models", {})
        has_version = isinstance(self.version, str) and bool(self.version.strip())
        if not isinstance(models, dict) or ((models or self.version is not None) and not has_version):
            raise ValueError("price book requires a version and a models object")
        for model, rates in models.items():
            try:
                rates = tuple(Decimal(str(rates[key])) for key in ("cache_hit", "cache_miss", "output"))
            except (KeyError, TypeError, InvalidOperation) as exc:
                raise ValueError("invalid price book rates") from exc
            if not all(rate.is_finite() and 0 <= rate <= 1000000 for rate in rates):
                raise ValueError("invalid price book rates")
            self.rates[model] = rates

    def estimate(self, model, usage):
        if model not in self.rates or not usage:
            return None
        hit, miss, output = (usage.get(field) for field in ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "completion_tokens"))
        if any(type(count) is not int or count < 0 for count in (hit, miss, output)):
            return None
        if usage.get("prompt_tokens") is not None and hit + miss != usage["prompt_tokens"]:
            return None
        return str(sum(count * rate for count, rate in zip((hit, miss, output), self.rates[model])) / 1000000)


def cache_pair(row):
    hit = row.get("prompt_cache_hit_tokens")
    miss = row.get("prompt_cache_miss_tokens")
    total = row.get("prompt_tokens")
    if (type(hit) is int and type(miss) is int and hit >= 0 and miss >= 0
            and (total is None or hit + miss == total)):
        return hit, miss
    return None


def summarize_usage(attempts):
    def totals(rows):
        calls = [row for row in rows if row.get("mode")]
        real = [row for row in calls if row["mode"] == "real"]
        observed = {field: [row[field] for row in real if row.get(field) is not None] for field in USAGE_FIELDS}
        pairs = [pair for row in real if (pair := cache_pair(row)) is not None]
        cached = sum(hit for hit, _ in pairs)
        cache_inputs = sum(hit + miss for hit, miss in pairs)
        priced = [row for row in real if row.get("estimated_cost_usd") is not None]
        retries = [row for row in priced if row["attempt_no"] > 1]
        failed = [row for row in priced if row["status"] == "FAILED"]

        def cost(rows_with_price):
            return str(sum(Decimal(row["estimated_cost_usd"]) for row in rows_with_price)) if rows_with_price else None

        return {
            "recorded_attempts": len(rows), "measured_calls": len(calls),
            "real_calls": len(real), "simulation_calls": len(calls) - len(real),
            "unclassified_attempts": len(rows) - len(calls),
            "failed_calls": sum(row["status"] == "FAILED" for row in calls),
            "invalid_output_calls": sum(row.get("error_code") == "invalid_output" for row in calls),
            "retry_calls": sum(row["attempt_no"] > 1 for row in calls),
            "known_token_subtotals": {field: sum(counts) if counts else None for field, counts in observed.items()},
            "token_observed_calls": {field: len(counts) for field, counts in observed.items()},
            "cache_hit_rate": cached / cache_inputs if cache_inputs else None,
            "cache_observed_calls": len(pairs),
            "cache_missing_calls": len(real) - len(pairs),
            "priced_calls": len(priced), "estimated_cost_usd": cost(priced),
            "estimated_retry_cost_usd": cost(retries), "estimated_failed_cost_usd": cost(failed),
        }

    summary = {"total": totals(attempts)}
    for key, name in (("role", "by_role"), ("task_kind", "by_task")):
        groups = {}
        for row in attempts:
            groups.setdefault(row[key], []).append(row)
        summary[name] = {label: totals(rows) for label, rows in groups.items()}
    return summary
