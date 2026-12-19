"""Current import context cannot extend an exact historical recipe's closure."""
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


@pytest.mark.parametrize("historical", [False, True])
def test_only_current_export_adds_current_import_provider_context(tmp_path, historical):
    f, _, records = verified_fixture(tmp_path / "originals")
    old_seed = tmp_path / "verified-original-seed"
    old_seed.mkdir()
    seed = tmp_path / "new-import-seed"
    directory = seed / "retained-providers/current-parent"
    directory.mkdir(parents=True)
    raw = canonical_bytes({"policy": "new-current-import-context"})
    (directory / "policy.json").write_bytes(raw)
    archive = RetainedProviderArchive(directory, {"policy.json": sha256(raw).hexdigest()})
    parent = tmp_path / "original-parent"
    parent.mkdir()
    files = {"entries.json": canonical_bytes(owner_state(f.entries)),
        "source-view.json": canonical_bytes({"source_view_ref": f.library.source_view_ref})}
    for path, data in files.items():
        (parent / path).write_bytes(data)
    frozen = {"run_id": "research-codex-historical-provider-scope-unit"}
    (parent / "run-manifest.json").write_bytes(canonical_bytes({"schema_version": "research_run.v1",
        "frozen": frozen, "frozen_digest": digest(frozen),
        "artifacts": {path: sha256(data).hexdigest() for path, data in files.items()}}))
    parent_root = _Root("original-parent", parent)
    provenance = GuideOwnerInputBundle(parent_manifest=parent_root.manifest_binding, page_id=f.basis.metadata.id,
        depiction_key="opening", basis=f.basis, entries=f.entries,
        producers=OwnerInputProducers(basis_root_id=parent_root.root_id,
            entries=parent_root.read("entries.json", manifested=True)[1]),
        initial_source_view=parent_root.read("source-view.json", manifested=True)[1],
        source_segments=[OwnerSourceSegment(root_id=parent_root.root_id, operations=[],
            start_view=f.library.source_view_ref, final_view=f.library.source_view_ref)])
    packet = {"source_records": list(records.values())}
    phase = SimpleNamespace(root=parent_root, path="entry.json", packet=packet,
        artifact={"payload": {}}, history=[{"role": "user", "content": json.dumps(packet)}])
    # Native/provider authentication is the explicit upstream seam, matching
    # the importer-issued context in the existing provider-closure fixture.
    loaded = SimpleNamespace(library=f.library, entries=f.entries, basis=f.basis,
        page_id=provenance.page_id, depiction_key=provenance.depiction_key,
        selection_proposal=None, selection=None, plan_proposal=None, raw_draft=None,
        parent_run_id="current-parent", source_seed_path=seed / "capture-input.json",
        artifact_roots={parent_root.root_id: parent, "source-seed-current-parent": old_seed},
        provider_index=SimpleNamespace(archives=[archive]))
    before = digest(provenance.model_dump(mode="json"))
    if not historical:
        with pytest.raises(ValueError, match="conflicts with inherited source authority"):
            qualify_loaded_owner_inputs(loaded, [phase], provenance=provenance)
    else:
        owner = qualify_loaded_owner_inputs(loaded, [phase], provenance=provenance,
            include_imported_provider_closure=False)
        owner.validate()
        assert owner.provenance == provenance
        assert owner.artifact_roots == loaded.artifact_roots
        assert not owner.provenance.provider_archives
    assert digest(provenance.model_dump(mode="json")) == before
