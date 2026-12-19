"""Explicit, checked source-image inputs shared by both AAG callers.

This is source admission, not approval of an observation or a public caption.
Unknown views remain recorded leads and do not silently become model inputs.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline.research.captures import CaptureStore
from pipeline.research.guide_descriptive import _frame
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.visual_evidence import (
    IMAGE_INPUT_PROFILE,
    ImageApplicabilityV1,
    ImageAssetV1,
    resolve_image_witnesses,
    validate_asset_provenance,
)


@dataclass(frozen=True)
class AagVisualInputs:
    path: Path
    manifest_sha256: str
    assets: tuple[ImageAssetV1, ...]
    applicabilities: tuple[ImageApplicabilityV1, ...]
    store: CaptureStore

    @property
    def qualified_assets(self) -> list[ImageAssetV1]:
        qualified = {row.image_id for row in self.applicabilities if row.status == "qualified"}
        return [row for row in self.assets if row.id in qualified]


def load_aag_visual_inputs(path: Path, *, seed: Any) -> AagVisualInputs:
    path = Path(path)
    value = json.loads(path.read_bytes())
    if (set(value) != {"schema_version", "store_path", "image_assets", "image_applicabilities"}
            or value["schema_version"] != "aag_visual_input.v1"):
        raise ValueError("Unsupported AAG visual source input")
    assets = tuple(ImageAssetV1.model_validate_json(canonical_bytes(row)) for row in value["image_assets"])
    apps = tuple(ImageApplicabilityV1.model_validate_json(canonical_bytes(row))
        for row in value["image_applicabilities"])
    if (len({row.id for row in assets}) != len(assets)
            or len({row.image_id for row in apps}) != len(apps)
            or {row.image_id for row in apps} - {row.id for row in assets}):
        raise ValueError("Duplicate or missing visual source identities")
    frame = _frame(seed.basis)
    if any(row.frame_sha256 != digest(frame) or row.depiction_key != seed.basis.inventory.depiction_key
            for row in apps):
        raise ValueError("Visual source input belongs to another local frame")
    store_path = Path(value["store_path"])
    store = CaptureStore(store_path if store_path.is_absolute() else path.parent / store_path)
    for asset in assets:
        if asset.representation == "synthetic":
            raise ValueError("Synthetic qualification images are not production source evidence")
        validate_asset_provenance(asset, store)
    resolve_image_witnesses(apps, assets, originals=seed.accepted_originals, store=store)
    return AagVisualInputs(path.resolve(), digest(value), assets, apps, store)


def copy_aag_image_objects(assets: Any, *, source: Any, destination: Any) -> None:
    """Copy hash-addressed image and metadata objects without touching the text view."""
    for asset in assets:
        validate_asset_provenance(asset, source)
        for key in {asset.bytes_sha256, asset.metadata_sha256, asset.acquisition_sha256}:
            if destination.put_raw(source.get_raw(key)) != key:
                raise ValueError("AAG image object changed while copying its source proof")


def apply_aag_visual_inputs(run: Any, seed: Any, inputs: AagVisualInputs) -> None:
    qualified = inputs.qualified_assets
    if qualified and getattr(run.client, "image_input_profile", None) != IMAGE_INPUT_PROFILE:
        raise ValueError("Qualified visual sources require the explicit native image-input capability")
    copy_aag_image_objects(inputs.assets, source=inputs.store, destination=run.library.store)
    selected = {row.id for row in qualified}
    run.aag_image_assets = qualified
    run.aag_image_applicabilities = [row for row in inputs.applicabilities if row.image_id in selected]
    # This report preserves unqualified leads without feeding them to research.
    run.save(f"editorial/{seed.basis.metadata.id}/aag-visual-input.json", {
        "schema_version": "aag_visual_admission.v1", "manifest_sha256": inputs.manifest_sha256,
        "frame_sha256": digest(_frame(seed.basis)),
        "assets": [row.model_dump(mode="json") for row in inputs.assets],
        "applicabilities": [row.model_dump(mode="json") for row in inputs.applicabilities],
        "qualified_asset_ids": [row.id for row in qualified],
        "status": "qualified_source_candidates" if qualified else "no_qualified_source_image",
        "observation_approval": False, "publication_approval": False})


def restore_aag_visual_package(run: Any, seed: Any, package: Any) -> None:
    assets = list(getattr(package, "image_assets", []))
    if not assets:
        return
    if getattr(run.client, "image_input_profile", None) != IMAGE_INPUT_PROFILE:
        raise ValueError("Saved visual AAG proof needs the native image-input capability for source review")
    copy_aag_image_objects(assets, source=seed.library.store, destination=run.library.store)
    run.aag_image_assets = assets
    run.aag_image_applicabilities = list(package.image_applicabilities)
