"""A writer-only child keeps the real inherited plan after its first review."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_planning_inputs import fixture, token_for

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_owner_inputs import (
    GuideOwnerInputBundle,
    OwnerInputProducers,
    OwnerSourceSegment,
    _current_root,
    _verified_owner_inputs,
    owner_state,
    persist_current_owner_inputs,
)
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _Run


@pytest.mark.parametrize("fault", [None, "ambiguous", "changed_bytes"])
def test_writer_review_persists_exact_inherited_plan_without_a_local_planner_clone(tmp_path, monkeypatch, fault):
    f = fixture(tmp_path / "accepted-plan", monkeypatch)
    planning = token_for(f)
    owner = planning.owner_inputs
    old_root = _current_root(f.run)
    prefix = "editorial/zone-valley/"
    f.save(prefix + "guide-entries.json", owner_state(owner.entries))
    f.save(prefix + "guide-selection.json", owner.selection.model_dump(mode="json"))
    f.save(prefix + "guide-entry-selection.json", {"payload": owner.selection_proposal.model_dump(mode="json")})
    f.save("source-view.json", {"source_view_ref": f.run.library.source_view_ref})
    frozen = f.run.manifest["frozen"]
    f.run.manifest["frozen_digest"] = digest(frozen)
    (f.run.directory / "run-manifest.json").write_bytes(canonical_bytes(f.run.manifest))
    parent = GuideArtifactBinding(root_id=old_root.root_id, path="run-manifest.json",
        raw_sha256=sha256((f.run.directory / "run-manifest.json").read_bytes()).hexdigest(),
        canonical_payload_sha256=digest(f.run.manifest))
    prior = GuideOwnerInputBundle(parent_manifest=parent, page_id="zone-valley", depiction_key="standing",
        basis=owner.basis, entries=owner.entries, selection_proposal=owner.selection_proposal, selection=owner.selection,
        producers=OwnerInputProducers(basis_root_id=old_root.root_id,
            entries=old_root.read(prefix + "guide-entries.json")[1],
            selection_proposal=old_root.read(prefix + "guide-entry-selection.json")[1],
            selection=old_root.read(prefix + "guide-selection.json")[1]),
        initial_source_view=old_root.read("source-view.json")[1],
        source_segments=[OwnerSourceSegment(root_id=old_root.root_id, operations=[],
            start_view=f.run.library.source_view_ref, final_view=f.run.library.source_view_ref)],
        immutable_inputs=[planning.producer, planning.prepared_plan_binding])
    roots = dict(owner.artifact_roots)
    if fault == "ambiguous":
        alternate = tmp_path / "alternate-plan"
        target = alternate / planning.producer.path
        target.parent.mkdir(parents=True)
        target.write_bytes((f.run.directory / planning.producer.path).read_bytes())
        roots["another-producer"] = alternate
        prior.immutable_inputs.append(planning.producer.model_copy(update={"root_id": "another-producer"}))
    verified = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, selection_proposal=owner.selection_proposal,
        selection=owner.selection, library=owner.library, records=owner.source_records, by_owner=owner.by_owner,
        producer_bindings=owner.producer_bindings, provenance=prior, artifact_roots=roots)
    if fault == "changed_bytes":
        (f.run.directory / planning.prepared_plan_binding.path).write_bytes(b'{"unapproved":"changed plan"}')

    directory = tmp_path / "writer-only-child"
    directory.mkdir()
    run = _Run.__new__(_Run)
    run.directory, run.run_id, run._library, run.sources = directory, "research-codex-writer-only-unit", owner.library, None
    new_frozen = {"run_id": run.run_id, "campaign_id": "unit-no-execution"}
    run.manifest = {"schema_version": "research_run.v1", "frozen": new_frozen,
        "frozen_digest": digest(new_frozen), "artifacts": {}}
    run.save("source-view.json", {"source_view_ref": owner.library.source_view_ref})
    run.save(prefix + "guide-entries.json", owner_state(owner.entries))
    run.save(prefix + "guide-selection.json", owner.selection.model_dump(mode="json"))
    audit = prefix + "guide-review-0-source-audit.json"
    source_path = prefix + "guide-review-0-source.json"
    # These labeled unit review files exercise immutable dependency persistence;
    # they do not claim an actual source-review/model outcome or cold admission.
    run.save(audit, {"unit": "source review metadata"})
    review_source = {"header": {"created_at": "2026-11-24T23:00:00+00:00"}, "payload": {},
        "history": [{"role": "user", "content": json.dumps({"source_review_metadata_audit": {"artifact_path": audit}})}]}
    run.save(source_path, review_source)
    run.save(prefix + "guide-review-result-0.json", {"selection_sha256": digest(owner.selection.model_dump(mode="json")),
        "phase_paths": [source_path]})
    for path in ("guides/zone-valley/revision-0/page.json", "guides/zone-valley/revision-0/prepared-draft.json",
                 prefix + "guide-draft-0.json", prefix + "guide-bound-prose-0.json"):
        run.save(path, {"unit_dependency": path})
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase",
        lambda _root, path: SimpleNamespace(root=_root, path=path, artifact=review_source))
    if fault:
        with pytest.raises(ValueError):
            persist_current_owner_inputs(run, verified, depiction_key="standing")
    else:
        path = persist_current_owner_inputs(run, verified, depiction_key="standing")
        saved = json.loads((directory / path).read_bytes())
        assert prior.rank_dependencies is None
        assert saved["rank_dependencies"]["plan_proposal"] == planning.producer.model_dump(mode="json")
        assert saved["rank_dependencies"]["prepared_plan"] == planning.prepared_plan_binding.model_dump(mode="json")
        assert not (directory / planning.producer.path).exists()
        assert not (directory / planning.prepared_plan_binding.path).exists()
