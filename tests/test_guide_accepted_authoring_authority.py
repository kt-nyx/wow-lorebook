"""Retained originals come from real qualified native delivery, not citations."""
from copy import deepcopy

import pytest
from test_guide_authoring import sources
from test_guide_cast_role_service import role_parent as role_parent

from pipeline.research.guide_correction_inputs import _completed_phase, _Root
from pipeline.research.guide_delivery import phase_original_records
from pipeline.research.guide_owner_inputs import _verified_owner_inputs, verify_native_producer
from pipeline.research.packets import referenced_evidence


def native_predecessor_and_receiver(parent):
    loaded = parent.loaded
    prior = loaded.protected_authoring
    prior.validate(library=loaded.library)
    reference = loaded.authoring_artifacts.producer.body_phase
    root = _Root(reference.root_id, loaded.artifact_roots[reference.root_id])
    origin_id = loaded.owner_inputs.provenance.native_origins.get(root.root_id, root.root_id)
    origin = root if origin_id == root.root_id else _Root(origin_id, loaded.artifact_roots[origin_id])
    phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    delivered = phase_original_records(phase)
    # Use an original genuinely delivered to and used by this declared body.
    needed = sorted(referenced_evidence(prior.raw_draft) & delivered.keys() & prior.owner_inputs.authorized_original_ids)[0]
    owner = loaded.owner_inputs
    receiver = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=owner.library,
        records={key: row for key, row in owner.source_records.items() if key != needed},
        by_owner={key: set(ids) - {needed} for key, ids in owner.by_owner.items()},
        producer_bindings=owner.producer_bindings, selection_proposal=owner.selection_proposal,
        selection=owner.selection, provenance=owner.provenance, artifact_roots=owner.artifact_roots)
    receiver.validate()
    assert needed not in receiver.authorized_original_ids
    return prior, receiver, needed, delivered


def test_real_accepted_native_original_reaches_receiver_before_field_guard(role_parent):
    from pipeline.research.guide_retained_authoring import conserve_retained_authoring_originals

    prior, receiver, needed, delivered = native_predecessor_and_receiver(role_parent)
    restored = conserve_retained_authoring_originals(receiver, prior, library=role_parent.loaded.library)
    restored.validate()
    assert needed in restored.by_owner["retained_authoring"]
    assert restored.source_records[needed]["text"] == delivered[needed]["text"]
    assert restored.basis == receiver.basis and restored.entries == receiver.entries
    assert restored.selection_proposal == receiver.selection_proposal and restored.selection == receiver.selection
    assert receiver.authorized_original_ids <= restored.authorized_original_ids
    assert restored.authorized_original_ids <= receiver.authorized_original_ids | prior.owner_inputs.authorized_original_ids
    assert needed not in receiver.authorized_original_ids


def test_same_id_changed_original_is_not_granted_authority(role_parent, monkeypatch):
    from pipeline.research.guide_retained_authoring import conserve_retained_authoring_originals

    prior, receiver, needed, _ = native_predecessor_and_receiver(role_parent)
    library = role_parent.loaded.library
    original = library.record

    def changed(key):
        value = original(key)
        if key == needed:
            value = deepcopy(value)
            value["text"] += " Changed original under the same evidence ID."
        return value

    monkeypatch.setattr(library, "record", changed)
    with pytest.raises(ValueError):
        conserve_retained_authoring_originals(receiver, prior, library=library)


def test_foreign_reader_cannot_supply_retained_original_authority(role_parent, tmp_path):
    from pipeline.research.guide_retained_authoring import conserve_retained_authoring_originals

    prior, receiver, _, _ = native_predecessor_and_receiver(role_parent)
    foreign, _ = sources(tmp_path)
    with pytest.raises((KeyError, ValueError)):
        conserve_retained_authoring_originals(receiver, prior, library=foreign)


def assert_retained_warning_boundaries(effect):
    """Exercise a real rank->prose service result without forging a capability."""
    from pipeline.research.guide_retained_authoring import RetainedRequirements

    assert isinstance(effect, RetainedRequirements)
    effect.validate()
    prior = effect.context.current.raw_draft
    approved = [(index, row) for index, row in enumerate(prior.writer_gaps) if effect.permits_warning(index, row)]
    assert approved, "The accepted rank exclusion must actually survive the unrelated History edit"
    for index, row in approved:
        before = row.model_dump(mode="json")
        assert row.material
        changed = row.model_copy(update={"explanation": row.explanation + " A different, unreviewed concern."})
        assert not effect.permits_warning(index, changed)
        fresh = row.model_copy(update={"key": "fresh-unapproved-concern"})
        assert not effect.permits_warning(len(prior.writer_gaps), fresh)
        altered_draft = prior.model_copy(deep=True)
        altered_draft.writer_gaps[index] = changed
        with pytest.raises(ValueError):
            effect.validate_draft(altered_draft, effect.context.current.selection)
        assert row.model_dump(mode="json") == before


def assert_inherited_rank_persistence_boundaries(loaded):
    """Use a real cold successor to check narrow historical-proof retention."""
    from dataclasses import replace

    from pipeline.research.guide_owner_inputs import (
        _inherited_rank_derivation,
        verify_artifact_binding,
    )

    owner = loaded.owner_inputs
    owner.validate()
    prior = owner.provenance
    assert prior is not None and prior.rank_derivation is not None
    assert _inherited_rank_derivation(owner, prior.producers, loaded.artifact_roots) == prior.rank_derivation

    # The current manuscript genuinely binds the same selected values, but a
    # different producer is not the exact historical owner whose proof we keep.
    alternative = loaded.authoring_artifacts.selection
    assert alternative != prior.producers.selection
    assert verify_artifact_binding(alternative, loaded.artifact_roots).value == owner.selection.model_dump(mode="json")
    changed_producers = prior.producers.model_copy(update={"selection": alternative})
    assert _inherited_rank_derivation(owner, changed_producers, loaded.artifact_roots) is None

    changed_selection = owner.selection.model_copy(update={"name": owner.selection.name + " Changed"})
    stale_owner = replace(owner, selection=changed_selection)
    with pytest.raises(ValueError, match="changed after qualification"):
        _inherited_rank_derivation(stale_owner, prior.producers, loaded.artifact_roots)
