"""Explicit execution identity for the new guide contract, never a pilot switch."""
from collections.abc import Mapping
from typing import Any

GUIDE_QUALITY_POLICY = "guide_quality.v1"


def guide_quality_enabled(run: Any) -> bool:
    manifest = getattr(run, "manifest", {})
    frozen = manifest.get("frozen", {}) if isinstance(manifest, Mapping) else {}
    value = frozen.get("guide_quality_policy")
    if value is not None and value != GUIDE_QUALITY_POLICY:
        raise ValueError("Unknown recorded guide-quality contract")
    return value == GUIDE_QUALITY_POLICY
