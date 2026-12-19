"""Historical envelopes keep old provenance and require separate current authority.

The protected-parent fixture has an explicit authenticated-native unit seam;
its source records, packet/audit, bindings and compiler are real. Native partial
and extraction cases reuse the existing offline subprocess fixture. No test
fabricates a projected catalogue, capability seal or new owner permission.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_protected_authoring import authored_parent
from test_guide_targeted_orchestration import extraction_child, write
from test_guide_targeted_orchestration import fixture as targeted_fixture

from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV1,
    HostDerivationProducerV1,
    artifact_roots,
    read_model,
    save_record,
    validate_authoring_artifacts,
)
from pipeline.research.guide_correction_authoring import (
    GuideCorrectionAuthoringReceipt,
    GuideCorrectionAuthoringReceiptV3,
    parse_correction_authoring_receipt,
    persist_historical_correction_receipt,
    rebind_unchanged_author_draft,
    replay_targeted_correction,
    require_current_receipt_qualification,
    resolve_historical_correction_receipt,
    retained_effective_link_derivation,
    verified_targeted_receipt,
    write_targeted_author_draft,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_owner_inputs import (
    qualified_protected_authoring_inputs,
    qualify_current_manuscript,
)
from pipeline.research.guide_workflow import save_guide_views
from pipeline.research.runtime import canonical_bytes, digest


def binding_envelope(tmp_path, monkeypatch):
    f = authored_parent(tmp_path, monkeypatch)
    protected, owner, qualification = qualified_protected_authoring_inputs(
        f.loaded, owner=f.owner, phases=f.phases)
    assert protected is not None and qualification is not None
    assert not qualification.projection_required
    run = f.f.run
    original = canonical_bytes(protected.recipe.model_dump(mode="json"))
    result = rebind_unchanged_author_draft(
        original_draft_payload=protected.original_draft_payload,
        prior_bound=qualification.working_bound, prior_prepared=qualification.working_prepared,
        retained_link_derivation=qualification.working_effective_derivation,
        retained_link_repair=protected.retained_link_repair,
        plan_proposal=protected.plan_proposal, parent_plan=protected.prepared_plan,
        parent_selection=protected.selection,
        parent_plan_proposal_sha256=digest(protected.plan_proposal.model_dump(mode="json")),
        selection=protected.selection, depiction_key="standing", library=run.library,
        offered_evidence_ids=qualification.working_bound.offered_evidence_ids,
        lore_targets=qualification.working_bound.lore_targets,
        source_packet=qualification.working_bound.source_packet,
        required_account_keys={"institution"}, allowed_account_keys={"institution"})
    envelope = persist_historical_correction_receipt(run, protected=protected,
        qualification=qualification, operation=result.receipt, page_id="zone-valley")
    envelope_ref = save_record(run, envelope, category="historical-receipts", page_id="zone-valley")
    roots = artifact_roots(run, owner)
    return SimpleNamespace(parent=f, run=run, protected=protected, owner=owner,
        qualification=qualification, result=result, envelope=envelope,
        envelope_ref=envelope_ref, roots=roots, original=original)


def test_v1_operation_persists_inside_v3_without_changing_old_bytes_or_hash_domain(tmp_path, monkeypatch):
    f = binding_envelope(tmp_path, monkeypatch)
    envelope = read_model(f.envelope_ref, f.roots, GuideCorrectionAuthoringReceiptV3)
    inventory = resolve_historical_correction_receipt(envelope, roots=f.roots)
    require_current_receipt_qualification(inventory, f.qualification, roots=f.roots, library=f.run.library)
    assert read_model(envelope.operation_receipt, f.roots, GuideCorrectionAuthoringReceipt) == f.result.receipt
    assert canonical_bytes(inventory.operation.model_dump(mode="json")) == canonical_bytes(f.result.receipt.model_dump(mode="json"))
    assert canonical_bytes(f.protected.recipe.model_dump(mode="json")) == f.original
    assert inventory.operation.binding_only_revalidation
    assert inventory.operation.writer_phases == inventory.operation.writing_calls == 0
    assert inventory.operation.publication_approved is False
    assert f.result.bound.draft == f.protected.raw_draft
    assert parse_correction_authoring_receipt(envelope.model_dump(mode="json")) == envelope


def test_v3_binding_only_common_host_inventory_uses_existing_saved_output_path(tmp_path, monkeypatch):
    f = binding_envelope(tmp_path, monkeypatch)
    saved = save_guide_views(f.run, f.result.prepared, revision=0)
    bound = save_record(f.run, f.result.bound, category="bound-test-output", page_id="zone-valley")
    draft = save_record(f.run, f.result.bound.draft, category="draft-test-output", page_id="zone-valley")
    plan = save_record(f.run, f.result.plan, category="plan-test-output", page_id="zone-valley")
    effective = save_record(f.run, f.result.effective_link_derivation,
        category="effective-test-output", page_id="zone-valley")
    value = GuideAuthoringArtifactsV1(page_id="zone-valley", depiction_key="standing", revision_key="0",
        producer=HostDerivationProducerV1(derivation="binding_only",
            predecessors=[f.envelope.predecessor], receipt=f.envelope_ref),
        predecessor=f.envelope.predecessor, derivation_receipt=f.envelope_ref,
        selection=f.protected.recipe.owner.producers.selection,
        plan_proposal=f.protected.recipe.plan_proposal, prepared_plan=plan,
        draft=draft, bound_prose=bound, saved_output=GuideArtifactBinding.model_validate(saved["saved_output"]),
        link_state="compiled", effective_links=effective)
    assert validate_authoring_artifacts(value, f.roots) == f.result.prepared


@pytest.mark.parametrize("channel", ["predecessor", "qualification", "working_bound_prose", "working_prepared_draft", "operation_receipt"])
def test_v3_rejects_resaved_tampering_in_each_old_working_operation_channel(tmp_path, monkeypatch, channel):
    f = binding_envelope(tmp_path, monkeypatch)
    if channel == "predecessor":
        changed = f.protected.recipe.model_copy(update={"page": f.protected.recipe.bound_prose}, deep=True)
    elif channel == "qualification":
        changed = f.qualification.record.model_copy(update={"protected_recipe_sha256": "0" * 64}, deep=True)
    elif channel == "working_bound_prose":
        changed = f.qualification.working_bound.model_copy(update={"gaps": ["Unqualified replacement"]}, deep=True)
    elif channel == "working_prepared_draft":
        changed = f.qualification.working_prepared.model_copy(update={"gaps": ["Unqualified replacement"]}, deep=True)
    else:
        changed = f.result.receipt.model_copy(update={"original_bound_prose_sha256": "0" * 64}, deep=True)
    reference = save_record(f.run, changed, category="tampered-receipt-input", page_id="zone-valley")
    envelope = f.envelope.model_copy(update={channel: reference})
    with pytest.raises(ValueError):
        resolve_historical_correction_receipt(envelope, roots=f.roots)


@pytest.mark.parametrize("fault", ["stale_file_binding", "nested_envelope", "whole_page_operation"])
def test_v3_cannot_change_binding_or_add_an_unsupported_operation(tmp_path, monkeypatch, fault):
    f = binding_envelope(tmp_path, monkeypatch)
    if fault == "stale_file_binding":
        reference = f.envelope.operation_receipt.model_copy(update={"raw_sha256": "0" * 64})
    else:
        changed = f.envelope if fault == "nested_envelope" else f.result.receipt.model_copy(
            update={"binding_only_revalidation": False, "writer_phases": 1, "writing_calls": None})
        reference = save_record(f.run, changed, category="unsupported-operation", page_id="zone-valley")
    with pytest.raises(ValueError):
        resolve_historical_correction_receipt(f.envelope.model_copy(update={"operation_receipt": reference}), roots=f.roots)


@pytest.mark.parametrize("fault", ["inventory_seal", "qualification_seal", "qualification_record"])
def test_structural_inventory_cannot_replace_current_sealed_qualification(tmp_path, monkeypatch, fault):
    f = binding_envelope(tmp_path, monkeypatch)
    inventory = resolve_historical_correction_receipt(f.envelope, roots=f.roots)
    qualification = f.qualification
    if fault == "inventory_seal":
        inventory = replace(inventory, _seal=object())
    elif fault == "qualification_seal":
        qualification = replace(qualification, _capability=object())
    else:
        qualification = replace(qualification, record=qualification.record.model_copy(
            update={"protected_recipe_sha256": "0" * 64}, deep=True))
    with pytest.raises(ValueError):
        require_current_receipt_qualification(inventory, qualification, roots=f.roots, library=f.run.library)


def test_authenticated_saved_qualification_reproduces_before_receipt_reuse(tmp_path, monkeypatch):
    f = binding_envelope(tmp_path, monkeypatch)
    replay = qualify_current_manuscript(f.protected, library=f.run.library,
        code_profile=f.qualification.verifier_code_profile, code_sha256=f.qualification.verifier_code_sha256,
        recorded_qualification=f.envelope.qualification)
    inventory = resolve_historical_correction_receipt(f.envelope, roots=f.roots)
    require_current_receipt_qualification(inventory, replay, roots=f.roots, library=f.run.library)
    assert replay.record == f.qualification.record
    assert replay.working_bound == f.qualification.working_bound
    assert replay.working_prepared == f.qualification.working_prepared


@pytest.mark.parametrize("extracted", [False, True])
def test_existing_native_targeted_operation_replays_with_explicit_v3_qualification(tmp_path, monkeypatch, correction, extracted):
    f = targeted_fixture(tmp_path, monkeypatch, correction, turns=6 if extracted else 2)
    if extracted:
        f = extraction_child(f, write(f))
    qualification = qualify_current_manuscript(f.prior, library=f.run.library,
        code_profile=f.run.manifest["frozen"]["code_profile"],
        code_sha256=digest(f.run.manifest["frozen"]["code"]),
        retained_effective_derivation=retained_effective_link_derivation(f.prior, f.prior.artifact_roots))
    from pipeline.research.guide_corrections import _story_context

    result = write_targeted_author_draft(f.run, request=f.request, protected_authoring=f.prior,
        qualification=qualification, basis=f.basis, owner_inputs=f.owner, selection=f.selection,
        plan=f.plan, edits=f.edits, packet=_story_context(f.owner.entries, f.owner.selection_proposal, f.basis),
        lore_targets=[], max_turns=f.run.config.writer_turns)
    envelope = persist_historical_correction_receipt(f.run, protected=f.prior,
        qualification=qualification, operation=result.receipt, page_id=f.selection.page_id)
    roots = artifact_roots(f.run, f.owner)
    inventory = resolve_historical_correction_receipt(envelope, roots=roots)
    request, _, _, records = verified_targeted_receipt(result.receipt, roots=roots,
        page_id=f.selection.page_id, historical_inventory=inventory)
    replay, replay_records = replay_targeted_correction(result.receipt, prior=f.prior, owner=f.owner,
        plan=result.plan, bound=result.bound, prepared=result.prepared, roots=roots,
        library=f.run.library, qualification=qualification, historical_inventory=inventory)
    assert request == f.request
    assert replay.bound == result.bound and replay_records == records
    assert result.targeted_producer.kind == ("extracted_failed_native" if extracted else "native_correction_output")
    assert result.receipt.publication_approved is False
    with pytest.raises(ValueError, match="both exact sealed qualification and envelope"):
        replay_targeted_correction(result.receipt, prior=f.prior, owner=f.owner,
            plan=result.plan, bound=result.bound, prepared=result.prepared, roots=roots,
            library=f.run.library, historical_inventory=inventory)
