"""Bind the manifested derived entry result to its already-qualified owner."""
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_authoring_owner_binding import qualified_arguments

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_owner_inputs import (
    _verified_owner_inputs,
    owner_state,
    prepare_selection_continuation,
    verified_current_owner_inputs,
)
from pipeline.research.guide_selection_proposals import SelectionPredecessor
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _Run


def fixture(tmp_path):
    library, basis, _, _, selected, _ = qualified_arguments(tmp_path / "sources")
    old_root = tmp_path / "old-owner"
    old_root.mkdir()
    old_value = owner_state(selected.entries)
    path = "editorial/zone-valley/guide-entries.json"
    target = old_root / path
    target.parent.mkdir(parents=True)
    target.write_bytes(canonical_bytes(old_value))
    old_binding = GuideArtifactBinding(root_id="old-owner", path=path,
        raw_sha256=sha256(target.read_bytes()).hexdigest(), canonical_payload_sha256=digest(old_value))
    old_frozen = {"run_id": "research-codex-old-entry-unit"}
    (old_root / "run-manifest.json").write_bytes(canonical_bytes({
        "schema_version": "research_run.v1", "frozen": old_frozen,
        "frozen_digest": digest(old_frozen), "artifacts": {path: old_binding.raw_sha256}}))
    # This is a prequalified owner-return unit fixture. Its new assessment is
    # already sealed; the coordinator has not yet saved the host entry artifact.
    question = selected.entries.source_questions[0].model_copy(update={"resolution_or_null": "A current qualified assessment"})
    entries = replace(selected.entries, source_questions=(question,))
    owner = _verified_owner_inputs(basis=basis, entries=entries, library=library,
        records=selected.source_records, by_owner=selected.by_owner,
        producer_bindings=(old_binding,), artifact_roots={"old-owner": old_root})
    run = _Run.__new__(_Run)
    run.directory = tmp_path / "current-owner"
    run.directory.mkdir()
    run.run_id, run._library, run.sources = "research-codex-current-entry-unit", library, None
    frozen = {"run_id": run.run_id}
    run.manifest = {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {}}
    predecessor = SelectionPredecessor(proposal=old_binding, entries=old_binding, selection=old_binding)
    return SimpleNamespace(run=run, basis=basis, entries=entries, owner=owner, selected=selected,
        path=path, predecessor=predecessor)


def test_fresh_entry_handoff_binds_exact_saved_successor_without_research_or_new_source_authority(tmp_path, monkeypatch):
    f = fixture(tmp_path)
    f.run.save(f.path, owner_state(f.entries))
    with pytest.raises(ValueError, match="lacks its exact current entries producer"):
        prepare_selection_continuation(f.owner, predecessor=f.predecessor, child_guides=())

    def no_native_replay(*_args, **_kwargs):
        raise AssertionError("Already-qualified owner must not be relabeled as another native model payload")

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", no_native_replay)
    current = verified_current_owner_inputs(f.run, f.basis, f.entries, retained=f.owner)
    current.validate()
    assert current.source_records == f.owner.source_records and current.by_owner == f.owner.by_owner
    assert owner_state(current.entries) == owner_state(f.owner.entries)
    assert current.snapshot_sha256 != f.owner.snapshot_sha256
    expected = next(reference for reference in current.producer_bindings if reference.root_id != "old-owner")
    assert expected.raw_sha256 == f.run.manifest["artifacts"][f.path]
    assert expected.canonical_payload_sha256 == digest(owner_state(f.entries))

    def inspect_recipe(context, **kwargs):
        assert context["current_entries"] == expected.model_dump(mode="json")
        assert kwargs["entries"] is current.entries
        return SimpleNamespace(_baseline=f.selected.selection_proposal.model_dump(mode="json"))

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.selection_continuation_adapter", inspect_recipe)
    adapter, context = prepare_selection_continuation(current, predecessor=f.predecessor, child_guides=())
    assert adapter is not None and context["current_entries"]["root_id"] == expected.root_id


def test_current_filename_cannot_stand_in_for_the_exact_qualified_entry_state(tmp_path):
    f = fixture(tmp_path)
    altered = owner_state(f.entries)
    altered["gaps"] = ["An unqualified host change"]
    f.run.save(f.path, altered)
    with pytest.raises(ValueError, match="differ from their producer"):
        verified_current_owner_inputs(f.run, f.basis, f.entries, retained=f.owner)
    f.owner.validate()
