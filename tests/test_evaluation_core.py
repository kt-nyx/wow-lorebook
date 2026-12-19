"""Immutable case membership, exact original evidence and private view boundaries."""

from hashlib import sha256

import pytest
from pydantic import ValidationError

from pipeline.contracts.guide_v2 import ViewContext
from pipeline.contracts.models import SourcePointer
from pipeline.evaluation.evidence import verify_original_records
from pipeline.evaluation.models import (
    AnnotationRecord,
    ArchiveRoot,
    ArtifactRef,
    CaseRecord,
    CollectionRecord,
    CompletionAxes,
    LegacyResult,
    OriginalEvidence,
    ReviewResult,
    ViewSnapshot,
    record_digest,
)
from pipeline.evaluation.store import CaseStore, validate_roots
from pipeline.research.captures import (
    BlockRecord,
    CaptureStore,
    SourceCaptureV1,
    SourceIdentity,
    SourceView,
)
from pipeline.research.wire import compact_source_records

NOW = "2026-11-22T12:00:00+00:00"
HASH = "a" * 64


def snapshot(**changes):
    display = {"text": "A quiet grove."}
    markdown = "A quiet grove."
    values = dict(
        key="view-unknown-concealed", context=ViewContext(), display=display,
        display_sha256=record_digest(display), markdown=markdown,
        markdown_sha256=sha256(markdown.encode()).hexdigest(), variant_id="saved-v1",
        representation_status="matched",
    )
    values.update(changes)
    return ViewSnapshot(**values)


def case(**changes):
    values = dict(case_id="case-a", family_id="family-a", archive_id="fixture",
                  route="fictional", classification="fictional_calibration",
                  scope="focused_excerpt", views=(snapshot(),))
    values.update(changes)
    return CaseRecord(**values)


def result(value, **changes):
    view = value.views[0]
    values = dict(result_id="result-a", case_id=value.case_id, case_sha256=value.digest,
                  view_key=view.key, view_sha256=view.display_sha256,
                  view_variant_id=view.variant_id, view_origin=view.origin,
                  role="newcomer", rubric_sha256=HASH, build_sha256=HASH,
                  input_sha256=HASH, evaluator="fixture", created_at=NOW,
                  execution_status="completed", payload={"assessment": "retained"},
                  finding_ids=("finding-a",))
    values.update(changes)
    return ReviewResult(**values)


def original(store):
    raw = store.put_raw(b"original page bytes")
    capture = SourceCaptureV1(
        identity=SourceIdentity(wiki_id="fixture", page_id=1, canonical_title="Grove",
                                canonical_url="https://example.invalid/grove", revision_id=2),
        acquisition_format="rendered_html", parser_version="fixture.v1",
        content_status="complete", raw_object_refs=(raw,),
        blocks=(BlockRecord(id="b0", index=0, kind="paragraph", text="A quiet grove."),),
    )
    store.put_capture(capture)
    pointer = SourcePointer(source_id=capture.identity.source_id,
                            revision_id=capture.identity.revision_key,
                            locator=f"capture:{capture.digest}/block:0:0:14",
                            excerpt_hash="sha256:" + sha256(b"A quiet grove.").hexdigest())
    return capture, {"evidence_id": "e0", "text": "A quiet grove.", "source_pointer": pointer.model_dump()}


def test_versioned_models_reject_unknown_and_wrong_types():
    with pytest.raises(ValidationError):
        case(unknown=True)
    with pytest.raises(ValidationError):
        case(selected_revision=2)
    with pytest.raises(ValidationError):
        case(schema_version="review_case.v2")


@pytest.mark.parametrize("path", ["../private.json", "/absolute", "a/../b", "a//b", "./a", "C:/a", "a\\b"])
def test_artifact_paths_reject_traversal_and_platform_escapes(path):
    with pytest.raises(ValidationError):
        ArtifactRef(root_id="a", path=path, sha256=HASH)


def test_archive_output_overlap_rejected_both_directions(tmp_path):
    with pytest.raises(ValueError, match="overlap"):
        validate_roots(tmp_path, [tmp_path / "archive"])
    with pytest.raises(ValueError, match="overlap"):
        validate_roots(tmp_path / "archive" / "output", [tmp_path / "archive"])


def test_artifact_hash_checked_each_read_and_reference_is_private(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    path = archive / "file.json"
    path.write_bytes(b"exact\r\nbytes")
    store = CaseStore(tmp_path / "output", archives=[ArchiveRoot(root_id="a", path=str(archive))])
    ref = store.artifact_ref("a", path)
    assert ref.visibility == "restricted"
    assert store.read_artifact(ref) == b"exact\r\nbytes"
    path.write_bytes(b"different")
    with pytest.raises(ValueError, match="hash mismatch"):
        store.read_artifact(ref)


def test_artifact_symlink_escape_rejected(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"private")
    try:
        (archive / "link").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symbolic link creation unavailable: {exc}")
    store = CaseStore(tmp_path / "output", archives=[ArchiveRoot(root_id="a", path=str(archive))])
    with pytest.raises(ValueError, match="outside"):
        store.artifact_ref("a", "link/secret")


def test_case_collection_create_only_and_missing_rows_stay_in_membership(tmp_path):
    store = CaseStore(tmp_path)
    collection = CollectionRecord(collection_id="one", archives=(), case_ids=("case-a", "case-missing"),
                                  frozen_inputs_sha256=HASH, created_at=NOW)
    store.put_collection(collection)
    assert store.put_collection(collection).is_file()
    value = case()
    store.put_case(value)
    assert store.get_case(value.case_id) == value
    assert store.collection_cases("one") == (value, None)
    with pytest.raises(ValueError, match="Create-only"):
        store.put_collection(collection.model_copy(update={"case_ids": ("case-a",)}))
    with pytest.raises(ValueError, match="Create-only"):
        store.put_case(case(error_codes=("late-change",)))


def test_missing_and_error_cases_are_valid_without_manuscript():
    value = case(page_id=None, views=(), completion=CompletionAxes(manuscript="missing"),
                 error_codes=("archive_unparseable",), private_metadata={"diagnostic": "restricted"})
    assert value.page_id is None
    assert value.completion.manuscript == "missing"


def test_view_exact_hash_context_and_public_boundary():
    assert snapshot().public_export_allowed
    assert not snapshot(representation_status="mismatch").public_export_allowed
    assert not snapshot(representation_status="unchecked").public_export_allowed
    assert not snapshot(key="view-unknown-revealed",
                        context=ViewContext(disclosure="revealed")).public_export_allowed
    for changes in ({"display_sha256": HASH}, {"markdown_sha256": HASH}, {"key": "view-horde-concealed"}):
        with pytest.raises(ValidationError):
            snapshot(**changes)


def test_historical_grade_survives_renderer_mismatch_but_cannot_bind_new_view():
    old = snapshot(representation_status="mismatch")
    current = snapshot(origin="current", variant_id="renderer-v2", representation_status="mismatch")
    legacy = LegacyResult(result_id="legacy", kind="reader", raw_payload={"disposition": "pass"},
                          view_bindings={old.key: old.display_sha256}, binding_status="verified")
    value = case(views=(old, current), legacy_results=(legacy,))
    assert value.legacy_results[0].raw_payload["disposition"] == "pass"
    with pytest.raises(ValidationError, match="historical"):
        case(views=(current,), legacy_results=(legacy,))


def test_original_resolves_exact_capture_and_ignores_unrelated_later_view(tmp_path):
    store = CaptureStore(tmp_path)
    _, row = original(store)
    evidence = verify_original_records(compact_source_records([row]), capture_store=store,
                                       source_view=SourceView(capture_digests=()),
                                       delivery_status="starting_packet_verified")
    assert evidence[0].verification == "verified"
    assert evidence[0].eligible_for_factual_pass
    assert evidence[0].text_sha256 == sha256(row["text"].encode()).hexdigest()


def test_bad_quote_hash_delivery_and_metadata_cannot_ground_factual_pass(tmp_path):
    store = CaptureStore(tmp_path)
    _, row = original(store)
    wrong_text = {**row, "text": "A loud grove."}
    retained = verify_original_records([wrong_text], capture_store=store)[0]
    assert retained.verification == "unverified"
    assert not retained.eligible_for_factual_pass
    with pytest.raises(ValueError, match="differs"):
        verify_original_records([wrong_text], capture_store=store, strict=True)
    wrong_hash = {**row, "source_pointer": {**row["source_pointer"], "excerpt_hash": "sha256:" + HASH}}
    assert verify_original_records([wrong_hash], capture_store=store)[0].verification == "unverified"
    context = verify_original_records([{"id": "ctx", "text": "label", "document_id": "page"}],
                                      capture_store=store)[0]
    assert context.kind == "context"
    assert not context.eligible_for_factual_pass
    available = verify_original_records([row], capture_store=store, delivery_status="later_delivery_unverified")[0]
    assert available.verification == "verified"
    assert not available.eligible_for_factual_pass


def test_corrupted_capture_and_duplicate_evidence_fail(tmp_path):
    store = CaptureStore(tmp_path)
    capture, row = original(store)
    with pytest.raises(ValueError, match="Repeated"):
        verify_original_records([row, row], capture_store=store)
    store._path("captures", capture.digest, ".json").write_bytes(b"{}")
    assert verify_original_records([row], capture_store=store)[0].verification == "unverified"


@pytest.mark.parametrize("metadata", [
    {"source_provenance": "legacy_derived_parser_observation", "pointer_status": "resolved"},
    {"pointer_status": "context_only"},
    {"pointer_status": "ambiguous_legacy_context"},
    {"kind": "context"},
])
def test_explicit_context_or_derived_record_cannot_become_original_with_resolvable_pointer(tmp_path, metadata):
    store = CaptureStore(tmp_path)
    _, row = original(store)
    excluded = verify_original_records([{**row, **metadata}], capture_store=store,
                                       delivery_status="starting_packet_verified", strict=True)[0]
    assert excluded.kind == "context"
    assert excluded.verification == "unverified"
    assert not excluded.eligible_for_factual_pass
    # Metadata is not mandatory on genuinely original exact-pointer rows.
    permitted = verify_original_records([row], capture_store=store,
                                        delivery_status="starting_packet_verified", strict=True)[0]
    assert permitted.eligible_for_factual_pass


def test_completion_axes_preserve_independent_unknown_and_negative_states():
    axes = CompletionAxes(source_review="pass", newcomer_review="revise", section_coverage="incomplete",
                          linking="unverified", execution="stopped")
    assert axes.source_review == "pass"
    assert axes.newcomer_review == "revise"
    assert axes.section_coverage == "incomplete"
    assert axes.maps == "not_assessed"
    assert axes.navigation == "not_assessed"
    assert CompletionAxes().source_review == "unknown"
    assert CompletionAxes().execution == "unknown"


def test_pairwise_result_requires_other_case_and_rejects_stale_other_binding(tmp_path):
    store = CaseStore(tmp_path)
    first, second = case(), case(case_id="case-b")
    store.put_case(first)
    store.put_case(second)
    with pytest.raises(ValidationError, match="other case"):
        result(first, role="pairwise")
    with pytest.raises(ValidationError, match="other case"):
        result(first, role="pairwise", related_case_sha256={first.case_id: first.digest})
    with pytest.raises(ValidationError, match="Only pairwise"):
        result(first, related_case_sha256={second.case_id: second.digest})
    with pytest.raises(ValueError, match="related case binding"):
        store.put_result(result(first, role="pairwise", related_case_sha256={second.case_id: HASH}))
    comparison = result(first, role="pairwise", related_case_sha256={second.case_id: second.digest})
    store.put_result(comparison)
    assert store.get_result(comparison.result_id).related_case_sha256 == {second.case_id: second.digest}


def test_synthetic_fixture_hash_and_classification_are_explicit():
    text = "Fictional grove."
    evidence = OriginalEvidence(id="e0", kind="synthetic", verification="synthetic_fixture",
                                text=text, text_sha256=sha256(text.encode()).hexdigest())
    assert not evidence.eligible_for_factual_pass
    assert case(evidence=(evidence,)).classification == "fictional_calibration"
    with pytest.raises(ValidationError, match="confined"):
        case(classification="known_saved_output", evidence=(evidence,))
    with pytest.raises(ValidationError, match="text hash"):
        OriginalEvidence(id="bad", kind="synthetic", verification="synthetic_fixture", text=text)


def test_result_binding_and_append_only_annotations_preserve_original(tmp_path):
    store = CaseStore(tmp_path)
    value = case()
    store.put_case(value)
    verdict = result(value)
    store.put_result(verdict)
    with pytest.raises(ValueError, match="case binding"):
        store.put_result(result(value, case_sha256=HASH))
    with pytest.raises(ValueError, match="view binding"):
        store.put_result(result(value, view_variant_id="different"))
    note = AnnotationRecord(annotation_id="note-a", case_id=value.case_id, case_sha256=value.digest,
                            result_id=verdict.result_id, result_sha256=record_digest(verdict),
                            finding_id="finding-a", author="fixture agent", author_kind="agent",
                            created_at=NOW, decision="rejected", reason="Counterevidence retained.")
    store.put_annotation(note)
    store.put_annotation(note)
    with pytest.raises(ValueError, match="Create-only"):
        store.put_annotation(note.model_copy(update={"decision": "upheld"}))
    with pytest.raises(ValueError, match="finding"):
        store.put_annotation(note.model_copy(update={"annotation_id": "other", "finding_id": "absent"}))
    store.put_annotation(note.model_copy(update={"annotation_id": "conflicting", "decision": "upheld"}))
    assert store.get_result(verdict.result_id) == verdict
    assert store.get_annotation("note-a").decision == "rejected"
    assert store.get_annotation("conflicting").decision == "upheld"
    assert store.list_results(case_id=value.case_id) == (verdict,)
    assert store.list_results(case_id="absent") == ()
    assert {entry.annotation_id for entry in store.list_annotations(result_id=verdict.result_id)} == {
        "note-a", "conflicting",
    }
    assert store.list_annotations(case_id="absent") == ()


def test_store_revalidates_mutated_nested_payload(tmp_path):
    value = case()
    value.views[0].display["text"] = "changed after construction"
    with pytest.raises(ValidationError, match="display hash"):
        CaseStore(tmp_path).put_case(value)
