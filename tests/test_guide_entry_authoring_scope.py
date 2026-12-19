"""A readiness scope reaches writing only through an actual qualified card."""

from dataclasses import replace

import pytest
from test_guide_correction_entries import decision_for
from test_guide_entries import basis_for
from test_guide_entry_scope import scope as scope
from test_guide_maps import observation, qualified_catalog

from pipeline.research.guide_entries import (
    EntryMapProposal,
    GuideEntries,
    SelectionProposal,
    finalize_selection,
    qualify_entry_map,
)
from pipeline.research.guide_entry_scope import (
    bind_entry_scope_application,
    entry_claim_scope_inputs,
)
from pipeline.research.guide_models import GuideResearchPayload
from pipeline.research.guide_stories import StoryDecisionPayload, story_family_id, story_invitations
from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
from pipeline.research.projection import PageMetadata


@pytest.fixture
def qualified(scope):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    app = bind_entry_scope_application(decision_for(inputs, scope["description"]), inputs=inputs,
        owner_records=values["owner_records"], library=values["library"],
        offered_evidence_ids=values["offered_evidence_ids"])
    group = values["group"].model_copy(deep=True)
    group.entries[0].kind = "principal"
    payload = StoryDecisionPayload(groups=[group], omissions=values["omissions"], pair_decisions=[], source_gaps=[values["question"]])
    entry = group.entries[0]
    quest = next(q for q in values["quests"] if q.key == entry.quest_key)
    variant = quest.offer_variants[0]
    coordinates = observation(quest).model_copy(update={"quest_id": variant.quest_id, "npc_id": variant.npc_id,
        "giver_name": variant.giver_name, "faction": variant.faction,
        "giver_evidence_ids": variant.evidence_ids, "faction_evidence_ids": variant.evidence_ids})
    route = story_family_id("zone-town", quest) + "-" + entry.route_key
    resolution = qualify_entry_map(EntryMapProposal(route_key=route, coordinates=coordinates,
        external_coordinate_id=variant.external_coordinate_id), entry=entry, group=group, quests=values["quests"],
        library=values["library"], sources=scope["active"], map_catalog=qualified_catalog(), depiction_key="standing",
        offered_evidence_ids=values["offered_evidence_ids"], entry_scopes=(app,))
    maps = {route: resolution}
    cards, gaps = story_invitations(payload, zone_id="zone-town", quests=values["quests"], maps=maps,
        entry_scopes=(app,), library=values["library"], offered_evidence_ids=values["offered_evidence_ids"])
    assert cards and not gaps
    basis = basis_for(values["library"], PageMetadata("zone-town", "zone", "The Town", "https://warcraft.wiki.gg/wiki/Town"))
    other = values["question"].model_copy(update={"key": "map-unknown", "question": "Which other map is valid?"})
    brief = basis.brief.model_copy(update={"open_questions": [values["question"], other], "omissions": []}, deep=True)
    raw = dict(brief=brief.model_dump(mode="json"), candidates=[], coverage=[],
        question_routes=[dict(question_key=q.key, phase="entries") for q in brief.open_questions],
        omission_links=[dict(omission_subject="Required opening", question_keys=[values["question"].key]),
            dict(omission_subject="Mixed map precision", question_keys=[values["question"].key, other.key])])
    raw["brief"]["omissions"] = [dict(subject=subject, essential=True, reason="Original unmet duty.",
        evidence_ids=[scope["description"]]) for subject in ("Required opening", "Mixed map precision", "Unlinked cause")]
    research = GuideResearchPayload.model_validate(raw)
    basis = replace(basis, brief=research.brief, research=research)
    entries = GuideEntries(None, payload, tuple(cards), maps, tuple(values["quests"]),
        frozenset(values["offered_evidence_ids"]), frozenset(values["library"].documents), basis.source_packet,
        (), (), basis.inventory, (values["question"],), (app,))
    proposal = SelectionProposal(landmarks=[], characters=[], questions=brief.open_questions,
        coverage=[dict(section=s, complete=True, evidence_ids=[scope["description"]], reason="Complete inventory.")
                  for s in ("landmarks", "story_invitations")])
    selected = finalize_selection(proposal, basis=basis, entries=entries, library=values["library"])
    return values, basis, entries, selected, brief.open_questions


def test_qualified_public_opening_projects_only_its_linked_omission_and_preserves_history(qualified):
    values, basis, entries, selection, questions = qualified
    original = basis.brief.model_dump(mode="json")
    result = authoring_basis_with_entry_dispositions(basis, questions, entries=entries, selection=selection,
        library=values["library"], offered_evidence_ids=set(values["offered_evidence_ids"]))
    assert [item.subject for item in result.brief.omissions] == ["Mixed map precision", "Unlinked cause"]
    assert result.brief.open_questions == questions
    assert questions[0].material and questions[0].status == "open"
    assert basis.brief.model_dump(mode="json") == original
    assert result.research is basis.research and result.blockers == basis.blockers
    scope_packet = result.source_packet["publication_scope"]["entry_claim_scope_decisions"][0]
    assert scope_packet["retained_question"] == questions[0].model_dump(mode="json")
    assert scope_packet["supported_public_opening"]["call_to_action"] == entries.story_cards[0].call_to_action.text
    assert scope_packet["excluded_precision"]
    assert {item["subject"] for item in scope_packet["original_linked_omissions"]} == {"Required opening", "Mixed map precision"}
    assert not selection.inventory_complete  # Separate unresolved map question remains blocking.


def later_question_basis(basis, questions):
    """The entry owner added its exact question after the original basis phase."""
    raw = basis.research.model_dump(mode="json")
    raw["brief"]["open_questions"] = [questions[1].model_dump(mode="json")]
    raw["question_routes"] = []
    raw["omission_links"] = []
    research = GuideResearchPayload.model_validate(raw)
    return replace(basis, brief=research.brief, research=research)


def test_later_owner_question_scope_reaches_writing_without_clearing_unlinked_original_omissions(qualified):
    values, basis, entries, selection, questions = qualified
    basis = later_question_basis(basis, questions)
    result = authoring_basis_with_entry_dispositions(basis, questions, entries=entries, selection=selection,
        library=values["library"], offered_evidence_ids=set(values["offered_evidence_ids"]))
    assert result.brief.omissions == basis.brief.omissions
    assert result.brief.open_questions == basis.brief.open_questions
    assert result.research is basis.research
    scoped = result.source_packet["publication_scope"]["entry_claim_scope_decisions"][0]
    assert scoped["retained_question"] == questions[0].model_dump(mode="json")
    assert scoped["original_linked_omissions"] == []


@pytest.mark.parametrize("flaw", ["no-map", "map-identity", "no-card", "not-selected", "changed-question"])
def test_scope_alone_cannot_clear_missing_or_changed_public_entry(qualified, flaw):
    values, basis, entries, selection, questions = qualified
    if flaw == "no-map":
        entries = replace(entries, map_resolutions={})
    elif flaw == "map-identity":
        maps = {key: value.model_copy(update={"entry_document_id": "different-original"}) for key, value in entries.map_resolutions.items()}
        entries = replace(entries, map_resolutions=maps)
    elif flaw == "no-card":
        entries = replace(entries, story_cards=())
    elif flaw == "not-selected":
        selection = selection.model_copy(update={"story_invitations": []})
    else:
        questions = [questions[0].model_copy(update={"question": "A substituted factual question"}), questions[1]]
        with pytest.raises(ValueError):
            authoring_basis_with_entry_dispositions(basis, questions, entries=entries, selection=selection,
                library=values["library"], offered_evidence_ids=set(values["offered_evidence_ids"]))
        return
    result = authoring_basis_with_entry_dispositions(basis, questions, entries=entries, selection=selection,
        library=values["library"], offered_evidence_ids=set(values["offered_evidence_ids"]))
    assert result.brief.omissions == basis.brief.omissions
    assert "publication_scope" not in result.source_packet


@pytest.mark.parametrize("later_created", [False, True])
def test_fresh_whole_source_review_receives_the_same_qualified_projection_and_readers_do_not(qualified, later_created):
    from test_guide_authoring import draft_for, plain_page, plan_for
    from test_guide_review import ReviewRun

    from pipeline.research.guide_authoring import finalize_author_draft
    from pipeline.research.guide_research import select_guide_sources
    from pipeline.research.guide_review import review_guide

    values, basis, entries, selection, questions = qualified
    if later_created:
        basis = later_question_basis(basis, questions)
    library, offered = values["library"], set(values["offered_evidence_ids"])
    authored = authoring_basis_with_entry_dispositions(basis, questions, entries=entries, selection=selection,
        library=library, offered_evidence_ids=offered)
    page = plain_page().model_copy(update={"zone_id": selection.page_id, "name": selection.name,
        "wiki_url": selection.wiki_url, "landmarks": [], "story_invitations": list(entries.story_cards)})
    eid = entries.story_cards[0].entry_ref
    eid = next(q for q in entries.quests if q.key == eid).field_evidence["description"][0]
    _, plan, _ = plan_for(page, library, [{"evidence_id": eid}], selection=selection)
    draft = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=offered, lore_targets=[])
    authored = replace(authored, source_packet={**authored.source_packet,
        **select_guide_sources(library, offered_evidence_ids=offered, required_evidence_ids=offered,
                              max_chars=220000, max_records=1024)})
    run = ReviewRun(eid)
    run.library = library
    reviewed = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=authored)
    assert len(reviewed.reader_reviews) == 6
    source = run.calls[0][2]
    assert source["publication_scope"] == authored.source_packet["publication_scope"]
    assert source["checked_basis"]["brief"]["open_questions"][0]["status"] == "open"
    expected = {"Mixed map precision", "Unlinked cause"} | ({"Required opening"} if later_created else set())
    assert {item["subject"] for item in source["checked_basis"]["brief"]["omissions"]} == expected
    assert source["publication_scope"]["entry_claim_scope_decisions"][0]["retained_question"] == questions[0].model_dump(mode="json")
    for _, _, packet, _ in run.calls[1:]:
        assert "publication_scope" not in packet and "source_records" not in packet
