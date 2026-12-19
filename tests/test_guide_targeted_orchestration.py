"""Native partial-output receipts and bounded orchestration, entirely offline.

Only the subprocess is simulated for new writer actions: actual _Run phases,
native request/response receipts, request-prefix authentication and assembly run.
The shared parent fixture explicitly prequalifies its older native/domain work;
these cases do not claim independent factual admission of that synthetic lore.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_codex_research_client import Runner
from test_codex_research_client import _client as native_client
from test_guide_authoring import draft_for, plain_page
from test_guide_authoring_artifacts import fixture as parent_fixture
from test_guide_correction_assembly import entries_for as story_entries_for
from test_guide_correction_contracts import correction as correction

from pipeline.research import guide_correction_inputs, guide_owner_inputs
from pipeline.research.guide_authoring import AuthorDraftPayload
from pipeline.research.guide_authoring_artifacts import (
    artifact_roots,
    qualify_output,
)
from pipeline.research.guide_correction_assembly import extract_correction_output
from pipeline.research.guide_correction_authoring import (
    AuthorizedCardEdit,
    authenticate_targeted_output,
    refinalize_correction_plan,
    replay_targeted_correction,
    verified_targeted_receipt,
    write_targeted_author_draft,
)
from pipeline.research.guide_correction_contracts import (
    GuideCorrectionRequestV3,
    GuideDecisionContext,
    GuideFailedAuthoringCandidateV1,
)
from pipeline.research.guide_correction_output import (
    GuideStructuralDeltaV2,
    TargetedAuthoringPolicyV2,
)
from pipeline.research.guide_entries import finalize_selection
from pipeline.research.guide_owner_inputs import (
    _current_root,
    _verified_owner_inputs,
    owner_bundle_from_state,
    owner_producer_binding,
    owner_state,
    parse_owner_input_state,
    persist_current_owner_inputs,
    protected_authoring_inputs,
)
from pipeline.research.guide_stories import story_family_id
from pipeline.research.guide_workflow import (
    authoring_basis_with_entry_dispositions,
)
from pipeline.research.runtime import ResearchRuntimeError, RunState, canonical_bytes, digest
from pipeline.research.stage import (
    CURRENT_CODE_PROFILE,
    ResearchConfiguration,
    _code_fingerprints,
    _Run,
)


class PartialRunner(Runner):
    def __init__(self, response):
        super().__init__()
        self.response = response

    def __call__(self, arguments, **kwargs):
        if "exec" in arguments:
            prompt = json.loads(kwargs["input"])
            self.action = self.response(prompt, len(self.dispatches))
        return super().__call__(arguments, **kwargs)


def fixture(tmp_path, monkeypatch, correction, *, mode="valid", turns=2):
    real_completed = guide_correction_inputs._completed_phase
    real_authenticate = guide_owner_inputs.verify_native_producer
    f = parent_fixture(tmp_path / "old", monkeypatch, linked=True)
    # Complete the shared fixture's linker header before freezing its cold refs.
    linker = next(phase for phase in f.phases.values() if phase.path.endswith("guide-links-3.json"))
    linker.artifact["header"].update(schema_version="LinkRepair.v1", model_operation_id="old-linker-fixture")
    f.run.save(linker.path, linker.artifact)
    f.value.effective_links = owner_producer_binding(f.run, linker.path)
    old_output = qualify_output(f.run, f.value, owner=f.owner)
    state_path = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing",
        authoring_artifacts=f.value, authoring_reference=old_output)
    old_root = _current_root(f.run)
    bundle = owner_bundle_from_state(parse_owner_input_state(old_root.read(state_path)[0]), old_root.read("run-manifest.json")[1])
    bundle.native_phases = [old_root.read(ref.path, manifested=True)[1] for ref in bundle.native_phases]
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.owner.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, producer_bindings=f.owner.producer_bindings,
        selection=f.owner.selection, selection_proposal=f.owner.selection_proposal,
        provenance=bundle, artifact_roots={old_root.root_id: old_root.path})
    loaded = replace(f.parent.loaded, owner_inputs=owner, artifact_roots=dict(owner.artifact_roots),
        raw_draft=f.bound.draft, original_draft_payload=f.bound.draft.model_dump(mode="json"),
        bound_prose=f.bound, prepared_draft=f.prepared, authoring_artifacts=f.value, authoring_reference=old_output)
    prior, owner = protected_authoring_inputs(loaded, owner=owner, phases=list(f.phases.values()))
    old_authenticate = guide_owner_inputs.verify_native_producer
    monkeypatch.setattr(guide_correction_inputs, "_completed_phase", lambda root, path, **kwargs:
        f.phases[path] if path in f.phases else real_completed(root, path, **kwargs))
    monkeypatch.setattr(guide_owner_inputs, "verify_native_producer", lambda root, phase:
        old_authenticate(root, phase) if phase.path in f.phases else real_authenticate(root, phase))
    eid = next(key for key, row in owner.source_records.items() if "Sunspire" in row["text"])
    card = plain_page().story_invitations[0].model_copy(deep=True)
    card.id, card.entry_ref, card.entry_variant_id = "new-invitation", "quest-new-invitation", "new-entry-variant"
    card.call_to_action.text = "Help the local institution."
    story_entries = story_entries_for([card], eid)
    family = story_family_id(owner.basis.metadata.id, story_entries.quests[0])
    old_family, card.story_family_id = card.story_family_id, family
    entries = replace(owner.entries, story_cards=(card,), quests=story_entries.quests,
        story_decisions=story_entries.story_decisions,
        map_resolutions={key.replace(old_family, family): value for key, value in story_entries.map_resolutions.items()})
    proposal = owner.selection_proposal.model_copy(deep=True)
    selection = finalize_selection(proposal, basis=owner.basis, entries=entries, library=owner.library)
    plan = refinalize_correction_plan(prior.plan_proposal, parent_plan=prior.prepared_plan,
        parent_selection=prior.selection, parent_plan_proposal_sha256=digest(prior.plan_proposal.model_dump(mode="json")),
        selection=selection, depiction_key="standing", library=owner.library, offered_evidence_ids=owner.authorized_original_ids,
        required_account_keys={"institution"}, allowed_account_keys={"institution"})
    page = prior.raw_draft.page.model_copy(deep=True)
    page.story_invitations = [card]
    candidate = draft_for(page, eid)
    cached = owner.library.read(owner.source_records[eid]["document_id"], max_chars=12)["units"][0]["evidence_id"]
    assert cached not in owner.source_records
    calls = []

    def response(prompt, index):
        packet = json.loads(prompt["conversation"][0]["content"])
        calls.append(prompt)
        delta = GuideStructuralDeltaV2.model_validate(packet["targeted_correction"]["allowance"])
        output = extract_correction_output(candidate, prior_draft=prior.raw_draft, delta=delta)
        raw = output.model_dump(mode="json")
        if mode == "retry" and index == 0:
            raw["card_outputs"][0]["card_id"] = "wrong-invitation"
        elif mode == "pending":
            raw["card_outputs"][0]["lore_links"] = [{"field_suffix": "call_to_action/text",
                "exact_phrase": "Sunspire", "target_id": "observed-city", "target_uri": None,
                "context_evidence_ids": [], "context_text": None}]
        elif mode == "cached_proof":
            raw["card_outputs"][0]["field_evidence"][0]["evidence_ids"] = [cached]
        return {"name": "submit_guide_correction", "arguments": raw}

    native_dir = tmp_path / "native"
    native_dir.mkdir()
    runner = PartialRunner(response)
    client, ledger, runner = native_client(native_dir, monkeypatch, runner=runner)
    directory = tmp_path / "targeted-child"
    directory.mkdir()
    (directory / "inputs").mkdir()
    (directory / "source_manifest.json").write_bytes(b"[]")
    (directory / "inputs/snapshots.json").write_bytes(b"[]")
    config = ResearchConfiguration(publication_format="guide-v2", writer_turns=turns)
    frozen = {"run_id": "one", "code_profile": CURRENT_CODE_PROFILE, "code": _code_fingerprints(),
        "configuration": asdict(config), "source_manifest_sha256": sha256(b"[]").hexdigest(),
        "source_snapshots_name": "snapshots.json", "source_snapshots_sha256": sha256(b"[]").hexdigest()}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}}
    state = RunState(directory, frozen, {selection.page_id + "-writer": turns}, deadline_seconds=600)
    run = _Run(directory, client, ledger, "one", config, owner.library, None, manifest, state)
    run.owner_producer_root = old_root
    prefix = "editorial/" + selection.page_id + "/"
    run.save(prefix + "guide-entries.json", owner_state(entries))
    run.save(prefix + "guide-selection.json", selection.model_dump(mode="json"))
    selector_path = prefix + "correction-entry-selection.json"
    selector = SimpleNamespace(path=selector_path, root=_current_root(run), packet={"child_guides": []},
        artifact={"header": {"subject_id": selection.page_id}, "payload": proposal.model_dump(mode="json")},
        actual_originals=dict(owner.source_records))
    run.save(selector_path, selector.artifact)
    f.phases[selector_path] = selector
    provenance = owner.provenance.model_copy(deep=True)
    provenance.selection, provenance.selection_proposal = selection, proposal
    provenance.producers.selection = owner_producer_binding(run, prefix + "guide-selection.json")
    provenance.producers.selection_proposal = owner_producer_binding(run, selector_path)
    provenance.native_phases.append(provenance.producers.selection_proposal)
    owner = _verified_owner_inputs(basis=owner.basis, entries=entries, library=owner.library,
        records=owner.source_records, by_owner=owner.by_owner, producer_bindings=owner.producer_bindings,
        selection=selection, selection_proposal=proposal, provenance=provenance, artifact_roots=artifact_roots(run, owner))
    basis = authoring_basis_with_entry_dispositions(owner.basis, proposal.questions, library=owner.library,
        offered_evidence_ids=set(owner.authorized_original_ids), entries=entries, selection=selection)
    run.save("correction/approval.json", {"purpose": "Synthetic prequalified implementation-approval fixture"})
    approval = owner_producer_binding(run, "correction/approval.json")
    policy = TargetedAuthoringPolicyV2(prior_draft_sha256=digest(prior.raw_draft.model_dump(mode="json")),
        parent_selection_sha256=digest(prior.selection.model_dump(mode="json")), owner="entries",
        authoring_approval_raw_sha256=approval.raw_sha256,
        card_permissions=[{"owner_key": card.entry_ref, "collection": "story_invitations", "actions": ["added"]}])
    base = correction[0]
    context = GuideDecisionContext(owner="entries", page_id=selection.page_id, depiction_key="standing",
        parent_manifest=base.parent_manifest, assessment_sets=(), owner_question_versions=(),
        owner_records_sha256=digest({}), sources=base.sources)
    request = GuideCorrectionRequestV3.model_validate_json(canonical_bytes({**base.model_dump(mode="json"),
        "schema_version": "guide_correction_request.v3", "page_id": selection.page_id, "depiction_key": "standing",
        "question_revisions": {}, "decision_context": context.model_dump(mode="json"),
        "authoring_policy": policy.model_dump(mode="json"), "authoring_approval": approval.model_dump(mode="json")}))
    run.save("correction/request.json", request.model_dump(mode="json"))
    return SimpleNamespace(run=run, owner=owner, prior=prior, request=request, basis=basis, selection=selection,
        plan=plan, edits=[AuthorizedCardEdit(collection="story_invitations", card_id=card.id, action="added")],
        candidate=candidate, calls=calls, runner=runner, ledger=ledger)


def write(f):
    from pipeline.research.guide_corrections import _story_context

    return write_targeted_author_draft(f.run, request=f.request, protected_authoring=f.prior, basis=f.basis,
        owner_inputs=f.owner, selection=f.selection, plan=f.plan, edits=f.edits,
        packet=_story_context(f.owner.entries, f.owner.selection_proposal, f.basis), lore_targets=[],
        max_turns=f.run.config.writer_turns)


@pytest.mark.parametrize("mode,expected_calls", [("valid", 1), ("retry", 2)])
def test_native_partial_writer_retries_narrow_output_and_authenticates_exact_receipt(tmp_path, monkeypatch, correction, mode, expected_calls):
    f = fixture(tmp_path, monkeypatch, correction, mode=mode)
    result = write(f)
    assert len(f.runner.dispatches) == expected_calls
    assert result.targeted_producer.kind == "native_correction_output"
    assert result.receipt.schema_version == "guide_correction_authoring_receipt.v2"
    assert result.bound.draft.page.history_sections == f.prior.raw_draft.page.history_sections
    roots = artifact_roots(f.run, f.owner)
    _, _, output, records = verified_targeted_receipt(result.receipt, roots=roots, page_id=f.selection.page_id)
    assert authenticate_targeted_output(result.targeted_producer, output, roots=roots, page_id=f.selection.page_id) == records
    assembled, cold_records = replay_targeted_correction(result.receipt, prior=f.prior, owner=f.owner,
        plan=result.plan, bound=result.bound, prepared=result.prepared, roots=roots, library=f.run.library)
    assert assembled.bound == result.bound and cold_records == result.original_records
    assert result.receipt.publication_approved is False


def test_bounded_invalid_links_return_authenticated_pending_native_candidate(tmp_path, monkeypatch, correction):
    f = fixture(tmp_path, monkeypatch, correction, mode="pending", turns=2)
    result = write(f)
    assert len(f.runner.dispatches) == 2
    assert result.prepared.status == "links_pending"
    assert result.targeted_producer.kind == "failed_native_correction_output"
    assert result.targeted_producer.phase.path.endswith("-failed.json")
    assert result.receipt.publication_approved is False
    assert len(f.ledger.summary()["operations"]) == 2
    roots = artifact_roots(f.run, f.owner)
    verified_targeted_receipt(result.receipt, roots=roots, page_id=f.selection.page_id)
    assembled, _ = replay_targeted_correction(result.receipt, prior=f.prior, owner=f.owner,
        plan=result.plan, bound=result.bound, prepared=result.prepared, roots=roots, library=f.run.library)
    assert assembled.prepared == result.prepared


def test_native_partial_cannot_borrow_cached_original_outside_actual_prefix(tmp_path, monkeypatch, correction):
    f = fixture(tmp_path, monkeypatch, correction, mode="cached_proof", turns=2)
    with pytest.raises(ResearchRuntimeError):
        write(f)
    assert len(f.runner.dispatches) == 2
    assert not (f.run.directory / "editorial/zone-valley/partial-corrections").exists()


def extraction_child(f, first, *, stale=False):
    """Archive a rejected earlier whole action, then accept a later whole action.

    The preservation rejection is synthetic; the native request prefix, action,
    completed phase and subsequent extraction authentication remain real.
    """
    body = deepcopy(first.bound.source_packet)
    delta = json.loads((f.run.directory / first.receipt.structural_delta.path).read_bytes())
    body["structural_correction"] = {key: delta[key] for key in (
        "prior_draft_sha256", "parent_selection_sha256", "successor_selection_sha256")}
    submitted = []

    def response(prompt, index):
        candidate = f.candidate.model_copy(deep=True)
        if submitted:
            candidate.page.history_sections[0].body.text += " Unrelated later drift."
        submitted.append(candidate)
        return {"name": "submit_guide_draft", "arguments": candidate.model_dump(mode="json")}

    f.runner.response = response

    def reject_earlier(candidate, offered):
        if len(submitted) == 1:
            raise ValueError("Synthetic old preservation rejection")

    phase = f.run.phase(f.selection.page_id, "old-whole-candidate", f.selection.page_id + "-writer",
        AuthorDraftPayload, "Submit the historical whole-page candidate.", body, max_turns=2,
        terminal="submit_guide_draft", source_tools=False, semantic_validator=reject_earlier)
    assert len(submitted) == 2
    operation = f.selection.page_id + "-old-whole-candidate-1"
    assert phase.payload == submitted[1] and submitted[0] != submitted[1]
    assert phase.operation_id != operation
    selector = GuideFailedAuthoringCandidateV1(phase=owner_producer_binding(f.run, phase.artifact_path),
        operation_id=operation, candidate_payload_sha256="0" * 64 if stale else digest(submitted[0].model_dump(mode="json")))
    directory = f.run.directory.parent / "extraction-child"
    directory.mkdir()
    (directory / "inputs").mkdir()
    (directory / "source_manifest.json").write_bytes(b"[]")
    (directory / "inputs/snapshots.json").write_bytes(b"[]")
    frozen = {**f.run.manifest["frozen"], "run_id": "two"}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {}}
    f.ledger.attach_run("two", max_calls=20, max_tokens=100_000)
    state = RunState(directory, frozen, {f.selection.page_id + "-writer": 6}, deadline_seconds=600)
    run = _Run(directory, f.run.client, f.ledger, "two", f.run.config, f.run.library, None, manifest, state)
    run.owner_producer_root = f.run.owner_producer_root
    prefix = "editorial/" + f.selection.page_id + "/"
    run.save(prefix + "guide-entries.json", owner_state(f.owner.entries))
    run.save(prefix + "guide-selection.json", f.selection.model_dump(mode="json"))
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.owner.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, producer_bindings=f.owner.producer_bindings,
        selection=f.selection, selection_proposal=f.owner.selection_proposal, provenance=f.owner.provenance,
        artifact_roots={**dict(f.owner.artifact_roots), **artifact_roots(f.run, f.owner), **artifact_roots(run, f.owner)})
    request = f.request.model_copy(update={"failed_authoring_candidate": selector}, deep=True)
    run.save("correction/request.json", request.model_dump(mode="json"))
    return SimpleNamespace(**{**vars(f), "run": run, "owner": owner, "request": request,
        "selected_operation": operation})


@pytest.mark.parametrize("stale", [False, True])
def test_explicit_extraction_authenticates_earlier_action_without_new_writer(tmp_path, monkeypatch, correction, stale):
    f = fixture(tmp_path, monkeypatch, correction, turns=6)
    first = write(f)
    child = extraction_child(f, first, stale=stale)
    calls = len(f.runner.dispatches)
    charged = f.ledger.summary()["charged_or_reserved_calls"]
    if stale:
        with pytest.raises(ValueError, match="declared payload"):
            write(child)
        stop = json.loads((child.run.directory / "correction/extraction-stop.json").read_bytes())
        assert stop["old_failure_preserved"] is True and stop["new_native_answer"] is False
    else:
        result = write(child)
        assert result.targeted_producer.kind == "extracted_failed_native"
        assert result.receipt.writer_operation_id == child.selected_operation
        assert result.receipt.writing_calls == result.receipt.writer_phases == 0
        assert result.bound.draft.page.history_sections == child.prior.raw_draft.page.history_sections
        roots = artifact_roots(child.run, child.owner)
        verified_targeted_receipt(result.receipt, roots=roots, page_id=child.selection.page_id)
        replay, _ = replay_targeted_correction(result.receipt, prior=child.prior, owner=child.owner,
            plan=result.plan, bound=result.bound, prepared=result.prepared, roots=roots, library=child.run.library)
        assert replay.bound == result.bound
    assert len(f.runner.dispatches) == calls
    assert f.ledger.summary()["charged_or_reserved_calls"] == charged
