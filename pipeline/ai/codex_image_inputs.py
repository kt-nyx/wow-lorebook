"""Safe prepared-image inputs for direct AAG sessions.

These records identify bytes, not their provenance. Source pages, filenames and
scene descriptions stay with the AAG collector and never enter this projection.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from pipeline.research.runtime import atomic_bytes
from pipeline.research.visual_evidence import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_IMAGE_SIDE,
    MAX_IMAGES,
    Digest,
    ImageDeliveryItemV1,
    ImageDeliveryReceiptV1,
    Text,
    VisualModel,
    verify_image_bytes,
)

PREPARED_IMAGE_SCHEMA = "codex_prepared_image.v1"


class PreparedImageAssetV1(VisualModel):
    schema_version: Literal["codex_prepared_image.v1"] = PREPARED_IMAGE_SCHEMA
    id: Annotated[str, Field(pattern=r"^(?:image-[0-9]{1,6}|img-[0-9a-f]{8,64})$")]
    bytes_sha256: Digest
    byte_length: Annotated[int, Field(gt=0, le=MAX_IMAGE_BYTES)]
    mime_type: Literal["image/jpeg", "image/png"]
    width: Annotated[int, Field(gt=0, le=MAX_IMAGE_SIDE)]
    height: Annotated[int, Field(gt=0, le=MAX_IMAGE_SIDE)]

    @model_validator(mode="after")
    def pixel_bound(self):
        if self.width * self.height > MAX_IMAGE_PIXELS:
            raise ValueError("Prepared image decoded-pixel limit exceeded")
        return self


class PreparedImageAttachmentV1(VisualModel):
    asset: PreparedImageAssetV1
    path: Text

    @model_validator(mode="after")
    def absolute_path(self):
        if not Path(self.path).is_absolute():
            raise ValueError("Prepared image path must be absolute")
        return self


def parse_prepared_images(rows: Sequence[Mapping[str, Any]]) -> list[PreparedImageAttachmentV1]:
    if not 1 <= len(rows) <= MAX_IMAGES:
        raise ValueError("Image input requires one to three explicit prepared images")
    result = [PreparedImageAttachmentV1.model_validate(row) for row in rows]
    if len({row.asset.id for row in result}) != len(result):
        raise ValueError("Duplicate prepared image identity")
    return result


def retained_name(asset: PreparedImageAssetV1) -> str:
    return asset.bytes_sha256 + (".jpg" if asset.mime_type == "image/jpeg" else ".png")


def retain_images(rows: Sequence[Mapping[str, Any]], folder: Path) -> list[dict[str, Any]]:
    """Freeze bytes before dispatch; replay can survive disappearance of sources."""
    result = []
    for row in parse_prepared_images(rows):
        relative = "input-images/" + retained_name(row.asset)
        target = folder / relative
        data = target.read_bytes() if target.is_file() else Path(row.path).read_bytes()
        verify_image_bytes(row.asset, data)
        if not target.is_file():
            atomic_bytes(target, data)
        result.append({"asset": row.asset.model_dump(mode="json"), "retained_path": relative})
    return result


def verify_retained_images(rows: Any, folder: Path) -> list[PreparedImageAssetV1]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_IMAGES:
        raise ValueError("Saved prepared image input count changed")
    assets = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"asset", "retained_path"}:
            raise ValueError("Saved prepared image record changed")
        asset = PreparedImageAssetV1.model_validate(row["asset"])
        expected = "input-images/" + retained_name(asset)
        if row["retained_path"] != expected or PurePosixPath(expected).is_absolute():
            raise ValueError("Saved prepared image path changed")
        verify_image_bytes(asset, (folder / expected).read_bytes())
        assets.append(asset)
    if len({asset.id for asset in assets}) != len(assets):
        raise ValueError("Saved prepared image identities changed")
    return assets


def image_delivery(request: dict[str, Any]) -> dict[str, Any]:
    """Deterministically bind ordered retained files to the exact operation."""
    from pipeline.research.runtime import digest

    rows = request.get("input_images")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_IMAGES:
        raise ValueError("Saved prepared image input count changed")
    items = []
    for ordinal, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != {"asset", "retained_path"}:
            raise ValueError("Saved prepared image record changed")
        asset = PreparedImageAssetV1.model_validate(row["asset"])
        if row["retained_path"] != "input-images/" + retained_name(asset):
            raise ValueError("Saved prepared image path changed")
        items.append(ImageDeliveryItemV1(ordinal=ordinal, asset_id=asset.id,
            bytes_sha256=asset.bytes_sha256, byte_length=asset.byte_length,
            mime_type=asset.mime_type, width=asset.width, height=asset.height,
            retained_path=f"model-operations/{request['operation_id']}/{row['retained_path']}"))
    return ImageDeliveryReceiptV1(run_id=request["run_id"], operation_id=request["operation_id"],
        role=request["role"], request_fingerprint=digest(request), attachments=items).model_dump(mode="json")


def image_payload(request: dict[str, Any]) -> dict[str, Any]:
    """Add neutral image order metadata without exposing retained file paths."""
    value = dict(request["payload"])
    if "input_images" in request:
        if "attached_images" in value:
            raise ValueError("attached_images is reserved for verified image metadata")
        value["attached_images"] = [
            {"ordinal": index, "asset": row["asset"]}
            for index, row in enumerate(request["input_images"], 1)]
    return value
