"""Current records use the ordinary protected-work finalizers on cold reads.

Only the inherited fixture's native-process admission is a labeled unit seam;
record, owner, source, binding and protected-recipe validators stay real.
"""
from dataclasses import replace

from test_guide_authoring_artifacts import fixture

from pipeline.research.guide_authoring_artifacts import qualify_output
from pipeline.research.guide_owner_inputs import (
    _current_root,
    _verified_owner_inputs,
    owner_bundle_from_state,
    parse_owner_input_state,
    persist_current_owner_inputs,
    protected_authoring_inputs,
)


def test_current_native_record_reproduces_in_versioned_protected_recipe(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    output = qualify_output(f.run, f.value, owner=f.owner)
    state_path = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing",
        authoring_artifacts=f.value, authoring_reference=output)
    root = _current_root(f.run)
    state = parse_owner_input_state(root.read(state_path, manifested=True)[0])
    bundle = owner_bundle_from_state(state, root.read("run-manifest.json")[1])
    # The reusable synthetic fixture adds the complete writer header after its
    # old native inventory was built. Freeze those fixture refs once, before
    # treating the archive as cold; real immutable archives never do this.
    bundle.native_phases = list({reference.path: root.read(reference.path, manifested=True)[1]
                                 for reference in bundle.native_phases}.values())
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.owner.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, producer_bindings=f.owner.producer_bindings,
        selection=f.owner.selection, selection_proposal=f.owner.selection_proposal,
        provenance=bundle, artifact_roots={root.root_id: root.path})
    loaded = replace(f.parent.loaded, owner_inputs=owner, artifact_roots=dict(owner.artifact_roots),
        authoring_artifacts=f.value, authoring_reference=output)
    protected, inherited = protected_authoring_inputs(loaded, owner=owner, phases=list(f.phases.values()))
    protected.validate(library=loaded.library)
    inherited.validate()
    assert protected.recipe.schema_version == "guide_protected_authoring.v2"
    assert protected.recipe.authoring_output == output
    assert protected.bound_prose == f.bound
    assert protected.prepared_draft == f.prepared
