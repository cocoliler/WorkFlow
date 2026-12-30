"""Immutable, host-owned template packs used by native execution."""

from .contracts import TemplatePackManifest, TemplatePackReference
from .registry import TemplateRegistry, TemplateRegistryError
from .renderer import TemplateRenderError, render

__all__ = [
    "TemplatePackManifest",
    "TemplatePackReference",
    "TemplateRegistry",
    "TemplateRegistryError",
    "TemplateRenderError",
    "render",
]
