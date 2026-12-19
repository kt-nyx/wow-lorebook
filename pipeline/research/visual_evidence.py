"""Private image proof, deliberately separate from exact textual originals.

An asset identifies received bytes. Applicability is an independently checked
claim about their scene; an observation describes only visible, scoped content.
Delivery receipts bind those bytes to an actual native operation, not a URL.
"""
from __future__ import annotations

import base64
import io
import json
from collections.abc import Mapping, Sequence
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipeline.ai.research_tokens import CODEX_IMAGE_TOKEN_ALLOWANCE
from pipeline.contracts.models import SourcePointer
from pipeline.research.runtime import digest

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
IMAGE_INPUT_PROFILE = "codex_image_input.v1"
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 2048 * 2048
MAX_IMAGE_SIDE = 2048
IMAGE_TOKEN_ALLOWANCE = CODEX_IMAGE_TOKEN_ALLOWANCE


class VisualModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ImageAssetV1(VisualModel):
    schema_version: Literal["image_asset.v1"] = "image_asset.v1"
    id: Text
    bytes_sha256: Digest
    byte_length: Annotated[int, Field(gt=0, le=MAX_IMAGE_BYTES)]
    mime_type: Literal["image/jpeg", "image/png"]
    width: Annotated[int, Field(gt=0, le=MAX_IMAGE_SIDE)]
    height: Annotated[int, Field(gt=0, le=MAX_IMAGE_SIDE)]
    source_id: Text
    file_title: Text
    file_page_id: Annotated[int, Field(gt=0)]
    file_revision_id: Text
    source_url: Text
    acquisition_sha256: Digest
    metadata_sha256: Digest
    caption: str | None = Field(description="Retained supplied caption label; factual use requires actual source witnesses, not this field alone.")
    representation: Literal["original", "served_variant", "synthetic"]
    reported_original_sha1: str | None
    reported_original_size: Annotated[int, Field(gt=0)] | None

    @model_validator(mode="after")
    def bounded(self):
        if self.width * self.height > MAX_IMAGE_PIXELS:
            raise ValueError("Image decoded-pixel limit exceeded")
        if self.representation == "synthetic" and not self.source_id.startswith("synthetic:"):
            raise ValueError("Synthetic image must have synthetic source identity")
        return self


class ImageApplicabilityV1(VisualModel):
    schema_version: Literal["image_applicability.v1"] = "image_applicability.v1"
    image_id: Text
    frame_sha256: Digest
    depiction_key: Text
    subject: Text
    spatial_scope: Text
    location_evidence_ids: list[Text]
    depiction_evidence_ids: list[Text]
    opening_evidence_ids: list[Text]
    status: Literal["qualified", "unknown", "incompatible"]
    reason: Text

    @model_validator(mode="after")
    def qualified_witnesses(self):
        if self.status == "qualified" and not all((self.location_evidence_ids,
                self.depiction_evidence_ids, self.opening_evidence_ids)):
            raise ValueError("Qualified image needs location, depiction and opening witnesses")
        return self


class AagVisualObservationV1(VisualModel):
    schema_version: Literal["aag_visual_observation.v1"] = "aag_visual_observation.v1"
    id: Text
    image_ids: Annotated[list[Text], Field(min_length=1, max_length=MAX_IMAGES)]
    text: Text
    subject: Text
    spatial_scope: Text
    use_qualification: Text | None
    applicability_sha256: Digest

    @model_validator(mode="after")
    def unique_images(self):
        if len(set(self.image_ids)) != len(self.image_ids):
            raise ValueError("Visual observation repeats an image")
        return self


class ImageAttachmentV1(VisualModel):
    asset: ImageAssetV1
    path: Text


class ImageDeliveryItemV1(VisualModel):
    ordinal: Annotated[int, Field(ge=1, le=MAX_IMAGES)]
    asset_id: Text
    bytes_sha256: Digest
    byte_length: Annotated[int, Field(gt=0)]
    mime_type: Literal["image/jpeg", "image/png"]
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]
    retained_path: Text


class ImageDeliveryReceiptV1(VisualModel):
    schema_version: Literal["image_delivery.v1"] = "image_delivery.v1"
    profile: Literal["codex_image_input.v1"] = IMAGE_INPUT_PROFILE
    run_id: Text
    operation_id: Text
    role: Text
    request_fingerprint: Digest
    attachments: Annotated[list[ImageDeliveryItemV1], Field(min_length=1, max_length=MAX_IMAGES)]


def image_input_profile() -> dict[str, Any]:
    if version("Pillow") != "13.0.0":
        raise ValueError("Image decoder differs from the pinned input profile")
    return {"schema_version": IMAGE_INPUT_PROFILE, "maximum_images": MAX_IMAGES,
        "maximum_bytes_per_image": MAX_IMAGE_BYTES, "maximum_decoded_pixels": MAX_IMAGE_PIXELS,
        "maximum_side": MAX_IMAGE_SIDE, "formats": ["JPEG", "PNG"],
        "image_token_estimate_per_image": IMAGE_TOKEN_ALLOWANCE,
        "estimate_is_model_native": False, "reservation": "full_input_guard_plus_output",
        "provider_usage_authoritative": True, "decoder": "Pillow", "decoder_version": "13.0.0"}


def inspect_image_bytes(data: bytes) -> tuple[str, int, int]:
    """Decode bounded single-frame JPEG/PNG; refuse malformed or huge inputs."""
    if not 0 < len(data) <= MAX_IMAGE_BYTES:
        raise ValueError("Image byte limit exceeded")
    try:
        with Image.open(io.BytesIO(data)) as image:
            fmt, (width, height) = image.format, image.size
            if (fmt not in {"JPEG", "PNG"} or max(width, height) > MAX_IMAGE_SIDE
                    or width * height > MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1):
                raise ValueError("Unsupported image format, dimensions or frame count")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
        return "image/jpeg" if fmt == "JPEG" else "image/png", width, height
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid image bytes") from exc


def verify_image_bytes(asset: ImageAssetV1, data: bytes) -> None:
    if len(data) != asset.byte_length or sha256(data).hexdigest() != asset.bytes_sha256:
        raise ValueError("Image bytes differ from bound asset")
    if inspect_image_bytes(data) != (asset.mime_type, asset.width, asset.height):
        raise ValueError("Decoded image differs from bound metadata")


def parse_image_attachments(rows: Sequence[Mapping[str, Any]]) -> list[ImageAttachmentV1]:
    if not 1 <= len(rows) <= MAX_IMAGES:
        raise ValueError("Image input requires one to three explicit attachments")
    result = [ImageAttachmentV1.model_validate(row) for row in rows]
    if len({item.asset.id for item in result}) != len(result):
        raise ValueError("Duplicate attached image identity")
    return result


def image_attachments(assets: Sequence[ImageAssetV1], store: Any) -> list[dict[str, Any]]:
    rows = []
    for asset in assets:
        data = store.get_raw(asset.bytes_sha256)
        verify_image_bytes(asset, data)
        path = Path(store.root) / "raw" / asset.bytes_sha256[:2] / (asset.bytes_sha256 + ".bin")
        rows.append({"asset": asset.model_dump(mode="json"), "path": str(path.resolve(strict=True))})
    return [row.model_dump(mode="json") for row in parse_image_attachments(rows)] if rows else []


def applicability_digest(image_ids: Sequence[str], applicabilities: Sequence[ImageApplicabilityV1]) -> str:
    by_id = {item.image_id: item for item in applicabilities}
    if len(by_id) != len(applicabilities) or set(image_ids) - by_id.keys():
        raise ValueError("Missing or duplicate image applicability")
    return digest([by_id[key].model_dump(mode="json") for key in image_ids])


def validate_visual_observations(observations: Sequence[AagVisualObservationV1],
        assets: Sequence[ImageAssetV1], applicabilities: Sequence[ImageApplicabilityV1], *,
        frame_sha256: str) -> None:
    by_id = {asset.id: asset for asset in assets}
    apps = {item.image_id: item for item in applicabilities}
    if (len(by_id) != len(assets) or len(apps) != len(applicabilities)
            or len({item.id for item in observations}) != len(observations)):
        raise ValueError("Duplicate visual evidence identity")
    if set(apps) - by_id.keys():
        raise ValueError("Applicability names an unavailable image")
    for observation in observations:
        if set(observation.image_ids) - by_id.keys():
            raise ValueError("Observation names an unavailable image")
        if observation.applicability_sha256 != applicability_digest(observation.image_ids, applicabilities):
            raise ValueError("Visual observation applicability changed")
        if any(apps[key].status != "qualified" or apps[key].frame_sha256 != frame_sha256
                for key in observation.image_ids):
            raise ValueError("Visual observation lacks qualified frame applicability")


def observation_pointer(observation: AagVisualObservationV1, assets: Sequence[ImageAssetV1],
        applicabilities: Sequence[ImageApplicabilityV1]) -> SourcePointer:
    apps = {item.image_id: item for item in applicabilities}
    frame = apps[observation.image_ids[0]].frame_sha256
    validate_visual_observations([observation], assets, applicabilities, frame_sha256=frame)
    selected = [{"asset": asset.model_dump(mode="json"), "applicability": apps[asset.id].model_dump(mode="json")}
        for key in observation.image_ids for asset in assets if asset.id == key]
    first = selected[0]["asset"]
    proof_hash = digest({"observation": observation.model_dump(mode="json"), "images": selected})
    return SourcePointer(source_id=first["source_id"], revision_id=first["file_revision_id"],
        locator=f"image:{first['bytes_sha256']}/observation:{observation.id}/proof:{proof_hash}",
        excerpt_hash="sha256:" + proof_hash)


def visual_evidence_pointers(ids: Sequence[str], observations: Sequence[AagVisualObservationV1],
        assets: Sequence[ImageAssetV1], applicabilities: Sequence[ImageApplicabilityV1], *,
        frame_sha256: str) -> list[SourcePointer]:
    validate_visual_observations(observations, assets, applicabilities, frame_sha256=frame_sha256)
    by_id = {observation.id: observation for observation in observations}
    if set(ids) - by_id.keys():
        raise ValueError("Caption cites unavailable visual observations")
    return [observation_pointer(by_id[key], assets, applicabilities) for key in dict.fromkeys(ids)]


def image_delivery_from_operation(run_dir: Path, operation_id: str) -> ImageDeliveryReceiptV1:
    """Reopen native proof and retained pixels without any source or model call."""
    from pipeline.research.archive_read_context import archive_identity_path, archive_read_bytes
    from pipeline.research.runtime import safe_id

    # Preserve recorded identity; the shared reader inventories dependencies and
    # maps their physical reads when a retained package has moved.
    identity = archive_identity_path(Path(run_dir))
    folder = identity / "model-operations" / safe_id(operation_id)
    request = json.loads(archive_read_bytes(folder / "codex-request.json"))
    dispatch = json.loads(archive_read_bytes(folder / "codex-dispatch.json"))
    receipt = json.loads(archive_read_bytes(folder / "codex-response-receipt.json"))
    expected = ImageDeliveryReceiptV1.model_validate(dispatch["image_delivery"])
    fingerprint = digest(request)
    if (expected.operation_id != operation_id or expected.request_fingerprint != fingerprint
            or request["role"] != expected.role or request["run_id"] != expected.run_id
            or dispatch["request_fingerprint"] != fingerprint or receipt["request_fingerprint"] != fingerprint
            or receipt["returncode"] != 0 or receipt["redacted"] is not False
            or request["execution"].get("image_input") != image_input_profile()):
        raise ValueError("Image delivery differs from its actual native operation")
    for name in ("stdout", "stderr", "final"):
        value = base64.b64decode(receipt[name + "_base64"], validate=True)
        if sha256(value).hexdigest() != receipt[name + "_sha256"]:
            raise ValueError("Image native receipt bytes changed")
    rows = parse_image_attachments(request["host_request"]["input_images"])
    if len(rows) != len(expected.attachments):
        raise ValueError("Image delivery count differs from request")
    args = dispatch["argv"]
    native_paths = [args[index + 1] for index, value in enumerate(args[:-1]) if value == "-i"]
    if len(native_paths) != len(rows):
        raise ValueError("Native image arguments differ from delivery")
    for ordinal, (attachment, delivered) in enumerate(zip(rows, expected.attachments, strict=True), 1):
        asset = attachment.asset
        relative = Path("model-operations") / operation_id / "input-images" / (asset.bytes_sha256 +
            (".jpg" if asset.mime_type == "image/jpeg" else ".png"))
        if delivered != ImageDeliveryItemV1(ordinal=ordinal, asset_id=asset.id,
                bytes_sha256=asset.bytes_sha256, byte_length=asset.byte_length, mime_type=asset.mime_type,
                width=asset.width, height=asset.height, retained_path=relative.as_posix()):
            raise ValueError("Retained image delivery manifest changed")
        if Path(native_paths[ordinal - 1]) != Path(dispatch["working_directory"]) / Path(relative).name:
            raise ValueError("Native image ordinal changed")
        verify_image_bytes(asset, archive_read_bytes(identity / relative))
    return expected


def validate_visual_bundle(observations: Sequence[AagVisualObservationV1],
        assets: Sequence[ImageAssetV1], applicabilities: Sequence[ImageApplicabilityV1],
        deliveries: Sequence[ImageDeliveryReceiptV1], *, frame_sha256: str,
        run_roots: Mapping[str, Path] | None = None,
        producer_operations: Mapping[str, tuple[str, str]] | None = None,
        store: Any = None, originals: Mapping[str, dict[str, Any]] | None = None,
        allow_synthetic: bool = False,
        required_roles: Sequence[str] = ("source", "independent_check")) -> None:
    """Validate typed closure, and authenticate delivery when archive roots exist.

    Semantic approval and native terminal authenticity remain the owning AAG
    package's responsibility. This function never blesses model prose alone.
    """
    validate_visual_observations(observations, assets, applicabilities, frame_sha256=frame_sha256)
    needed = {image_id for observation in observations for image_id in observation.image_ids}
    by_id = {asset.id: asset for asset in assets}
    if not needed:
        return
    if not allow_synthetic and any(asset.id in needed and asset.representation == "synthetic" for asset in assets):
        raise ValueError("Synthetic images are nonpublishing qualification inputs only")
    production = [asset for asset in assets if asset.id in needed and asset.representation != "synthetic"]
    if production:
        if store is None or originals is None:
            raise ValueError("Production visual proof requires retained source bytes and witness originals")
        for asset in production:
            validate_asset_provenance(asset, store)
        resolve_image_witnesses(applicabilities, assets, originals=originals, store=store)
    if len({(item.run_id, item.operation_id) for item in deliveries}) != len(deliveries):
        raise ValueError("Duplicate visual delivery operation")
    if producer_operations is not None and len(set(producer_operations.values())) != len(producer_operations):
        raise ValueError("Independent visual roles require distinct native operations")
    for role in required_roles:
        present = set()
        for delivery in deliveries:
            if run_roots is not None:
                if delivery.run_id not in run_roots or image_delivery_from_operation(
                        run_roots[delivery.run_id], delivery.operation_id) != delivery:
                    raise ValueError("Visual bundle lacks authenticated native delivery")
            matches = ((delivery.run_id, delivery.operation_id) == producer_operations.get(role)
                if producer_operations is not None else delivery.role == role)
            if matches:
                for item in delivery.attachments:
                    asset = by_id.get(item.asset_id)
                    if asset is None or (item.bytes_sha256, item.byte_length, item.mime_type,
                            item.width, item.height) != (asset.bytes_sha256, asset.byte_length,
                            asset.mime_type, asset.width, asset.height):
                        raise ValueError("Visual bundle delivery differs from asset")
                    present.add(item.asset_id)
        if needed - present:
            raise ValueError("Visual observations lack same-image role delivery: " + role)


def read_image_asset(asset: ImageAssetV1, store: Any) -> bytes:
    data = store.get_raw(asset.bytes_sha256)
    verify_image_bytes(asset, data)
    return data


def validate_asset_provenance(asset: ImageAssetV1, store: Any) -> None:
    """Authenticate received bytes and source metadata, not scene applicability."""
    from hashlib import sha1

    data = read_image_asset(asset, store)
    if asset.representation == "synthetic":
        raise ValueError("Synthetic image has no production source provenance")
    metadata = json.loads(store.get_raw(asset.metadata_sha256))
    acquisition = json.loads(store.get_raw(asset.acquisition_sha256))
    page = metadata["query"]["pages"][0]
    info = page["imageinfo"][0]
    policy = acquisition["request"]["policy"]
    url, origin = urlsplit(asset.source_url), urlsplit(policy["origin"])
    original = sha1(data).hexdigest() == info["sha1"] and len(data) == info["size"]
    expected_representation = "original" if original else "served_variant"
    if (len(metadata["query"]["pages"]) != 1 or page.get("ns") != 6
            or (page["pageid"], page["title"], str(page["revisions"][0]["revid"])) != (
                asset.file_page_id, asset.file_title, asset.file_revision_id)
            or asset.source_id != f"{policy['wiki_id']}:file:{asset.file_page_id}"
            or acquisition["request"]["file_title"] not in policy["offered_file_titles"]
            or acquisition["request"]["caption"] != asset.caption
            or acquisition["status"] != "received" or acquisition["http_status"] != 200
            or acquisition["url"] != asset.source_url or info["url"] != asset.source_url
            or url.scheme != "https" or url.netloc != origin.netloc or url.username or url.password
            or not url.path.startswith("/images/") or acquisition["redirect_chain"] != []
            or acquisition["metadata_sha256"] != asset.metadata_sha256
            or acquisition["bytes_sha256"] != asset.bytes_sha256
            or acquisition["byte_length"] != asset.byte_length
            or acquisition["headers"].get("content-type", "").split(";", 1)[0].strip() != asset.mime_type
            or (info["width"], info["height"]) != (asset.width, asset.height)
            or (info["sha1"], info["size"]) != (asset.reported_original_sha1, asset.reported_original_size)
            or asset.representation != expected_representation
            or acquisition["representation"] != expected_representation
            or (not original and "cf-polished" not in acquisition["headers"])):
        raise ValueError("Image source/file acquisition provenance changed")


def resolve_image_witnesses(applicabilities: Sequence[ImageApplicabilityV1],
        assets: Sequence[ImageAssetV1], *, originals: Mapping[str, dict[str, Any]], store: Any) -> list[dict[str, Any]]:
    """Resolve declared text IDs or exact retained metadata JSON pointers.

    These are private checking witnesses, never exact text source records. The
    independent check judges whether their meanings establish location/era/phase.
    """
    by_id = {asset.id: asset for asset in assets}
    result: dict[str, dict[str, Any]] = {}
    for applicability in applicabilities:
        asset = by_id[applicability.image_id]
        for ref in [*applicability.location_evidence_ids, *applicability.depiction_evidence_ids,
                *applicability.opening_evidence_ids]:
            if ref in originals:
                result[ref] = {"id": ref, "kind": "text_original", "record": originals[ref]}
                continue
            prefix = "metadata:" + asset.metadata_sha256 + "#"
            if not ref.startswith(prefix):
                raise ValueError("Image applicability cites unavailable source witness: " + ref)
            pointer = ref[len(prefix):]
            if not pointer.startswith("/"):
                raise ValueError("Image metadata witness needs an exact JSON pointer")
            value = json.loads(store.get_raw(asset.metadata_sha256))
            try:
                for raw_key in pointer.split("/")[1:]:
                    key = raw_key.replace("~1", "/").replace("~0", "~")
                    value = value[int(key)] if isinstance(value, list) and key.isdecimal() else value[key]
            except (KeyError, IndexError, TypeError) as exc:
                raise ValueError("Image metadata witness pointer is unavailable") from exc
            if isinstance(value, (dict, list)) or value is None:
                raise ValueError("Image metadata witness must select a literal scalar")
            result[ref] = {"id": ref, "kind": "file_metadata", "metadata_sha256": asset.metadata_sha256,
                "json_pointer": pointer, "value": value}
    return list(result.values())
