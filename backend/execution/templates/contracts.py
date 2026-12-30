"""Versioned Template Pack contracts."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from backend.platform.contracts import Contract


SCHEMA_VERSION = "template-pack/v1"
MAX_VARIABLES = 32
MAX_FILES = 64
MAX_DOCUMENTS = 32
_VARIABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")


class TemplatePackReference(Contract):
    template_id: str = Field(
        min_length=1, max_length=120,
        pattern=r"^[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*){0,3}$",
    )
    version: str = Field(
        min_length=5, max_length=64,
        pattern=r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$",
    )


class TemplateVariable(Contract):
    type: Literal["text", "identifier", "number", "boolean", "enum", "path", "json"]
    required: bool = True
    max_length: int | None = Field(default=None, ge=1, le=4000)
    values: list[str] | None = Field(default=None, max_length=128)
    minimum: float | None = None
    maximum: float | None = None
    default: JsonValue | None = None

    @model_validator(mode="after")
    def validate_constraints(self):
        if self.type == "enum" and (not self.values or len(set(self.values)) != len(self.values)):
            raise ValueError("enum variable needs unique values")
        if self.type != "enum" and self.values is not None:
            raise ValueError("values is only available for enum")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum cannot exceed maximum")
        if self.type != "number" and (self.minimum is not None or self.maximum is not None):
            raise ValueError("number bounds are only available for number")
        return self


class TemplateCompatibility(Contract):
    languages: list[str] = Field(default_factory=list, max_length=24)
    capabilities: list[str] = Field(default_factory=list, max_length=32)
    artifact_formats: list[str] = Field(default_factory=list, max_length=16)


class TemplateWorkflow(Contract):
    stages: list[str] = Field(default_factory=list, max_length=24)
    roles: list[str] = Field(default_factory=list, max_length=24)
    verification_profile_refs: list[str] = Field(default_factory=list, max_length=16)


class TemplateFile(Contract):
    path: str = Field(min_length=1, max_length=200)
    role: Literal["host_file", "baseline_file", "model_artifact"]
    source: str | None = Field(default=None, min_length=1, max_length=200)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    required: bool = True

    @model_validator(mode="after")
    def validate_source(self):
        if self.role in {"host_file", "baseline_file"}:
            if self.source is None or self.sha256 is None:
                raise ValueError("host and baseline files require source and sha256")
        elif self.source is not None or self.sha256 is not None:
            raise ValueError("model artifacts cannot declare a host source")
        return self


class TemplateDocument(Contract):
    path: str = Field(min_length=1, max_length=200)
    template: str = Field(min_length=1, max_length=200)
    role: Literal["rendered_document"] = "rendered_document"


class TemplatePackManifest(Contract):
    schema_version: Literal["template-pack/v1"]
    template_id: str = Field(
        min_length=1, max_length=120,
        pattern=r"^[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*){0,3}$",
    )
    version: str = Field(
        min_length=5, max_length=64,
        pattern=r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$",
    )
    kind: list[Literal["workflow", "scaffold", "verification", "documentation"]] = Field(
        min_length=1, max_length=8,
    )
    description: str = Field(min_length=1, max_length=600)
    compatibility: TemplateCompatibility = Field(default_factory=TemplateCompatibility)
    variables: dict[str, TemplateVariable] = Field(default_factory=dict, max_length=MAX_VARIABLES)
    workflow: TemplateWorkflow = Field(default_factory=TemplateWorkflow)
    files: list[TemplateFile] = Field(default_factory=list, max_length=MAX_FILES)
    documents: list[TemplateDocument] = Field(default_factory=list, max_length=MAX_DOCUMENTS)

    @model_validator(mode="after")
    def validate_paths(self):
        if len(set(self.kind)) != len(self.kind):
            raise ValueError("template kinds must be unique")
        if any(not _VARIABLE_NAME.fullmatch(name) for name in self.variables):
            raise ValueError("template variable names must be identifiers")
        outputs = [item.path.replace("\\", "/").casefold() for item in (*self.files, *self.documents)]
        if len(outputs) != len(set(outputs)):
            raise ValueError("template output paths must be unique")
        return self


__all__ = [
    "MAX_DOCUMENTS",
    "MAX_FILES",
    "MAX_VARIABLES",
    "SCHEMA_VERSION",
    "TemplateCompatibility",
    "TemplateDocument",
    "TemplateFile",
    "TemplatePackManifest",
    "TemplatePackReference",
    "TemplateVariable",
    "TemplateWorkflow",
]
