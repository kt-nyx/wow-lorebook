"""Persistence retains provider proof already admitted by the input importer."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_owner_inputs import verified_fixture

from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_owner_inputs import (
    GuideOwnerInputBundle,
    OwnerInputProducers,
    OwnerSourceSegment,
    owner_state,
    qualify_loaded_owner_inputs,
)
from pipeline.research.guide_provider_reuse import RetainedProviderArchive
from pipeline.research.runtime import canonical_bytes, digest


@pytest.mark.parametrize("problem", [None, "tampered", "outside_seed",
    "retained_copy", "retained_missing", "retained_tampered", "retained_wrong_directory"])
def test_imported_own_provider_archive_survives_export_with_exact_binding(tmp_path, problem):
    fixture, _, records = verified_fixture(tmp_path / "originals")
    seed = tmp_path / "new-seed"
    seed.mkdir()
    directory = (tmp_path / "foreign" if problem == "outside_seed" else seed / "retained-providers" / "work-parent")
    directory.mkdir(parents=True)
    raw = canonical_bytes({"id": "already-admitted-provider-response"})
    (directory / "receipt.json").write_bytes(raw)
    admitted = RetainedProviderArchive(directory, {"receipt.json": sha256(raw).hexdigest()})
    if problem == "tampered":
        (directory / "receipt.json").write_bytes(b"changed")
    # The fixture varies export of an importer-issued archive, not its prior
    # provider/native qualification. The real saved02 import tests that boundary.
    parent = tmp_path / "bound-parent"
    parent.mkdir()
    entries_raw = canonical_bytes(owner_state(fixture.entries))
    view_raw = canonical_bytes({"source_view_ref": fixture.library.source_view_ref})
    (parent / "entries.json").write_bytes(entries_raw)
    (parent / "source-view.json").write_bytes(view_raw)
    frozen = {"run_id": "research-codex-provider-export-unit"}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen),
        "artifacts": {"entries.json": sha256(entries_raw).hexdigest(), "source-view.json": sha256(view_raw).hexdigest()}}
    (parent / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    parent_root = _Root("old-parent", parent)
    binding = parent_root.read("entries.json", manifested=True)[1]
    provenance = GuideOwnerInputBundle(parent_manifest=parent_root.manifest_binding, page_id=fixture.basis.metadata.id,
        depiction_key="opening", basis=fixture.basis, entries=fixture.entries,
        producers=OwnerInputProducers(basis_root_id="old-parent", entries=binding),
        initial_source_view=parent_root.read("source-view.json", manifested=True)[1],
        source_segments=[OwnerSourceSegment(root_id="old-parent", operations=[],
            start_view=fixture.library.source_view_ref, final_view=fixture.library.source_view_ref)])
    packet = {"source_records": list(records.values())}
    history = [{"role": "user", "content": json.dumps(packet)}]
    phase = SimpleNamespace(root=parent_root, path="entry.json", packet=packet,
        artifact={"payload": {}}, history=history)
    loaded = SimpleNamespace(library=fixture.library, entries=fixture.entries, basis=fixture.basis,
        page_id=provenance.page_id, depiction_key=provenance.depiction_key,
        selection_proposal=None, selection=None, plan_proposal=None, raw_draft=None,
        parent_run_id="work-parent", source_seed_path=seed / "capture-input.json",
        artifact_roots={"old-parent": parent}, provider_index=SimpleNamespace(archives=[admitted]))
    selected_seed = seed
    if problem and problem.startswith("retained_"):
        selected_seed = tmp_path / "historical-seed"
        selected = selected_seed / "retained-providers" / (
            "other-parent" if problem == "retained_wrong_directory" else "work-parent")
        selected.mkdir(parents=True)
        if problem != "retained_missing":
            (selected / "receipt.json").write_bytes(b"different" if problem == "retained_tampered" else raw)
        loaded.artifact_roots["source-seed-work-parent"] = selected_seed
    original = digest(provenance.model_dump(mode="json"))
    if problem not in (None, "retained_copy"):
        message = ("outside its verified imported seed" if problem == "outside_seed"
            else "raw_hash_mismatch" if problem in ("tampered", "retained_tampered") else "missing")
        with pytest.raises(ValueError, match=message):
            qualify_loaded_owner_inputs(loaded, [phase], provenance=provenance)
    else:
        capability = qualify_loaded_owner_inputs(loaded, [phase], provenance=provenance)
        capability.validate()
        archive = capability.provenance.provider_archives[0]
        assert archive.root_id == "source-seed-work-parent"
        assert archive.directory == "retained-providers/work-parent"
        assert archive.files == admitted.file_hashes
        assert capability.artifact_roots[archive.root_id] == selected_seed.resolve()
        assert loaded.artifact_roots.get(archive.root_id, selected_seed) == selected_seed
    assert digest(provenance.model_dump(mode="json")) == original
