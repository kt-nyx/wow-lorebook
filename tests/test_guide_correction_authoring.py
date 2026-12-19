"""Correction authoring preserves retained whole-page work and real proof checks."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_authoring import draft_for, plain_page, plan_for, sources, target

from pipeline.research.guide_authoring import (
    AuthorFieldEvidence,
    LinkRepairPayload,
    LoreLinkOccurrence,
    StorySpec,
    authored_fields,
    bind_author_prose,
    selection_from_page,
)
from pipeline.research.guide_correction_authoring import (
    AuthorizedCardEdit,
    CorrectionAuthoringProblem,
    prepare_structural_delta,
    rebind_unchanged_author_draft,
    refinalize_correction_plan,
    reindex_authoring_metadata,
    validate_correction_draft,
    write_corrected_author_draft,
)
from pipeline.research.runtime import digest


def authoring_fixture(tmp_path, *, incomplete=False, bad_context=False):
    library, units = sources(tmp_path)
    page = plain_page()
    page.story_invitations[0].call_to_action.text = "The river wardens guard the woodland."
    selection = selection_from_page(page, inventory_complete=not incomplete,
        inventory_gaps=["Exact provisional section obligation"] if incomplete else [])
    _, plan, proposal = plan_for(page, library, units, selection=selection)
    links = [LoreLinkOccurrence(field_path="/story_invitations/0/call_to_action/text",
        exact_phrase="river wardens", target_id="river-wardens",
        context_text="Not in the manuscript" if bad_context else None)]
    draft = draft_for(page, units[0]["evidence_id"], links)
    targets = [target(units)]
    packet = {"source_records": deepcopy(units),
        "approved_lore_targets": [item.model_dump(mode="json") for item in targets]}
    bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=targets, source_packet=packet)
    accounts = [key for chapter in proposal.chapters for key in chapter.account_keys]
    return SimpleNamespace(library=library, units=units, prior=draft, bound=bound,
        parent_selection=selection, parent_plan=plan, proposal=proposal, targets=targets,
        packet=packet, accounts=accounts)


def refinalize(f, selection, proposal=None):
    return refinalize_correction_plan(proposal or f.proposal, parent_plan=f.parent_plan,
        parent_plan_proposal_sha256=digest(f.proposal.model_dump(mode="json")),
        parent_selection=f.parent_selection, selection=selection, depiction_key="opening",
        library=f.library, offered_evidence_ids=set(f.library._records),
        required_account_keys=f.accounts, allowed_account_keys=f.accounts)


def reuse(f, selection, **extra):
    return rebind_unchanged_author_draft(original_draft_payload=f.prior.model_dump(mode="json"),
        prior_bound=f.bound, plan_proposal=f.proposal, parent_plan=f.parent_plan,
        parent_plan_proposal_sha256=digest(f.proposal.model_dump(mode="json")),
        parent_selection=f.parent_selection, selection=selection, depiction_key="opening",
        library=f.library, offered_evidence_ids=set(f.library._records), lore_targets=f.targets,
        source_packet=f.packet, required_account_keys=f.accounts, allowed_account_keys=f.accounts, **extra)


def test_coverage_only_rebind_uses_exact_raw_draft_and_zero_writer(tmp_path):
    f = authoring_fixture(tmp_path, incomplete=True)
    before = f.bound.model_dump(mode="json")
    selection = f.parent_selection.model_copy(update={"inventory_complete": True, "inventory_gaps": []})
    result = reuse(f, selection)
    assert result.bound.draft.model_dump(mode="json") == f.prior.model_dump(mode="json")
    assert result.plan.plan.chapters == f.parent_plan.plan.chapters
    assert result.bound.plan_sha256 != f.bound.plan_sha256
    assert result.receipt.writing_calls == 0 and result.receipt.writer_phases == 0
    assert result.receipt.binding_only_revalidation and not result.receipt.prose_changed
    assert result.receipt.original_field_evidence_sha256 == result.receipt.successor_field_evidence_sha256
    assert result.receipt.original_link_intentions_sha256 == result.receipt.successor_raw_link_intentions_sha256
    assert result.prepared.page.references
    assert authored_fields(result.prepared.page) == authored_fields(f.prior.page)
    assert result.receipt.fresh_source_review_required and result.receipt.fresh_distinct_view_reviews_required
    assert not result.receipt.publication_approved
    assert f.bound.model_dump(mode="json") == before


def test_coverage_reuses_old_bound_repair_metadata_without_rewriting_its_producer(tmp_path):
    f = authoring_fixture(tmp_path, incomplete=True, bad_context=True)
    repair = LinkRepairPayload(bound_prose_sha256=f.bound.bound_prose_sha256,
        lore_links=[f.prior.lore_links[0].model_copy(update={"context_text": None})])
    before = repair.model_dump(mode="json")
    selection = f.parent_selection.model_copy(update={"inventory_complete": True, "inventory_gaps": []})
    result = reuse(f, selection, retained_link_repair=repair)
    assert result.prepared.status == "awaiting_source_review"
    assert result.bound.draft == f.prior
    assert result.bound.bound_prose_sha256 != repair.bound_prose_sha256
    assert repair.model_dump(mode="json") == before
    assert result.receipt.retained_link_repair_sha256 == digest(before)
    assert result.prepared.link_assembly.original_proposals == repair.lore_links


def test_unqualified_repair_and_missing_exact_context_stay_honestly_blocked(tmp_path):
    f = authoring_fixture(tmp_path, bad_context=True)
    result = reuse(f, f.parent_selection)
    assert result.prepared.status == "links_pending" and result.receipt.links_status == "pending"
    repair = LinkRepairPayload(bound_prose_sha256="0" * 64, lore_links=f.prior.lore_links)
    with pytest.raises(ValueError, match="old producer"):
        reuse(f, f.parent_selection, retained_link_repair=repair)


@pytest.mark.parametrize("change", ["chapter", "accounts", "account-allocation", "basis"])
def test_real_plan_or_basis_change_reports_the_owning_stage(tmp_path, change):
    f = authoring_fixture(tmp_path)
    proposal = f.proposal.model_copy(deep=True)
    selection = f.parent_selection
    if change == "chapter":
        proposal.chapters[0].purpose += " A different purpose."
    elif change == "accounts":
        proposal.chapters[0].account_keys = []
    elif change == "account-allocation":
        proposal.chapters[0].account_keys, proposal.chapters[1].account_keys = (
            proposal.chapters[1].account_keys, proposal.chapters[0].account_keys)
    else:
        selection = selection.model_copy(update={"name": "A different place"})
    with pytest.raises(CorrectionAuthoringProblem) as problem:
        refinalize(f, selection, proposal)
    assert problem.value.required_owner == ("basis" if change == "basis" else "planning")


def structural_fixture(tmp_path):
    f = authoring_fixture(tmp_path)
    card = f.prior.page.story_invitations[0].model_copy(deep=True)
    card.id, card.entry_variant_id, card.entry_ref = "new-story", "new-variant", "new-route"
    card.title = "The wardens need help"
    card.call_to_action.text = "Help the river wardens guard the woodland."
    selection = f.parent_selection.model_copy(deep=True)
    selection.story_invitations.insert(0, StorySpec.model_validate(card.model_dump(mode="json", exclude={"title", "call_to_action"})))
    plan = refinalize(f, selection)
    delta = prepare_structural_delta(f.prior, parent_selection=f.parent_selection, selection=selection,
        edits=[AuthorizedCardEdit(collection="story_invitations", card_id=card.id, action="added")])
    page = f.prior.page.model_copy(deep=True)
    page.story_invitations.insert(0, card)
    metadata = reindex_authoring_metadata(f.prior, page)
    candidate = draft_for(page, f.units[0]["evidence_id"], metadata.lore_links)
    candidate.lore_links.append(LoreLinkOccurrence(field_path="/story_invitations/0/call_to_action/text",
        exact_phrase="river wardens", target_id="river-wardens"))
    return f, selection, plan, delta, candidate


def bind_candidate(f, selection, plan, candidate):
    return bind_author_prose(candidate, prepared_plan=plan, selection=selection, library=f.library,
        offered_evidence_ids=set(f.library._records), lore_targets=f.targets, source_packet=f.packet)


def test_inserted_card_reindexes_retained_proof_and_links_by_stable_identity(tmp_path):
    f, selection, plan, delta, candidate = structural_fixture(tmp_path)
    bound = bind_candidate(f, selection, plan, candidate)
    mapping = validate_correction_draft(bound, prior_draft=f.prior, delta=delta)
    assert mapping.path_map["/story_invitations/0/call_to_action/text"] == "/story_invitations/1/call_to_action/text"
    assert mapping.lore_links[0].field_path == "/story_invitations/1/call_to_action/text"
    assert candidate.page.story_invitations[1].id == f.prior.page.story_invitations[0].id
    assert candidate.page.history_sections == f.prior.page.history_sections


@pytest.mark.parametrize("drift", ["history", "other-card", "proof", "link", "gap", "order"])
def test_whole_page_correction_refuses_unapproved_drift_after_insertion(tmp_path, drift):
    f, selection, plan, delta, candidate = structural_fixture(tmp_path)
    if drift == "history":
        candidate.page.history_sections[0].body.text += " New history."
    elif drift == "other-card":
        candidate.page.story_invitations[1].call_to_action.text += " Unapproved addition."
    elif drift == "proof":
        next(item for item in candidate.field_evidence if item.field_path == "/story_invitations/1/call_to_action/text").evidence_ids = [f.units[1]["evidence_id"]]
    elif drift == "link":
        candidate.lore_links[0].context_text = "The river wardens guard the woodland."
    elif drift == "gap":
        from pipeline.research.guide_authoring import WriterGap
        candidate.writer_gaps.append(WriterGap(key="drift", field_path="/overview/text",
            explanation="An invented unrelated omission.", material=True, evidence_ids=[]))
    else:
        candidate.page.story_invitations[1:] = reversed(candidate.page.story_invitations[1:])
        # Keep valid final paths so this tests relative order, not a malformed proof row.
        candidate.field_evidence = draft_for(candidate.page, f.units[0]["evidence_id"]).field_evidence
    with pytest.raises(ValueError, match="untouched|relative order"):
        validate_correction_draft(bind_candidate(f, selection, plan, candidate), prior_draft=f.prior, delta=delta)


def test_delta_does_not_authorize_unlisted_structural_metadata(tmp_path):
    f, selection, _, _, _ = structural_fixture(tmp_path)
    selection.landmarks[0].type_label += " Changed"
    with pytest.raises(ValueError, match="outside the authorized"):
        prepare_structural_delta(f.prior, parent_selection=f.parent_selection, selection=selection,
            edits=[AuthorizedCardEdit(collection="story_invitations", card_id="new-story", action="added")])


def test_changed_card_can_update_only_authorized_text_and_changed_url_proof(tmp_path):
    f = authoring_fixture(tmp_path)
    selection = f.parent_selection.model_copy(deep=True)
    card = selection.story_invitations[0]
    card.giver_name, card.wiki_url = "Líana", "https://warcraft.wiki.gg/wiki/Liana"
    delta = prepare_structural_delta(f.prior, parent_selection=f.parent_selection, selection=selection,
        edits=[AuthorizedCardEdit(collection="story_invitations", card_id=card.id, action="updated",
            allowed_authored_suffixes=["call_to_action/text", "giver_name"])])
    page = f.prior.page.model_copy(deep=True)
    page.story_invitations[0].giver_name, page.story_invitations[0].wiki_url = card.giver_name, card.wiki_url
    page.story_invitations[0].call_to_action.text = "The keeper Líana tends the records."
    candidate = draft_for(page, f.units[0]["evidence_id"])
    candidate.lore_links = []  # Only this authorized card's text/link intentions may change.
    candidate.field_evidence.append(AuthorFieldEvidence(field_path="/story_invitations/0/wiki_url",
        evidence_ids=[f.units[4]["evidence_id"]]))
    for row in candidate.field_evidence:
        if row.field_path in {"/story_invitations/0/call_to_action/text", "/story_invitations/0/giver_name"}:
            row.evidence_ids = [f.units[4]["evidence_id"]]
    plan = refinalize(f, selection)
    validate_correction_draft(bind_candidate(f, selection, plan, candidate), prior_draft=f.prior, delta=delta)
    candidate.page.story_invitations[0].title += " An unrelated title revision."
    with pytest.raises(ValueError, match="untouched authored text"):
        validate_correction_draft(bind_candidate(f, selection, plan, candidate), prior_draft=f.prior, delta=delta)


def test_explicitly_removed_card_keeps_other_work_and_reindexes_metadata(tmp_path):
    f = authoring_fixture(tmp_path)
    removed = f.prior.page.story_invitations[0].id
    selection = f.parent_selection.model_copy(deep=True)
    selection.story_invitations.pop(0)
    delta = prepare_structural_delta(f.prior, parent_selection=f.parent_selection, selection=selection,
        edits=[AuthorizedCardEdit(collection="story_invitations", card_id=removed, action="removed")])
    page = f.prior.page.model_copy(deep=True)
    page.story_invitations.pop(0)
    mapping = reindex_authoring_metadata(f.prior, page)
    assert "/story_invitations/0/call_to_action/text" not in mapping.path_map
    assert mapping.path_map["/story_invitations/1/title"] == "/story_invitations/0/title"
    candidate = draft_for(page, f.units[0]["evidence_id"], mapping.lore_links)
    validate_correction_draft(bind_candidate(f, selection, refinalize(f, selection), candidate),
        prior_draft=f.prior, delta=delta)


def test_coverage_only_cannot_replace_raw_evidence_or_clear_other_blockers(tmp_path):
    f = authoring_fixture(tmp_path, incomplete=True)
    selection = f.parent_selection.model_copy(update={"inventory_gaps": ["Unrelated initial-role uncertainty"]})
    result = reuse(f, selection)
    assert not result.prepared.structurally_complete
    assert "Unrelated initial-role uncertainty" in result.prepared.gaps
    raw = f.prior.model_dump(mode="json")
    raw["field_evidence"][0]["evidence_ids"] = [f.units[1]["evidence_id"]]
    with pytest.raises(ValueError, match="exact retained raw"):
        rebind_unchanged_author_draft(original_draft_payload=raw, prior_bound=f.bound,
            plan_proposal=f.proposal, parent_plan=f.parent_plan, parent_selection=f.parent_selection,
            parent_plan_proposal_sha256=digest(f.proposal.model_dump(mode="json")),
            selection=selection, depiction_key="opening", library=f.library,
            offered_evidence_ids=set(f.library._records), lore_targets=f.targets, source_packet=f.packet,
            required_account_keys=f.accounts, allowed_account_keys=f.accounts)


def test_existing_whole_page_writer_keeps_budget_and_real_original_proof_validation(tmp_path):
    f, selection, plan, delta, candidate = structural_fixture(tmp_path)
    saved, calls = {}, []
    def phase(*args, **options):
        calls.append((args, options))
        assert args[3].__name__ == "AuthorDraftPayload" and not options["source_tools"]
        assert args[5]["prior_manuscript"] == f.prior.page.model_dump(mode="json")
        assert args[5]["structural_correction"] == delta.model_dump(mode="json")
        assert options["max_turns"] == 1
        invalid = candidate.model_copy(deep=True)
        next(item for item in invalid.field_evidence if item.field_path == "/story_invitations/0/title").evidence_ids = ["undelivered-original"]
        with pytest.raises(ValueError, match="not delivered"):
            options["semantic_validator"](invalid, set(f.library._records))
        options["semantic_validator"](candidate, set(f.library._records))
        return SimpleNamespace(payload=candidate, offered=set(f.library._records), operation_id="exact-correction-writer")
    run = SimpleNamespace(library=f.library, save=lambda path, value: saved.update({path: value}), phase=phase,
        remaining_before_phase=lambda role, name: 1)
    result = write_corrected_author_draft(run, original_draft_payload=f.prior.model_dump(mode="json"),
        prior_bound=f.bound, plan_proposal=f.proposal, parent_plan=f.parent_plan,
        parent_plan_proposal_sha256=digest(f.proposal.model_dump(mode="json")),
        parent_selection=f.parent_selection, plan=plan, selection=selection, delta=delta,
        packet=f.packet, lore_targets=f.targets, max_turns=2)
    assert len(calls) == 1 and result.receipt.writer_phases == 1
    assert result.receipt.writing_calls is None  # Actual calls stay in the existing run accounting.
    assert result.receipt.writer_operation_id == "exact-correction-writer"
    assert result.receipt.path_reindex_sha256
    assert result.prepared.page.references and not result.receipt.publication_approved
    assert result.prepared.page.story_invitations[1].call_to_action.text == f.prior.page.story_invitations[0].call_to_action.text
