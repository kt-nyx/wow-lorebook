"""A shared document does not make another guide's delivery our own."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_owner_inputs import verified_fixture

from pipeline.research.guide_correction_inputs import (
    ParentInputProblem,
    _page_owns_phase,
    _read_owner_phase,
)
from pipeline.research.guide_owner_inputs import qualify_loaded_owner_inputs


def phase_value(page_id, records, payload=None):
    packet = {"subject": {"id": page_id}, "source_records": list(records)}
    return {"header": {"subject_id": page_id}, "payload": payload or {},
        "history": [{"role": "user", "content": json.dumps(packet)}]}


def root_for(values):
    return SimpleNamespace(read=lambda path, **kwargs: (values[path], None), refs={})


def test_foreign_page_passage_stays_unavailable_even_with_shared_document(tmp_path):
    f, _, records = verified_fixture(tmp_path)
    subject = f.basis.metadata.id
    own = phase_value(subject, records.values())
    foreign_row = {**deepcopy(next(iter(records.values()))), "evidence_id": "ev-4d5de7f3b095"}
    # The exact handle from the saved Valley failure was delivered only to
    # Brewery. Keep the document shared here to reproduce the old false match.
    foreign = phase_value("instance-stormstout-brewery", [foreign_row])
    values = {"editorial/owned.json": own, "editorial/foreign.json": foreign}
    root = root_for(values)

    def completed(path, value):
        packet = json.loads(value["history"][0]["content"])
        return SimpleNamespace(root=root, path=path, artifact=value, packet=packet, history=value["history"])

    all_phases = [completed(path, value) for path, value in values.items()]
    loaded = SimpleNamespace(page_id=subject, library=f.library, basis=f.basis, entries=f.entries,
        selection_proposal=None, selection=None, plan_proposal=None, raw_draft=None, artifact_roots={})
    with pytest.raises(ValueError, match="Unknown or unread evidence"):
        qualify_loaded_owner_inputs(loaded, all_phases)
    # The loader filters by actual phase subject BEFORE both restoration and
    # qualification. A document-ID match cannot grant this foreign handle.
    selected = [phase for phase in all_phases if _page_owns_phase(phase, subject)]
    assert len(selected) == 1
    sealed = qualify_loaded_owner_inputs(loaded, selected)
    sealed.validate()
    assert foreign_row["evidence_id"] not in sealed.authorized_original_ids
    assert set(records) <= sealed.authorized_original_ids


def test_explicit_foreign_producer_stays_chain_ancestry_without_page_authority():
    value = phase_value("instance-brewery", [])
    root = root_for({"editorial/phase.json": value})
    assert _read_owner_phase(root, "editorial/phase.json", prefix="", declared=True) is value
    phase = SimpleNamespace(artifact=value, packet=json.loads(value["history"][0]["content"]))
    assert not _page_owns_phase(phase, "zone-valley")


def test_renamed_header_cannot_change_the_authenticated_packet_subject():
    value = phase_value("instance-brewery", [])
    value["header"]["subject_id"] = "zone-valley"
    phase = SimpleNamespace(artifact=value, packet=json.loads(value["history"][0]["content"]))
    with pytest.raises(ParentInputProblem, match="subject_mismatch"):
        _page_owns_phase(phase, "zone-valley")


def test_owned_phase_keeps_complete_history_and_all_ordinary_checks():
    value = phase_value("zone-valley", [])
    root = root_for({"checkpoint/custom-producer.json": value})
    assert _read_owner_phase(root, "checkpoint/custom-producer.json", prefix="", declared=True) is value
    phase = SimpleNamespace(artifact=value, packet=json.loads(value["history"][0]["content"]))
    assert _page_owns_phase(phase, "zone-valley")
    # Directory rules are still enforced for inferred inventory.
    assert _read_owner_phase(root, "checkpoint/custom-producer.json", prefix="", declared=False) is None


def legacy_scope_phase(page_id="zone-valley"):
    # Exact authenticated producer shape from the actual Valley failure. The
    # nested packet does not count as factual delivery; this only selects which
    # already-authenticated phase owns its actual literal/source receipts.
    packet = {"input_sha256": "a" * 64, "preserved_omissions_sha256": "b" * 64,
        "prior_question_targets": [], "scope_review_inputs": {"page_id": page_id}}
    return SimpleNamespace(packet=packet, artifact={"header": {
        "schema_version": "EntryClaimScopeReview.v1", "subject_id": page_id}})


def test_actual_legacy_scope_shape_uses_its_explicit_typed_page_identity():
    phase = legacy_scope_phase()
    assert _page_owns_phase(phase, "zone-valley")
    assert not _page_owns_phase(phase, "instance-brewery")


@pytest.mark.parametrize("fault", ["wrong_header", "unknown_shape", "missing_scope_page", "contradictory_subject"])
def test_scope_page_identity_cannot_override_native_header_or_unknown_shape(fault):
    phase = legacy_scope_phase()
    if fault == "wrong_header":
        phase.artifact["header"]["subject_id"] = "instance-brewery"
    elif fault == "unknown_shape":
        phase.artifact["header"]["schema_version"] = "UnrelatedReview.v1"
    elif fault == "missing_scope_page":
        del phase.packet["scope_review_inputs"]["page_id"]
    else:
        phase.packet["subject"] = {"id": "instance-brewery"}
    with pytest.raises(ParentInputProblem, match="subject_mismatch"):
        _page_owns_phase(phase, "zone-valley")


def test_standard_future_scope_subject_must_agree_with_immutable_scope_page():
    phase = legacy_scope_phase()
    phase.packet["subject"] = {"id": "zone-valley"}
    assert _page_owns_phase(phase, "zone-valley")
