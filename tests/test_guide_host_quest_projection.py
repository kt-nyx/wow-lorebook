"""Host receipts replay real raw Questboxes, without becoming native delivery.

The helper receives already authenticated phase objects from its callers. These
tests label that upstream seam and keep source parsing/projection/reader real.
"""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_quest_fields import make_library, raw_offer

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_owner_inputs import (
    _entry_projection_bindings,
    _verify_entry_projection_receipts,
)
from pipeline.research.guide_quest_fields import project_quest_fields
from pipeline.research.runtime import digest


def fixture(tmp_path):
    library, doc, _ = make_library(tmp_path)
    offered = sorted(raw_offer(library, doc))
    projected = project_quest_fields(library, offered)
    inputs = {"offered_evidence_ids": offered, "source_view_digest": library.view_digest}
    record = {"schema_version": "guide_quest_field_projection.v1", "subject_id": "zone-fixture",
        **inputs, "input_digest": digest(inputs), "additional_evidence_ids": sorted(projected.additional_evidence_ids),
        "original_evidence_ids": sorted(projected.original_evidence_ids),
        "lineage": list(projected.lineage), "diagnostics": list(projected.diagnostics)}
    path = "editorial/zone-fixture/ordinary-host-receipt.json"
    binding = GuideArtifactBinding(root_id="fixture", path=path, raw_sha256="a" * 64,
        canonical_payload_sha256=digest(record))
    root = SimpleNamespace(root_id="fixture", read=lambda name, **kwargs: (record, binding))
    originals = {}
    for key in offered:
        row = deepcopy(library.record(key))
        row["pointer"] = row["pointer"].model_dump(mode="json")
        originals[key] = row
    phase = SimpleNamespace(root=root, path="editorial/zone-fixture/actual-grouping.json",
        artifact={"header": {"subject_id": "zone-fixture", "schema_version": "StoryDecision.v1",
            "created_at": "2026-11-01T00:00:00+00:00",
            "input_hashes": {"source_view": library.view_digest}}},
        packet={"quest_field_projection": {"artifact_path": path, "artifact_digest": digest(record),
            "diagnostics": record["diagnostics"]}}, actual_originals=originals)
    return SimpleNamespace(library=library, record=record, phase=phase, binding=binding, path=path,
        entries=SimpleNamespace(phase_paths=(path, phase.path)))


def verify(f, library=None):
    return _verify_entry_projection_receipts(f.entries, [f.phase], library=library or f.library,
        subject_id="zone-fixture", expected_receipts=[f.binding], entry_producer_root_id="fixture")


def test_host_receipt_replays_exact_source_without_adding_delivery_authority(tmp_path):
    f = fixture(tmp_path)
    before = deepcopy(f.phase.actual_originals)
    assert f.record["additional_evidence_ids"]
    assert verify(f) == [f.binding]
    assert f.phase.actual_originals == before
    assert not set(f.record["additional_evidence_ids"]) & set(f.phase.actual_originals)


@pytest.mark.parametrize("source_subject,received_at,accepted", [
    ("zone-fixture", "2026-10-31T00:00:00+00:00", True),
    ("zone-other", "2026-10-31T00:00:00+00:00", False),
    ("zone-fixture", "2026-11-02T00:00:00+00:00", False),
])
def test_authenticated_failed_prefix_is_source_only_and_obeys_subject_and_time(tmp_path, source_subject, received_at, accepted):
    f = fixture(tmp_path)
    prefix = SimpleNamespace(root=SimpleNamespace(root_id="prior", read=lambda name, **kwargs:
        ({"received_at": received_at}, None)), path="editorial/zone-fixture/failed.json",
        artifact={"last_terminal": {"operation_id": "failed-source-owner"}},
        packet={"subject": {"id": source_subject}}, actual_originals=f.phase.actual_originals)
    f.phase.actual_originals = {}

    def check():
        return _verify_entry_projection_receipts(f.entries, [prefix, f.phase], library=f.library,
            subject_id="zone-fixture", expected_receipts=[f.binding], entry_producer_root_id="fixture")

    if accepted:
        assert check() == [f.binding]
    else:
        with pytest.raises(ValueError, match="lack actual prior native delivery"):
            check()


@pytest.mark.parametrize("fault", ["marker", "lineage", "input", "subject", "schema", "unoffered", "no_consumer"])
def test_host_receipt_never_bypasses_marker_source_or_reproduction_checks(tmp_path, fault):
    f = fixture(tmp_path)
    if fault == "marker":
        f.phase.packet["quest_field_projection"]["artifact_digest"] = "0" * 64
    elif fault == "lineage":
        f.record["lineage"][0]["parent_block_id"] = "different-original"
    elif fault == "input":
        f.record["input_digest"] = "0" * 64
    elif fault == "subject":
        f.record["subject_id"] = "another-page"
    elif fault == "schema":
        f.record["schema_version"] = "unknown-host-record"
    elif fault == "unoffered":
        f.phase.actual_originals = {}
    else:
        f.phase.packet = {}
    if fault not in {"marker", "no_consumer"}:
        f.phase.packet["quest_field_projection"]["artifact_digest"] = digest(f.record)
    with pytest.raises(ValueError):
        verify(f)


def test_cold_retained_reader_replays_the_original_projection(tmp_path):
    f = fixture(tmp_path)
    # A distinct cold reader has no issued aliases. Replay restores only the
    # authenticated originals into the retained source view.
    cold = CaptureLibrary(f.library.store, f.library.source_view,
        bindings=f.library.manifest()["bindings"])
    cold.view_digest = "b" * 64
    setattr(cold, "_retained_reader_views", {f.library.view_digest: f.library.source_view})
    assert verify(f, cold) == [f.binding]


def test_cold_journal_reader_keeps_the_exact_receipt_binding_key(tmp_path, monkeypatch):
    f = fixture(tmp_path)
    cold = CaptureLibrary(f.library.store, f.library.source_view,
        bindings=f.library.manifest()["bindings"])
    cold.view_digest = "b" * 64
    f.phase.artifact["source_reads"] = [{"operation_id": "authenticated-source-operation"}]
    # Native/source-journal authentication is the explicit upstream fixture
    # seam. Actual capture-view lookup and projection replay remain real.
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._journal", lambda *args: (
        {"before_view": f.library.source_view.digest, "after_view": f.library.source_view.digest}, None, None))
    assert verify(f, cold) == [f.binding]


def test_missing_exact_reader_does_not_replay_using_a_different_view(tmp_path):
    f = fixture(tmp_path)
    cold = CaptureLibrary(f.library.store, f.library.source_view,
        bindings=f.library.manifest()["bindings"])
    cold.view_digest = "b" * 64
    with pytest.raises(ValueError, match="exact retained source reader"):
        verify(f, cold)


def test_later_source_marker_does_not_replace_groupings_original_reader(tmp_path):
    f = fixture(tmp_path)
    later = deepcopy(f.phase)
    later.artifact["header"].update(schema_version="EntrySource.v1", created_at="2026-11-01T00:01:00+00:00")
    later.artifact["header"]["input_hashes"]["source_view"] = "c" * 64
    assert _verify_entry_projection_receipts(f.entries, [f.phase, later], library=f.library,
        subject_id="zone-fixture", expected_receipts=[f.binding], entry_producer_root_id="fixture") == [f.binding]
    with pytest.raises(ValueError, match="authenticated native consumer"):
        _verify_entry_projection_receipts(f.entries, [later], library=f.library,
            subject_id="zone-fixture", expected_receipts=[f.binding], entry_producer_root_id="fixture")


def test_historical_other_root_marker_is_not_a_current_entry_dependency(tmp_path):
    f = fixture(tmp_path)
    f.phase.root.root_id = "older-authenticated-owner"
    entries = SimpleNamespace(phase_paths=("correction/current-entry-owner.json",))
    before = deepcopy(f.phase.actual_originals)
    assert _verify_entry_projection_receipts(entries, [f.phase], library=f.library,
        subject_id="zone-fixture", expected_receipts=[], entry_producer_root_id="current-owner") == []
    assert f.phase.actual_originals == before


def test_current_root_undeclared_marker_rejects_even_without_expected_receipts(tmp_path):
    f = fixture(tmp_path)
    entries = SimpleNamespace(phase_paths=(f.phase.path,))
    with pytest.raises(ValueError, match="lacks its declared entry artifact"):
        _verify_entry_projection_receipts(entries, [f.phase], library=f.library,
            subject_id="zone-fixture", expected_receipts=[], entry_producer_root_id="fixture")


def test_same_path_in_an_old_root_cannot_satisfy_current_receipt_binding(tmp_path):
    f = fixture(tmp_path)
    old = f.binding.model_copy(update={"root_id": "older-authenticated-root"})
    f.phase.root.read = lambda name, **kwargs: (f.record, old)
    with pytest.raises(ValueError, match="authenticated native consumer"):
        verify(f)


def test_cold_normal_entry_inventory_rejects_unknown_host_artifacts(tmp_path):
    f = fixture(tmp_path)
    root = SimpleNamespace(files={f.path: "saved"}, root_id="fixture",
        read=lambda name, **kwargs: ({"schema_version": "unknown-host-artifact.v1"}, f.binding))
    entries = SimpleNamespace(phase_paths=(f.path,))
    with pytest.raises(ValueError, match="Unknown nonnative normal entry artifact"):
        _entry_projection_bindings(root, entries, [])
    # Existing manifested correction routes retain their dedicated host-recipe
    # validators; this normal-entry guard is not a new generic schema registry.
    root.files["correction/request.json"] = "declared-correction-request"
    assert _entry_projection_bindings(root, entries, []) == []


@pytest.mark.parametrize("kind", ["inherited_copy", "changed_entries", "current_native_same_payload"])
def test_persistence_retains_only_the_declared_unchanged_inherited_entry_producer(tmp_path, monkeypatch, kind):
    from test_guide_owner_inputs import verified_fixture

    from pipeline.research.guide_owner_inputs import (
        _current_root,
        _verified_owner_inputs,
        owner_bundle_from_state,
        owner_state,
        parse_owner_input_state,
        persist_current_owner_inputs,
    )
    from pipeline.research.stage import _Run

    f, _, records = verified_fixture(tmp_path / "sources")
    entry_phase = f"editorial/{f.basis.metadata.id}/actual-entry-producer.json"
    entries = replace(f.entries, phase_paths=(entry_phase,))
    basis_phase = f"editorial/{f.basis.metadata.id}/fixture-basis-input.json"
    basis = replace(f.basis, phase_paths=(basis_phase,))

    def run(name):
        result = _Run.__new__(_Run)
        result.directory = tmp_path / name
        result.directory.mkdir()
        frozen = {"run_id": name}
        result.manifest = {"schema_version": "research_run.v1", "frozen": frozen,
            "frozen_digest": digest(frozen), "artifacts": {}}
        result._library, result.run_id, result.sources = f.library, name, None
        result.save("source-view.json", {"source_view_ref": f.library.source_view_ref})
        return result

    # Domain admission/native authentication is the explicit upstream fixture
    # seam. Persistence uses real manifested wire files and immutable bindings.
    old = run("original-owner")
    old.save(basis_phase, {"explicit_upstream_basis_fixture": True})
    path = f"editorial/{f.basis.metadata.id}/guide-entries.json"
    old.save(path, owner_state(entries))
    qualified = _verified_owner_inputs(basis=basis, entries=entries, library=f.library,
        records=records, by_owner={"basis": set(records), "entries": set(records)})
    state_path = persist_current_owner_inputs(old, qualified, depiction_key="opening")
    old_root = _current_root(old)
    state = parse_owner_input_state(old_root.read(state_path)[0])
    prior = owner_bundle_from_state(state, old_root.read("run-manifest.json")[1])

    current = run("successor-owner")
    if kind == "changed_entries":
        entries = replace(entries, gaps=(*entries.gaps, "New explicit unfinished entry gap."))
    current.save(path, owner_state(entries))
    if kind == "current_native_same_payload":
        native = {"header": {"created_at": "2026-11-01T00:00:00+00:00"},
            "history": [], "payload": {"fixture_native_entry": True}, "source_reads": []}
        current.save(entry_phase, native)
        monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase",
            lambda root, phase_path: SimpleNamespace(root=root, path=phase_path, artifact=native))
    qualified = _verified_owner_inputs(basis=basis, entries=entries, library=f.library,
        records=records, by_owner={"basis": set(records), "entries": set(records)},
        provenance=prior, artifact_roots={old_root.root_id: old.directory})
    current_path = persist_current_owner_inputs(current, qualified, depiction_key="opening")
    current_root = _current_root(current)
    saved = parse_owner_input_state(current_root.read(current_path)[0])
    expected = prior.producers.entries if kind == "inherited_copy" else current_root.read(path)[1]
    assert saved.producers.entries == expected
    assert current_root.read(path)[0] == owner_state(entries)  # Diagnostic copy stays present.
    assert saved.producers.basis_root_id == prior.producers.basis_root_id
