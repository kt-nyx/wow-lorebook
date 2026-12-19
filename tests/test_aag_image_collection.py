"""Observed source association, actual pixels and immutable set admission."""

import io
from hashlib import sha256

import httpx
import pytest
from PIL import Image

from pipeline.aag.image_collection import (
    ImageCollectionError,
    ImageCollector,
    candidate_source_context,
    extract_candidates,
    freeze_pack,
    inspect_original,
    pack_digest,
    verify_frozen_pack,
)
from pipeline.aag.image_contracts import (
    ImageInspection,
    ImageInspectionDecision,
    ImageSelection,
    ImageSetReview,
    ImageSourceEvidence,
    ImageStageOperation,
    SourcePage,
    TargetRetailState,
)
from pipeline.research.runtime import atomic_json


def image_bytes(size=(100, 70), fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, fmt)
    return out.getvalue()


def collector(tmp_path, handler):
    return ImageCollector(
        tmp_path, resolver=lambda host: ["93.184.216.34"], transport=httpx.MockTransport(handler)
    )


def test_extraction_preserves_offered_cdn_preview_and_local_context():
    raw = b"""<html><h1>Whole place</h1><h2>Named interior</h2>
    <figure><a href="https://cdn.test/full.jpg"><img src="thumb.jpg"></a><figcaption>Room</figcaption></figure>
    <div data-preview="https://press.test/preview.jpg?sig=public&amp;expiry=tomorrow" data-title="Named asset" data-guid="g1"></div>
    <picture><source srcset="small.png 1x, big.png 2x"></picture></html>"""
    page = SourcePage(
        id="page",
        requested_url="https://site.test/page",
        final_url="https://site.test/page",
        provider_family="site.test",
        status="received",
        body_path="page.html",
        body_sha256=sha256(raw).hexdigest(),
        byte_length=len(raw),
        received_at=1,
    )
    rows = extract_candidates(page, raw)
    linked = next(r for r in rows if r.asset_url == "https://cdn.test/full.jpg")
    assert linked.caption == "Room" and linked.heading == "Named interior"
    preview = next(r for r in rows if r.association == "data-preview")
    assert preview.asset_guid == "g1" and "&expiry=tomorrow" in preview.asset_url
    assert {r.asset_url for r in rows if r.association == "srcset"} == {
        "https://site.test/small.png",
        "https://site.test/big.png",
    }
    with pytest.raises(ImageCollectionError, match="extraction bytes"):
        extract_candidates(page, raw + b"changed")


@pytest.mark.parametrize("raw", [
    b'''<nav>Whole navigation should not appear</nav><div class="entry-content">
    <p>Older terrain before the redesign.</p><p><a href="old.jpg"><img src="old-small.jpg"></a></p>
    <p>Current rebuilt farm after the redesign.</p><p><a href="current.jpg"><img src="current-small.jpg"></a></p>
    <p>Next picture introduces the river.</p></div><footer>Other unrelated articles</footer>''',
    b'''<div class="post-body"><p>Older terrain before the redesign.</p>
    <div class="separator"><a href="old.jpg"><img src="old-small.jpg"></a></div>
    <p>Current rebuilt farm after the redesign.</p>
    <div class="separator"><a href="current.jpg"><img src="current-small.jpg"></a></div>
    <p>Next picture introduces the river.</p></div>''',
])
def test_private_context_preserves_adjacent_old_new_positions(tmp_path, raw):
    c = collector(tmp_path, lambda request: httpx.Response(
        200, content=raw, headers={"content-type": "text/html"}))
    page = c.collect_page("https://source.test/gallery", "context")
    candidate = next(r for r in c.extract_candidates(page) if r.asset_url.endswith("/current.jpg"))
    unchanged = candidate.model_dump(mode="json")
    context = candidate_source_context(candidate, page, tmp_path)
    assert "preceding: Current rebuilt farm after the redesign." in context
    assert "following: Next picture introduces the river." in context
    assert "Older terrain" not in context and "navigation" not in context
    assert candidate.model_dump(mode="json") == unchanged and candidate.caption == ""
    assert len(candidate_source_context(candidate, page, tmp_path, max_chars=30)) == 30
    with pytest.raises(ImageCollectionError, match="not an observed"):
        candidate_source_context(candidate.model_copy(update={"asset_url": "https://source.test/fake.jpg"}), page, tmp_path)


def test_private_context_figure_text_plain_and_page_hash_checked(tmp_path):
    raw = b'''<h1>Unrelated heading</h1><figure><a href="full.jpg"><img src="small.jpg"></a>
    <figcaption>Actual <b>caption</b><script>bad instruction</script></figcaption></figure>'''
    c = collector(tmp_path, lambda request: httpx.Response(200, content=raw, headers={"content-type":"text/html"}))
    page = c.collect_page("https://source.test/gallery", "context")
    candidate = c.extract_candidates(page)[0]
    assert candidate_source_context(candidate,page,tmp_path) == "image block: Actual caption"
    (tmp_path/page.body_path).write_bytes(raw+b"changed")
    with pytest.raises(ImageCollectionError,match="extraction bytes"):
        candidate_source_context(candidate,page,tmp_path)


def test_metadata_images_append_without_changing_existing_candidate_records(tmp_path):
    raw = b'''<html><head><meta property="og:title" content="Current gallery">
    <meta property="og:image" content="https://cdn.test/clean.jpg"><meta property="og:image:alt" content="Mine scene">
    <meta property="og:image" content="https://cdn.test/second.jpg"></head>
    <body><div><a href="shown.jpg"><img src="small.jpg" alt="Existing label"></a></div></body></html>'''
    c = collector(tmp_path, lambda request: httpx.Response(200,
        content=raw if request.url.host == "source.test" else image_bytes(),
        headers={"content-type":"text/html" if request.url.host == "source.test" else "image/png"}))
    page=c.collect_page("https://source.test/gallery", "metadata")
    rows=c.extract_candidates(page)
    assert [(r.occurrence,r.association,r.caption,r.heading) for r in rows[:2]] == [
        ("element-2/href","href","",""),("element-3/src","src","Existing label","")]
    from pipeline.research.runtime import digest
    assert rows[0].id == "candidate-"+digest({"page":page.body_sha256,"occurrence":2,"kind":"href","url":"https://source.test/shown.jpg"})[:20]
    assert [(r.association,r.caption) for r in rows[2:]] == [("meta","Mine scene"),("meta","Current gallery")]
    assert candidate_source_context(rows[2],page,tmp_path) == "image metadata: Mine scene"
    original=c.acquire(rows[2],"clean")
    assert original.candidate_id == rows[2].id


def test_blogger_tables_and_raw_breaks_keep_each_photo_context(tmp_path):
    # Actual Blogger layout: raw post text and BRs surround caption tables;
    # a middle comparison photo is in a separator div without its own caption.
    raw=b'''<div class="post-body entry-content">Current photos since the redesign arrived.<br><br>
    <table class="tr-caption-container"><tbody><tr><td><a href="current.jpg"><img src="current-small.jpg"></a></td></tr>
    <tr><td class="tr-caption">Current sunset</td></tr></tbody></table>
    Compare an older, pre-redesign shot like this one.<br><br>
    <div class="separator"><a href="old.jpg"><img src="old-small.jpg"></a></div><br>
    The current region also has dense river jungle.<br><br>
    <table class="tr-caption-container"><tbody><tr><td><a href="river.jpg"><img src="river-small.jpg"></a></td></tr>
    <tr><td class="tr-caption">Current river jungle</td></tr></tbody></table></div>'''
    c=collector(tmp_path,lambda request:httpx.Response(200,content=raw,headers={"content-type":"text/html"}))
    page=c.collect_page("https://source.test/gallery","blogger")
    rows=c.extract_candidates(page)
    contexts={name:candidate_source_context(next(r for r in rows if r.asset_url.endswith('/'+name+'.jpg')),page,tmp_path) for name in ['current','old','river']}
    assert 'preceding: Current photos since the redesign arrived.' in contexts['current']
    assert 'image block: Current sunset' in contexts['current']
    assert 'preceding: Compare an older, pre-redesign shot like this one.' in contexts['old']
    assert 'preceding: The current region also has dense river jungle.' in contexts['river']
    assert 'image block: Current river jungle' in contexts['river']
    assert 'pre-redesign' not in contexts['river']


def test_new_shortlist_unique_and_legacy_collection_limits_resume(tmp_path):
    import json

    from pydantic import ValidationError

    from pipeline.aag.image_contracts import ImageCandidateShortlist
    with pytest.raises(ValidationError, match="unique"):
        ImageCandidateShortlist(candidate_ids=["same", "same"], reason="duplicate")
    c = collector(tmp_path, lambda request: httpx.Response(200))
    state = c._state()
    state["limits"].pop("max_native_operations")
    atomic_json(c.state_path, state)
    collector(tmp_path, lambda request: httpx.Response(200))
    assert json.loads(c.state_path.read_bytes())["deadline"] == state["deadline"]


def test_blocked_provider_does_not_repeat_and_other_provider_can_proceed(tmp_path):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(
            403 if request.url.host == "blocked.test" else 200,
            headers={"content-type": "text/html"},
            content=b"<html></html>",
        )

    c = collector(tmp_path, handler)
    first = c.collect_page("https://blocked.test/a", "one")
    assert first.status == "blocked"
    assert c.collect_page("https://blocked.test/a", "one") == first
    with pytest.raises(ImageCollectionError, match="Provider already blocked"):
        c.collect_page("https://blocked.test/b", "two")
    assert c.collect_page("https://elsewhere.test/a", "other").status == "received"
    assert len(seen) == 2


def test_redirect_to_private_destination_rejected_before_request(tmp_path):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://127.0.0.1/private"})

    c = collector(tmp_path, handler)
    result = c.collect_page("https://source.test/page", "one")
    assert result.status == "unavailable" and "Nonpublic" in result.error
    assert seen == ["https://source.test/page"]


def acquired(tmp_path, size=(100, 70)):
    data = image_bytes(size)
    html = b'<html><figure><img src="https://cdn.test/looks-like-jpeg.jpg"><figcaption>Actual source image</figcaption></figure></html>'

    def handler(request):
        return httpx.Response(
            200,
            content=html if request.url.host == "source.test" else data,
            headers={
                "content-type": "text/html" if request.url.host == "source.test" else "image/jpeg"
            },
        )

    c = collector(tmp_path, handler)
    page = c.collect_page("https://source.test/page", "page")
    candidate = c.extract_candidates(page)[0]
    original = c.acquire(candidate, "image")
    return c, page, candidate, original


def test_original_can_be_larger_than_transport_and_prepared_separately(tmp_path):
    c, _, candidate, original = acquired(tmp_path, (2560, 1600))
    assert original.mime_type == "image/png"  # decoded content, despite URL/header
    assert inspect_original((tmp_path / original.path).read_bytes())[1:] == (2560, 1600)
    view = c.prepare(original, purpose="inspection", neutral_id="inspection-one")
    assert (view.width, view.height) == (2048, 1280)
    assert (
        view.original_sha256 == original.bytes_sha256 and view.bytes_sha256 != original.bytes_sha256
    )
    with pytest.raises(ImageCollectionError, match="not an observed"):
        c.acquire(
            candidate.model_copy(update={"asset_url": "https://cdn.test/invented.jpg"}), "invented"
        )
    again = c.acquire(candidate, "image")
    assert again == original


def test_safe_unchanged_and_bound_crop_are_different_views(tmp_path):
    c, _, _, original = acquired(tmp_path)
    view = c.prepare(original, purpose="inspection", neutral_id="inspection-one")
    assert view.recipe == "unchanged.v1" and view.bytes_sha256 == original.bytes_sha256
    safe = c.prepare(original, purpose="writer", neutral_id="writer-one", crop_box=[10, 5, 90, 60])
    assert safe.recipe == "crop_fit.v1" and (safe.width, safe.height) == (80, 55)
    with pytest.raises(ImageCollectionError, match="within"):
        c.prepare(original, purpose="writer", neutral_id="writer-bad", crop_box=[-1, 0, 500, 60])


def native_stub(tmp_path, operation_id, role, value, delivered, target=None):
    directory = tmp_path / "model-operations" / operation_id
    directory.mkdir(parents=True)
    receipt = directory / "codex-response-receipt.json"
    atomic_json(
        receipt, {"image_delivery": {"attachments": [{"bytes_sha256": h} for h in delivered]}}
    )
    atomic_json(
        directory / "codex-web-result.json", {"request_fingerprint": "a" * 64, "value": value}
    )
    atomic_json(
        directory / "codex-request.json",
        {"operation_id": operation_id, "role": role, "payload": {"target_state": target}},
    )
    return ImageStageOperation(
        operation_id=operation_id,
        role=role,
        receipt_path=receipt.relative_to(tmp_path).as_posix(),
        receipt_sha256=sha256(receipt.read_bytes()).hexdigest(),
        request_fingerprint="a" * 64,
        usage={},
    )


def admitted(tmp_path):
    c, page, candidate, original = acquired(tmp_path)
    view = c.prepare(original, purpose="inspection", neutral_id="inspection-one")
    writer = c.prepare(original, purpose="writer", neutral_id="writer-one")
    target = TargetRetailState(
        subject_id="zone-example",
        depiction_id="retail",
        status="confirmed",
        incarnation="persistent test",
        physical_state="fixture scenery",
        sources=[
            ImageSourceEvidence(
                id="source", url="https://source.test/page", support="Fixture identity"
            )
        ],
    )
    decision = ImageInspectionDecision(
        image_id=view.id,
        status="accepted",
        source_kind="screenshot",
        visible_scope="fixture",
        identity_support="source",
        version_support="source",
        safe_for_writer=True,
        reason="Image inspected",
    )
    selection = ImageSelection(
        status="sufficient", selected_ids=[writer.id], reason="Fixture is entire subject"
    )
    review = ImageSetReview(
        status="sufficient",
        image_ids=[writer.id],
        prepared_sha256s=[writer.bytes_sha256],
        operation_id="review",
        reason="Sufficient fixture",
        objections=[],
    )
    ops = [
        native_stub(
            tmp_path, "discovery", "discovery", {"target_state": target.model_dump(mode="json")}, []
        ),
        native_stub(
            tmp_path,
            "inspect",
            "inspection",
            {"inspections": [decision.model_dump(mode="json")]},
            [view.bytes_sha256],
            target.model_dump(mode="json"),
        ),
        native_stub(
            tmp_path,
            "review",
            "set_review",
            {
                "status": "sufficient",
                "image_ids": [writer.id],
                "objections": [],
                "reason": review.reason,
            },
            [writer.bytes_sha256],
            target.model_dump(mode="json"),
        ),
    ]
    return freeze_pack(
        root=tmp_path,
        subject_id=target.subject_id,
        depiction_id=target.depiction_id,
        target_state=target,
        pages=[page],
        candidates=[candidate],
        originals=[original],
        inspection_views=[view],
        images=[writer],
        inspections=[
            ImageInspection(
                original_id=original.id,
                inspected_image_id=view.id,
                inspected_sha256=view.bytes_sha256,
                operation_id="inspect",
                decision=decision,
            )
        ],
        selection=selection,
        review=review,
        stage_operations=ops,
        verify_native=False,
    )


def test_pack_gate_binds_pixels_source_and_independent_judgments(tmp_path):
    pack = admitted(tmp_path)
    verify_frozen_pack(pack, verify_native=False)
    changed = pack.model_copy(
        update={"selection": pack.selection.model_copy(update={"status": "local_only"})}
    )
    changed = changed.model_copy(update={"pack_sha256": pack_digest(changed)})
    # The provisional selection's concerns remain recorded; the independent
    # review of the exact final pixels holds the sufficient-set decision.
    verify_frozen_pack(changed, verify_native=False)
    rejected = changed.model_copy(update={"review": changed.review.model_copy(update={"status": "local_only"})})
    rejected = rejected.model_copy(update={"pack_sha256": pack_digest(rejected)})
    with pytest.raises(ImageCollectionError, match="not sufficient"):
        verify_frozen_pack(rejected, verify_native=False)
    # Even a recomputed host pack digest cannot promote a native uncertain decision.
    altered = pack.inspections[0].model_copy(
        update={
            "decision": pack.inspections[0].decision.model_copy(
                update={"reason": "Invented stronger support"}
            )
        }
    )
    changed = pack.model_copy(update={"inspections": [altered]})
    changed = changed.model_copy(update={"pack_sha256": pack_digest(changed)})
    with pytest.raises(ImageCollectionError, match="judgment differs"):
        verify_frozen_pack(changed, verify_native=False)


def test_pack_rejects_modified_preparation_or_source_bytes(tmp_path):
    pack = admitted(tmp_path)
    file = tmp_path / pack.images[0].path
    file.write_bytes(image_bytes((100, 71)))
    with pytest.raises(ImageCollectionError, match="Prepared image/recipe differs"):
        verify_frozen_pack(pack, verify_native=False)
