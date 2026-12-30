"""Bounded placeholder-only rendering for template documents."""

from __future__ import annotations

from hashlib import sha256
import json
import math
import re

from .contracts import TemplateVariable


MAX_RENDERED_BYTES = 512 * 1024
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")


class TemplateRenderError(ValueError):
    """A value or placeholder cannot be rendered safely and deterministically."""


def _validate_value(name, definition, value):
    kind = definition.type
    if kind in {"text", "identifier", "path"}:
        if not isinstance(value, str) or not value.strip():
            raise TemplateRenderError(f"{name} must be non-empty text")
        limit = definition.max_length or (
            128 if kind == "identifier" else 200 if kind == "path" else 4000
        )
        if len(value) > limit:
            raise TemplateRenderError(f"{name} exceeds {limit} characters")
        if kind == "identifier" and not _IDENTIFIER.fullmatch(value):
            raise TemplateRenderError(f"{name} must be an identifier")
        if kind == "path":
            normalized = value.replace("\\", "/")
            if (not normalized or len(normalized) > limit or normalized.startswith("/")
                    or ":" in normalized
                    or any(part in {"", ".", ".."} for part in normalized.split("/"))
                    or re.search(r"[\x00-\x1f\x7f]", normalized)):
                raise TemplateRenderError(f"{name} must be a clean relative path")
            return normalized
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise TemplateRenderError(f"{name} must be a finite number")
        if definition.minimum is not None and value < definition.minimum:
            raise TemplateRenderError(f"{name} is below its minimum")
        if definition.maximum is not None and value > definition.maximum:
            raise TemplateRenderError(f"{name} exceeds its maximum")
        return value
    if kind == "boolean":
        if type(value) is not bool:
            raise TemplateRenderError(f"{name} must be boolean")
        return value
    if kind == "enum":
        if not isinstance(value, str) or value not in (definition.values or ()):
            raise TemplateRenderError(f"{name} is not an allowed enum value")
        return value
    if kind == "json":
        try:
            rendered = json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            )
        except (TypeError, ValueError):
            raise TemplateRenderError(f"{name} must be JSON") from None
        if len(rendered.encode("utf-8")) > (definition.max_length or 32_768):
            raise TemplateRenderError(f"{name} exceeds its JSON length")
        return value
    raise TemplateRenderError(f"{name} has unsupported type")


def _render_value(name, definition, value):
    if definition.type in {"text", "identifier", "path", "enum"}:
        return value
    if definition.type == "number":
        return str(value)
    if definition.type == "boolean":
        return "true" if value else "false"
    if definition.type == "json":
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
    raise TemplateRenderError(f"{name} has unsupported type")


def validate_binding_values(variables: dict[str, TemplateVariable], values: dict | None):
    """Validate and retain binding-owned values for deterministic replay."""
    supplied = {} if values is None else values
    if not isinstance(supplied, dict):
        raise TemplateRenderError("template values must be an object")
    unknown = sorted(set(supplied) - set(variables))
    if unknown:
        raise TemplateRenderError("unknown template values: " + ", ".join(unknown))
    release_supplied = sorted(
        name for name in supplied
        if variables[name].source == "release"
    )
    if release_supplied:
        raise TemplateRenderError(
            "release template values cannot be supplied at binding: "
            + ", ".join(release_supplied)
        )
    normalized = {}
    for name, definition in sorted(variables.items()):
        if definition.source == "release":
            continue
        if name in supplied:
            value = supplied[name]
        elif "default" in definition.model_fields_set:
            value = definition.default
        elif definition.required:
            raise TemplateRenderError(f"missing required template value: {name}")
        else:
            continue
        normalized[name] = _validate_value(name, definition, value)
    return normalized


def validate_values(
    variables: dict[str, TemplateVariable], values: dict | None,
    *, owned: str | None = None,
):
    supplied = {} if values is None else values
    if not isinstance(supplied, dict):
        raise TemplateRenderError("template values must be an object")
    unknown = sorted(set(supplied) - set(variables))
    if unknown:
        raise TemplateRenderError("unknown template values: " + ", ".join(unknown))
    if owned is not None and any(
            definition.source != owned
            for name, definition in variables.items()
            if name in supplied):
        raise TemplateRenderError("template value belongs to another phase")
    rendered = {}
    for name, definition in sorted(variables.items()):
        if name in supplied:
            value = supplied[name]
        elif "default" in definition.model_fields_set:
            value = definition.default
        elif definition.required:
            raise TemplateRenderError(f"missing required template value: {name}")
        else:
            rendered[name] = ""
            continue
        normalized = _validate_value(name, definition, value)
        rendered[name] = _render_value(name, definition, normalized)
    return rendered


def render(text, variables: dict[str, TemplateVariable], values: dict | None = None):
    """Replace declared placeholders once; never execute expressions or scripts."""
    if not isinstance(text, str):
        raise TemplateRenderError("template content must be text")
    rendered_values = validate_values(variables, values)
    remainder = _PLACEHOLDER.sub("", text)
    if "{{" in remainder or "}}" in remainder:
        raise TemplateRenderError("unresolved or executable template expression")

    def replace(match):
        name = match.group(1)
        if name not in rendered_values:
            raise TemplateRenderError(f"undeclared template placeholder: {name}")
        return rendered_values[name]

    output = _PLACEHOLDER.sub(replace, text)
    data = output.encode("utf-8")
    if len(data) > MAX_RENDERED_BYTES:
        raise TemplateRenderError("rendered template exceeds the byte limit")
    return {
        "content": output,
        "sha256": sha256(data).hexdigest(),
        "size_bytes": len(data),
    }


__all__ = [
    "MAX_RENDERED_BYTES",
    "TemplateRenderError",
    "render",
    "validate_binding_values",
    "validate_values",
]
