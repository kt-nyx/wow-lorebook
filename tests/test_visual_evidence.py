"""Image proof remains typed, scoped and separate from exact text records."""
import io
from hashlib import sha1, sha256

import httpx
import pytest
from PIL import Image

from pipeline.research.captures import CaptureStore
from pipeline.research.visual_acquisition import WikiImageAcquisition
from pipeline.research.visual_evidence import (
    AagVisualObservationV1,
    ImageApplicabilityV1,
    ImageAssetV1,
    ImageDeliveryItemV1,
    ImageDeliveryReceiptV1,
    applicability_digest,
    image_attachments,
    inspect_image_bytes,
    observation_pointer,
    resolve_image_witnesses,
    validate_asset_provenance,
    validate_visual_bundle,
    validate_visual_observations,
    verify_image_bytes,
)
from pipeline.research.wiki import WikiClient, WikiUnavailable


def pixel_asset(tmp_path):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), "teal").save(buffer, format="PNG")
    data = buffer.getvalue()
    h = sha256(data).hexdigest()
    asset = ImageAssetV1(id="img-test", bytes_sha256=h, byte_length=len(data), mime_type="image/png",
        width=64, height=48, source_id="synthetic:test", file_title="Synthetic pixel test", file_page_id=1,
        file_revision_id="synthetic-v1", source_url="synthetic:pixel-test", acquisition_sha256=h,
        metadata_sha256=h, caption=None, representation="synthetic", reported_original_sha1=None,
        reported_original_size=None)
    store = CaptureStore(tmp_path / "objects")
    store.put_raw(data)
    app = ImageApplicabilityV1(image_id=asset.id, frame_sha256="a" * 64, depiction_key="synthetic",
        subject="synthetic shape", spatial_scope="whole test image", location_evidence_ids=["synthetic-owner"],
        depiction_evidence_ids=["synthetic-owner"], opening_evidence_ids=["synthetic-owner"],
        status="qualified", reason="Nonpublishing synthetic discriminator")
    obs = AagVisualObservationV1(id="vo-test", image_ids=[asset.id], text="A teal rectangle.",
        subject="test image", spatial_scope="whole test image", use_qualification=None,
        applicability_sha256=applicability_digest([asset.id], [app]))
    return asset, app, obs, store, data


def test_pixel_bytes_and_pointer_are_distinct_from_text_spans(tmp_path):
    asset, app, obs, store, data = pixel_asset(tmp_path)
    verify_image_bytes(asset, data)
    assert image_attachments([asset], store)[0]["asset"] == asset.model_dump(mode="json")
    pointer = observation_pointer(obs, [asset], [app])
    assert pointer.locator.startswith("image:" + asset.bytes_sha256 + "/observation:vo-test/")
    assert "start" not in obs.model_dump()
    with pytest.raises(ValueError, match="bytes differ"):
        verify_image_bytes(asset, data + b"changed")
    with pytest.raises(ValueError, match="Invalid image"):
        inspect_image_bytes(b"plain text")


def test_qualified_frame_scope_and_digest_are_bound(tmp_path):
    asset, app, obs, _, _ = pixel_asset(tmp_path)
    validate_visual_observations([obs], [asset], [app], frame_sha256=app.frame_sha256)
    for changed in (app.model_copy(update={"frame_sha256": "b" * 64}),
            app.model_copy(update={"status": "unknown"})):
        with pytest.raises(ValueError):
            validate_visual_observations([obs], [asset], [changed], frame_sha256=app.frame_sha256)
    with pytest.raises(ValueError, match="unavailable image"):
        validate_visual_observations([obs], [], [app], frame_sha256=app.frame_sha256)


def test_bundle_requires_same_bytes_in_distinct_role_operations(tmp_path):
    asset, app, obs, _, _ = pixel_asset(tmp_path)
    item = ImageDeliveryItemV1(ordinal=1, asset_id=asset.id, bytes_sha256=asset.bytes_sha256,
        byte_length=asset.byte_length, mime_type=asset.mime_type, width=asset.width,
        height=asset.height, retained_path="model-operations/source/input-images/test.png")
    source = ImageDeliveryReceiptV1(run_id="one", operation_id="source", role="actual-research-role",
        request_fingerprint="c" * 64, attachments=[item])
    check = source.model_copy(update={"operation_id": "check", "role": "actual-boundary-role"})
    kwargs = {"frame_sha256": app.frame_sha256, "producer_operations": {
        "source": ("one", "source"), "independent_check": ("one", "check")}, "allow_synthetic": True}
    validate_visual_bundle([obs], [asset], [app], [source, check], **kwargs)
    with pytest.raises(ValueError, match="same-image role"):
        validate_visual_bundle([obs], [asset], [app], [source], **kwargs)
    bad = check.model_copy(update={"attachments": [item.model_copy(update={"bytes_sha256": "b" * 64})]})
    with pytest.raises(ValueError, match="differs from asset"):
        validate_visual_bundle([obs], [asset], [app], [source, bad], **kwargs)


def _acquisition(tmp_path, *, variant=False, arbitrary_url=False):
    _, _, _, _, data = pixel_asset(tmp_path)
    original_sha = "f" * 40 if variant else sha1(data).hexdigest()
    url = "https://other.test/images/test.png" if arbitrary_url else "https://wiki.test/images/test.png?abc"
    metadata = {"query": {"pages": [{"pageid": 5, "ns": 6, "title": "File:Test.png",
        "imageinfo": [{"url": url, "width": 64, "height": 48, "sha1": original_sha,
            "size": len(data) + int(variant)}],
        "revisions": [{"revid": 7, "slots": {"main": {"content": "Explicit game-scene metadata"}}}]}]}}
    requests = []
    def handler(request):
        requests.append(request)
        return (httpx.Response(200, json=metadata) if request.url.path == "/api.php" else
            httpx.Response(200, content=data, headers={"content-type": "image/png",
                **({"cf-polished": "lossless"} if variant else {})}))
    store = CaptureStore(tmp_path / "acquired")
    wiki = WikiClient(store, origin="https://wiki.test", wiki_id="test-en", acquisition_dir=tmp_path / "wiki",
        user_agent="Lorebook test image acquisition", client=httpx.Client(transport=httpx.MockTransport(handler)))
    return WikiImageAcquisition(wiki, offered_file_titles={"File:Test.png"}), store, requests


@pytest.mark.parametrize("variant", [False, True])
def test_canonical_source_acquisition_replays_actual_bytes_and_metadata(tmp_path, variant):
    acquisition, store, requests = _acquisition(tmp_path, variant=variant)
    asset = acquisition.acquire("File:Test.png", operation_id="image-one", caption="Identified scene")
    assert asset.representation == ("served_variant" if variant else "original")
    validate_asset_provenance(asset, store)
    assert acquisition.acquire("File:Test.png", operation_id="image-one", caption="Identified scene") == asset
    assert len(requests) == 2
    assert store.get_raw(asset.bytes_sha256)
    with pytest.raises(ValueError, match="provenance changed"):
        validate_asset_provenance(asset.model_copy(update={"file_revision_id": "8"}), store)


def test_arbitrary_origin_is_not_fetched_and_unavailable_is_not_retried(tmp_path):
    acquisition, _, requests = _acquisition(tmp_path, arbitrary_url=True)
    with pytest.raises(WikiUnavailable, match="metadata origin"):
        acquisition.acquire("File:Test.png", operation_id="image-one")
    with pytest.raises(WikiUnavailable, match="interrupted or unavailable"):
        acquisition.acquire("File:Test.png", operation_id="image-one")
    assert len(requests) == 1


def test_metadata_witnesses_are_exact_private_typed_rows(tmp_path):
    acquisition, store, _ = _acquisition(tmp_path)
    asset = acquisition.acquire("File:Test.png", operation_id="image-one")
    metadata_ref = "metadata:" + asset.metadata_sha256 + "#/query/pages/0/revisions/0/slots/main/content"
    app = ImageApplicabilityV1(image_id=asset.id, frame_sha256="a" * 64, depiction_key="selected",
        subject="location", spatial_scope="one viewpoint", location_evidence_ids=["ev-location"],
        depiction_evidence_ids=[metadata_ref], opening_evidence_ids=["ev-opening"],
        status="qualified", reason="Checked witnesses")
    originals = {"ev-location": {"text": "actual location witness"}, "ev-opening": {"text": "opening witness"}}
    rows = resolve_image_witnesses([app], [asset], originals=originals, store=store)
    assert rows[1]["kind"] == "file_metadata"
    assert rows[1]["value"] == "Explicit game-scene metadata"
    assert "start" not in rows[1] and "evidence_id" not in rows[1]
    with pytest.raises(ValueError, match="unavailable source witness"):
        resolve_image_witnesses([app], [asset], originals={}, store=store)


def test_native_pixel_proof_is_inventoried_and_reopens_after_archive_move(tmp_path, monkeypatch):
    import shutil

    from test_codex_research_client import _body, _client, _pixel_input

    from pipeline.research.archive_read_context import (
        ArchiveInputRoot,
        ArchiveRootMapping,
        collect_archive_reads,
        verify_archive_read_context,
    )
    from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE, image_delivery_from_operation

    client_home = tmp_path / "client"
    client_home.mkdir()
    client, _, _ = _client(client_home, monkeypatch, image_input_profile=IMAGE_INPUT_PROFILE)
    image, _ = _pixel_input(tmp_path)
    body = _body()
    body["input_images"] = [image]
    original = tmp_path / "native-run"
    client.perform_model_turn(body, operation_id="pixels", run_id="one", run_dir=original, role="research")
    scratch = tmp_path / "scratch"
    with collect_archive_reads("zone-one", [ArchiveInputRoot("source", original)], scratch_root=scratch) as reads:
        expected = image_delivery_from_operation(original, "pixels")
    files = reads.files[original.resolve()]
    assert set(files) == {"model-operations/pixels/" + name for name in (
        "codex-request.json", "codex-dispatch.json", "codex-response-receipt.json",
        "input-images/" + image["asset"]["bytes_sha256"] + ".png")}
    package = tmp_path / "package"
    for relative in files:
        destination = package / "source" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original / relative, destination)
    mapping = ArchiveRootMapping("zone-one", "source", original, "source", files)
    original.rename(tmp_path / "original-unavailable")
    moved = tmp_path / "moved-package"
    package.rename(moved)
    context = verify_archive_read_context(moved, (mapping,))
    with context.reading("zone-one", scratch_root=scratch):
        assert image_delivery_from_operation(original, "pixels") == expected
        (moved / "source" / expected.attachments[0].retained_path).write_bytes(b"changed")
        with pytest.raises(ValueError, match="inventory_hash_mismatch"):
            image_delivery_from_operation(original, "pixels")
